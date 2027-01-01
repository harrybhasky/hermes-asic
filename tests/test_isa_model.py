"""Tests for the ISA generator, assembler and golden model.

Where possible the expected values come from an independent oracle (zlib, a hand-written
decoder, exact edge timestamps) rather than from the model itself.
"""
import pathlib
import random
import subprocess
import sys
import zlib

import pytest

from kairos.asm import AsmError, assemble, decode, encode, INS, ENUMS
from kairos.model import Chip

ROOT = pathlib.Path(__file__).resolve().parent.parent
EX = ROOT / "examples"


def prog(path):
    return assemble((EX / path).read_text(), path)


def pin_trace(chip, cycles, pin, feed=None):
    """Run and record the value of one output pin (index 0-15) after every clock."""
    out = []
    for c in range(cycles):
        if feed:
            feed(chip, c)
        chip.clock()
        out.append(chip.out_val[pin])
    return out


def edges(trace):
    return [i for i in range(1, len(trace)) if trace[i] != trace[i - 1]]


def uart_decode(trace, bit, starts=None):
    """Independent UART decoder: find falling edges on an idle-high line, sample mid-bit.
    If `starts` is a list, the index of each frame's start edge is appended to it."""
    out, i = [], 1
    while i < len(trace):
        if trace[i - 1] == 1 and trace[i] == 0:
            mid = i + bit // 2
            if mid + 9 * bit >= len(trace):
                break
            assert trace[mid] == 0, "start bit glitch"
            byte = sum(trace[mid + (k + 1) * bit] << k for k in range(8))
            assert trace[mid + 9 * bit] == 1, "missing stop bit"
            out.append(byte)
            if starts is not None:
                starts.append(i)
            i = mid + 9 * bit
        i += 1
    return out


# --------------------------------------------------------------------------- generator / encoding
def test_generated_files_up_to_date():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_isa.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_encode_decode_roundtrip_random():
    rng = random.Random(1)
    for _ in range(3000):
        name = rng.choice(list(INS))
        fields = {}
        for f, spec in INS[name]["fields"].items():
            width = spec["msb"] - spec["lsb"] + 1
            if "enum" in spec:
                fields[f] = rng.choice(list(ENUMS[spec["enum"]].values()))
            else:
                fields[f] = rng.randrange(1 << width)
        side = rng.choice([None, rng.randrange(16)])
        delay = rng.randrange(32)
        w = encode(name, fields, side, delay)
        assert decode(w) == (name, fields, side, delay)


def test_field_overflow_is_rejected():
    with pytest.raises(AsmError):
        assemble("set x, 40000")          # 15-bit immediate
    with pytest.raises(AsmError):
        assemble("nop [32]")              # 5-bit delay
    with pytest.raises(AsmError):
        assemble("out pins, 33")


def test_assembler_errors_carry_line_numbers():
    with pytest.raises(AsmError) as e:
        assemble("nop\nfrobnicate x\n")
    assert e.value.line == 2


def test_program_too_long():
    with pytest.raises(AsmError):
        assemble("nop\n" * 65)


def test_labels_and_expressions():
    p = assemble(".define N 3\nstart:\n nop\nloop: jmp x--, loop\n jmp start\n set x, (N+1)*2 << 1\n")
    assert decode(p.words[1])[1]["addr"] == 1
    assert decode(p.words[2])[1]["addr"] == 0
    assert decode(p.words[3])[1]["imm"] == 16


# --------------------------------------------------------------------------- timing contract
def test_delay_timing_is_exact():
    # set pins 1 (1+3 ticks) then set pins 0 (1+5 ticks): period exactly 10 clocks.
    c = Chip()
    c.load(0, assemble(".set_base uo1 1\n set pins, 1 [3]\n set pins, 0 [5]\n"))
    e = edges(pin_trace(c, 200, 9))
    assert len(e) > 30
    assert {b - a for a, b in zip(e[0::2], e[2::2])} == {10}
    assert {b - a for a, b in zip(e, e[1:])} == {4, 6}


def test_clkdiv_scales_ticks():
    c = Chip()
    c.load(0, assemble(".clkdiv 3\n.set_base uo1 1\n set pins, 1\n set pins, 0\n"))
    e = edges(pin_trace(c, 200, 9))
    assert {b - a for a, b in zip(e, e[1:])} == {3}


