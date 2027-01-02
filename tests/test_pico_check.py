"""tools/pico_check: wire format (Python and the firmware's C parser), capture readers, compare, and the
harness timing model. None of this touches hardware: the firmware has never run on a Pico."""
import json
import os
import random
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PC_DIR = ROOT / "tools" / "pico_check"
sys.path.insert(0, str(PC_DIR))

import capture as CAP  # noqa: E402
import case_format as F  # noqa: E402
import pico_check as K  # noqa: E402

DATA = Path(os.path.expanduser("~/hermes-exp/census-data"))
PIOASM = Path(os.path.expanduser("~/hermes-exp/toolsrc/pico-sdk/tools/pioasm/build/pioasm"))
HAVE_CENSUS = DATA.is_dir() and PIOASM.exists() and (ROOT / "census" / "results.json").exists()
needs_census = pytest.mark.skipif(not HAVE_CENSUS, reason="census results / blobs / pioasm not available")


# ----------------------------------------------------------------------------------------------- helpers
def rand_case(rng, **over):
    prog_len = rng.randint(1, 30)
    c = {"origin": rng.choice([-1, 0, 32 - prog_len]), "wrap_target": rng.randrange(prog_len),
         "wrap": rng.randrange(prog_len), "entry": rng.randrange(prog_len), "sideset_bits": rng.randint(0, 5),
         "flags": rng.randrange(64), "pull_thresh": rng.randint(1, 32), "push_thresh": rng.randint(1, 32),
         "fifo_join": rng.randint(0, 2), "status_sel": rng.randint(0, 1), "status_n": rng.randrange(8),
         "out_base": 8, "out_count": rng.randint(0, 4), "set_base": 8, "set_count": rng.randint(0, 4),
         "in_base": 5, "sideset_base": 9, "jmp_pin": 6, "stim_base": 5, "stim_count": 2, "trigger_pin": 4,
         "clkdiv_int": 125, "clkdiv_frac": 0, "sm0_pin_mask": 0b111100000000, "init_dir_mask": 0b001100000000,
         "init_val_mask": 0b000100000000, "stim_init": rng.randrange(4) << 5, "n_cycles": 400,
         "rx_max": rng.randrange(1000), "instr": [rng.randrange(1 << 16) for _ in range(prog_len)],
         "tx": [rng.getrandbits(32) for _ in range(rng.randrange(300))],
         "stim": [rng.getrandbits(32) for _ in range(110)]}
    if c["flags"] & F.F_SIDE_OPT and c["sideset_bits"] == 0:
        c["sideset_bits"] = 1
    c.update(over)
    return c


def fake_exp(rng, cycles=300):
    """A hand-made expectation (no census needed): SM0 drives GPIO 8, 9 (9 sometimes undriven), stimulus on
    GPIO 5, 6."""
    def wave(p_tog, z=False):
        s, v = [], "0"
        for _ in range(cycles):
            if rng.random() < p_tog:
                v = rng.choice("01Z") if z else ("1" if v == "0" else "0")
            s.append(v)
        return "".join(s)
    stim = {str(p): "".join(rng.choice("01") for _ in range(cycles + 1)) for p in (5, 6)}
    return {"case_file": "fake.bin", "program": {"name": "fake"}, "cycles": cycles, "clkdiv": 125,
            "trigger_gpio": 4, "channel_gpio": {str(i): 4 + i for i in range(8)}, "sm0_pins": [8, 9],
            "stim_pins": [5, 6], "expected": {"8": wave(0.2), "9": wave(0.1, z=True)},
            "expected_init": {"8": "0", "9": "Z"}, "stimulus": stim, "rx_expected": [1, 2, 3]}


def cmp_file(tmp_path, exp, ext, run=None, rate=24e6, **kw):
    p = str(tmp_path / ("c" + ext))
    K.write_synth(p, exp, rate=rate, **kw)
    return K.compare(exp, CAP.load_capture(p), run)


# ----------------------------------------------------------------------------------------------- wire format
def test_case_roundtrip_python():
    rng = random.Random(1)
    for _ in range(200):
        c = rand_case(rng)
        back = F.decode_case(F.encode_case(c))
        for k, v in c.items():
            assert back[k] == v, k


