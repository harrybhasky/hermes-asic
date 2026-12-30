# Research notes: Jane Street Protocol Emulator ASIC competition

Compiled 2026-12-30. Deadline: 2027-01-18 23:59 AoE (19 days). Tapeout shuttle TTIHP27a closes 2027-03-08.

## Files
| File | Contents |
|---|---|
| competition.md | Rules, FAQ, IO/clock facts, submission checklist, all 20 links |
| toolflow-precheck-pdk.md | tt-gds-action@ttihp27a, precheck internals, PDK commit, stdcells, SRAM table, shuttle, local hardening, known bugs |
| hardcaml-and-entrants.md | Hardcaml install/flow, Jane Street's judging taste, about 150 entrants (24 analysed), verification tool options |
| entrants.tsv | Raw list of entrant repos |
| prior-art.md | Full PIO ISA, TI PRU, FlexIO/XMOS/etc., PRISM deep-dive, measured area costs, ranked feature list |
| protocols.md | Timing and electrical details for 14 protocols, cycles per bit at 50/60 MHz, HW vs FW split, test peers |
| demo-board-fpga.md | RP2350 to ASIC pin map, loader path, clock API, FPGA options, logic analyzers, assembler approaches |
| ../refs/ (not committed, see scripts/clone_refs.sh) | Read-only clones (about 2.5 GB): TT templates and tools, PDK (sparse), LibreLane, PRISM, competitor repos, Hardcaml, Pico-PIO-USB, Pico-10BASE-T, datasheets. |

## Key facts (incl. corrections to the blog post)
- Toolchain pins: `tt-gds-action@ttihp27a`, `pdk: ihp-sg13cmos5l`, LibreLane 3.1.0 (the TT guide's 3.1.0.dev8 is stale), PDK commit `e73adb40…`.
- 8x4 die: 1724.16 × 710.64 µm (1.225 mm²). Real 8x4 entries reach 43-49K cells at 66-72% utilisation. Routing is the limit, so plan for 2-3 engines.
- All 43 signal pins sit on the top edge at x = 30-191 µm. Put the IO logic top-left.
- Routing is allowed on Metal1-4 only. Every flop has async reset (`dfrbpq_1` ≈ 49 µm²). No clock gating cells are allowed, so use clock enables. Latches are about 40% smaller than flops.
- SRAM: there are 30 `RM_IHPSG13_*` macros. Integrating one needs `ExtendPowerStripes`. These macros are not yet proven in CMOS5L silicon.
- Timing reference: a 4x2 RV32E on this shuttle reaches 56 MHz at the slow corner. A 50 MHz slow-corner target is safe; 60 MHz needs care.
- 10BASE-T needs a 60 MHz clock (3 cycles per half-bit). USB low speed is feasible but needs NRZI, bit stuffing, CRC and EOP handling in hardware.
- Known bug: LibreLane #1099. ABC's `mfs` can abort synthesis. Workaround: `SYNTH_STRATEGY "AREA 1"` with a custom ABC script that drops `mfs`.
- Demo board: the program is lost on every project select, so a loader script must run after each select. The natural loader link is UART on `ui_in[3]`/`uo_out[4]`, which reaches the RP2350's UART1.
- The name "HERMES" is already used by another entrant (jaxongrove/HERMES).
- Sign up for the submission form (link in 00) if not already done.

## What judges reward
Flexibility for protocols the design wasn't built for, a clear write-up others can learn from, verification whose tests are themselves tested (formal proofs, planted bugs, model vs RTL vs gate-level cross-checks), evidence on real hardware or an FPGA, and honest limits. Disclose any AI use.

## Tools

### Required (the official flow)
| Tool | Where | Install |
|---|---|---|
| git + GitHub repo from `ttihp-verilog-template` | - | "Use this template" on GitHub |
| GitHub Actions (gds, precheck, gl_test, test, docs) | cloud, free | already in the template |
| Python ≥3.11 venv + `cocotb==2.1.0`, `pytest==8.4.2` | Mac + Linux | `pip install -r test/requirements.txt` |
| Icarus Verilog | Mac + Linux | `brew install icarus-verilog` / apt. Keep it ahead of OSS CAD Suite on PATH, or cocotb breaks. |
| Docker | Linux box | used by `tt_tool.py --harden` |
| LibreLane 3.1.0 | Linux box | `pip install librelane==3.1.0` (it pulls the PDK into `PDK_ROOT`) |
| tt-support-tools | inside repo as `tt/` | `git clone https://github.com/TinyTapeout/tt-support-tools tt` |
| Waveform viewer | Mac | `brew install --cask surfer` or gtkwave |

### Strongly recommended
- OSS CAD Suite (darwin-arm64 and linux-x64): yosys, sby (SymbiYosys), eqy, solvers (boolector, yices, z3), nextpnr. Used for formal proofs and equivalence checks.
- Verilator for fast long simulations and random programs.
- KLayout to view the GDS.
- cocotbext-uart, cocotbext-spi, cocotbext-i2c. Write your own models for USB-LS and 10BASE-T.
- Assembler (your own, a required deliverable). Python is recommended, with one ISA spec generating the assembler, RTL constants and docs.

### Optional
- Hardcaml: `brew install opam`, then OCaml ≥5.3, then `opam install hardcaml hardcaml_waveterm ppx_hardcaml hardcaml_verify`. Generate `tt_um_*.v` and drop it into the template.
- FPGA: ULX3S-85F/45F (open toolchain, runs on an M1) or Tang Nano 20K. TT's UP5K board is too small.
- Logic analyzer: Pico 2 running the gusmanb firmware or an FX2 clone, with sigrok/PulseView.
- Protocol peers: the RP2350 on the board, a second Pico, a PC for USB, a 10 Mbit switch for Ethernet.

## Compute
- GPUs are useless here. No EDA tool uses them.
- Mac (M1, 8 GB): fine for editing, RTL sim, cocotb, small formal runs and FPGA builds. It is too little RAM for comfortable 8x4 hardening (the devcontainer asks for 10 GB) and Docker is not installed.
- SSH Linux box (strong CPU): use it for local hardening (expect about 20-60+ min per 8x4 run, an estimate), parallel random/formal regressions, and gate-level sims. Local runs give much faster iteration than CI. GitHub Actions stays the official record (6 h limit).
