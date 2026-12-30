# Jane Street Protocol Emulator ASIC Competition: main post and linked pages

Source: https://blog.janestreet.com/protocol-emulator-asic-competition/ (Sep 10 2026, Benjamin Devlin & Anish Singhani). Fetched 2026-12-30.
Contact: asic-competition@janestreet.com. The submission form was emailed to people on the sign-up list. If you didn't get it, email the address above.

## The task
- Design an open-source, general-purpose protocol emulator ASIC. It is a tiny CPU-like engine whose ISA can read pins, write pins, count cycles and keep precise timing, so that protocols live in firmware.
- Inspiration: RP2040 PIO state machines and TI Sitara PRU.
- Baseline protocols: UART, SPI, I2C. Stretch protocols: low-speed USB, 10 Mbit Ethernet (10BASE-T). Other ideas: JTAG, SWD, PS/2, CAN.
- The chip must be reprogrammable after fabrication for new protocols, within its timing and IO limits.
- Jane Street uses Hardcaml. They want to see interesting languages and verification: formal, constrained random, AI-assisted.
- You may prototype on an FPGA before the ASIC flow.

## Rules
| Item | Value |
|---|---|
| Process | IHP 130nm SG13CMOS5L via Tiny Tapeout |
| Template | https://github.com/TinyTapeout/ttihp-verilog-template (main branch now targets CMOS5L; no cmos5l branch needed) |
| Tiles | Set `tiles: "8x4"` in info.yaml. Max 8x4. Smaller is allowed, but every winner takes a full 8x4 slot. Tile sizes are final. |
| Open source | Required. Building in public is encouraged. The repo can be private until you submit. |
| Teams | Recommended; no size limit; one entry per team. Find teammates in the TT Discord #competitions channel: https://discord.gg/rMmn8kXJng |
| Deadline | 2027-01-18 23:59 AoE |
| Prize | Jane Street pays for tapeout of about 4 designs on the March 2027 CMOS5L shuttle. Winners get the chip on a TT demo board. Selected designs are announced in early February. Small non-functional fixes (for example re-hardening) are allowed after the deadline. |

## Area budget
- 8x4 = 32 tiles × (~202 × 155 µm) ≈ 1.0 mm² nominal. Plan for about 1K logic cells per tile, so ~32K cells.
- An SRAM macro is far denser than flip-flops for instruction memory: a DFF is ~52 µm², an SRAM bit is under 5 µm².
- Run synthesis early and check the mapped cell area. Leave room for CTS buffers and routing, then run full PnR and check timing.

## IO and clock facts (from the FAQ)
- 24 digital pins: `ui_in[7:0]` inputs, `uo_out[7:0]` outputs, `uio[7:0]` bidirectional (`uio_oe` is active high), plus `clk` and `rst_n`. The core supply is 1.2 V. The demo board IO is 3.3 V.
- No analog pads. Internal analog such as a PLL is allowed if it passes precheck.
- IO round trip is about 10 ns through the pads and mux. Max output frequency is about 66 MHz. These are estimates; no CMOS5L silicon exists yet.
- There is no fixed clock target. TT confirmed that 60 MHz is OK. The RP2350 runs at 120 MHz from a 12 MHz crystal and divides by 2 with PWM, giving 50% duty and negligible jitter. One board measured +92 ppm. For 10BASE-T (±100 ppm), drive the clock pin from a dedicated oscillator.
- Custom SDC: add `PNR_SDC_FILE` and `SIGNOFF_SDC_FILE` to src/config.json. The file replaces all default constraints, so it must define every clock and IO constraint. See the worked example: https://tinytapeout.com/faq/#how-can-i-map-an-additional-external-clock-to-one-of-the-gpios
- Flip-flops do not power up at 0, so use `rst_n`. When the design is deselected it is powered down and loses its program, so you must reload the program.
- External parts (pull-ups, transceivers, level shifters) go on a Pmod. Document them. Pinouts: https://tinytapeout.com/specs/pinouts/
- A CPU is not required. eFPGA and other architectures are fine if they can be reprogrammed after fabrication.
- Program loading is part of your design. The demo board's RP2350 is the natural host.
- Good targets: common UART bauds, SPI modes 0-3, I2C at 100/400 kHz. Concurrency and controller+target support are a plus. For USB and Ethernet, more hardware help (line coding, CRC, clock recovery) is better.