@pytest.mark.parametrize("field,value", [("instr", []), ("instr", [0] * 31), ("wrap", 40), ("sideset_bits", 6),
                                         ("pull_thresh", 0), ("fifo_join", 3), ("stim_base", 8),
                                         ("clkdiv_int", 0), ("init_dir_mask", 1), ("n_cycles", 0),
                                         ("n_cycles", 10 ** 6), ("trigger_pin", 30), ("stim", [])])
def test_case_rejects(field, value):
    c = rand_case(random.Random(2), **{field: value})
    with pytest.raises(F.FormatError):
        F.encode_case(c)


def test_frame_and_responses():
    payload = b"\x01\x02hello"
    fr = F.frame(payload)
    it = iter([b"x", b"y"] + [bytes([b]) for b in F.frame(payload, b"PCR1")])
    buf = b"".join(it)
    pos = [0]

    def read(n):
        out = buf[pos[0]:pos[0] + n]
        pos[0] += n
        return out
    assert F.read_frame(read) == payload
    assert fr[:4] == b"PCK1" and int.from_bytes(fr[-4:], "little") == zlib.crc32(payload)
    rx = [5, 6, 0xFFFFFFFF]
    r = F.decode_response(F.encode_result({"status": 0, "sys_clk_hz": 125000000, "run_us": 7}, rx))
    assert r["rx"] == rx and r["rx_count"] == 3 and r["sys_clk_hz"] == 125000000 and r["run_us"] == 7


@pytest.fixture(scope="module")
def hosttest(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no host C compiler")
    exe = tmp_path_factory.mktemp("hosttest") / "pck_hosttest"
    fw = PC_DIR / "firmware"
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-o", str(exe),
                    str(fw / "hosttest" / "pck_hosttest.c"), str(fw / "case_format.c")], check=True)
    return str(exe)


def _c_parse(exe, path):
    out = subprocess.run([exe, "parse", str(path)], capture_output=True, text=True)
    return dict(ln.split("=", 1) for ln in out.stdout.splitlines() if "=" in ln)


def test_c_parser_matches_python(hosttest, tmp_path):
    rng = random.Random(3)
    for i in range(60):
        c = rand_case(rng)
        p = tmp_path / f"c{i}.bin"
        p.write_bytes(F.encode_case(c))
        got = _c_parse(hosttest, p)
        assert got["err"] == "0", got
        for k, v in c.items():
            if k == "instr":
                assert got["instr"] == ",".join(map(str, v))
            elif k == "tx":
                assert int(got["tx_sum"]) == sum(w * (j + 1) for j, w in enumerate(v))
            elif k == "stim":
                assert int(got["stim_sum"]) == sum(w * (j + 1) for j, w in enumerate(v))
            else:
                assert int(got[k]) == v, k


def test_c_parser_rejects(hosttest, tmp_path):
    good = F.encode_case(rand_case(random.Random(4)))
    bad = {"short": good[:40], "length": good + b"\0\0\0\0", "version": b"\x02" + good[1:],
           "prog_len": good[:2] + b"\x00" + good[3:]}
    for name, b in bad.items():
        p = tmp_path / f"{name}.bin"
        p.write_bytes(b)
        assert _c_parse(hosttest, p)["err"] != "0", name


def test_c_result_and_crc(hosttest, tmp_path):
    p = tmp_path / "r.bin"
    subprocess.run([hosttest, "result", str(p), "37", "0"], check=True)
    r = F.decode_response(p.read_bytes())
    assert r["rx"] == [(i * 0x9E3779B9) & 0xFFFFFFFF for i in range(37)]
    assert (r["status"], r["sys_clk_hz"], r["tx_left"], r["fdebug"], r["sm0_pc"], r["irq_flags"], r["run_us"],
            r["prefill_tx0"], r["prefill_tx1"]) == (0, 125000000, 7, 0x01000000, 3, 5, 2600, 4, 8)
    q = tmp_path / "blob"
    q.write_bytes(bytes(range(256)) * 9)
    out = subprocess.run([hosttest, "crc", str(q)], capture_output=True, text=True, check=True).stdout
    assert int(out) == zlib.crc32(q.read_bytes())