def test_side_set_and_wrap():
    src = """
    .side_set 2
    .side_base uo2
    nop side 1
    .wrap_target
    nop side 2
    nop side 3
    .wrap
    """
    c = Chip()
    c.load(0, assemble(src))
    seq = []
    for _ in range(7):
        c.clock()
        seq.append(c.out_val[10] | c.out_val[11] << 1)
    assert seq == [1, 2, 3, 2, 3, 2, 3]


# --------------------------------------------------------------------------- UART programs
def test_uart_tx_pio_style():
    data = [0x48, 0x00, 0xFF, 0xA5, 0x5A]
    sent = []

    def feed(chip, cyc):
        if len(sent) < len(data) and chip.host_push(0, data[len(sent)]):
            sent.append(1)
    c2 = Chip()
    c2.load(0, prog("uart_tx.kasm"))
    trace = pin_trace(c2, 8 * 54 * 11 * (len(data) + 1), 8, feed)
    assert uart_decode(trace, 8 * 54) == data


def test_uart_tx_deadline_has_exact_bit_period():
    c = Chip()
    c.load(0, prog("uart_tx_deadline.kasm"))
    data = list(range(0x30, 0x30 + 12))
    queue = list(data)

    def feed(chip, cyc):
        if queue and chip.host_push(0, queue[0]):
            queue.pop(0)
    trace = pin_trace(c, 434 * 11 * (len(data) + 1), 8, feed)
    starts = []
    assert uart_decode(trace, 434, starts) == data
    assert len(starts) == len(data)
    # every edge inside a frame is an exact multiple of 434 clocks after that frame's start edge
    e = edges(trace)
    for s in starts:
        frame = [i for i in e if s <= i < s + 434 * 10]
        assert all((i - s) % 434 == 0 for i in frame), frame


def test_uart_rx():
    bit = 8 * 54
    data = [0x48, 0x69, 0x00, 0xFF, 0x81]
    wave = [1] * 300
    for b in data:
        wave += [0] * bit + sum(([(b >> k) & 1] * bit for k in range(8)), []) + [1] * bit * 2
    wave += [1] * 2000
    c = Chip()
    c.load(0, prog("uart_rx.kasm"))
    got = []
    for cyc, v in enumerate(wave):
        c.ui_in = v
        c.clock()
        w = c.host_pop(0)
        if w is not None:
            got.append(w >> 24)
    assert got == data


# --------------------------------------------------------------------------- line unit
LINE_TX = """
.shift out right auto 8
.set_base {pin} 1
.line_out {pin}
    set pins, {idle}           ; firmware sets the idle level before the first frame
    cfg crc_poly, {poly}
    cfg crc_width, {width}
    cfg crc_init, {init}
    cfg crc_enable, 1
    cfg enc_mode, {enc}
    cfg stuff_len, {stuff}
    cfg stuff_mode, {smode}
    cfg bit_period, {period}
.wrap_target
    out line, 8
.wrap
"""

LINE_RX = """
.shift in right auto 8
.line_in {pin}
    cfg enc_mode, {enc}
    cfg stuff_len, {stuff}
    cfg stuff_mode, {smode}
    cfg bit_period, {period}
.wrap_target
    in line, 8
.wrap
"""


IDLE = {"nrz": 0, "nrzi": 1, "manchester": 0, "manchester_inv": 1}


def line_chip(enc, period, stuff=0, smode=0, poly=0x04C11DB7, width=0, init=1, pin="v0", idle=None):
    kw = dict(pin=pin, poly=poly, width=width, init=init, enc=enc, stuff=stuff, smode=smode, period=period,
              idle=IDLE[enc] if idle is None else idle)
    c = Chip()
    c.load(0, assemble(LINE_TX.format(**kw)))
    c.load(1, assemble(LINE_RX.format(**kw)))
    return c


def run_line(c, data, max_cycles, trace_pin=None):
    queue, got, trace = list(data), [], []
    for _ in range(max_cycles):
        if queue and c.host_push(0, queue[0]):
            queue.pop(0)
        c.clock()
        if trace_pin is not None:
            trace.append(c.out_val[trace_pin])
        w = c.host_pop(1)
        if w is not None:
            got.append(w >> 24)
        if not queue and not c.engines[0].line.busy() and not c.engines[0].txf and len(got) >= len(data):
            break
    return got, trace


def test_crc32_matches_zlib():
    data = bytes(range(0, 200, 7)) + b"Kairos"
    c = line_chip("nrz", period=2)
    run_line(c, data, 10000)
    crc = c.engines[0].line.crc
    rev = int(f"{crc:032b}"[::-1], 2)
    assert rev ^ 0xFFFFFFFF == zlib.crc32(data)


