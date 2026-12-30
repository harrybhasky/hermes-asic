![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# PolyPIO v1.0 — 4-Core Programmable Protocol Emulator ASIC

**Jane Street Protocol Emulator ASIC Competition Entry** · Tiny Tapeout `ttihp27a` (`8x4` tiles) · **IHP SG13CMOS5L**

**PolyPIO** (`tt_um_protocol_emulator`) is a post-fabrication reprogrammable, 4-core 16-bit protocol emulator ASIC inspired by RP2040 PIO and TI PRU. It lets a host microcontroller load compact 16-bit microprograms over SPI after tape-out to emulate, bridge, or reverse-engineer serial protocols with single-cycle determinism at **50–56 MHz** typical.

![PolyPIO v1.0 hardened layout on IHP SG13CMOS5L 8x4](docs/layout.png)

## Architecture Block Diagram

![PolyPIO v1.0 Block Diagram](docs/block_diagram.png)

## OpenROAD & KLayout Hardened Layout Gallery

| Full Die — KLayout Render (`1724.16 × 710.64 µm`, Metal1–Metal4) | Earlier OpenROAD Routing Zoom (`300 × 180 µm`) |
| :---: | :---: |
| ![KLayout Full Layout](images/openroad/klayout_full_layout.png) | ![OpenROAD Routing Zoom](images/openroad/openroad_zoom_detail.png) |

Final tapeout deliverables are included in [`gds/`](gds/):
- [`gds/tt_um_protocol_emulator.gds`](gds/tt_um_protocol_emulator.gds) (`33 MB` — final signed-off GDSII)
- [`gds/tt_um_protocol_emulator.lef`](gds/tt_um_protocol_emulator.lef) (`20 KB` — macro LEF abstract)
- [`gds/tt_um_protocol_emulator.nl.v`](gds/tt_um_protocol_emulator.nl.v) (`6.5 MB` — hardened gate-level Verilog netlist, verified 10/10 PASS in GLS)

## Simulation Waveforms (Icarus Verilog + cocotb)

Rendered directly from real VCD traces captured during the `10/10 PASS` testbench run:

| Protocol Test | Waveform Screenshot |
| :--- | :---: |
| **Host SPI Mode 0 & IRQ** (`test_spi_regs_and_imem`) | ![Host SPI](images/simulations/sim_01_host_spi.png) |
| **Concurrent UART TX → RX** (`0xA5, 0x3C, 0x00, 0xFF, 0x55`) | ![UART TX RX](images/simulations/sim_02_uart_tx_rx.png) |
| **Full-Duplex SPI Master** (`TX=0xB7, RX=0x6E`) | ![SPI Master](images/simulations/sim_03_spi_master.png) |
| **Open-Drain I2C Master** (`START, 0x5A, ACK=0, STOP`) | ![I2C Open-Drain](images/simulations/sim_04_i2c_open_drain.png) |
| **Inline CRC-16-CCITT Frame TX** (`0x1234 → 0x13C6`) | ![CRC16 Frame](images/simulations/sim_05_crc16_frame.png) |
| **Manchester Line-Code TX** (`0xA5C3`, 5+5 ticks/chip) | ![Manchester TX](images/simulations/sim_06_manchester_tx.png) |
| **Full-Duplex JTAG Shift Engine** (`TDI=0xD3, TMS=0x4A, TDO=0x96`) | ![JTAG Shift](images/simulations/sim_07_jtag_shift.png) |

## Key Architectural Features

- **4 concurrent 16-bit protocol engines** sharing a **32 × 16-bit instruction memory** (`IMEM[0..31]`), each with independent `pc_base`, `wrap_bottom`/`wrap_top`, `X`/`Y`/`ISR`/`OSR` registers, and depth-4 TX/RX FIFOs.
- **Fractional 12.4 clock divider** per core for exact UART (9600 / 115200 / 921600), SPI, I2C, Manchester, and custom baud rates from a single clock.
- **Shared write barrel shifter & side-set engine** supporting simultaneous data shifting and clock/chip-select side-set pins with zero overwrite hazards.
- **Zero-overhead inline hardware CRC-16 engine** per core with shared configurable polynomial (`CRC_POLY`, default `0x1021` CCITT), automatic feeding on `IN`/`OUT` shifts, and MSB/LSB-first modes.
- **Hardware `EDGE` wait & cross-core event/IRQ matrix** (`evt[3:0]`) for zero-polling edge detection and multi-core protocol pipelining.
- **True open-drain & bidirectional pin control** across `uio[7:0]` with priority-based arbitration across enabled cores.
- **Single-clock synchronized Host SPI Mode 0 slave** (`ui[2:0]` = `SCK`/`MOSI`/`CS_N`, `uo[7]` = `MISO`, `uo[6]` = `HOST_IRQ`), eliminating CDC issues.

## Sign-Off Summary (IHP SG13CMOS5L, `8x4`)

| Metric | Result | Details |
| :--- | :--- | :--- |
| **Die / Core Area** | `1,724.16 × 710.64 µm` | `1.225 mm²` die / `1.208 mm²` core (`tt_block_8x4_pgvdd.def`) |
| **Standard Cells** | **31,180** (`418,130 µm²`) | `34.6%` stdcell utilization (`2,379` flip-flops, `398` antenna diodes) |
| **Wirelength / Vias** | `2.58 m` / `255,224` | Strictly `Metal2`–`Metal4` routing (**`TopMetal1`: `0 µm`**) |
| **RTL & GLS Verification** | **10 / 10 PASS** | cocotb + Icarus Verilog (GLS against hardened 31k-cell `nl.v` in `35.4 s`) |
| **Netgen LVS** | **PASS (0 errors)** | `Circuits match uniquely.` (`31,184` devices, `30,802` nets, 0 mismatches) |
| **TritonRoute DRC** | **0 errors** | Clean convergence on `Metal1`–`Metal4` |
| **KLayout DRC** | **0 errors** (333 rules) | Clean across all 333 SG13CMOS5L DRC rules |
| **Antenna Check** | **0 violations** | `167 → 163 → 34 → 4 → 2 → 0` (43 jumpers + 282 diodes pre-DRT; 0 post-DRT) |
| **Typical Setup / Hold (50 MHz)** | **`+2.14 ns` / `+0.29 ns`** | **~56.0 MHz** est. Fmax at `1.20 V, 25°C` (`0` hold violations across all 3 PVT corners) |
| **Fast Setup / Hold (50 MHz)** | `+8.42 ns` / `+0.11 ns` | ~86.3 MHz est. Fmax at `1.32 V, -40°C` |
| **Slow Setup / Hold (50 MHz)** | `-8.53 ns` / `+0.60 ns` | ~35.0 MHz est. Fmax at `1.08 V, 125°C` (`buf_1` fanout chains; documented in [VERIFICATION.md](docs/VERIFICATION.md)) |
| **Total Power / IR Drop (Typ)** | **9.13 mW** / **0.015%** | `0.181 mV` worst-case IR drop (`1.19982 V` min `VPWR`) |

## Included Protocol Programs (`programs/`)

Assembled with [`tools/asm.py`](tools/asm.py) into 16-bit PolyPIO machine code:

| Program | Protocol Demonstrated |
| :--- | :--- |
| `uart_tx.pasm` | 8N1 UART transmitter with fractional baud divider |
| `uart_rx.pasm` | 8N1 UART receiver with start-bit edge wait and mid-bit sampling |
| `spi_master.pasm` | Full-duplex SPI Mode 0 master with 2-bit `CS_N`/`SCK` side-set |
| `i2c_master.pasm` | Open-drain I2C master (START, 8-bit MSB-first TX, ACK sample, STOP) |
| `crc_frame_tx.pasm` | Zero-overhead inline hardware CRC-16-CCITT frame transmitter |
| `manchester_tx.pasm` | Symmetric 10BASE-T-style Manchester line-code encoder |
| `jtag_shift.pasm` | Simultaneous `TDI`/`TMS`/`TCK` shift and `TDO` capture engine |

## Repository Structure

```text
src/
  project.v            Top-level Tiny Tapeout wrapper (IMEM, CSRs, pin arbitration)
  polypio_core.v       16-bit protocol engine (ISA, barrel shifter, CRC-16, frac divider)
  polypio_fifo.v       Depth-4 synchronous TX/RX FIFOs
  polypio_spi_slave.v  Single-clock synchronized 24-bit SPI Mode 0 host slave
  config.json          Tiny Tapeout / LibreLane hardening config
programs/              7 reference .pasm protocol microprograms
tools/
  asm.py               Python assembler for PolyPIO 16-bit ISA
  openroad_standalone_io.tcl  Optional West-in/East-out standalone pin placement helper
test/
  test.py              10 cocotb tests (RTL & GATES=yes GLS)
  tb.v, Makefile       Icarus Verilog + cocotb harness
docs/
  ARCHITECTURE.md      Full ISA, pinout, and register map specification
  VERIFICATION.md      Lint, RTL, GLS, timing, DRC, LVS, and known items
  POST_SILICON.md      Tiny Tapeout RP2350 demo board bring-up guide
  info.md              Tiny Tapeout project datasheet
  block_diagram.png    High-resolution architecture block diagram
  layout.png           KLayout GDS layout render (142 KB)
gds/
  tt_um_protocol_emulator.gds   Final GDSII layout (33 MB)
  tt_um_protocol_emulator.lef   Macro LEF abstract (20 KB)
  tt_um_protocol_emulator.nl.v  Hardened gate-level netlist (6.5 MB)
images/
  openroad/            OpenROAD full-die & zoomed routing renders + KLayout render
  simulations/         7 real cocotb/Icarus Verilog VCD waveform screenshots
verification_reports/  RTL/GLS logs, XML, STA, DRC, LVS, antenna & metrics reports
```

## Quick Start

```bash
# Run RTL cocotb verification suite (10/10 PASS)
cd test && make clean && make

# Run Gate-Level Simulation against a hardened netlist
cp /path/to/tt_um_protocol_emulator.nl.v test/gate_level_netlist.v
cd test && make clean && make GATES=yes PDK=ihp-sg13cmos5l PDK_ROOT=/foss/pdks

# Assemble a protocol program
python3 tools/asm.py programs/uart_tx.pasm
```

## Documentation

- [Tiny Tapeout Datasheet](docs/info.md)
- [Architecture & ISA Specification](docs/ARCHITECTURE.md)
- [Verification, Sign-Off & Known Items](docs/VERIFICATION.md)
- [Verification & Sign-Off Reports](verification_reports/README.md) (RTL/GLS logs, XML, STA, DRC, LVS, antenna, metrics JSON)
- [Post-Silicon Bring-Up Guide](docs/POST_SILICON.md)

## Disclosure of AI Tool Usage

In accordance with the competition guidelines, AI coding assistance (**Google Antigravity**) was used to help draft the architecture specification, initial Verilog RTL modules, Python assembler, example `.pasm` protocol programs, cocotb testbench, and documentation. All RTL was linted, verified in both RTL and post-hardening gate-level simulation, hardened on `ihp-sg13cmos5l` via LibreLane, and iteratively reviewed using actual simulator, STA, DRC, and LVS tool outputs.