# ----------------------------------------------------------------------------------------------- compare
@pytest.mark.parametrize("ext", [".sr", ".vcd", ".csv", ".saleae.csv"])
@pytest.mark.parametrize("ppm", [0, 300, -300])
def test_synthetic_match(tmp_path, ext, ppm):
    exp = fake_exp(random.Random(5))
    r = cmp_file(tmp_path, exp, ext, ppm=ppm)
    assert r["verdict"] == "match", r
    assert r["pre_trigger_checked"]


def test_synthetic_match_low_rate(tmp_path):
    exp = fake_exp(random.Random(6))
    assert cmp_file(tmp_path, exp, ".sr", rate=8e6, ppm=100)["verdict"] == "match"


@pytest.mark.parametrize("ext", [".sr", ".vcd"])
def test_flipped_pin(tmp_path, ext):
    exp = fake_exp(random.Random(7))
    k = 123
    r = cmp_file(tmp_path, exp, ext, corrupt=lambda g, t, v: v ^ 1 if (g == 8 and t == k) else v)
    assert r["verdict"] == "mismatch"
    assert r["first_mismatch"]["cycle"] == k and r["first_mismatch"]["gpios"] == [8]
    assert r["mismatching_cycles"] == 1


def test_flipped_pin_before_enable(tmp_path):
    exp = fake_exp(random.Random(7))
    r = cmp_file(tmp_path, exp, ".sr", corrupt=lambda g, t, v: 1 if (g == 8 and t < 0) else v)
    assert r["verdict"] == "mismatch" and r["first_mismatch"]["cycle"] == -1


def test_shifted_cycle(tmp_path):
    """GPIO 8 one PIO cycle late (pio_ref one cycle early): mismatch at its first transition."""
    exp = fake_exp(random.Random(8))
    e = exp["expected"]["8"]
    first = next(t for t in range(1, len(e)) if e[t] != e[t - 1])

    def late(g, t, v):
        if g != 8 or t < 1:
            return v
        return int(e[min(t, len(e)) - 1])
    r = cmp_file(tmp_path, exp, ".vcd", corrupt=late)
    assert r["verdict"] == "mismatch"
    assert r["first_mismatch"]["cycle"] == first and r["first_mismatch"]["gpios"] == [8]


def test_all_sm0_pins_shifted(tmp_path):
    exp = fake_exp(random.Random(9))
    exp["expected"]["9"] = exp["expected"]["9"].replace("Z", "0")
    es = {g: exp["expected"][str(g)] for g in (8, 9)}
    first = min(next(t for t in range(1, len(s)) if s[t] != s[t - 1]) for s in es.values())
    r = cmp_file(tmp_path, exp, ".sr",
                 corrupt=lambda g, t, v: int(es[g][min(t, len(es[g])) - 1]) if g in es and t >= 1 else v)
    assert r["verdict"] == "mismatch" and r["first_mismatch"]["cycle"] == first


def test_stimulus_problem_is_unusable(tmp_path):
    exp = fake_exp(random.Random(10))
    r = cmp_file(tmp_path, exp, ".sr", corrupt=lambda g, t, v: v ^ 1 if (g == 6 and t == 50) else v)
    assert r["verdict"] == "unusable" and "stimulus on GPIO 6" in r["reason"] and "cycle 50" in r["reason"]


def test_unusable_captures(tmp_path):
    exp = fake_exp(random.Random(11))
    assert "capture ends" in cmp_file(tmp_path, exp, ".sr", post_cycles=-100)["reason"]
    r = cmp_file(tmp_path, exp, ".sr", corrupt=lambda g, t, v: 0 if g == 4 else v)
    assert r["verdict"] == "unusable" and "trigger" in r["reason"]
    # samplerate in the file wrong by 2x: the cycle period is off by 100 %
    init, ch, t0, t1, names = K.synth(exp)
    p = str(tmp_path / "wrong.sr")
    CAP.write_sr(p, 12e6, names, CAP.render_samples(init, ch, names, 24e6, t0, t1))
    r = K.compare(exp, CAP.load_capture(p))
    assert r["verdict"] == "unusable" and "cycle-clock" in r["reason"], r
    # missing channel
    init.pop("D5")
    ch.pop("D5")
    p = str(tmp_path / "missing.vcd")
    CAP.write_vcd(p, t0, t1, init, ch)
    r = K.compare(exp, CAP.load_capture(p))
    assert r["verdict"] == "unusable" and "no channel for GPIO [9]" in r["reason"]


