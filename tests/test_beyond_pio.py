"""Two things Kairos does that RP2040 PIO cannot, each shown by a program and checked here.

1. Deadline timing (WAITT). PIO timing is the sum of instruction cycles and delays, so code whose length depends
   on the data moves the edges. A Kairos WAITT stalls until an absolute clock (NOW) reaches T, then advances T
   by P, so edges land on a fixed grid whatever runs in between. uart_tx_branchy_deadline runs 8 extra clocks
   of code for every 1 bit; its edges stay exact. The same program with the WAITTs removed drifts.

2. Hardware line coding and CRC (the line unit). PIO has no arithmetic beyond X--/Y--, and no XOR, so CRCs and
   bit-stuffing counters are computed by the CPU in PIO-based USB or CAN stacks. On Kairos the line unit does
   NRZI, bit stuffing and CRC-16/CRC-15 as the bits go out. usb_ls_tx and can_tx are checked by independent
   decoders (tests/proto/cases.py, the usb_ls_tx_* and can_tx_* cases, run on the model in
   tests/test_protocols.py and on the RTL in test/lockstep `protocols`); this file adds a direct check that the
   CRC on the wire is computed by the chip: the host sends no CRC bytes.
"""
import pathlib
import random

from kairos.asm import assemble
from kairos.model import Chip

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"
BIT = 391


def _edges(trace):
    return [i for i in range(1, len(trace)) if trace[i] != trace[i - 1]]


def _run(src, data, cycles, seed=0):
    """Run a UART TX program on engine 0; the host pushes each byte after a random gap (the TX FIFO runs dry)."""
    rng = random.Random(seed)
    c = Chip()
    c.load(0, assemble(src, "demo"))
    queue, next_push, trace = list(data), rng.randrange(0, 3000), []
    for t in range(cycles):
        if queue and t >= next_push and c.host_push(0, queue[0]):
            queue.pop(0)
            next_push = t + rng.randrange(0, 6000)
        c.clock()
        trace.append(c.out_val[8])          # uo0 is model pin 8
    return trace


def _decode(trace, bit):
    """Independent 8N1 decoder, sampling mid-bit from each start edge. Returns (bytes, start edge indices)."""
    out, starts, i = [], [], 1
    while i < len(trace):
        if trace[i - 1] == 1 and trace[i] == 0:
            mid = i + bit // 2
            if mid + 9 * bit >= len(trace):
                break
            byte = sum(trace[mid + (k + 1) * bit] << k for k in range(8))
            assert trace[mid] == 0 and trace[mid + 9 * bit] == 1, "framing"
            out.append(byte)
            starts.append(i)
            i = mid + 9 * bit
        i += 1
    return out, starts


DATA = [0x00, 0xFF, 0x55, 0xAA, 0x0F, 0xF0, 0x81, 0x7E, 0x13, 0xC8]


def test_deadline_edges_are_exact_despite_data_dependent_code():
    src = (EX / "uart_tx_branchy_deadline.kasm").read_text()
    for seed in range(5):
        trace = _run(src, DATA, 80000, seed)
        got, starts = _decode(trace, BIT)
        assert got == DATA, f"seed {seed}: decoded {got}"
        e = _edges(trace)
        for s in starts:
            frame = [i for i in e if s <= i < s + BIT * 10]
            assert all((i - s) % BIT == 0 for i in frame), (seed, s, [(i - s) % BIT for i in frame])


def _without_deadlines(src):
    """The PIO way: drop the WAITTs, so each bit lasts as long as its instructions do."""
    return "\n".join(ln for ln in src.splitlines() if ln.split(";")[0].strip() != "waitt")


def test_same_code_without_deadlines_drifts():
    """Control: with the WAITTs removed, a 1 bit (which runs the 8-clock detour) lasts 8 clocks longer than a
    0 bit, so the edges of 0x55 (alternating bits) come at two different spacings 8 clocks apart."""
    src = _without_deadlines((EX / "uart_tx_branchy_deadline.kasm").read_text())
    trace = _run(src, [0x55], 20000, 1)
    e = _edges(trace)
    data_edges = e[1:9]                     # after the start edge: one edge per data bit (0x55 alternates)
    gaps = sorted({data_edges[k + 1] - data_edges[k] for k in range(len(data_edges) - 1)})
    assert len(gaps) == 2 and gaps[1] - gaps[0] == 8, gaps


def test_usb_crc16_is_computed_on_chip():
    """The host words for a USB DATA packet are a header plus the payload, with no CRC; the usb_ls_tx cases then
    decode the wire with an independent decoder and require a valid CRC-16 on every data packet."""
    from proto.cases import CASES, USB_PACKETS, usb_words
    for pid, data in USB_PACKETS:
        n = len(data or [])
        assert len(usb_words(pid, data, handshake=data is None)) == 1 + (n + 3) // 4   # header + payload only
    case = CASES["usb_ls_tx_bit30_45mhz"]
    case.check(case.build().result())       # includes: every decoded CRC16 is valid
