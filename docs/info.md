<!---
This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

Kairos is a reprogrammable protocol engine. Instead of hardwiring UART, SPI, I2C and so on, it has two small
programmable engines, similar to the RP2040's PIO blocks. A protocol is a short program (up to 64 32-bit
instructions per engine) that you load at run time, so protocols the chip was never designed for only need a new
program.

- **Deterministic timing.** Every instruction takes exactly 1 + delay clocks. A deadline wait (`waitt`) releases on
  an exact clock of a shared 32-bit timestamp, so bit timing never drifts whatever the code in between costs.
- **Hardware line unit per engine** for the bit-level work that is too fast for software at 33 MHz: CRC up to
  32 bits with any polynomial, bit stuffing (USB and CAN rules), NRZ/NRZI/Manchester coding and a receive
  clock-recovery loop.
- **22 protocol pins** (all of `uo_out` except bit 4, all of `uio` with per-pin direction and open-drain, all of
  `ui_in` except bit 3) and 8 internal virtual pins that connect the engines.
- **Loader**: an 8N1 UART at 497.5 kbaud (33.33 MHz / 67) on `ui_in[3]` (RX) / `uo_out[4]` (TX) with a CRC-checked packet protocol.
  It writes programs, resets engines and moves data in and out of each engine's FIFOs.

Full details: `docs/isa.md` (instruction set), `docs/loader-protocol.md`, `docs/rtl-interfaces.md`.

## How to test

Clock the design at 33.33 MHz (`clock_hz` 33333333) and release reset. From the RP2350 on the demo board, open UART1
(TX = GPIO20 → `ui_in[3]`, RX = GPIO37 ← `uo_out[4]`) at 497512 baud and use `tools/host/load_rp2350.py` (MicroPython)
or `tools/host/kairos_host.py` (desktop) to load an assembled program (`python tools/kasm.py examples/uart_tx.kasm`).
The program is lost whenever the project is deselected, so reload after every project select.

The simulation test (`test/test.py`) loads a UART transmitter into both engines over the loader and checks the
bytes that come out of `uo_out[0]` and `uo_out[1]`.

## External hardware

None for UART, SPI or I2C at 3.3 V (I2C needs pull-ups). Other protocols need the usual line drivers on a Pmod,
for example a CAN transceiver or 10BASE-T magnetics.