def test_soft_z_not_judged(tmp_path):
    exp = fake_exp(random.Random(12))
    e = "0" * 10 + "1" * 5 + "Z" * 285
    exp["expected"]["9"] = e
    # pin still high for one cycle after release (slow pull-down): not a mismatch
    r = cmp_file(tmp_path, exp, ".sr", corrupt=lambda g, t, v: 1 if (g == 9 and t == 15) else v)
    assert r["verdict"] == "match" and r["soft_z_samples"] == 1
    # ... but still high 3 cycles later is
    r = cmp_file(tmp_path, exp, ".sr", corrupt=lambda g, t, v: 1 if (g == 9 and t == 18) else v)
    assert r["verdict"] == "mismatch" and r["first_mismatch"]["cycle"] == 18


def test_rx_compare(tmp_path):
    exp = fake_exp(random.Random(13))
    ok = {"status": 0, "rx": [1, 2, 3, 4, 5], "sys_clk_hz": 125000000}
    assert cmp_file(tmp_path, exp, ".sr", run=ok)["rx"]["verdict"] == "match"
    r = cmp_file(tmp_path, exp, ".sr", run={**ok, "rx": [1, 7, 3]})
    assert r["verdict"] == "mismatch" and r["rx"]["index"] == 1
    r = cmp_file(tmp_path, exp, ".sr", run={**ok, "rx": [1, 2]})
    assert r["verdict"] == "mismatch" and r["rx"]["index"] == 2
    r = cmp_file(tmp_path, exp, ".sr", run={**ok, "status": 14})
    assert r["verdict"] == "unusable"


def test_channel_map(tmp_path):
    exp = fake_exp(random.Random(14))
    init, ch, t0, t1, names = K.synth(exp)
    ren = {f"D{i}": f"GP{4 + i}" for i in range(8)}
    p = str(tmp_path / "m.vcd")
    CAP.write_vcd(p, t0, t1, {ren[k]: v for k, v in init.items()}, {ren[k]: v for k, v in ch.items()})
    cm = {f"GP{4 + i}": 4 + i for i in range(8)}
    assert K.compare(exp, CAP.load_capture(p), channel_map=cm)["verdict"] == "match"


def test_talk_with_fake_firmware():
    """run's protocol code against a Python stand-in for the firmware (not the real USB firmware)."""
    payload = F.encode_case(rand_case(random.Random(15)))

    class FakePico:
        def __init__(self):
            self.inbuf, self.out, self.timeout, self.state = b"", b"", 1.0, "idle"

        def write(self, b):
            self.inbuf += b
            while True:
                if self.state == "idle" and self.inbuf.startswith(b"PCKH"):
                    self.inbuf = self.inbuf[4:]
                    self.out += F.frame(bytes([F.R_INFO, 0, 1, 0]) + (125000000).to_bytes(4, "little") + b"fake",
                                        b"PCR1")
                elif self.state == "idle" and self.inbuf.startswith(b"PCK1") and len(self.inbuf) >= 8:
                    n = int.from_bytes(self.inbuf[4:8], "little")
                    if len(self.inbuf) < 12 + n:
                        return
                    body = self.inbuf[8:8 + n]
                    assert zlib.crc32(body) == int.from_bytes(self.inbuf[8 + n:12 + n], "little")
                    F.decode_case(body)
                    self.inbuf = self.inbuf[12 + n:]
                    self.out += F.frame(bytes([F.R_READY, 0, 1, 0]) + (125000000).to_bytes(4, "little"), b"PCR1")
                    self.state = "ready"
                elif self.state == "ready" and self.inbuf.startswith(b"G"):
                    self.inbuf = self.inbuf[1:]
                    self.out += F.frame(F.encode_result({"sys_clk_hz": 125000000}, [9, 8, 7]), b"PCR1")
                    self.state = "idle"
                else:
                    return

        def read(self, n):
            b, self.out = self.out[:n], self.out[n:]
            return b
    called = []
    info, res = K.talk(FakePico(), payload, lambda h, i: called.append(h["n_cycles"]), log=lambda *_: None)
    assert called == [400] and info["firmware"] == "fake" and res["rx"] == [9, 8, 7]


