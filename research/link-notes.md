# Hermes - Research Notes

Notes from reading every technical link in the Jane Street post and the Tiny Tapeout pages linked from it (read 30 Dec 2026).
Sections are ordered by how often you'll need them.

---

## 0. Competition facts

| Item | Value |
|---|---|
| Post | https://blog.janestreet.com/protocol-emulator-asic-competition/ |
| TT competition page | https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/ |
| Deadline | 18 Jan 2027, 11:59 pm AoE (≈ 19 Jan, 5:30 pm IST) |
| Winners announced | early Feb 2027, about 4 designs taped out |
| Shuttle | March 2027, IHP 130 nm SG13CMOS5L (subject to foundry schedule) |
| Area | 8x4 tiles (32 tiles, ≈1.0-1.2 mm²). Smaller is allowed, but winners get a full 8x4, so fill it |
| Teams | solo or team, no size limit, one entry per team |
| Contact | asic-competition@janestreet.com |
| Sign-up form | https://docs.google.com/forms/d/e/1FAIpQLSeF7fq756MegxZRQxotBwUJYZx-cL9MrGjxV0z4uD_J0sADxQ/viewform |
| Discord | https://discord.gg/rMmn8kXJng (#competitions channel) |

⚠️ Submission link conflict: the blog says sign-ups were already emailed the submission form, but the TT page says "a final submission form will be added closer to the deadline." Sign up and email them to confirm.

Submit: a public repo containing:
- RTL
- tests
- a passing GDS + precheck from the TT flow
- architecture and ISA docs
- an assembler/toolchain with example programs
- a verification write-up, which must also say how AI tools were used

A video is optional. Gate-level simulation is "strongly recommended." The repo can stay private until you submit.

Judging: there's no fixed weighting.
- Flexibility comes first: can the chip run protocols it wasn't designed for?
- After that: protocols demonstrated, unique architecture features, and design and verification method.
- The write-up is weighted heavily, including readability.
- Fewer protocols with a strong architecture and verification can still win.

Protocols:
- Required: UART, SPI, I2C. Standard targets are common baud rates, SPI modes 0-3, and I2C at 100/400 kHz.
- Stretch: low-speed USB, 10BASE-T.
- Also nice: JTAG, SWD, PS/2, CAN.
- Pluses: running protocols concurrently, and supporting both controller and target roles.

---

## 1. Template: `TinyTapeout/ttihp-verilog-template` (main branch = CMOS5L)

### Top module (`src/project.v`)
```verilog
module tt_um_example (
    input  wire [7:0] ui_in,    // dedicated inputs
    output wire [7:0] uo_out,   // dedicated outputs
    input  wire [7:0] uio_in,   // bidir: input path
    output wire [7:0] uio_out,  // bidir: output path
    output wire [7:0] uio_oe,   // bidir: 1 = output, 0 = input
    input  wire       ena,      // high when selected; can ignore
    input  wire       clk,
    input  wire       rst_n     // active-low reset
);
```
- The name must start with `tt_um_` and be unique. Ours will be something like `tt_um_<githubuser>_hermes`.
- It must match in four places: info.yaml `top_module`, project.v, the tb.v instance, and the test README.
- Drive every output, using 0 if unused. List unused inputs in `wire _unused = &{...}`.

### `info.yaml`
- `yaml_version: 6`. Don't change it.
- Fields: `title`, `author`, `discord`, `description`, `language`, `clock_hz`, `tiles`, `top_module`, `source_files`.
- `tiles: "8x4"`. Valid values are 1x1, 1x2, 2x2, 3x2, 4x2, 6x2, 8x2, 3x4, 4x4, 5x4, 6x4, 8x4.
- `source_files` live in `src/`. Also update `PROJECT_SOURCES` in `test/Makefile`.
- `pinout`: fill in names for ui[0..7], uo[0..7] and uio[0..7]. Leave unused ones blank and never delete keys.
- `docs/info.md` needs "How it works", "How to test" and "External hardware" sections. Images must be under 512 KB each and under 1 MB in total.

