"""Encoding-permutation test of the single-source ISA claim (research/differentiators.md, idea 2.1).

For several seeds: copy the repo into a temporary directory, re-encode isa/isa.yaml there with
tools/isa_shuffle.py (new opcode numbers, new enum values, operand/header/config fields moved), regenerate
with tools/gen_isa.py, and then
  * run the whole existing test suite against the copy in a subprocess,
  * assemble every example and check that the words changed but the disassembly and the model's pin
    waveforms and FIFO output are identical to the unshuffled repo,
  * compile any src/*.v RTL with iverilog against the re-encoded kairos_isa.vh.
If anything passes only with the original numbering, some file hard-codes an encoding.

Known hard-codings live in files this test does not own. They are listed in KNOWN_BREAKAGE with the
fix; a case whose only failures are known ones is reported as xfail (so the finding stays visible and
the case turns green by itself once the fix lands). Set KAIROS_SHUFFLE_STRICT=1 to make them fail.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
THIS = pathlib.Path(__file__).name
STRICT = os.environ.get("KAIROS_SHUFFLE_STRICT") == "1"

# (seed, shuffle options). "enums": opcodes stay in 0-15 and only numbers change; "layout": also move
# operand and config fields; "all": opcodes anywhere in the 5-bit field and the header reordered too.
MODES = {
    "enums": [],
    "layout": ["--fields", "--config"],
    "all": ["--all"],
}
CASES = [(1, "enums"), (2, "enums"), (3, "layout"), (4, "layout"), (1, "all"), (3, "all"), (4, "all")]

KNOWN_BREAKAGE = {
    "tests/test_isa_model.py::test_disassembler_roundtrip_random_words":
        "tests/test_isa_model.py:539 hard-codes the irq_mode values as rng.choice([0, 1, 2]); a permuted "
        "irq_mode uses 3, so disasm.py raises KeyError. Fix: delete the line (the field is already drawn "
        "from ENUMS['irq_mode'] above) or use rng.choice(list(ENUMS['irq_mode'].values())).",
    "tests/test_isa_model.py::test_unused_opcode_halts":
        "tests/test_isa_model.py:566 hard-codes '.word 0x80000000' as an unused opcode: that assumes the "
        "opcode sits in [31:27] and that 16 is unassigned. With the header reordered the word decodes as a "
        "real instruction whose enum fields are 0, and model.py raises KeyError on enum values the ISA "
        "does not assign (see model.py INV lookups). Fix: build the word from the tables, e.g. "
        "put(0, HDR['opcode'], min(set(range(1 << w)) - used_opcodes)).",
}

PROBE = r'''
import json, pathlib, re, sys
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / "tools"))
from kairos.asm import assemble
from kairos.disasm import disassemble_word
from kairos.model import Chip

BIT = 432
def uart_wave(data, lead=300):
    w = [1] * lead
    for b in data:
        w += [0] * BIT + sum(([(b >> k) & 1] * BIT for k in range(8)), []) + [1] * 2 * BIT
    return w

# A line-unit program that never sets enc_mode: it relies on the power-on encoding being NRZ *by name*.
# Its pin waveform and the bits it reads back must not change when the enc_mode values are permuted.
LINE_DEFAULT_ENC = """
.program line_default_enc
.set_base uo0 1
.line_out uo0
.line_in uo0
.shift out right
.shift in right
    set pins, 1
    cfg bit_period, 10
.wrap_target
    set x, 0x0D2                ; first bit 0: an edge for the receiver to lock on
    mov osr, x
    out line, 9
    in line, 9
    push