## Submission and judging
- Submit a link to a public repo containing: RTL, tests, and a passing GDS + precheck from the TT flow; architecture + ISA docs; assembler/toolchain + example programs; a verification write-up. A video is optional.
- Gate-level simulation is strongly recommended. A clean TT flow and precheck counts as sign-off.
- If the GitHub Actions run exceeds its 6 h limit, harden locally and use TT's custom GDS action (latest ttihp27a). For the setup, see the analog template https://github.com/TinyTapeout/ttihp-analog-template and https://tinytapeout.com/guides/local-hardening/
- Your own verification tools and AI tools are allowed. Describe them in the write-up.
- Judging: there is no fixed weighting. The main criterion is flexibility: can the chip be reprogrammed for protocols it was not designed for? Also judged: the protocols you demonstrate, unique capabilities, and your design and verification approach. A few protocols with a strong architecture and verification can compete. The write-up is weighted heavily for clarity.

## SRAM
- IHP SRAM macros are allowed, and you may use several, if everything fits and passes precheck.
- Official example: https://github.com/TinyTapeout/ttihp-cmos5l-sram-example (cloned to `refs/`). It uses `RM_IHPSG13_1P_256x16_c2_bm_bist` (236.8 × 118.78 µm) and the `Project.ExtendPowerStripes` LibreLane step. Copy the PDN values `FP_PDN_VPITCH 44.96 / VWIDTH 2.1 / VSPACING 3.52 / VOFFSET 6.15`. Place the macro at x = 3.36 + n·11.24 µm with orientation N or FS. Do not hack the LEF. Check LVS and confirm that irdrop.rpt shows all VPWR/VGND shapes connected. Magic DRC errors inside the macro are OK; KLayout DRC is the one that counts.
- Ken Pettit's walkthrough: https://kdp1965.github.io/ihp-um-janestreet-prism/ihp_sram_macro.html. His entry is "PRISM": https://github.com/kdp1965/ihp-um-janestreet-prism
  - Naming: `RM_IHPSG13_<1P|2P>_<words>x<bits>_c2_bm_bist`. The page lists single-port sizes from 64x16 to 8192x32 and dual-port up to 1024x32.
  - The 512x32 macro (2 KB) is 416.64 × 191.34 µm, about 6.5% of the 8x4 tile. The full 8x4 die is about 1724.16 × 710.64 µm.
  - Ports: A_CLK, A_MEN, A_WEN, A_REN, A_ADDR, A_DIN, A_BM (bit mask), A_DLY (tie to 1), A_DOUT. Read data is registered, so it is valid one cycle after the address. Tie all A_BIST_* inputs to 0.
  - Simulation needs the PDK behavioural models (`-DSIM -DFUNCTIONAL`), including for GL sim.

## Recommended Pmod pinouts (https://tinytapeout.com/specs/pinouts/)
- UART to the RP2350: `ui_in[3]`=RX, `uo_out[4]`=TX.
- SPI on uio (top row): CS=uio0, MOSI=uio1, MISO=uio2, SCK=uio3. The bottom row is +4.
- UART on uio: CTS=0, TXD=1, RXD=2, RTS=3.
- I2C on uio: INT=0, RESET=1, SCL=2, SDA=3.
- QSPI flash/PSRAM Pmod: CS0=uio0, SD0..SD3=uio1,2,4,5, SCK=uio3, CS1=uio6, CS2=uio7.