# ----------------------------------------------------------------------------------------------- census-backed
@pytest.fixture(scope="module")
def sample():
    return json.loads((PC_DIR / "sample.json").read_text())


def test_sample_file_shape(sample):
    progs = sample["programs"]
    assert len(progs) == sum(s["quota"] for s in sample["strata"]) == 40
    assert len({p["mc_key"] for p in progs}) == len(progs)
    for s in sample["strata"]:
        assert sum(1 for p in progs if p["stratum"] == s["name"]) == s["quota"]
    assert sum(1 for p in progs if p["stim_pins"]) >= 20          # several input-reading programs
    for p in progs:
        assert len(p["sm0_pins"]) + len(p["stim_pins"]) <= 7      # 8 analyser channels incl. the trigger
        assert set(p["sm0_pins"]) | set(p["stim_pins"]) <= set(range(5, 12))


@needs_census
def test_sample_is_deterministic(tmp_path, sample):
    out = tmp_path / "s.json"
    K.main(["sample", "--out", str(out)])
    assert json.loads(out.read_text())["programs"] == sample["programs"]


@needs_census
def test_prepare_boardsim_and_selftest(tmp_path, sample):
    """Prepare a few sampled cases, re-simulate each .bin as the whole board (both SMs at clkdiv 125 with
    the 2-flop synchronizer at system-clock granularity) and check it reproduces the cycle-level
    expectation; then a synthetic capture of each must compare as a match."""
    import refmodel as M
    d = json.loads((ROOT / "census" / "results.json").read_text())
    by = {(p["key"], p["name"]): p for p in d["programs"]}
    picks = [p for p in sample["programs"] if p["stratum"] == "in-pins"][:2] + \
            [p for p in sample["programs"] if p["stratum"] == "in-rx"][:2] + \
            [p for p in sample["programs"] if p["stratum"] == "out-tx"][:1]
    for s in picks:
        case, exp = M.build(by[(s["key"], s["name"])], str(DATA), str(PIOASM), cycles=400)
        h = F.decode_case(F.encode_case(case))
        assert K.boardsim_check(exp, h) == [], s["name"]
        p = str(tmp_path / "x.sr")
        K.write_synth(p, exp, ppm=-120)
        run = {"status": 0, "rx": exp["rx_expected"] + [0xDEADBEEF]}    # a Pico that agrees (+1 late word)
        assert K.compare(exp, CAP.load_capture(p), run)["verdict"] == "match"


@needs_census
def test_boardsim_is_sensitive_to_synchronizer_latency(sample):
    """With clkdiv 1 the 2-flop synchronizer delays the stimulus by 2 PIO cycles, so a program whose
    outputs follow its inputs must then differ from the clkdiv-125 expectation (shows the board-level
    check can fail)."""
    import refmodel as M
    d = json.loads((ROOT / "census" / "results.json").read_text())
    by = {(p["key"], p["name"]): p for p in d["programs"]}
    s = next(p for p in sample["programs"] if p["name"] == "sequencer_pio_clock_freerun_start_rising")
    case, exp = M.build(by[(s["key"], s["name"])], str(DATA), str(PIOASM), cycles=600)
    h = F.decode_case(F.encode_case(case))
    lv, _ = M.simulate_board(h, 600, clkdiv=1)
    e = [0 if c == "Z" else int(c) for c in exp["expected"][str(exp["sm0_pins"][0])]]
    assert lv[exp["sm0_pins"][0]] != e
    lv, _ = M.simulate_board(h, 600, clkdiv=125)
    assert lv[exp["sm0_pins"][0]] == e