def test_crc5_usb_token():
    # USB SETUP token addr 0 endp 0: CRC5 = 0b01000 (transmitted inverted, LSB first in the spec tables)
    # Independent reference computed bit by bit here, then compared with the line unit.
    bits = [0] * 11
    ref = 0b11111
    for b in bits:
        fb = ((ref >> 4) & 1) ^ b
        ref = (ref << 1) & 0x1F
        if fb:
            ref ^= 0x05
    c = Chip()
    c.load(0, assemble("""
    .shift out right
    .line_out v0
        cfg crc_poly, 5
        cfg crc_width, 5
        cfg crc_init, 1
        cfg crc_enable, 1
        cfg bit_period, 2
        set x, 0
        mov osr, x
        out line, 11
    end: jmp end
    """))
    c.run(200)
    assert c.engines[0].line.crc == ref
    # Known token SETUP addr 0 endp 0 = 0x2D 0x00 0x10. The CRC5 sits in bits 7:3 of the last byte, sent
    # LSB first, i.e. the wire carries the inverted CRC MSB first: 0,1,0,0,0.
    inv = ref ^ 0x1F
    wire = [(inv >> (4 - i)) & 1 for i in range(5)]
    assert wire == [(0x10 >> (3 + i)) & 1 for i in range(5)]


@pytest.mark.parametrize("enc,period", [("nrz", 5), ("nrzi", 4), ("manchester", 6), ("manchester_inv", 8)])
def test_line_loopback(enc, period):
    data = [0x80 if enc == "nrzi" else 0x55, 0x55, 0x00, 0xFF, 0x3C, 0xA7, 0x01]
    c = line_chip(enc, period)
    got, _ = run_line(c, data, 20000)
    assert got == data


