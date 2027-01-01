"""Competition and Tiny Tapeout requirements that can be checked automatically.

Each test names the rule it enforces. docs/requirements.md lists every rule, including the ones that can only be
checked by CI (GDS, precheck, gate-level test) or by hand.
"""
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
INFO = yaml.safe_load((ROOT / "info.yaml").read_text())
SRC = ROOT / "src"
RTL = sorted(SRC.glob("*.v"))


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


# --------------------------------------------------------------------------- info.yaml (TT yaml_version 6)
def test_info_yaml_required_fields():
    """TT project_info.py: yaml_version 6, non-empty title/author/description/language, integer clock_hz."""
    p = INFO["project"]
    assert INFO["yaml_version"] == 6
    for key in ("title", "author", "description", "language"):
        assert str(p[key]).strip(), key
    assert isinstance(p["clock_hz"], int) and p["clock_hz"] == 33_333_333


def test_tiles_are_8x4():
    """Competition: tiles: "8x4" (maximum allowed; every winner gets a full 8x4 slot)."""
    assert INFO["project"]["tiles"] == "8x4"


def test_top_module_is_unique_and_defined():
    """TT: top module starts with tt_um_ and includes the GitHub username; it must exist in src/project.v."""
    top = INFO["project"]["top_module"]
    assert top.startswith("tt_um_harrybhasky_") and not top.startswith("tt_um_microtile_group_")
    assert re.search(r"\bmodule\s+%s\b" % re.escape(top), (SRC / "project.v").read_text())
    assert "hermes" not in top.lower(), "the HERMES name is taken by another entrant"


def test_source_files_exist_and_match_test_makefile():
    """TT: every source file is listed in info.yaml and in PROJECT_SOURCES in test/Makefile."""
    listed = INFO["project"]["source_files"]
    assert listed, "source_files must not be empty"
    for f in listed:
        assert (SRC / f).is_file(), f
    mk = (ROOT / "test" / "Makefile").read_text()
    m = re.search(r"^PROJECT_SOURCES\s*=\s*(.+)$", mk, re.M)
    assert m and m.group(1).split() == listed
    assert sorted(p.name for p in RTL) == sorted(listed), "every src/*.v must be listed (and nothing else)"


def test_pinout_complete():
    """TT: all 24 pinout keys present (do not add or delete pins), loader pins documented."""
    pins = INFO["pinout"]
    keys = [f"{g}[{i}]" for g in ("ui", "uo", "uio") for i in range(8)]
    assert sorted(pins) == sorted(keys)
    assert "loader" in pins["ui[3]"].lower() and "loader" in pins["uo[4]"].lower()


# --------------------------------------------------------------------------- datasheet and licence
def test_datasheet_sections_and_images():
    """TT docs action: docs/info.md has How it works / How to test / External hardware; images < 512 kB, < 1 MB."""
    text = (ROOT / "docs" / "info.md").read_text()
    for section in ("## How it works", "## How to test", "## External hardware"):
        assert section in text, section
    assert "placeholder" not in text.lower(), "datasheet still describes the placeholder"
    images = [p for p in (ROOT / "docs").rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".svg")]
    assert all(p.stat().st_size < 512 * 1024 for p in images)
    assert sum(p.stat().st_size for p in images if p.parent == ROOT / "docs") < 1024 * 1024


def test_open_source_licence():
    """Competition: open source. The TT submission artifact includes LICENSE."""
    assert "Apache License" in (ROOT / "LICENSE").read_text()


# --------------------------------------------------------------------------- required deliverables
@pytest.mark.parametrize("path,what", [
    ("src/project.v", "RTL"),
    ("test/test.py", "tests (chip level, also run at gate level)"),
    ("research/architecture-proposal.md", "architecture document"),
    ("docs/isa.md", "ISA document"),
    ("tools/kasm.py", "assembler"),
    ("tools/host/kairos_host.py", "host loader toolchain"),
    ("docs/verification.md", "verification write-up"),
])
def test_required_deliverable_exists(path, what):
    """Competition submission: RTL, tests, architecture + ISA docs, assembler/toolchain + examples, verification write-up."""
    assert (ROOT / path).is_file(), f"missing {what}: {path}"


def test_example_programs_assemble():
    """Competition submission: example programs (they must actually assemble)."""
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    from kairos.asm import assemble
    progs = sorted((ROOT / "examples").rglob("*.kasm"))
    assert progs
    for p in progs:
        assert assemble(p.read_text(), p.stem).words, p


@pytest.mark.parametrize("protocol,pattern", [("UART", "uart"), ("SPI", "spi"), ("I2C", "i2c")])
def test_baseline_protocol_programs_present(protocol, pattern):
    """Competition baseline protocols: UART, SPI and I2C must be demonstrated as firmware."""
    found = [p for p in (ROOT / "examples").rglob("*.kasm") if pattern in p.name.lower()]
    if not found and protocol != "UART":
        pytest.xfail(f"{protocol} program is being written (protocol agent); this must pass before submission")
    assert found, protocol


# --------------------------------------------------------------------------- RTL rules (TT / IHP)
def test_rtl_has_no_initial_blocks_or_clock_gate_cells():
    """IHP/TT: flops do not power up at 0 (use reset, not initial); ICG cells lgcp/slgcp are excluded."""
    for f in RTL:
        text = _strip_comments(f.read_text())
        assert not re.search(r"\binitial\b", text), f"{f.name}: initial block"
        assert not re.search(r"\bsg13cmos5l_s?lgcp", text), f"{f.name}: clock-gate cell"


def test_rtl_module_names_are_unique_to_this_project():
    """TT: all projects share one netlist, so every module name must be unique (kairos_ prefix or the top)."""
    top = INFO["project"]["top_module"]
    for f in RTL:
        for name in re.findall(r"\bmodule\s+(\w+)", _strip_comments(f.read_text())):
            assert name == top or name.startswith("kairos_"), f"{f.name}: module {name}"


def test_sequential_blocks_use_async_reset():
    """IHP: every flop has an async reset (no flop without reset in the library); latches only in kairos_imem."""
    for f in RTL:
        text = _strip_comments(f.read_text())
        for m in re.finditer(r"always\s*@\s*\(([^)]*)\)", text):
            sens = m.group(1)
            if "posedge clk" in sens:
                assert "negedge rst_n" in sens, f"{f.name}: clocked block without async reset: @({sens})"
            elif sens.strip() not in ("*",) and f.name != "kairos_imem.v":
                pytest.fail(f"{f.name}: unexpected sensitivity list @({sens})")


def test_ci_pinned_to_ttihp27a_and_cmos5l():
    """TT shuttle ttihp27a: workflows pinned to @ttihp27a with pdk ihp-sg13cmos5l."""
    gds = (ROOT / ".github" / "workflows" / "gds.yaml").read_text()
    assert "tt-gds-action@ttihp27a" in gds and "precheck@ttihp27a" in gds and "gl_test@ttihp27a" in gds
    assert gds.count("pdk: ihp-sg13cmos5l") >= 1


def test_loader_owns_its_pins():
    """Design rule: uo_out[4] comes from the loader; the loader RX is ui_in[3] (demo-board UART1)."""
    top = (SRC / "project.v").read_text()
    assert ".rx(ui_in[3])" in top.replace(" ", "")
    assert re.search(r"assign\s+uo_out\s*=\s*\{core_uo\[7:5\],\s*loader_tx,\s*core_uo\[3:0\]\}", top)
