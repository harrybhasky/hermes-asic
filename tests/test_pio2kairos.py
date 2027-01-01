"""pio2kairos: translate third-party PIO programs, run original (tools/pio_ref.py) and translation (Kairos model)
on the same stimulus, and compare. See docs/pio-compatibility.md."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import pio2kairos as P  # noqa: E402
import pio_ref as R  # noqa: E402
from pio_corpus import CASES  # noqa: E402
from pio_cosim import run_case  # noqa: E402


# ----------------------------------------------------------------------------------------- corpus
@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_corpus(case):
    oc = run_case(case)            # also runs case.check on the reference output (protocol-level sanity)
    trs = oc.translations
    if case.expect_unsupported:
        assert not all(t.ok for t in trs), "expected an unsupported feature"
        return
    assert all(t.ok for t in trs), oc.detail
    if case.known_gap:
        # the gap must only affect what the case says it affects
        assert not oc.match
        if case.mode == "decoded":
            a, b = case.decode(oc.ref), case.decode(oc.kai)
            assert a["mosi"] == b["mosi"] and a.get("cs_frames") == b.get("cs_frames"), (a, b)
        return
    assert oc.match, oc.detail
    # a translation flagged "timing differs" may still match exactly when the stimulus never triggers the
    # flagged situation; the converse must hold: "timing preserved" means no shift at all
    preserved = all(t.timing_preserved for t in trs)
    if preserved and case.mode != "decoded":
        assert oc.shift == 0, "translator claims timing is preserved but the waveforms are shifted"


def test_corpus_coverage():
    names = {c.name for c in CASES}
    for want in ("uart_tx", "uart_rx", "uart_rx_mini", "spi_cpha0", "spi_cpha1", "i2c", "ws2812",
                 "manchester_tx", "manchester_rx", "differential_manchester_tx", "differential_manchester_rx",
                 "onewire", "quadrature_encoder", "pwm", "squarewave", "logic_analyser", "clocked_input",
                 "hub75_row", "hub75_data_rgb888"):
        assert want in names


# ----------------------------------------------------------------------------------------- reference assembler
def test_ref_encoding_known_vectors():
    # machine code as produced by pioasm for these pico-examples programs
    src = open(os.path.join(ROOT, "examples/pio/uart_tx.pio")).read()
    assert R.assemble(src, "uart_tx").words == [0x9FA0, 0xF727, 0x6001, 0x0642]
    src = open(os.path.join(ROOT, "examples/pio/squarewave.pio")).read()
    assert R.assemble(src, "squarewave").words == [0xE081, 0xE101, 0xE000, 0x0001]


def test_ref_assembler_pioasm_grammar_and_quirks():
    # expected words from the official pioasm 2.3.1 (`pioasm -v 1 -o json`, 17th JSON bit dropped)
    src = """
.define public K (1 + 2 & 3)   ; pioasm precedence: & binds tighter than +, so K = 3
.program quirks
    SET X 7                    /* no comma, upper case
                                  multi-line comment */
    jmp x != y, later
    set y, K [1]
    wait 1 irq 1 side 0 [9]    // side without .side_set: pioasm sets bit 12 (= delay 25)
    mov x, ~ null
    .wrap_target
later:
    set pindirs, ((::0x7FFFFFFE - 1) & 31)
    jmp (end_ & 7 * 2 - 7 / -2 + -10)
end_:
    in pins 1
    .wrap
.program gpio_hi
.pio_version 1
    wait 0 gpio 40
    wait 1 jmppin + 2
    irq next set 3
    wait 1 irq prev, 2
