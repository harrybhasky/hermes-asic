# SPDX-FileCopyrightText: © 2026 Hari Bhaskaran
# SPDX-License-Identifier: Apache-2.0
#
# Chip-level test, run on both the RTL and the gate-level netlist (GATES=yes).
# It does what the RP2350 on the demo board does: talk to the loader over the UART on ui_in[3]/uo_out[4],
# load a program into each engine, push data, and check the protocol that comes out of the pins.
# The UART frames on the engine pins are decoded independently here (not with the Python model).

import pathlib
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "host"))

from kairos.asm import assemble  # noqa: E402
import kairos_host as kh  # noqa: E402

CLK_PS = 22222              # 45 MHz, info.yaml clock_hz 45000000
LOADER_BIT = 90             # loader UART: 90 clocks per bit (src/project.v) = 500 kbaud at 45 MHz
TX_CLKDIV = 2               # engine UART: 8 ticks per bit x clkdiv 2 = 16 clocks per bit


def uart_tx_program(pin):
    src = (ROOT / "examples" / "uart_tx.kasm").read_text()
    src = src.replace(".side_base uo0", f".side_base {pin}").replace(".out_base  uo0 1", f".out_base  {pin} 1")
    src = src.replace(".clkdiv 49", f".clkdiv {TX_CLKDIV}")
    assert f".side_base {pin}" in src and f".clkdiv {TX_CLKDIV}" in src
    return assemble(src, f"uart_tx_{pin}")


class LoaderLink:
    """Bit-level UART to the chip's loader plus the response parser from tools/host/kairos_host.py."""

    def __init__(self, dut):
        self.dut = dut
        self.parser = kh.ResponseParser()
        self.responses = []
        cocotb.start_soon(self._rx())

    def _set_rx(self, v):
        cur = int(self.dut.ui_in.value)
        self.dut.ui_in.value = (cur & ~(1 << 3)) | (v << 3)

    async def send(self, data):
        for byte in data:
            for bit in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
                self._set_rx(bit)
                await ClockCycles(self.dut.clk, LOADER_BIT)

    async def _rx(self):
        while True:
            await FallingEdge(self.dut.clk)
            if (int(self.dut.uo_out.value) >> 4) & 1:
                continue
            await ClockCycles(self.dut.clk, LOADER_BIT // 2)
            byte = 0
            for i in range(8):
                await ClockCycles(self.dut.clk, LOADER_BIT)
                byte |= ((int(self.dut.uo_out.value) >> 4) & 1) << i
            await ClockCycles(self.dut.clk, LOADER_BIT)
            self.responses += self.parser.feed(bytes([byte]))

    async def transact(self, packet, timeout_bytes=40):
        n = len(self.responses)
        await self.send(packet)
        for _ in range(timeout_bytes * 10):
            if len(self.responses) > n:
                return self.responses[n]
            await ClockCycles(self.dut.clk, LOADER_BIT)
        raise AssertionError("no response from the loader")

    async def ok(self, packet):
        r = await self.transact(packet)
        assert r.ok, f"loader answered {r!r}"
        return r


async def load_program(link, eng, prog):
    words = prog.words
    cfg = prog.config_words()
    c = [cfg["cfg0"], cfg["cfg1"], cfg["cfg2"], cfg["cfg3"]]
    enable = 1 << kh.CFG1_ENABLE_BIT
    for i in range(0, len(words), 4):
        await link.ok(kh.pkt_write(eng, i, words[i:i + 4]))
    await link.ok(kh.pkt_write(eng, kh.CFG_BASE, [c[0], c[1] & ~enable, c[2], c[3]]))
    await link.ok(kh.pkt_ctrl(eng, True))
    await link.ok(kh.pkt_write(eng, kh.CFG_BASE + 1, [c[1]]))


async def decode_uart(dut, bit_index, nbytes, bit_clks):
    """Independent 8N1 decoder on uo_out[bit_index]."""
    out = []
    while len(out) < nbytes:
        await FallingEdge(dut.clk)
        if (int(dut.uo_out.value) >> bit_index) & 1:
            continue
        await ClockCycles(dut.clk, bit_clks // 2)
        assert ((int(dut.uo_out.value) >> bit_index) & 1) == 0, "start bit glitch"
        byte = 0
        for i in range(8):
            await ClockCycles(dut.clk, bit_clks)
            byte |= ((int(dut.uo_out.value) >> bit_index) & 1) << i
        await ClockCycles(dut.clk, bit_clks)
        assert (int(dut.uo_out.value) >> bit_index) & 1, "missing stop bit"
        out.append(byte)
    return out


@cocotb.test()
async def test_load_and_run_two_engines(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_PS, unit="ps").start())
    dut.ena.value = 1
    dut.ui_in.value = 1 << 3          # loader RX idles high
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    assert (int(dut.uo_out.value) >> 4) & 1 == 1, "loader TX must idle high"
    assert int(dut.uio_oe.value) == 0, "no bidirectional pin may drive after reset"

    link = LoaderLink(dut)
    status = await link.ok(kh.pkt_status(0))
    dut._log.info(f"STATUS: {status!r}")
    # status word, little-endian: proto version, {0, halted[3:0]}, {burst, 0, 0, txf_full, rxf_empty}, ISA version.
    # Nothing is halted after reset, and the halted bits of the engines the chip does not have read 0
    # (mutation campaign, docs/mutation.md: a mutant tying them to 1 passed every other test).
    assert len(status.payload) == 4 and status.payload[1] == 0, f"halted field after reset: {status.payload!r}"

    await load_program(link, 0, uart_tx_program("uo0"))
    await load_program(link, 1, uart_tx_program("uo1"))

    msg0, msg1 = [0x4B, 0x61, 0x69, 0x72], [0x6F, 0x73, 0x00, 0xFF]
    rx0 = cocotb.start_soon(decode_uart(dut, 0, len(msg0), 8 * TX_CLKDIV))
    rx1 = cocotb.start_soon(decode_uart(dut, 1, len(msg1), 8 * TX_CLKDIV))
    r0 = await link.ok(kh.pkt_push(0, msg0))
    r1 = await link.ok(kh.pkt_push(1, msg1))
    assert r0.count_and_words()[0] == len(msg0) and r1.count_and_words()[0] == len(msg1)

    got0, got1 = await rx0, await rx1
    dut._log.info(f"engine 0 sent {bytes(got0)!r}, engine 1 sent {bytes(got1)!r}")
    assert got0 == msg0
    assert got1 == msg1
