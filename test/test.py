# SPDX-FileCopyrightText: © 2026 Hari Bhaskaran
# SPDX-License-Identifier: Apache-2.0
#
# Placeholder test: decode the UART stream on uo_out[4] and check it repeats the fixed byte.

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

CLK_NS = 20  # 50 MHz, matches info.yaml clock_hz
CLKS_PER_BIT = 434
EXPECTED = 0x48
FRAMES = 3


def tx(dut):
    return (int(dut.uo_out.value) >> 4) & 1


async def recv_byte(dut):
    """Wait for a start bit, sample each bit at its centre, check the stop bit."""
    while tx(dut) != 0:
        await FallingEdge(dut.clk)
    await ClockCycles(dut.clk, CLKS_PER_BIT // 2)
    assert tx(dut) == 0, "start bit not low at mid-bit"
    value = 0
    for i in range(8):
        await ClockCycles(dut.clk, CLKS_PER_BIT)
        value |= tx(dut) << i
    await ClockCycles(dut.clk, CLKS_PER_BIT)
    assert tx(dut) == 1, "stop bit not high (framing error)"
    return value


@cocotb.test()
async def test_uart_tx_fixed_byte(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_NS, unit="ns").start())

    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)

    # Line must idle high in reset, and the bidir pins must stay inputs.
    assert tx(dut) == 1, "TX not idle-high during reset"
    assert int(dut.uio_oe.value) == 0
    dut.rst_n.value = 1

    for n in range(FRAMES):
        got = await recv_byte(dut)
        dut._log.info(f"frame {n}: 0x{got:02x}")
        assert got == EXPECTED, f"frame {n}: got 0x{got:02x}, expected 0x{EXPECTED:02x}"

    # Other dedicated outputs are tied low.
    assert int(dut.uo_out.value) & 0xEF == 0