### `src/config.json` (tunable keys only)
| Key | Default | Notes |
|---|---|---|
| `CLOCK_PERIOD` | 20 (ns = 50 MHz) | We'll likely target 16.67 ns (60 MHz) |
| `PL_TARGET_DENSITY_PCT` | 60 | Raise it if you get GPL-0302. Up to ~80 has worked |
| `PL_RESIZER_HOLD_SLACK_MARGIN` / `GRT_RESIZER_HOLD_SLACK_MARGIN` | 0.1 / 0.05 | Raise for hold violations |
| `RUN_LINTER` | 1 | Keep it on |
| `CLOCK_PORT` | "clk" | |

Everything below the "DO NOT CHANGE" line stays untouched. There's no die-area key: the tile count flows from info.yaml through `tt_tool.py --create-user-config`.

### Custom SDC (only needed if, for example, SCK comes in as a second clock)
Add `"PNR_SDC_FILE": "dir::project.sdc"` and `"SIGNOFF_SDC_FILE": "dir::project.sdc"`. The SDC replaces all defaults, so it must define every clock and I/O delay. Use `set_clock_groups -asynchronous` for unrelated clocks. Synthesis only uses `CLOCK_PERIOD`.
Plan: avoid this. Oversample every external signal on `clk` through 2-flop synchronisers. At 60 MHz that easily covers I2C at 400 kHz, UART at 1-3 Mbaud and SPI at several MHz.

### Tests (cocotb + Icarus)
- `cd test && make -B` runs RTL simulation and writes `tb.fst`. View it with `gtkwave tb.fst` or `surfer tb.fst`.
- `make` exits 0 even when tests fail. Check with `python -m cocotb_tools.check_results results.xml`.
- The template uses cocotb 2.x syntax: `Clock(dut.clk, 10, unit="us")`.
- Gate-level simulation: copy `runs/wokwi/final/nl/$TOP.nl.v` to `test/gate_level_netlist.v`, then `make -B GATES=yes`. This needs `PDK_ROOT`, and `PDK=ihp-sg13cmos5l`.

### GitHub Actions
- `gds.yaml`:
  - `TinyTapeout/tt-gds-action@ttihp27a` with `pdk: ihp-sg13cmos5l`
  - then the `precheck`, `gl_test` and `viewer` jobs
  - the viewer job needs GitHub Pages enabled
- `test.yaml`: Ubuntu, iverilog from apt, Python 3.11, `pip install -r test/requirements.txt`.
- The `ttihp27a` tag is dated 23 Dec 2026 (commit `cb8b422…`).

---

## 2. Local hardening (https://tinytapeout.com/guides/local-hardening/)
You need this to iterate quickly on area and timing without waiting on GitHub. It requires Docker running and Python 3.11+.
```bash
cd ~/code/Projects/Hermes
git clone https://github.com/TinyTapeout/tt-support-tools tt
python3 -m venv ~/ttsetup/venv && source ~/ttsetup/venv/bin/activate
brew install libpng qhull cairo           # macOS only
pip install -r tt/requirements.txt
export PDK_ROOT=~/ttsetup/pdk
export PDK=ihp-sg13cmos5l
export LIBRELANE_TAG=3.1.0.dev8           # verify against LIBRELANE_VERSION in tt-gds-action action.yml @ttihp27a
pip install librelane==$LIBRELANE_TAG
./tt/tt_tool.py --pdk $PDK --create-user-config   # re-run after ANY info.yaml/config change
./tt/tt_tool.py --pdk $PDK --harden
./tt/tt_tool.py --pdk $PDK --print-warnings
./tt/tt_tool.py --pdk $PDK --create-png           # gds_render.png
```
- If you get a "No rule … primitives.v" error in gate-level simulation, run `ciel ls` and then `ciel enable <hash>`.
- Keep the local LibreLane version matched to the action, or results will differ from precheck.
- The custom GDS action (`tt-gds-action/custom_gds@ttihp27a`, as used in the analog template) only packages a GDS, LEF and Verilog you've already hardened. It's a fallback for when the GitHub flow exceeds 6 hours.

---