def test_usb_style_nrzi_stuffing_on_the_wire():
    data = [0x80, 0xFF, 0xFF, 0x7E, 0x00]          # SYNC then long runs of ones
    c = line_chip("nrzi", period=4, stuff=6, smode=0, pin="uo0")
    got, trace = run_line(c, data, 20000, trace_pin=8)
    assert got == data
    # independent decode of the wire: NRZI with idle level 1, 4 clocks per bit, sample mid-cell
    first = trace.index(0)
    raw, level = [], 1
    for k in range((len(trace) - first) // 4):
        v = trace[first + 4 * k + 2]
        raw.append(1 if v == level else 0)
        level = v
    sent_bits = [(b >> i) & 1 for b in data for i in range(8)]
    destuffed, run, skip = [], 0, False
    for b in raw:
        if skip:
            assert b == 0, "stuff bit must be 0"
            skip, run = False, 0
            continue
        destuffed.append(b)
        run = run + 1 if b else 0
        if run == 6:
            skip = True
    assert destuffed[:len(sent_bits)] == sent_bits
    assert len(raw) - len(destuffed) >= 2, "expected stuff bits after runs of six ones"


def test_can_style_stuffing_loopback():
    data = [0x00, 0x00, 0xFF, 0xFF, 0x0F, 0xF0]
    c = line_chip("nrz", period=6, stuff=5, smode=1, idle=1)    # CAN idles recessive (1)
    got, _ = run_line(c, data, 20000)
    assert got == data
    assert c.engines[1].line.stuff_err == 0


# --------------------------------------------------------------------------- control flow, ALU, IRQ, pins
def test_alu_cmp_call_ret():
    src = """
    .shift in left auto 32
        set x, 100
        add x, 23            ; 123
        set y, 5
        shl y, 4             ; 80
        call sub
        cmp x, y
        jmp lt, bad
        in x, 32             ; push 123+80 = 203
    done: jmp done
    sub:
        add x, y             ; x = 203
        ret
    bad: brk
    """
    c = Chip()
    c.load(0, assemble(src))
    c.run(50)
    assert c.host_pop(0) == 203
    assert not c.engines[0].halted


def test_wait_timeout_sets_flag():
    src = """
    .shift in left auto 32
        set y, 20
        wait high ui5 timeout
        jmp timeout, to
        set x, 1
        jmp out
    to: set x, 2
    out: in x, 32
    end: jmp end
    """
    c = Chip()
    c.load(0, assemble(src))
    c.run(60)
    assert c.host_pop(0) == 2
    c = Chip()
    c.load(0, assemble(src))
    c.ui_in = 1 << 5
    c.run(60)
    assert c.host_pop(0) == 1


def test_irq_handshake_between_engines():
    a = """
    .set_base uo1 1
        irq wait 3          ; set flag 3 and wait until engine 1 clears it
        set pins, 1
    end: jmp end
    """
    b = """
        set x, 10
    d:  jmp x--, d          ; burn ~11 ticks
        wait irq 3          ; wait for flag set, then clear it
    end: jmp end
    """
    c = Chip()
    c.load(0, assemble(a))
    c.load(1, assemble(b))
    trace = pin_trace(c, 60, 9)
    # Hand-derived: engine 1 reaches `wait irq 3` on clock 12 (1 set + 11 jmp x--), clears the flag;
    # engine 0 sees it cleared on clock 13 and runs `set pins, 1` on clock 14.
    assert trace.index(1) == 14


def test_higher_engine_wins_pin_conflicts():
    c = Chip()
    c.load(0, assemble(".set_base uo3 1\nl: set pins, 1\n jmp l\n"))
    c.load(1, assemble(".set_base uo3 1\nl: set pins, 0\n jmp l\n"))
    assert set(pin_trace(c, 20, 11)) == {0}


def test_open_drain_mapping():
    c = Chip()
    c.load(0, assemble(".od uio2\n.set_base uio2 1\n set pins, 0 [3]\n set pins, 1 [3]\n"))
    seen = set()
    for _ in range(20):
        c.clock()
        uo, uio_out, uio_oe = c.outputs()
        seen.add(((uio_out >> 2) & 1, (uio_oe >> 2) & 1))
    assert seen == {(0, 1), (0, 0)}        # drive low, or release; never drive high


def test_input_synchronizer_latency():
    c = Chip()
    c.load(0, assemble(".shift in left auto 32\n wait high ui1\n mov isr, now\n push\nend: jmp end\n"))
    c.run(5)
    c.ui_in = 0b10              # external change applied before clock 5
    c.run(10)
    t = c.host_pop(0)
    assert t == 5 + 2 + 1       # visible at clock 7 (2-flop sync), WAIT completes then, MOV at clock 8


def test_loader_pins_are_protected():
    c = Chip()
    c.load(0, assemble(".set_base uo4 1\nl: set pins, 0\n jmp l\n"))
    assert set(pin_trace(c, 10, 12)) == {1}


def manchester_decode(trace, period):
    """Independent IEEE 802.3 Manchester decoder: the second half of each bit cell carries the value.
    Assumes the first transition in the trace is a mid-bit transition (true for a 0x55 preamble)."""
    e = edges(trace)
    bits = []
    cell_mid = e[0]
    while cell_mid + period // 4 < len(trace):
        bits.append(trace[cell_mid + period // 4])
        cell_mid += period
    return bits


def test_manchester_on_the_wire():
    data = [0x55, 0x55, 0xD5, 0x00, 0xFF, 0x3C]    # preamble, SFD, payload
    c = line_chip("manchester", period=6, pin="uo0")
    got, trace = run_line(c, data, 20000, trace_pin=8)
    assert got == data
    sent_bits = [(b >> i) & 1 for b in data for i in range(8)]
    wire = manchester_decode(trace, 6)
    assert wire[:len(sent_bits)] == sent_bits
    # 10BASE-T timing at 60 MHz: every edge lands on a 3-clock half-bit grid
    e = edges(trace)
    assert all((x - e[0]) % 3 == 0 for x in e)


def _peer_scenario(src, dst):
    """Target FIFO full; target PULLs in the same clock the source does MOV PEER (clock 8)."""
    c = Chip()
    c.load(dst, assemble("nop [7]\n pull block\nend: jmp end\n"))
    c.load(src, assemble("set x, 7\n nop [6]\n mov peer, x\nend: jmp end\n"))
    trace = []
    for k in range(14):
        if k < 4:
            assert c.host_push(dst, 100 + k)
        c.clock()
        trace.append((list(c.engines[dst].txf), c.engines[src].pc))
    return trace


def test_peer_push_does_not_depend_on_engine_order():
    a, b = _peer_scenario(0, 1), _peer_scenario(1, 0)
    assert a == b
    # FIFO was full at the start of clock 8, so MOV PEER stalls there and lands at the end of clock 9.
    assert a[8][0] == [101, 102, 103]
    assert a[9][0] == [101, 102, 103, 7]


def test_host_fifo_timing():
    c = Chip()
    c.load(0, assemble(".shift in left auto 32\n pull block\n mov isr, now\n push\nend: jmp end\n"))
    assert c.host_push(0, 5)
    assert not c.host_push(0, 6)          # one host push per clock
    c.clock()                             # clock 0: push lands at its end
    c.clock()                             # clock 1: PULL sees it
    c.clock()                             # clock 2: MOV ISR, NOW (now = 2)
    c.clock()                             # clock 3: PUSH, lands at the end of clock 3
    assert c.host_pop(0) == 2             # head is visible; removed at the end of the next clock
    assert c.host_pop(0) is None          # one host pop per clock
    assert c.engines[0].rxf == [2]
    c.clock()
    assert c.engines[0].rxf == []


def test_soft_reset_clears_fifos_and_line():
    c = Chip()
    p = assemble("cfg bit_period, 10\nend: jmp end\n")
    c.load(0, p)
    c.host_push(0, 1)
    c.run(5)
    assert c.engines[0].txf and c.engines[0].line.period == 10
    c.load(0, p)
    assert c.engines[0].txf == [] and c.engines[0].line.period == 0


def test_disassembler_roundtrip_random_words():
    from kairos.disasm import disassemble_word
    rng = random.Random(7)
    for _ in range(3000):
        name = rng.choice(list(INS))
        fields = {}
        for f, spec in INS[name]["fields"].items():
            width = spec["msb"] - spec["lsb"] + 1
            fields[f] = (rng.choice(list(ENUMS[spec["enum"]].values())) if "enum" in spec
                         else rng.randrange(1 << width))
        if name == "wait" and fields["src"] == ENUMS["wait_src"]["irq"]:
            fields["idx"] &= 7          # only 3 bits are meaningful for IRQ waits
        if name == "wait" and fields["src"] in (ENUMS["wait_src"]["rise"], ENUMS["wait_src"]["fall"],
                                                 ENUMS["wait_src"]["edge"]):
            fields["pol"] = 0           # edge waits have no polarity
        if name == "jmp" and fields["cond"] not in (ENUMS["jmp_cond"]["pin"], ENUMS["jmp_cond"]["npin"]):
            fields["idx"] = 0           # idx is only meaningful for pin conditions
        w = encode(name, fields, rng.choice([None, rng.randrange(16)]), rng.randrange(32))
        text = disassemble_word(w)
        assert assemble(text).words == [w], (hex(w), text)


def test_disassembler_roundtrip_examples():
    from kairos.disasm import disassemble_word
    for path in EX.glob("*.kasm"):
        p = prog(path.name)
        assert [assemble(disassemble_word(w)).words[0] for w in p.words] == p.words, path.name


def test_wait_edge_on_uo_pin_driven_by_other_engine():
    # Engine 1 toggles uo2; engine 0 waits for its rising edge and records the time.
    c = Chip()
    c.load(1, assemble(".set_base uo2 1\n set pins, 0 [9]\n set pins, 1\nend: jmp end\n"))
    c.load(0, assemble(".shift in left auto 32\n wait rise uo2\n mov isr, now\n push\nend: jmp end\n"))
    c.run(30)
    # uo2 goes high at the end of clock 10, so the edge is seen on clock 11 and NOW is read on clock 12.
    assert c.host_pop(0) == 12


def test_unused_opcode_halts():
    c = Chip()
    from kairos.asm import HDR, put
    unused = min(set(range(32)) - {v["opcode"] for v in INS.values()})
    c.load(0, assemble("nop\n.word %d\n nop\n" % put(0, HDR["opcode"], unused)))
    c.run(10)
    e = c.engines[0]
    assert e.halted and e.pc == 1 and e.retired == 1


def test_manchester_short_period_decodes():
    data = [0x55, 0x55, 0xD5, 0x3C, 0xA7]
    c = line_chip("manchester", period=4)
    got, _ = run_line(c, data, 20000)
    assert got == data


def test_manchester_rx_tolerates_one_clock_jitter_at_period_12():
    """Feed a Manchester waveform with every edge moved by -1/0/+1 clock; all bits must decode."""
    from kairos.model import LineUnit, E
    rng = random.Random(3)
    period = 12
    bits = [1, 0] * 8 + [rng.randrange(2) for _ in range(400)]
    wave = []
    for b in bits:                       # IEEE: first half = ~b, second half = b
        wave += [1 - b] * (period // 2) + [b] * (period // 2)
    edges_at = [i for i in range(1, len(wave)) if wave[i] != wave[i - 1]]
    jittered = list(wave)
    for i in edges_at:
        d = rng.choice([-1, 0, 1])
        if d == -1:
            jittered[i - 1] = wave[i]
        elif d == 1 and i + 1 < len(wave) and wave[i + 1] == wave[i]:
            jittered[i] = wave[i - 1]
    lu = LineUnit()
    lu.cfg(E["line_field"]["enc_mode"], E["enc_mode"]["manchester"])
    lu.cfg(E["line_field"]["bit_period_lo"], period)
    out = []
    for level in jittered:
        lu.rx_step(level)
        out += lu.rx_bits
        lu.rx_bits = []
    assert out == bits[:len(out)] and len(out) >= len(bits) - 1


def test_crc_follows_only_the_selected_direction():
    data = bytes([0x12, 0x34, 0x56, 0x78, 0x9A])
    for src, expect_tx_crc in ((1, True), (2, False)):
        c = line_chip("nrz", period=2)
        c.engines[0].line.crc_enable = 0
        c.load(0, assemble(LINE_TX.format(pin="v0", poly=0x04C11DB7, width=0, init=1, enc="nrz", stuff=0,
                                          smode=0, period=2, idle=0).replace("cfg crc_enable, 1",
                                                                             f"cfg crc_enable, {src}")))
        run_line(c, data, 5000)
        rev = int(f"{c.engines[0].line.crc:032b}"[::-1], 2) ^ 0xFFFFFFFF
        assert (rev == zlib.crc32(data)) == expect_tx_crc


def test_busy_covers_a_pending_stuff_bit():
    from kairos.model import LineUnit, E
    lu = LineUnit()
    lu.cfg(E["line_field"]["bit_period_lo"], 2)
    lu.cfg(E["line_field"]["stuff_len"], 6)
    lu.txq = [1] * 6
    seen_pending_and_busy = False
    for _ in range(40):
        lu.tx_step()
        if lu.tx_stuff_next and lu.tx_bit is None and not lu.txq:
            seen_pending_and_busy = lu.busy()
    assert seen_pending_and_busy


def test_unassigned_enum_values_are_harmless_noops():
    """Fill every enum-typed operand with each value isa.yaml leaves unassigned; the model must not crash,
    and must not halt (an invalid WAIT source may stall forever, like a WAIT that is never met)."""
    from kairos.asm import HDR, put
    checked = 0
    for name, ins in INS.items():
        for fname, spec in ins["fields"].items():
            if "enum" not in spec:
                continue
            width = spec["msb"] - spec["lsb"] + 1
            for bad in sorted(set(range(1 << width)) - set(ENUMS[spec["enum"]].values())):
                w = put(put(0, HDR["opcode"], ins["opcode"]), spec, bad)
                c = Chip()
                c.load(0, assemble(".word %d\n nop\n" % w))
                c.engines[0].y = 3          # so a timeout-enabled WAIT would finish
                c.run(20)
                e = c.engines[0]
                assert not e.halted, (name, fname, bad)
                checked += 1
    assert checked > 20


# --------------------------------------------------------------------------- open-drain release on cfg2 write
def _od_prog(pin, extra=""):
    return assemble(f".program od\n.od uio{pin}\n.set_base uio{pin} 1\n{extra}"
                    "    set pins, 0\n    set pins, 1\n.wrap_target\n    nop\n.wrap\n")


def test_cfg2_od_write_releases_pin():
    """Writing cfg2 with an od_mask bit set releases that pin (value 1, uio_oe 0) in the same clock, even
    over an engine write of 0 in that clock; pins whose od bit is 0 in the written word keep their value."""
    from kairos.fuzz import apply_load_op
    from kairos.isa_tables import SPEC
    depth = SPEC["imem_depth"]
    od = SPEC["engine_config"]["cfg2"]["od_mask"]
    c = Chip()
    assert c.out_val[0] == 0 and c.out_val[1] == 0                 # power-on value 0
    c.clock()
    apply_load_op(c, ("wr", 0, depth + 2, 0b01 << od["lsb"]))      # od on uio0 only
    uo, uio_out, uio_oe = c.outputs()
    assert c.out_val[0] == 1 and uio_oe & 1 == 0                    # released, not pulled low
    assert c.out_val[1] == 0                                        # untouched
    # same clock as an engine driving the pin low: the release wins
    c.load(1, _od_prog(0))                                          # enabled, pc 0 = set pins, 0
    c.clock()
    assert c.out_val[0] == 0 and c.outputs()[2] & 1 == 1            # program drives low: oe = 1
    c.engines[1].reset()                                            # back to pc 0
    c.clock()                                                       # set pins, 0 again ...
    apply_load_op(c, ("wr", 0, depth + 2, 0b01 << od["lsb"]))      # ... while cfg2 is written
    assert c.out_val[0] == 1 and c.outputs()[2] & 1 == 0


def test_od_pins_released_during_load():
    """Through the real load sequence (the one RTL lockstep replays and compares clock by clock), an
    open-drain pin's uio_oe stays 0 from power-on through loading until the program first drives it low."""
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from proto.bench import Bench
    b = Bench([_od_prog(0)])
    b.run(4)
    oe = [o[2] & 1 for o in b.outs]
    first_low = oe.index(1)
    assert first_low == b.start, (first_low, b.start)               # the program's first instruction
    assert not any(oe[:first_low])


# --------------------------------------------------------------------------- tx_empty, nrzi_idle, line_comp
def _status_bit(name):
    from kairos.isa_tables import SPEC
    return SPEC["status_bits"][name]["bit"]


def test_status_reads_the_bits_isa_yaml_assigns():
    """Idle engine: TX FIFO empty and line TX queue empty are the only status bits set."""
    c = Chip()
    c.load(0, assemble("""
        mov isr, status
        push
    end: jmp end
    """))
    c.run(10)
    assert c.engines[0].rxf == [(1 << _status_bit("txf_empty")) | (1 << _status_bit("tx_empty"))]


def test_assembler_status_masks_and_line_comp_directive():
    from kairos.asm import CFGW, get
    p = assemble(".line_out uo2\n.line_comp uo1\n    set x, status_tx_empty\n    and x, status_line_busy\n")
    c3 = p.config_words()["cfg3"]
    assert get(c3, CFGW["cfg3"]["line_out"]) == 10 and get(c3, CFGW["cfg3"]["line_comp"]) == 9
    assert get(c3, CFGW["cfg3"]["line_comp_en"]) == 1
    assert decode(p.words[0])[1]["imm"] == 1 << _status_bit("tx_empty")
    assert decode(p.words[1])[1]["imm"] == 1 << _status_bit("line_busy")
    assert get(assemble(".line_out uo2\n nop\n").config_words()["cfg3"], CFGW["cfg3"]["line_comp_en"]) == 0


def test_tx_empty_vs_line_busy_timeline():
    """N bits queued before clock 0, period P: bit k starts at clock k*P. tx_empty (start-of-clock view) is
    0 until the last bit has started, i.e. 1 from clock (N-1)*P + 1; busy stays 1 until the last bit's
    final clock N*P - 1."""
    from kairos.model import LineUnit, E
    P, N = 5, 4
    lu = LineUnit()
    lu.cfg(E["line_field"]["bit_period_lo"], P)
    lu.txq = [1, 0, 1, 1]
    empty, busy = [], []
    for _ in range(N * P + 3):
        empty.append(lu.tx_empty())
        busy.append(lu.busy())
        lu.tx_step()
    assert empty == [False] * ((N - 1) * P + 1) + [True] * (P + 2)
    assert busy == [True] * (N * P) + [False] * 3


def test_tx_empty_ignores_an_owed_stuff_bit():
    from kairos.model import LineUnit, E
    lu = LineUnit()
    lu.cfg(E["line_field"]["bit_period_lo"], 2)
    lu.cfg(E["line_field"]["stuff_len"], 3)
    lu.txq = [1, 1, 1]
    seen = False
    for _ in range(20):
        lu.tx_step()
        if lu.tx_stuff_next:
            assert lu.tx_empty() and lu.busy()
            seen = True
    assert seen


TXE_POLL = """
.set_base uo0 1
.line_out uo0
.shift out right
    set pins, 1
    cfg bit_period, {period}
    set x, 0x2D
    mov osr, x
    out line, 8
wait_empty:
    mov y, status
    and y, status_tx_empty
    jmp !y, wait_empty
    mov isr, now
    push
    set x, 0
    mov osr, x
    out line, 1                 ; must follow the 8th bit with no gap
end: jmp end
"""


def test_status_tx_empty_lets_firmware_append_without_a_gap():
    """Poll tx_empty, record NOW, then append one bit: the wire must carry 9 back-to-back bits, and the poll
    must see tx_empty within 4 clocks of the last queued bit starting."""
    P = 8
    c = Chip()
    c.load(0, assemble(TXE_POLL.format(period=P)))
    trace = pin_trace(c, 200, 8)
    first = trace.index(0)          # bit 0 of 0x2D is 1 (no edge); bit 1 is 0
    start = first - P               # bit 0 starts one period earlier
    wire = [trace[start + k * P + P // 2] for k in range(9)]
    assert wire == [(0x2D >> k) & 1 for k in range(8)] + [0]
    t_seen = c.engines[0].rxf[0]
    last_bit_start = start + 7 * P   # pin_trace index i = value after clock i; bit k drives from clock start + kP
    assert 1 <= t_seen - last_bit_start <= 4, (t_seen, last_bit_start)


NRZI_IDLE = """
.set_base uo0 1
.line_out uo0
.line_in uo0
.shift out right
.shift in right
    set pins, {idle}
    cfg enc_mode, nrzi
    cfg nrzi_idle, {idle}
    cfg line_reset, 1           ; line_reset restores the nrzi_idle level, not 1
    cfg bit_period, 6
    set x, 0x1FE                ; first bit 0: an edge for the receiver
    mov osr, x
    out line, 12
    in line, 12
    push
end: jmp end
"""


@pytest.mark.parametrize("idle", [0, 1])
def test_nrzi_idle_level_sets_tx_and_rx(idle):
    c = Chip()
    c.load(0, assemble(NRZI_IDLE.format(idle=idle)))
    trace = pin_trace(c, 300, 8)
    # independent NRZI decode from the idle level: a 0 toggles the line, a 1 keeps it
    first = next(i for i, v in enumerate(trace) if v != idle)
    level, raw = idle, []
    for k in range(12):
        v = trace[first + k * 6 + 3]
        raw.append(1 if v == level else 0)
        level = v
    assert raw == [(0x1FE >> k) & 1 for k in range(12)]
    assert c.engines[0].rxf and c.engines[0].rxf[0] >> 20 == 0x1FE


def test_nrzi_idle_survives_line_reset_not_soft_reset():
    from kairos.model import LineUnit, E
    lu = LineUnit()
    assert lu.tx_level == 1 and lu.rx_nrzi_prev == 1
    lu.cfg(E["line_field"]["nrzi_idle"], 0x2)      # only bit 0 counts
    assert (lu.nrzi_idle, lu.tx_level, lu.rx_nrzi_prev) == (0, 0, 0)
    lu.tx_level = lu.rx_nrzi_prev = 1
    lu.cfg(E["line_field"]["line_reset"], 0)
    assert (lu.tx_level, lu.rx_nrzi_prev) == (0, 0)
    assert LineUnit().tx_level == 1                # soft reset = a fresh unit


LINE_COMP = """
.set_base uo1 1
.line_out {out}
.line_comp {comp}
.shift out right
    set pins, 1                 ; uo1 high: the line must override it while sending
    cfg enc_mode, nrzi
    cfg bit_period, 4
    set x, 0x0B5
    mov osr, x
    out line, 9
    set pins, 0                 ; ignored on uo1: the line (priority 3) drives it in this clock
w:  jmp line_busy, w
    set pins, 1                 ; the line is idle: uo1 belongs to the program again
end: jmp end
"""


def test_line_comp_is_the_exact_complement_while_sending():
    c = Chip()
    c.load(0, assemble(LINE_COMP.format(out="uo0", comp="uo1")))
    a, b, drove = [], [], []
    for _ in range(80):
        drove.append(c.engines[0].line.busy())     # start-of-clock busy with a period set = drives this clock
        c.clock()
        a.append(c.out_val[8])
        b.append(c.out_val[9])
    assert sum(drove) == 9 * 4
    for i in range(80):
        if drove[i]:
            assert b[i] == 1 - a[i], i
    last = max(i for i in range(80) if drove[i])
    assert a[-1] == a[last] and b[last + 1] == 1 - a[last]   # both hold their last levels when the line stops
    assert b[-1] == 1                                         # then the program's SET owns uo1 again


def test_line_comp_on_line_out_pin_gets_the_true_level():
    c1, c2 = Chip(), Chip()
    c1.load(0, assemble(LINE_COMP.format(out="uo0", comp="uo0")))
    c2.load(0, assemble(LINE_COMP.format(out="uo0", comp="uo3").replace(".line_comp uo3", "")))
    t1 = pin_trace(c1, 80, 8)
    t2 = pin_trace(c2, 80, 8)
    assert t1 == t2 and len(edges(t1)) >= 3