.wrap
"""
def disasm(p):
    """Disassembly with ALU immediates written as status_<name> in the source shown by that name: the mask's
    number follows the (shuffled) STATUS bit position, like an opcode, so only the name must match."""
    out = [disassemble_word(w) for w in p.words]
    for addr, _, src in p.listing:
        m = re.search(r"\bstatus_\w+", src.split(";")[0])
        if m:
            out[addr] = re.sub(r"\d+$", m.group(0), out[addr])
    return out

sources = [(path.name, path.read_text(), path.stem) for path in sorted((root / "examples").glob("*.kasm"))]
sources.append(("_line_default_enc", LINE_DEFAULT_ENC, "line_default_enc"))
out = {}
for name, src, stem in sources:
    p = assemble(src, stem)
    # same stimulus for every example: host pushes bytes to engine 0, a UART byte stream on ui0,
    # host pops engine 0. Record every change of the tt_um outputs and every popped word.
    data = [0x48, 0x00, 0xFF, 0xA5, 0x5A]
    wave = uart_wave([0x69, 0x81, 0x00, 0xFF])
    c = Chip()
    c.load(0, p)
    queue, last, changes, pops = list(data), None, [], []
    for cyc in range(434 * 11 * (len(data) + 2)):
        if queue and c.host_push(0, queue[0]):
            queue.pop(0)
        c.ui_in = wave[cyc] if cyc < len(wave) else 1
        c.clock()
        o = c.outputs()
        if o != last:
            changes.append([cyc, *o])
            last = o
        w = c.host_pop(0)
        if w is not None:
            pops.append([cyc, w])
    out[name] = {"words": p.words, "config": p.config_words(),
                      "disasm": disasm(p),
                      "changes": changes, "pops": pops, "halted": c.engines[0].halted,
                      "retired": c.engines[0].retired}
print(json.dumps(out))
'''


def _run(cmd, cwd, **kw):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env, **kw)


def make_copy(dst):
    ign = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc")
    for d in ("isa", "tools", "tests", "examples"):
        shutil.copytree(ROOT / d, dst / d, ignore=ign)
    (dst / "src").mkdir()
    for f in list((ROOT / "src").glob("*.vh")) + list((ROOT / "src").glob("*.v")):
        shutil.copy2(f, dst / "src" / f.name)
    return dst


def probe(root, tmp):
    script = tmp / "probe_examples.py"
    script.write_text(PROBE)
    r = _run([sys.executable, "-I", str(script), str(root)], cwd=tmp)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    return probe(ROOT, tmp_path_factory.mktemp("baseline"))


@pytest.fixture(scope="module", params=CASES, ids=[f"seed{s}-{m}" for s, m in CASES])
def shuffled(request, tmp_path_factory):
    seed, mode = request.param
    tmp = tmp_path_factory.mktemp(f"shuffle{seed}{mode}")
    root = make_copy(tmp / "repo")
    r = _run([sys.executable, str(root / "tools" / "isa_shuffle.py"), "--seed", str(seed), "--root", str(root),
              "--in-place", *MODES[mode]], cwd=root)
    assert r.returncode == 0, r.stdout + r.stderr
    r = _run([sys.executable, str(root / "tools" / "gen_isa.py")], cwd=root)
    assert r.returncode == 0, r.stdout + r.stderr
    for gen in ("src/kairos_isa.vh", "tools/kairos/isa_tables.py"):
        assert (root / gen).read_text() != (ROOT / gen).read_text(), f"shuffle did not change {gen}"
    return seed, mode, root, tmp


def test_existing_suite_passes_on_shuffled_isa(shuffled):
    seed, mode, root, _ = shuffled
    r = _run([sys.executable, "-m", "pytest", "-q", "-rfE", "-p", "no:cacheprovider",
              f"--ignore=tests/{THIS}",
              "--ignore=tests/test_requirements.py",   # repo metadata (info.yaml, docs), not ISA-dependent
              "--ignore=tests/test_formal_results.py",  # formal evidence file (not copied), not ISA-dependent
              "--ignore=tests/test_render_claims.py",   # write-up renderer on its own temp roots, not ISA-dependent
              "tests"], cwd=root)
    failed = sorted(set(re.findall(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$", r.stdout, flags=re.M)))
    summary = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr
    assert r.returncode in (0, 1), r.stdout + r.stderr          # 0 = all passed, 1 = some failed
    unknown = [t for t in failed if t not in KNOWN_BREAKAGE]
    assert not unknown, f"seed {seed} ({mode}): new failures {unknown}\n{summary}\n{r.stdout[-4000:]}"
    assert r.returncode == 0 or failed, r.stdout
    if failed:
        msg = f"seed {seed} ({mode}): {summary}; known hard-codings: " + " | ".join(KNOWN_BREAKAGE[t] for t in failed)
        if STRICT:
            pytest.fail(msg)
        pytest.xfail(msg)


def test_examples_reencode_but_behave_identically(shuffled, baseline):
    seed, mode, root, tmp = shuffled
    got = probe(root, tmp)
    assert set(got) == set(baseline) and got, "examples missing"
    for name, base in baseline.items():
        new = got[name]
        assert len(new["words"]) == len(base["words"])
        assert new["words"] != base["words"], f"{name}: shuffle did not change the encoding"
        changed = sum(a != b for a, b in zip(new["words"], base["words"]))
        assert changed >= len(base["words"]) // 2, f"{name}: only {changed} words changed"
        if mode != "enums":
            assert new["config"] != base["config"], f"{name}: config fields did not move"
        assert new["disasm"] == base["disasm"], name
        for k in ("changes", "pops", "halted", "retired"):
            assert new[k] == base[k], f"{name}: model behaviour differs in {k}"
    # the UART TX waveform really is a UART waveform, not two identical empty traces
    assert len(baseline["uart_tx.kasm"]["changes"]) > 20
    assert len(baseline["uart_rx.kasm"]["pops"]) >= 3
    # the program without `cfg enc_mode` really sends NRZ and reads its own bits back
    assert len(baseline["_line_default_enc"]["changes"]) > 20
    assert {w for _, w in baseline["_line_default_enc"]["pops"]} == {0x0D2 << 23}


# --------------------------------------------------------------------------- RTL
def _rtl_files(root):
    return sorted((root / "src").glob("*.v"))


def _stubs(files, tmp):
    """Port-compatible empty modules for modules that are instantiated but not (yet) in src/."""
    text = "\n".join(re.sub(r"//[^\n]*|/\*.*?\*/", "", f.read_text(), flags=re.S) for f in files)
    defined = set(re.findall(r"\bmodule\s+(\w+)", text))
    stubs = []
    for m in re.finditer(r"\b(\w+)\s*(#\s*\()?", text):
        mod = m.group(1)
        if mod in defined or not mod.startswith("kairos_"):
            continue
        pos, params = m.end(), set()
        if m.group(2):
            depth, start = 1, pos
            while depth and pos < len(text):
                depth += {"(": 1, ")": -1}.get(text[pos], 0)
                pos += 1
            params = set(re.findall(r"\.(\w+)\s*\(", text[start:pos]))
        inst = re.match(r"\s*(\w+)\s*\(", text[pos:])
        if not inst:
            continue
        pos += inst.end()
        depth, start = 1, pos
        while depth and pos < len(text):
            depth += {"(": 1, ")": -1}.get(text[pos], 0)
            pos += 1
        body, ports, d = text[start:pos - 1], [], 0
        for i, ch in enumerate(body):
            d += {"(": 1, ")": -1}.get(ch, 0)
            if ch == "." and d == 0:
                pm = re.match(r"\.(\w+)", body[i:])
                if pm:
                    ports.append(pm.group(1))
        ps = "".join(f"parameter {p} = 1; " for p in sorted(params))
        stubs.append(f"module {mod}({', '.join(ports)}); {ps}"
                     + "".join(f"input [63:0] {p}; " for p in ports) + "endmodule")
        defined.add(mod)
    if not stubs:
        return []
    path = tmp / "missing_module_stubs.v"
    path.write_text("\n".join(stubs) + "\n")
    return [path]


def _compile(root, tmp):
    files = _rtl_files(root)
    cmd = ["iverilog", "-g2012", "-I", str(root / "src"), "-o", str(tmp / "a.out"),
           *map(str, files), *map(str, _stubs(files, tmp))]
    r = _run(cmd, cwd=tmp)
    return r.returncode, (r.stdout + r.stderr).replace(str(root), "<root>")


@pytest.mark.skipif(not shutil.which("iverilog"), reason="iverilog not installed")
@pytest.mark.skipif(not _rtl_files(ROOT), reason="no RTL in src/")
def test_rtl_compiles_against_shuffled_header(shuffled, tmp_path):
    _, _, root, _ = shuffled
    (tmp_path / "base").mkdir()
    (tmp_path / "shuf").mkdir()
    base_rc, base_log = _compile(ROOT, tmp_path / "base")
    rc, log = _compile(root, tmp_path / "shuf")
    if base_rc == 0:
        assert rc == 0, log
    else:      # RTL already broken before shuffling: the shuffle must not change the diagnostics
        assert (rc, log) == (base_rc, base_log), log


def test_rtl_has_no_magic_numbers():
    r = _run([sys.executable, str(ROOT / "tools" / "check_no_magic_numbers.py")], cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


# --------------------------------------------------------------------------- the shuffler itself
def _shuffle_mod():
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import isa_shuffle
    finally:
        sys.path.pop(0)
    return isa_shuffle


def test_shuffler_keeps_meaning_and_changes_every_encoding_class():
    import yaml
    sh = _shuffle_mod()
    gen = sh._load_gen()
    spec = yaml.safe_load((ROOT / "isa" / "isa.yaml").read_text())
    for seed in range(20):
        new = sh.shuffle(spec, seed, "full", True, True, True)
        gen.validate(new)
        assert new == sh.shuffle(spec, seed, "full", True, True, True), "not deterministic"
        assert list(new["instructions"]) == list(spec["instructions"])
        for ename, e in spec["enums"].items():
            assert list(new["enums"][ename]["values"]) == list(e["values"])
            assert new["enums"][ename]["values"] != e["values"], ename
        for iname, ins in spec["instructions"].items():
            for fname, f in ins["fields"].items():
                g = new["instructions"][iname]["fields"][fname]
                assert g["msb"] - g["lsb"] == f["msb"] - f["lsb"]
        assert [i["opcode"] for i in new["instructions"].values()] != \
               [i["opcode"] for i in spec["instructions"].values()]
        assert new["header"] != spec["header"]
        # an enum-only shuffle must not touch layout
        only = sh.shuffle(spec, seed)
        gen.validate(only)
        assert only["header"] == spec["header"] and only["engine_config"] == spec["engine_config"]
        assert all(only["instructions"][i]["fields"].keys() == spec["instructions"][i]["fields"].keys()
                   for i in spec["instructions"])
        assert max(i["opcode"] for i in only["instructions"].values()) < 16