"""
    p = R.assemble(src, "quirks")
    assert p.words == [0xE027, 0x00A5, 0xE143, 0x39C1, 0xA02B, 0xE09E, 0x0007, 0x4001]
    assert (p.wrap_target, p.wrap, p.defines["K"], p.side_bits, p.side_opt) == (5, 7, 3, 0, False)
    p = R.assemble(src, "gpio_hi")
    assert p.words == [0x2008, 0x20E2, 0xC01B, 0x20CA] and p.used_gpio_ranges == 4


def _ref_run(src, cfg, cycles, tx=(), pre=()):
    blk = R.PioBlock()
    prog = R.assemble(src)
    sm = blk.add(prog, cfg)
    sm.txf.extend(pre)
    feed = list(tx)
    for _ in range(cycles):
        if feed and blk.host_push(0, feed[0]):
            feed.pop(0)
        blk.clock()
    return blk, sm


def test_ref_background_autopull_sets_osre():
    # with autopull the OSR is refilled in the background, so !OSRE sees the refilled word
    src = ".program t\n out x, 32\n jmp !osre yes\n set y, 1\n.wrap_target\nyes:\n jmp yes\n.wrap\n"
    blk, sm = _ref_run(src, R.SmConfig(autopull=True, pull_thresh=32), 12, pre=[5, 6])
    assert sm.x == 5 and sm.y == 0 and sm.osr == 6


def test_ref_out_on_empty_osr_costs_a_cycle():
    src = ".program t\n out pins, 1\n set x, 1\n.wrap_target\nh:\n jmp h\n.wrap\n"
    blk, sm = _ref_run(src, R.SmConfig(autopull=True, pull_thresh=1, out_base=8, out_count=1), 1, pre=[1])
    assert sm.retired == 0           # first cycle: refill only
    blk.clock()
    assert sm.retired == 1 and blk.out_val[8] == 1


def test_ref_pull_is_noop_on_full_osr_with_autopull():
    src = ".program t\n pull\n out x, 8\n.wrap_target\nh:\n jmp h\n.wrap\n"
    blk, sm = _ref_run(src, R.SmConfig(autopull=True, pull_thresh=32, out_shift_right=True), 6, pre=[0xAB, 0xCD])
    assert sm.x == 0xAB              # PULL loaded 0xAB; nothing skipped


def test_ref_irq_rel():
    src = ".program t\n irq 1 rel\n.wrap_target\nh:\n jmp h\n.wrap\n"
    blk, sm = _ref_run(src, R.SmConfig(sm=3), 2)
    assert blk.irq == [1, 0, 0, 0, 0, 0, 0, 0]          # (1 + 3) mod 4 = 0


# ----------------------------------------------------------------------------------------- translator
def _tr(body, setup=None, header=""):
    return P.translate(f".program t\n{header}\n{body}\n", "t", setup or P.SmSetup(sideset_base=8, out_base=8,
                                                                                    out_count=1, in_base=16,
                                                                                    set_base=8, set_count=1,
                                                                                    jmp_pin=17))


def test_translate_side_opt_delay_define_wrap():
    tr = _tr(".define D 3\n.wrap_target\nl: nop side 1 [D]\n jmp l [D - 1]\n.wrap", header=".side_set 1 opt")
    assert tr.ok and tr.timing_preserved
    assert "nop side 1 [3]" in tr.kasm and "jmp l [2]" in tr.kasm
    assert ".wrap_target" in tr.kasm and ".wrap" in tr.kasm
    assert tr.kairos_words == 2


def test_translate_pioasm_syntax_variants():
    # spellings official pioasm accepts: optional operand commas, tabs, blanks inside jmp conditions, `~` for
    # `!`, `sideset` for `side`, multi-line block comments, `.side_set n optional`, `.pio_version rp2040`,
    # no blank in `jmp!osre`, a WAIT polarity given as an expression
    src = (".pio_version rp2040\n.program p\n.side_set 1 optional\n/* a\n block */\n"
           ".define LOW 0\nl:\tset\tx 3\tsideset 1\n mov y ~ null\n jmp x != y l\n jmp ~ x l\n jmp x -- l\n"
           " in pins 1\n jmp!osre l\n wait LOW pin 0\n")
    tr = P.translate(src, "p", P.SmSetup(in_base=16, sideset_base=8))
    assert tr.ok, tr.unsupported
    for want in ("set x, 3 side 1", "mov y, ~null", "jmp x!=y, l", "jmp !x, l", "jmp x--, l", "in pins, 1",
                 "jmp !osre, l", "wait low ui0"):
        assert want in tr.kasm, want


def test_translate_non_opt_side_set_defaults_to_zero():
    tr = _tr("nop side 1\n nop", header=".side_set 1")
    assert "nop side 0" in tr.kasm


def test_translate_side_without_side_set_is_delay_bit_4():
    # pioasm sets bit 12 for `side 0` without `.side_set`; with side-set count 0 the SM reads it as delay bit 4
    src = ".program t\n nop side 0 [9]\n set pins, 1 side 0 [20]\n nop side 0\n nop [3]\n"
    assert [(w >> 8) & 31 for w in R.assemble(src, "t").words] == [25, 20, 16, 3]
    tr = _tr(src.split("\n", 1)[1])
    assert tr.ok and tr.timing_preserved
    assert "nop [25]" in tr.kasm and "set pins, 1 [20]" in tr.kasm and "nop [16]" in tr.kasm
    assert "nop [3]" in tr.kasm and ".side_set" not in tr.kasm
    assert not any(" side " in ln.split(";")[0] for ln in tr.kasm.splitlines())
    assert sum("without `.side_set`" in n for n in tr.notes) == 3
    # an explicit `.side_set 0` is not optional: pioasm leaves bit 12 clear and the delay is as written
    src0 = ".program t\n.side_set 0\n nop side 0 [9]\n"
    assert (R.assemble(src0, "t").words[0] >> 8) & 31 == 9
    tr0 = _tr(src0.split("\n", 1)[1])
    assert "nop [9]" in tr0.kasm and not any("without `.side_set`" in n for n in tr0.notes)


def test_translate_jmp_pin_and_wait_pin_are_static():
    tr = _tr("wait 1 pin 2\n jmp pin out\nout: nop")
    assert "wait high ui2" in tr.kasm and "jmp pin ui1, out" in tr.kasm and tr.timing_preserved


def test_translate_wait_jmppin_folded():
    tr = _tr("wait 0 jmppin + 1")
    assert tr.ok and "wait low ui2" in tr.kasm


def test_translate_irq_rel_resolved():
    s = P.SmSetup(sm=2)
    tr = P.translate(".program t\n irq wait 3 rel\n wait 1 irq 1 rel\n", "t", s)
    assert "irq wait 1" in tr.kasm and "wait irq 3, 1" in tr.kasm


@pytest.mark.parametrize("body,why", [
    ("out exec, 16", "OUT EXEC"),
    ("mov exec, x", "MOV EXEC"),
    ("mov x, status", "STATUS"),
    ("irq next 1", "cross-PIO-block"),
    ("mov pc, ~x", "5-bit PC"),
])
def test_translate_unsupported(body, why):
    tr = _tr(body)
    assert not tr.ok and why in " ".join(tr.unsupported)


def test_translate_side_set_width_limit():
    tr = _tr("nop side 0", header=".side_set 5")
    assert not tr.ok and "at most 4" in tr.unsupported[0]


def test_translate_osre_with_autopull_expands():
    s = P.SmSetup(autopull=True, pull_thresh=8)
    tr = P.translate(".program t\nl: out x, 1\n jmp !osre l\n", "t", s)
    m = tr.mappings[1]
    assert m.kind == "expanded" and len(m.kasm) == 2 and "fifo_avail" in m.kasm[1]
    assert tr.ok and not tr.timing_preserved


def test_translate_computed_jump_needs_pc0_start():
    s = P.SmSetup(entry=1, out_shift_right=True)
    tr = P.translate(".program t\n.origin 0\n nop\n out pc, 2\n", "t", s)
    assert not tr.ok and "start" in " ".join(tr.unsupported)


def test_translate_oe_inverted_maps_pindirs_to_open_drain():
    s = P.SmSetup(out_base=0, out_count=1, set_base=0, set_count=1, sideset_base=1, oe_inverted=[0, 1])
    tr = P.translate(".program t\n.side_set 1 opt pindirs\n out pindirs, 1 side 1\n set pindirs, 0\n", "t", s)
    assert tr.ok
    assert "out pins, 1 side 1" in tr.kasm and "set pins, 0" in tr.kasm and ".od uio0, uio1" in tr.kasm
    assert ".side_set 1\n" in tr.kasm            # side-set drives levels, not directions


def test_translate_input_inversion():
    s = P.SmSetup(in_base=16, jmp_pin=16, in_inverted=[16])
    tr = P.translate(".program t\n wait 1 pin 0\n jmp pin t2\nt2: in pins, 1\n", "t", s)
    assert "wait low ui0" in tr.kasm and "jmp !pin ui0" in tr.kasm
    assert not tr.ok and "input-inverted" in tr.unsupported[0]


def test_cli_report(capsys):
    rc = P.main([os.path.join(ROOT, "examples/pio/uart_tx.pio"), "--report"])
    assert rc == 0
    assert "uart_tx" in capsys.readouterr().out