## 3. FPGA → ASIC pitfalls (tinytapeout.com/hdl/fpga_vs_asic)
- No initial values. Flops power up random and `initial` isn't synthesised, so everything resets on `rst_n`.
- Flops are expensive, about 52 µm² each on IHP. Prefer logic over pipeline registers.
- Yosys strips unused bits. Check that cell counts match expectations.
- Check the logs for: multiple drivers, undriven outputs, combinational loops, unconnected nets.
- The design powers down when deselected, so the program must be reloaded after reselection.
- Avoid latches.

---

## 4. Pins, I/O, clock, demo board
- 24 digital pins: 8 `ui` (in), 8 `uo` (out), 8 `uio` (bidirectional), plus `clk` and `rst_n`.
- The tiles run on 1.2 V. The board's I/O is 3.3 V, and inputs are not 5 V tolerant.
- I/O: about 10 ns round trip and about 66 MHz max output. These are estimates; no CMOS5L silicon has been measured yet. Older SKY130 pads did about 33 MHz out, 66 MHz in and 4 mA.
- Clock: the RP2350 at 120 MHz uses PWM ÷2 to give 60 MHz, confirmed OK, with 50% duty and very low jitter, but ±crystal ppm (+92 ppm measured on one board). 10BASE-T needs a dedicated oscillator.
- Demo board (https://tinytapeout.com/specs/pcb-etr/): RP2350 running MicroPython with the TT SDK, USB-C, Pmod headers, DIP switches and a 7-segment display. The host can set the clock, drive inputs, read outputs and run hardware-in-the-loop tests (microcotb). Program loading is up to us. The RP2350 is the natural host.
- Pull-ups, transceivers and level shifters go on a Pmod and must be documented.

### Recommended pinouts (https://tinytapeout.com/specs/pinouts/)
| Protocol | uio[0] | uio[1] | uio[2] | uio[3] | (bottom row uio[4..7] = same order) |
|---|---|---|---|---|---|
| UART | CTS | TXD | RXD | RTS | |
| SPI | CS | MOSI | MISO | SCK | |
| I2C | INT | RESET | SCL | SDA | |
| QSPI flash/PSRAM | CS0 | SD0 | SD1 | SCK | uio4 SD2, uio5 SD3, uio6 CS1, uio7 CS2 |

- Demo board USB-serial bridge: `ui_in[3]` = RX, `uo_out[4]` = TX (alternative: `ui_in[1]`/`uo_out[0]`). This is a good path for loading programs from a PC.
- I2C open-drain: set `uio_out=0` permanently. Drive low with `uio_oe=1` and release with `uio_oe=0`. External pull-ups are needed on the Pmod.

---

## 5. SRAM macros (optional; Ken Pettit walkthrough + TT CMOS5L SRAM example)
| Macro | Size | Footprint |
|---|---|---|
| `RM_IHPSG13_1P_256x16_c2_bm_bist` | 256×16 | 236.8 × 118.8 µm (~0.028 mm²) |
| `RM_IHPSG13_1P_512x32_c2_bm_bist` | 512×32 (2 KB) | 416.6 × 191.3 µm (~0.080 mm², ~6.5% of 8x4) |

- About 4.9 µm²/bit, versus about 52 µm² per flop, so roughly 10× denser than flip-flops.
- Ports: `A_CLK`, `A_MEN` (enable), `A_WEN`, `A_REN`, `A_ADDR`, `A_DIN`, `A_DOUT`, `A_BM` (bit mask, 1 = write). `A_DLY` must be tied to 1. Tie all `A_BIST_*` to 0.
- Inputs are sampled on the rising edge. Reads take 1 cycle (registered).
- Config needs:
  - `MACROS` (gds/lef/lib from `pdk_dir::libs.ref/sg13cmos5l_sram/...`)
  - `PDN_MACRO_CONNECTIONS` (`VDD!`, `VDDARRAY!`, `VSS!`)
  - a custom `pdn_cfg.tcl`
  - `meta.substituting_steps: {"+OpenROAD.GeneratePDN": "Project.ExtendPowerStripes"}` plus the plugin `librelane_plugin_sram_pdn.py`
  - `FP_PDN_VPITCH 44.96 / VWIDTH 2.1 / VSPACING 3.52 / VOFFSET 6.15`
  - `RUN_MAGIC_DRC: 0`, `ERROR_ON_ILLEGAL_OVERLAPS: 0`, `ERROR_ON_PDN_VIOLATIONS: 0`
- Place at `x = 3.36 + n·11.24 µm`, orientation N or FS.
- Precheck runs KLayout DRC; Magic DRC flags false errors inside the macro. Don't edit the LEF to pass checks. Verify LVS and the `irdrop.rpt` line "all VPWR/VGND shapes connected."
- Simulation uses a `(* blackbox *)` stub for synthesis plus the PDK behavioural model with `-DFUNCTIONAL`.
- The TT example says the SRAM power scheme is not yet proven in silicon, so treat it as experimental.
- Decision for Hermes: start with flip-flop/latch instruction memory (for example 32-64 × 16-bit). Add one 256×16 SRAM only if the core is done early.

---

## 6. Architecture inspiration

### RP2040 PIO (from the RP2040 datasheet, ch. 3, verify details)
- 4 state machines per block, sharing a 32 × 16-bit instruction memory.
- Each state machine has: a fractional clock divider (16.8), OSR/ISR shift registers with autopull/autopush thresholds, X/Y scratch registers, 4-deep TX and RX FIFOs (can join into 8), and a PC with configurable wrap.
- 9 instructions, each 16-bit: `JMP` (with conditions: !X, X--, !Y, Y--, X!=Y, PIN, !OSRE), `WAIT` (pin/gpio/irq, polarity), `IN`, `OUT`, `PUSH`, `PULL`, `MOV` (with invert/bit-reverse), `IRQ`, `SET`.
- Every instruction has a 5-bit delay/side-set field: delay cycles plus up to 5 side-set pins toggled for free. This is the key trick that makes cycle-exact protocols compact.
- Pin mapping bases (OUT/SET/IN/side-set/JMP pin) are configurable, so the same program works on any pins.
- Weaknesses to improve on (possible write-up points):
  - only 32 instructions
  - no arithmetic beyond decrement
  - no CRC or bit-stuffing help (USB/Ethernet are hard)
  - limited conditional branching on data

### TI PRU (Sitara AM335x etc.)
- Small 32-bit deterministic RISC cores (200 MHz, single-cycle instructions, no pipeline stalls) with direct register-mapped GPIO (R30 out, R31 in).
- More general-purpose than PIO, but needs more instructions per bit.

### Ideas to stand out (judges value flexibility + novel features)
- A PIO-style core plus a hardware CRC/LFSR unit (configurable polynomial) and a bit-stuff/NRZI helper. That makes USB-LS/10BASE-T feasible and shows clear thinking.
- 2-4 parallel engines sharing instruction memory, for concurrent protocols such as an SPI master and a UART logger at once.
- A logic-analyser / sniffer mode (capture pins into a FIFO). This is useful for reverse engineering, which Jane Street explicitly mentions.
- Program loading over the demo board's UART or SPI bridge, plus a Python assembler.
- Verification: cocotb tests against real protocol models, random constrained tests, possibly formal checks with SymbiYosys on small properties, and gate-level simulation. Write all of it up clearly.

---

## 7. Hardcaml
OCaml HDL used by Jane Street (https://hardcaml.org/). It's impressive, but we're sticking to Verilog for a 19-day entry, since the template and tools are Verilog. It could be mentioned in the write-up as future work.

---

## 8. Sources read
- Jane Street post, and the previous reverse-engineering post
- TT competition page, verilog template (all files), local-hardening guide, analog template + custom_gds action, CMOS5L SRAM example (config, pdn_cfg, RTL, plugin), urish SRAM test chip page, Ken Pettit's SRAM walkthrough
- TT FAQ, fpga_vs_asic, pinouts, pcb-etr, gpio, clock, hdl/important, hdl/testing
- hardcaml.org, Wikipedia on PIO and Sitara

Not fetched / not readable:
- PIO instruction details are unchecked. The PDF was too large to process, so verify against the RP2040 datasheet ch. 3.
- TI PRU wiki pages were blocked.
- Sign-up form and Discord: not technical.