## Demo board (https://tinytapeout.com/specs/pcb-etr/)
- The board has an RP2350 running the TT MicroPython SDK (https://github.com/TinyTapeout/tt-micropython-firmware), a REPL, Commander (https://commander.tinytapeout.com), and HIL tests with microcotb (https://github.com/psychogenic/microcotb). It also has Pmod headers, DIP switches and a 7-segment display.

## Local hardening (https://tinytapeout.com/guides/local-hardening/)
```
git clone https://github.com/TinyTapeout/tt-support-tools tt     # inside your project
python3 -m venv ~/ttsetup/venv && source ~/ttsetup/venv/bin/activate
pip install -r tt/requirements.txt          # macOS: brew install libpng qhull cairo first
export PDK_ROOT=~/ttsetup/pdk PDK=ihp-sg13cmos5l LIBRELANE_TAG=3.1.0   # NOTE: TT guide says 3.1.0.dev8 but ttihp27a action uses 3.1.0 (see 10_toolflow)
pip install librelane==$LIBRELANE_TAG
./tt/tt_tool.py --pdk $PDK --create-user-config
./tt/tt_tool.py --pdk $PDK --harden          # needs Docker
./tt/tt_tool.py --pdk $PDK --print-warnings
# RTL test:  cd test && pip install -r requirements.txt && make -B
# GL test:   cp ../runs/wokwi/final/nl/$TOP.nl.v gate_level_netlist.v && make -B GATES=yes   (IHP uses nl, not pnl)
```
The LibreLane version must match the `LIBRELANE_VERSION` in tt-gds-action `action.yml` at tag `ttihp27a`.

## Template facts (refs/ttihp-verilog-template)
- Top module `tt_um_<unique>`. Every source file must be listed in info.yaml and in `PROJECT_SOURCES` in test/Makefile.
- The default `CLOCK_PERIOD` is 20 ns. Raise it to ~16.67 ns only if you target 60 MHz. `PL_TARGET_DENSITY_PCT` is 60 by default; up to 80 is OK.
- Tests: cocotb 2.1.0 + pytest 8.4.2 with Icarus. The GL sim uses the sg13cmos5l stdcell and io Verilog models.
- CI workflows: gds (+ precheck, gl_test, viewer), test, docs, fpga (ICE40UP5K, off by default). All are pinned to `@ttihp27a` and run on `ubuntu-26.04`.
- Devcontainer: Ubuntu 24.04, iverilog, verilator, gtkwave, verible, librelane 3.1.0.dev8, Docker-in-Docker, 10 GB RAM.
- `docs/info.md` becomes the datasheet. Images must each be under 512 KB, and under 1 MB in total.

## All hyperlinks in the post
1. mailto:asic-competition@janestreet.com
2. https://blog.janestreet.com/can-you-reverse-engineer-an-asic/ (previous puzzle)
3. https://hardcaml.org/
4. https://www.tinytapeout.com/
5. https://github.com/TinyTapeout/ttihp-verilog-template
6. https://discord.gg/rMmn8kXJng
7. https://tinytapeout.com/specs/pcb-etr/
8. https://www.tinytapeout.com/chips/ttihp0p2/tt_um_urish_sram_test (1024x8 SRAM test chip, repo urish/ttihp-sram-test)
9. https://kdp1965.github.io/ihp-um-janestreet-prism/ihp_sram_macro.html
10. Sign-up form: https://docs.google.com/forms/d/e/1FAIpQLSeF7fq756MegxZRQxotBwUJYZx-cL9MrGjxV0z4uD_J0sADxQ/viewform
11. #faq
12. https://github.com/TinyTapeout/ttihp-cmos5l-sram-example
13. https://tinytapeout.com/specs/pinouts/
14. https://tinytapeout.com/faq/#how-can-i-map-an-additional-external-clock-to-one-of-the-gpios
15. https://tinytapeout.com/hdl/fpga_vs_asic/ (use explicit reset; flops are expensive on an ASIC; do GL testing)
16. https://github.com/TinyTapeout/ttihp-analog-template
17. https://tinytapeout.com/guides/local-hardening/
18-20. Jane Street job and contact links (not relevant to the build)
