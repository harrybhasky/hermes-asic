"""Tests for the playground glue, run on plain CPython: python -m pytest -q web"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for d in ("tools", os.path.join("web", "static")):
    sys.path.insert(0, os.path.join(ROOT, d))

import pio2kairos  # noqa: E402
import pio_corpus  # noqa: E402
import pio_cosim  # noqa: E402
import playground as P  # noqa: E402
from setup_guess import guess  # noqa: E402

PROGRAMS = [(f, p) for f in sorted(os.listdir(pio_cosim.PIO_DIR)) if f.endswith(".pio")
            for p in pio2kairos.programs_in(open(os.path.join(pio_cosim.PIO_DIR, f)).read())]


def request(source, setup, program="t", **kw):
    return {"source": source, "cycles": kw.pop("cycles", 100), "example": None, "stimulus": kw.pop("stimulus", ""),
            "sms": [{"program": program, "setup": setup, "pre": kw.pop("pre", []), "tx": kw.pop("tx", [])}]}


# ---- the page must say what tools/pio_cosim.py says
@pytest.mark.parametrize("case", pio_corpus.CASES, ids=lambda c: c.name)
def test_example_has_the_cosim_result(case):
    want = pio_cosim.run_case(case)
    got = P.run(P.example_request(case.name))
    assert got["error"] is None
    sim = got["sim"]
    if case.expect_unsupported:
        assert sim["verdict"] == "unsupported" and got["translations"][0]["unsupported"]
        return
    assert (sim["verdict"] in ("exact", "shifted", "decoded")) == want.match
    assert sim["match_shift"] == want.shift
    if want.match and case.mode != "decoded":
        assert sim["views"][want.shift]["first"] is None
    if want.shift:
        assert sim["views"][0]["first"] is not None


@pytest.mark.parametrize("case", [c for c in pio_corpus.CASES if not c.expect_unsupported], ids=lambda c: c.name)
def test_edited_example_still_runs(case):
    """Any edit drops the corpus case and goes through the form path; a comment must not change the traces."""
    req = P.example_request(case.name)
    base = P.run(req)["sim"]
    req["source"] += "\n; edited\n"
    got = P.run(req)
    assert got["error"] is None
    lanes = {ln["id"]: ln for ln in got["sim"]["lanes"]}
    assert all(lanes[ln["id"]] == ln for ln in base["lanes"])
    assert got["sim"]["pops"] == base["pops"]


def test_setup_json_round_trip():
    for c in pio_corpus.CASES:
        for sm in c.sms:
            assert P.setup_from_json(P.setup_to_json(sm.setup)) == sm.setup


# ---- divergences
def test_first_divergence_agrees_with_cosim_compare():
    # OUT with autopull on an empty OSR: one clock of difference, visible on uo0
    got = P.run(P.example_request("ws2812"))["sim"]
    oc = pio_cosim.run_case(pio_corpus.CASES_BY_NAME["ws2812"])
    _, why = pio_cosim._compare(oc.ref, oc.kai, oc.kai.start, 0, oc.case.cycles)
    first = got["views"][0]["first"]
    assert f"clock {first['clock']}:" in why and first["what"] == "uo0"


def test_rx_divergence_is_reported():
    got = P.run(P.example_request("spi_cpha0"))["sim"]
    assert got["verdict"] == "gap" and got["views"][1]["first"]["what"] == "RX FIFO"
    assert got["decoded"]["ref"]["mosi"] == got["decoded"]["kai"]["mosi"]


# ---- bad input gives a message, not a traceback
@pytest.mark.parametrize("source,setup,stim,word", [
    ("nop\n", {}, "", "program"),
    (".program t\n set x, FOO\n", {}, "", "FOO"),
    (".program t\n nop\n", {"bogus": 1}, "", "bogus"),
    (".program t\n nop\n", {"in_base": "ui9"}, "", "ui9"),
    (".program t\n nop\n", {}, "uo0: high", "not an input"),
    (".program t\n nop\n", {}, "ui0: bits 0 1", "cannot read"),
    (".program t\n nop\n", {}, "ui0: nonsense", "nonsense"),
])
def test_bad_input(source, setup, stim, word):
    err = P.run(request(source, setup, stimulus=stim))["error"]
    assert err["stage"] == "input" and word in err["message"]


def test_reference_assembler_error_keeps_the_report():
    got = P.run(request(".program t\n.side_set 1\n nop side 0 [31]\n", {"sideset_base": "uo0"}))
    assert got["error"]["stage"] == "pio_ref" and got["translations"][0]["mappings"]


def test_clock_div_directive_applies_to_both_sides():
    src = ".program t\n.pio_version 1\n.clock_div 3\n set pins, 1\n set pins, 0\n"
    got = P.run(request(src, {"set_base": "uo0", "set_count": 1}))
    assert got["sim"]["verdict"] == "exact" and got["notes"]


@pytest.mark.parametrize("stim", ["ui0: high", "ui0: clock 4", "ui0: uart 8 0x41", "ui0: bits 5 1011",
                                  "ui0: runs 1*20 0*8", "ui0: random 5", "ui0: wire uo0"])
def test_stimulus_kinds(stim):
    src = ".program t\n mov x, pins\n mov pins, ~x\n"
    got = P.run(request(src, {"in_base": "ui0", "out_base": "uo0", "out_count": 1}, stimulus=stim))
    assert got["sim"]["verdict"] == "exact"
    assert [ln["label"] for ln in got["sim"]["lanes"]] == ["uo0", "ui0 in"]


# ---- the setup guess
@pytest.mark.parametrize("f,prog", PROGRAMS, ids=[p for _, p in PROGRAMS])
def test_guess_always_gives_a_runnable_form(f, prog):
    src = open(os.path.join(pio_cosim.PIO_DIR, f)).read()
    g = guess(src, prog)
    got = P.run(request(src, g["setup"], prog, tx=g["tx"], cycles=g["cycles"], stimulus=g["stimulus"]))
    assert got["error"] is None


FIELDS = ("in_shift_right", "out_shift_right", "autopush", "autopull", "push_thresh", "pull_thresh", "entry",
          "set_count")        # not fifo_join: the corpus leaves it out for some programs that do join


@pytest.mark.parametrize("name", ["uart_tx", "uart_rx_mini", "uart_rx", "spi_cpha0", "spi_cpha1", "spi_cpha0_cs",
                                  "ws2812", "manchester_tx", "manchester_rx", "differential_manchester_tx",
                                  "onewire", "clocked_input", "hub75_row", "apa102_mini", "st7789_lcd", "i2c", "usb_tx_dpdm"])
def test_guess_matches_the_hand_written_setup(name):
    case = pio_corpus.CASES_BY_NAME[name]
    want = case.sms[0].setup
    got = P.setup_from_json(guess(P._case_source(case), case.sms[0].program)["setup"])
    assert {k: getattr(got, k) for k in FIELDS} == {k: getattr(want, k) for k in FIELDS}
    assert [x.replace(" block", "") for x in got.init] == [x.replace(" block", "") for x in want.init]
    # same groups on the same pins as each other, whatever the pins are
    def shared(s):
        b = [s.in_base, s.out_base, s.set_base, s.sideset_base, s.jmp_pin]
        return [[x is not None and x == y for y in b] for x in b]
    assert shared(got) == shared(want)


@pytest.mark.parametrize("name", [c.name for c in pio_corpus.CASES if c.expect_unsupported])
def test_guess_does_not_hide_unsupported_programs(name):
    case = pio_corpus.CASES_BY_NAME[name]
    src, prog = P._case_source(case), case.sms[0].program
    assert not pio2kairos.translate(src, prog, P.setup_from_json(guess(src, prog)["setup"])).ok
