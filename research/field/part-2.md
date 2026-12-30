# Field survey, part 2: rows 68-132 of `research/entrants.tsv`

Surveyed 2026-12-30. The method was read-only: `gh api` for metadata, trees and READMEs, `gh run list` for CI, and the `tt_submission` artifacts of each repo's latest **successful** gds run, which give the real cell count, utilisation and slack (`stats/metrics.csv`, `synthesis-stats.txt`). No third-party code was run. "CI" numbers come from those artifacts. "README" numbers are the authors' own claims. A mark of (inferred) means the point is my reading, not something stated in the repo.

Counts for the 65 rows: **T1 = 18, T2 = 15, T3 = 18, NOT-ENTRANT = 14.**

Abbreviations used below:
- ws = worst setup slack at the slow corner (1.08 V, 125 C), at the period in `resolved.json`.
- util = instance utilisation, including SRAM macros.
- "lat" = number of `dlhrq` latch cells.

---

## 1. T1 / T2 entrants

### 1a. Summary table

| Repo (name) | Tier | Architecture / engines | ISA | Program memory | Line/CRC/stuff/DPLL hw | Clock target; CI ws | CI cells / util | CI state (latest) | Protocols and evidence level | Verification | Docs (1-5) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **tavelarocque/protocol-emulator** | T1 | 4 CPU threads. Hardcaml generates the Verilog | 16-bit; delay 0-15; side-set | 256x16 per thread in SRAM (5 macros: 1024x16 + 256x16) | Per-thread "bit sampler" recovers clock in 4 clk/bit; CRC of any polynomial up to 32 bits; **pad-side output injector**; wait with timeout; open-drain mode | 40 MHz; ws **+3.73 ns** @25 ns (matches README) | 30,367 std / 47.4% | All 7 workflows green 12-22 (gds, test, ocaml, census_rtl, board, docs, precheck-pdk) | 68/68 sigrok+DSView catalogue protocols that fit 8 pins; blind census 26/27 (60/62 overall). Includes CAN, LS-USB host, 10BASE-T, RailCom. RTL sim and GL only; **no FPGA, no silicon** (stated) | SAT proof that RTL clock = separate spec clock; **755/755 mutants caught**; 168/168 GL tests; census rerun on RTL lockstep with model (63/63) | 5: claims table with an evidence link per claim, judge card, browser playground |
| **TeslaCoilerOW/ttihp-protocol-emulator** | T1 | 4 engines + a host-free "mover" (RX queue to another engine's TX); mailboxes; common timestamp. Hardcaml | (not read in detail) | 64 instructions per engine in 8 SRAM macros | None in the design of record; line coding/CRC-16 only on a branch | Signed off at 15 ns (66.7 MHz), run at 50 MHz (README); artifacts expired | n/a (artifacts expired) | All 9 workflows green 10-01, **no pushes since 2026-10-01** | UART, SPI, I2C, JTAG, SWD, WS2812, PS/2, 1-Wire: 26 firmware images. RTL/formal only; FPGA bitstream never run on a board | **Per-image timing certificates** (SBY: 350/350 + 91/91 segments, negative controls); unbounded 2-copy isolation proof per engine; **RTL-netlist sequential equivalence in CI**; mutation; bug ledger | 4: very rigorous, but the pitch paragraph is still a placeholder |
| **mrnathanhumphrey-droid/protocol-emulator-asic** ("Resolve") | T1 | 1 scheduled engine with 5 lanes (up to 5 protocols at once) | 20 opcodes | SRAM 256x32 macro (README says "512 bytes"; spec/RTL mismatch, inferred) | CRC up to 32; NRZI/Manchester; clock recovery; CAN and USB receive helpers | 60 MHz; CI ws **+3.31 ns** (README +3.85; a different build) | 51,867 std / 61.4% | `harden` green 12-30; latest gds in progress; test cancelled | ~25 protocols **on an FPGA bench against real parts**: Windows enumerates a USB keyboard; an ESC arms on DShot600; Ethernet ping 47/48 through a switch; blind signal naming 40/40 | Lean 4 per-program timing bounds; response-time analysis for each lane; logic-analyser captures judged by an independent tool; `claims.json` of all published numbers | 5: film, paper draft, "judges start here" |
| **Het-Bhavsar/tessera** | T1 | 3 engines; shared global time counter ("wait until T") | 16 instruction types; 1-3 clk | 256x32 SRAM per engine (1 KB program+data) | 16-bit line-code table (Manchester, NRZI, WS2812; **atlas of all 139,808 formats**); any-poly CRC; 4-lane fast host link | 60 MHz; CI ws **+0.66 ns** (fmax 62.5, matches README) | 51,964 std / **69.4%** | main gds green 12-22; latest branch gds cancelled; test, formal, fpga, linux, hunt green 12-24 | 22+ protocols. **Linux kernel in the loop** (ping/ARP/UDP over 10BASE-T; USB HID mouse via vhci). AC'97 is read by sigrok. FPGA "passes on the model" (board runs appear to be replays, inferred) | 66/66 RTL, 65/65 GL; 5/5 formal; **netlist = RTL proved (4,564 points), 100/100 mutated netlists refused**; 293 SDK tests; on-chip bug hunter with delta reduction | 5: interactive explainer, write-up, decisions log |
| **prasadp4009/tt_um_pemu** ("Tarang") | T1 | 1 engine + an independent **Observer** trace block (no data path from the engine to trace memory) | 32-bit timed: opcode, 5-bit delay, operands; 24 opcodes; `WAIT` returns elapsed cycles; `CAP` snapshots timestamp+pins | 512x32 IMEM SRAM, 1024x8 trace SRAM, 512x32 data RAM | None dedicated (all in firmware) | 50 MHz; **CI ws -2.93 ns @20 ns, fails slow corner** (README admits it: <=43.6 MHz guaranteed) | 16,931 std / 37.9% | gds/test/docs green 12-25 | 39 protocols, including LS-USB device enumeration, run in cycle-exact co-sim against wire decoders; Observer capture shown on FPGA | 37 SBY files (per earlier survey); co-sim decoders | 4: datasheet PDF, browser simulator, GDS 3D explorer |
| **supreetgulavani/...competition** ("REFLEX") | T1 | **Rule engine, no CPU**: 64 states x 4 rules matched in parallel each clock | 64-bit rule words; DSL compiler `reflex_c` | Rule SRAM (256x64) + 2 KB frame-buffer SRAM | Serial lane: NRZ/NRZI/Manchester/biphase-mark; stuffing; HDLC flags; CRC up to 32; sync hunt; USB EOP | 60 MHz; CI ws **+0.19 ns** (matches README) | 22,084 std / 41.2% | gds/test/docs green 12-28 | UART, SPI, I2C, 1-Wire, JTAG, SWD, PS/2, CAN, LS-USB (HID enumeration against an independent host model), 10BASE-T, HDLC, Modbus, LIN, plus an invented protocol. RTL sim and GL | **Pin-to-response = 4 clk, proved formally for every program**; `deadline 900ns` checked by the compiler; k-induction on the lane | 4 |
| **Sameerakhatoon/...Competition** ("TSE", Timed Spec Engine) | T1 | 2 lanes + event unit + crossbar; modes Speak / Check / Trigger | 16-bit, **generated from `isa/tse_isa.yaml`** (CI fails on drift) | One shared 512x32 SRAM with fixed fetch slots per lane; 1,703 latches (CI) | CRC 5-32; bit stuffer; NRZI and Manchester; **DPLL**; two response rules that answer inside a bit | 60 MHz; CI ws +1.61 ns (11-10 build) | 29,153 std / 44.0% | gds green **11-10** only; latest nightly skipped | 27 timed specs (UART, SPI, I2C, flash, JTAG, SWD, CAN, 10BASE-T, PS/2, LS-USB). RTL sim only | Compiler proves each response is inside its datasheet window or refuses the spec; SRAM BIST + CRC-32 boot check | 4: **closest architecture to Kairos** |
| **segfault610/JaneStreet_Protocol_ASIC_TTIHP_Template** ("Polyglot") | T1 | **8 identical lanes**; 16 queues in 2 KB data SRAM; any lane to any pin | `@t` deadline suffix; a missed deadline is reported | 8 x 256x16 SRAM + 1024x16 data SRAM (9 macros) | CRC, stuffing, line codes as settings; "first edge after a tick" clock recovery | 60 MHz; CI ws **+0.10 ns** | 31,447 std / 61.8% | gds/test/docs green 12-13 | UART (3 Mbaud), SPI, I2C, CAN, 10BASE-T on **FPGA at 60 MHz, lane-to-lane** (no external device); LS-USB and WS2812 sim only | Unit, lane, formal and system benches (counts not stated) | 4: "start here", 3D viewer |
| **WilliamZhang20/protocol-emulator** | T1 | CPU (8x16 regfile + ALU) + 2 x 16-slot real-time action lanes | Bytecode + compound actions | SRAM 1024x8 macro; **2,657 latches** (CI) | Per-lane configurable CRC/LFSR | 50 MHz; CI ws +1.95 ns (branch `exp/grid15-crc-strip`) | 46,208 std / 60.6% | test/formal/docs green 12-29; gds in progress | UART in firmware; SPI/I2C/JTAG as action programs. RTL sim | Formal (FIFO, ownership, lane admission) + mutation; cocotb fuzz | 2: README only |
| **pragyaangaur/linecraft** | T1 | 4 "shuttles" sharing 64 instructions | 24-bit PIO-like, 10 opcodes; delay up to 31; side pins | 64x24 shared, in flops | **16-state line-code FSM table** (NRZI, Manchester, USB/CAN stuffing, HDLC); CRC 1-32; 16.8 fractional divider that can restart on an edge (simple CDR) | 25 MHz; CI ws +3.53 ns @40 ns | 57,867 std / **66.8%** | test/formal/docs green 12-13; gds 11-22 | 20 programs. Cycle-accurate model and RTL | **Proves RX inverts TX for every table**; clock-tolerance prediction checked to 0.4%; **receiver synthesised from the TX table**; "checksums that are secretly CRCs" | 5: explanatory, teaches |
| **rohen97/...Competition** | T1 | 2 engines on one clock; rolling event log ("dashcam") | Small ISA; Python assembler | 32 instructions per engine + 16 events (flops) | None; parity done by "which loop am I in" | 50 MHz; CI ws +3.58 ns | 23,639 std / 35.4% | gds/test/docs/pin-tests green 12-26 | Fault-reproduction scenarios: AS5040-style sensor, PS/2 (1,024/1,024), 1-Wire, LIN. RTL and GL | 144k-case interruption sweeps (2,007/2,007); **matched comparison against RP2040 PIO** (also at 125 MHz); formal check shown to catch a seeded bug | **5: best narrative write-up in this slice** |
| **qong022/ttihp-protocol-emulator** | T1 | 2 lanes; shared 16-bit timer; sticky SYNC/PEER_IRQ | 16-bit, 14 opcodes, `1+D` timing | 64x16 per lane in flops | CRC-5/8/15/16; NRZI + USB stuffing; differential Manchester; 16.8 divider; timestamps | 60 MHz; CI ws +0.78 ns (main 12-28) | 23,413 std / 31.7% | v3-peak: gds cancelled, **formal failing**; test green | 11 programs. RTL and GL | 47 pytest; lockstep fuzz 5,120 cycles; mutation 8/8; 17 cocotb tests | 3: marketing tone ("why this beats PIO/PRU") |
| **WayneHsieh9/...Emulator** ("ChronoWire") | T1 | 2 barrel-threaded PIO+ contexts | 16-bit | 64x16 IMEM (SRAM scaffold, 1 macro in CI) | RAW/NRZI/Manchester; stuffing N=0..7; **micro-DPLL**; shared 1-32 bit CRC/LFSR/PRBS **with fault injection** | README: signed off 40 MHz (fmax 44.35). CI 12-30: ws +2.10 @20 ns, fmax 55.9. README and CI differ | 22,608 std / 28.6% | gds/test/docs green 12-30 | UART, SPI, I2C, WS2812, LS-USB, 10BASE-T: cocotb + ISS | ISS-vs-RTL fuzzer 20,000 checks; 9 SBY specs (18/18); 10/10 GLS | 3 |
| **skwuwu/Janestreet_ASIC_challenge** ("Transition-Row Engine") | T1 | 2 engines, horizontal-microcode rows | **64-bit row**: wait condition + 2 pin actions + timer + datapath op + branch | 256x64 SRAM per engine | Configurable CRC; run-length counter; condition LUTs | 60 MHz; CI ws +0.42 ns (matches README) | 23,762 std / 44.7% | All green 12-03 (candidate-1) | UART, SPI, I2C, 1-Wire, SWD, JTAG, plus **5 added after RTL freeze** (CAN 130 rows, LS-USB 94 rows). Golden model + RTL | 135 pytest against peer models; RTL **lockstep with golden model** + fuzzer; SBY prove+cover | 4 |
| **raghuavy/protocol-emulator-asic** ("Polyglot") | T1 | 2 PIO-compatible state machines (RTL supports 1-4) | **RP2040 PIO ISA + extensions** (pioasm syntax) | 64 instructions, relocatable base; 1,657 latches + 512x32 SRAM (CI) | Per-SM CRC (any width up to 32); **16-state wire automaton** (stuffing/NRZI/Manchester, I2C START/STOP watch); traps; `mov prog` self-write; **seeded chaos** | 60 MHz; CI ws +2.80 ns (branch trial/gates-40mhz) | 37,540 std / 54.8% | gds green 12-29 | UART, SPI, I2C, WS2812, CAN, I2C target, plus **6 held-out protocols drawn at random after RTL freeze** (PS/2, RS-485, HDLC, S/PDIF, SWD, SPI target) | 27 cocotb tests; random lockstep vs Python model; exhaustive table proofs | 4 |
| **TheSiliconForge/SiliconForge-Protocol-Emulator** | T1 | 2 engines; launch control locks configuration; pin router | 16-bit | 2 x 64x16 flop stores | None noted | 60 MHz; CI ws **+4.11 ns** | 17,448 std / 26.0% | gds/test/docs green 12-30 | 17 firmware images. RTL + GL | Yosys induction (ownership, lock, FIFO); per-clock compare against the M5 baseline | 4: clear module tables and diagrams |
| **parzi-val/janestreet-asic** ("Autonomous Link") | T1 | 3 modes: 2 rule lanes / shifter / autonomous receiver | 8 rules per lane + lookahead reply table | 256x16 SRAM | CRC by table; rate recovery with training (break + 0x55) | 60 MHz; CI ws +2.61 ns (branch build); README +5.48 (other run) | 12,703 std / 20.1% | Protocol + coverage green 12-30; GDS green 12-29 | SPI target (4 modes), I2C, UART, 1-Wire, RC-5; USB/Ethernet experiments on branches. Routed replay | Routed (GL) replay; multi-agent generated architecture families | 3 |
| **vrajeshkumar1/ProtocolEmulatorASIC** | T1 | 4 **heterogeneous** cores (different sizes) + 8 shared flags | 32-bit; condition; delay 0-15; 2-pin side-set | One IHP SRAM per core (local hardening; no CI stats) | CRC unit; shifter variants | 60 MHz met at all corners (README; not checkable in CI) | n/a (layout committed from local run) | gds/test/docs green 12-27 | UART, SPI, I2C, LS-USB, 10BASE-T in sim + GL; **PYNQ-Z2: host link + UART TX checked with instruments** | Engine + chip cocotb, GL; UVM started | 3: honest, informal |
| dz3ai/protocol-emulator | T2 | SERV RV32E + hardware schedule-table pin sequencer (64-bit timestamped entries) | RV32E + table | 2 x 1024x32 SRAM | None | 50 MHz; CI ws +8.85 ns | 10,596 std / 38.5% | All green 12-29 | **README still says "walking skeleton"** while CI builds SERV + sequencer (spec/repo drift) | Planned "UCAgent" AI scenario generation | 3 |
| neight777/EXPEM | T2 | Hardcaml barrel core, 8 threads planned; current build is host link + SRAM only | DSL assembler (OCaml) | 256x16 SRAM | Planned | 60 MHz; CI ws +7.55 ns | 5,542 std / 13.0% | gds/test/docs green 12-24 | Load/readback only | Hardcaml expect tests | 4: **AI-usage log**, best Hardcaml-to-TT reference |
| knight-edes/Aalu-ASIC | T2 | Core + SPI block (README thin) | ? | Flops | ? | 60 MHz; CI ws +0.09 ns (branch) | 23,603 std / 29.3% | main gds failing 12-25; branch gds green 12-24 | Not stated | cocotb + pytest | 1 |
| rj-905/ttihp-proto-emu ("Polywire") | T2 | PIO engine + pin arbiter + dual-mode timer | `isa_spec.md`; polyasm/dis/load tools | Flops (4,951 FFs) | Open-drain guard | 50 MHz; CI ws +0.18 ns @20 ns | 36,690 std / 49.7% | gds failing 12-26 (green 12-25) | Not shown | Template test | 1 |
| TBK9119/ttihp-protocol-emulator | T2 | proto_core + decoder; bit stuffer; CRC engine | `.pasm` + asm.py | instr_mem in flops | Stuffer, CRC (formal on both) | 50 MHz; CI ws +5.76 ns | 9,597 std / 14.4% | gds green 12-28; docs failing | 4 firmware files (UART, SPI, I2C, CAN-CRC) | 3 SBY | 1: template docs |
| itsmeleow/jane-street-protocol-emulator | T2 | PE-v0 engine; UART program loader; "peripheral impersonator" with fault replies | Experimental | Writable IMEM (flops) | Tick divider | CI ws +3.43 ns @20 ns | 11,511 std / 23.5% (6x4) | Green 11-09 (stale) | UART, SPI, I2C probe, reactive SPI with corrupt replies; model + RTL | Differential engine tests | 3 |
| Raghuveer22/jane-street-protocol-emulator | T2 | Pin engine with 2 x 32x16 banks (swap at HALT) | 16-bit, 8 host commands | Flops | None | 50 MHz; CI ws +5.31 ns | 11,383 std / 18.2% (6x4) | Green 10-10 (stale) | UART, SPI, I2C, LS-USB TX firmware | Template test | 3 |
| yibeizzZZ/FoRG-protocol-emulator | T2 | Single small engine, 4 registers | 16-bit | 32x16 | None | 10 MHz | 5,689 std / 13.6% | gds green 12-07; sta-frequency failing | UART TX, SPI firmware | cocotb; honest limits | 3 |
| RISC-M/COMMS-M | T2 | **Dual-core transport-triggered architecture (TTA)** | TTA assembly + linker | ? | None | n/a | n/a | gds and docs failing 11-24 | None shown | Per-functional-unit pytest | 1: template docs |
| Sheffield-Chip-Design-Team/piolab | T2 (tooling) | **Pre-RTL ISA framework**: an ISA yaml generates an assembler, timing model, bench with independent decoders, GDB/VS Code debugger, and an area study | PIO pack | n/a | n/a | n/a | n/a | ci green 11-19; gds failing | UART, SPI, I2C, WS2812 on the model | Python/RTL backend parity | 4 |
| TAEHYUN9999/protocol-emulator-site ("Four-Hart") | T2 (site only; **RTL repo private**) | 2 barrel cores x 2 harts; period timer; "Protocol Block" line logic on a branch | Pin-op ISA, 40 ns per instruction per hart | SRAM over SPI | 5 dedicated line units → Protocol Block | 50 MHz | n/a (claims GDS + precheck 10/10, GL 19/19) | n/a | **ZCU104 against real devices**: SWD to STM32, LS-USB enumerates on Linux 10/10, CAN 500k against KD240, 10BASE-T 20/20 | 864 RTL tests; **627-number receipt ledger with SHA-256**; predictive edge launcher measures the host's sampling window | 4 (cannot audit the RTL) |
| Poorvi-007/protocol-emulator-asic | T2 | Small engine, 10 instructions | 16-bit | Flops | None | n/a | n/a | gds failing 12-19 | None | 9 cocotb | 2 |
| PeterL-Engineering/jane-street-protocol-emulator | T2 | SystemVerilog core + assembler | Custom | ? | ? | n/a | n/a | gds failing 09-21 (stale) | None | None | 1 |
| muchmirul/...submission-progress | T2 | Snapshot of 7 frozen RTL files (I2C macro OE timing) | ? | ? | ? | n/a | n/a | No CI | 176 directed + 149 seeded cases | "Formal inconclusive" (stated) | 2 |
| Megha06-byte/sounika_protemul | T2 | Pipelined processor + scheduler + sampling/timing/waveform engines (~170 KB RTL) | ? | instruction_memory.v | ? | n/a | Last green GDS was `tt_um_example` (69 cells) | gds failing 12-29 | None | None | 1 |

### 1b. Per-entrant notes (novelty / weak spots / spec-vs-RTL gap)

- **tavelarocque.** Novel:
  - an output injector that flips one chosen bit at the pad while the firmware stays unchanged; it rediscovered a 2009 OpenCores CAN bug in sim;
  - a pre-registered blind census, with draws ordered by a drand beacon, of programs written by fresh AI sessions from the docs alone and judged by sigrok;
  - a "wait that gives up" (wait with a host-set limit).

  Weak:
  - 40 MHz only; 24 of 60 blind passes had to be re-judged at 40 MHz;
  - no FPGA and no silicon;
  - integer clock divider only.

  Gap: none seen. The README numbers match CI exactly.
- **TeslaCoilerOW.** Novel: per-firmware-image timing certificates, generated SBY proofs that every pad edge lands on its predicted clock; netlist sequential equivalence in CI. Weak: no activity since Oct 1; the pitch is a placeholder; no line coding in the design of record; the board has never been programmed.
- **Resolve.**
  - Novel: "learn from the wire" (record → host synthesises a program → replay); 5 protocols on one engine with response-time analysis; real-device bench (Windows HID, ESC, Ethernet through a switch).
  - Weak: one engine; util 61%; latest gds still running.
  - Gap: the README says 512 B of program memory, but CI shows a 256x32 macro (1 KB); possibly only half is used (inferred). The README slack (+3.85 ns) is not the CI value (+3.31 ns).
- **Tessera.**
  - Novel: the Linux kernel is the far end in CI (ping, lsusb); an on-chip bug hunter that delta-reduces faults without a host; the line-code atlas; netlist equivalence plus a mutated-netlist check.
  - Weak: 69% util and +0.66 ns margin, so little room to grow; the FPGA "hardware" rows say "passes on the model".
- **Tarang.** Novel: an Observer logic analyser that is structurally isolated from the engine; `WAIT` returns elapsed cycles, which makes autobaud and pulse measurement firmware idioms. Weak: **fails setup at the slow corner at its stated 50 MHz** (-2.93 ns); single engine; no CRC or line hardware, so USB and CAN are pure firmware.
- **REFLEX.** Novel: a parallel rule-match engine with a fixed 4-cycle reaction, proved formally for every program; the compiler checks `deadline` annotations. Weak: +0.19 ns slack; a rule table is less natural for long sequential protocols (inferred).
- **TSE.** Nearly the Kairos feature list: 2 lanes, ISA yaml as the single source, CRC, stuffer, NRZI/Manchester, DPLL, plus a compiler that proves datasheet windows and a Check/Trigger bus-monitor mode. Weak: last green GDS is 11-10; no hardware; repo inactive since 11-10 apart from nightly runs.
- **segfault610.** Novel: 8 lanes in 8x4 (most engines in the slice); `@t` deadlines with miss reporting; lanes running on FPGA at 60 MHz. Weak: +0.10 ns slack; 9 macros; no external device yet.
- **Linecraft.** Novel: line codes as FSM tables with exact analysis (round-trip proof, max run length, Karp mean-cycle symbol rate); a receiver synthesised from the TX table; table composition (explains USB's 14 states). Weak: 25 MHz; 66.8% util; only 64 instruction words shared by 4 shuttles.
- **rohen97.** Novel: a "send me the program that makes it fail" fault-reproduction framing; a fair PIO baseline that admits where PIO wins; an event-log dashcam. Weak: 32 instructions per engine (the live sensor program fills 30 of 32); no CRC or line hardware.
- **qong022.** Weak: formal failing on the latest branch; only 8 mutants; marketing tone.
- **ChronoWire.** Gap: the README claims 40 MHz sign-off (fmax 44.35), while today's CI shows fmax 55.9; the README is not regenerated from CI.
- **skwuwu.** Novel: 64-bit horizontal rows (a VLIW-like PIO); the firmware/host split is documented per protocol. Weak: CAN takes 130 of 256 rows.
- **raghuavy.** Novel:
  - PIO binary compatibility, so the pioasm corpus carries over;
  - `mov prog`, which lets the chip reload itself over any protocol;
  - traps on automaton alarm or timeout;
  - seeded chaos fault injection;
  - a held-out protocol study after RTL freeze.

  Weak: the latest test run was cancelled.
- **SiliconForge.** The best timing margin among the 60 MHz T1s (+4.11 ns) at low util (26%), but no line or CRC hardware.

---

## 2. T3 and NOT-ENTRANT

**T3 (empty, template or abandoned):**
- Nuk3-W/jane-street-protocol-emulator: TT template, 1.9 KB of Verilog, pushed 09-23.
- ic-icarus/jane-street-protocol-emulator: TT template.
- Zeroo-two1x/jane-street-protocol-emu: TT template.
- wonkyqubit139/ttihp-protocol-emulator: TT template (README unchanged).
- Tfloow/JaneStreetChip: template; README only quotes the brief.
- SethBarberee/jane_street_protocol_challenge: TT template.
- propane865/ProtocolEmulator: TT template.
- Pagol1/ttihp-protocol-emulator-asic: TT template.
- nirnayrana/SoCratics: template; the README has a target list only.
- nanda-s-circuits/ttihp-protocol-emulator: TT template.
- mtanneer/janestreet.asic.protocol-emulator: "Status: scaffold", dummy `project.v`; has a nice CI image setup.
- vaibhavjnf/janus-asic: empty repo (0 KB). The description, "interposer & fuzzer", is a good idea with nothing behind it.
- proxima-602110/jane-street-protocol-emulator-challenge: empty (1 file).
- Prayag-Mohanty/Jane-Street-Protocol-Emulator-ASIC: empty (1 file).
- PrakashDV-byte/Jane-Street-ASIC-protocol-Emulator-challenge: 3 files, no RTL.
- sankalpswarup/jane_street_asic_challenge: hardwired UART TX prototype only.
- Pratham-Jain-3903/protocol-emulator-asic: hardwired UART TX/RX v1 only; engine "next".
- varun-r-mallya/janestreet-asic-design-contest: Hardcaml hardwired UART TX only; gds failing; stale since 09-16.

**NOT-ENTRANT:**
- zxygentoo/oberon-risc-hardcaml: Oberon RISC CPU in Hardcaml.
- ujamjar/hardcaml-game-of-life: 2017 Hardcaml demo.
- mattopia/spectraclock: Spectracom time-protocol software emulator (2020).
- jawline/hardcaml_risc_v: RISC-V in Hardcaml.
- janestreet/hardcaml_test_harness: library.
- janestreet/hardcaml_lws: library.
- janestreet/hardcaml_agents_docs: docs.
- janestreet/hardcaml_tools_config: config.
- Hardcaml-Mini-Course-at-Stevens/hardcaml-project-template: course template.
- zentec/emul-gs232: satellite rotator protocol emulator in Python (2021).
- ujamjar/hardcaml-docs: 2017 docs.
- talsania/asic-puzzle-2026-sol: reverse-engineering puzzle solution.
- AnonymousEccentricPersonality/JanestreetASICReversechllenge: reverse-engineering puzzle solution.
- pierregobin/Hardcaml: empty.

---

## 3. Top 5 strongest in this slice

1. **tavelarocque/protocol-emulator.** It has the most defensible flexibility evidence in the field: 68/68 catalogue protocols and a 26/27 pre-registered blind census judged by third-party decoders. The verification is deepest too: SAT RTL-vs-spec, 755/755 mutants, 168 GL tests. Its write-up ties every number to evidence, and CI matches the README exactly (30,367 cells, +3.73 ns @40 MHz). Its weak spots are the 40 MHz clock and the lack of any hardware.
2. **Het-Bhavsar/tessera.** It has 3 engines and the line-code atlas. Linux-kernel-in-the-loop CI and the netlist-equivalence proof (with 100/100 mutated netlists refused) stand out. It passes 65/65 GL tests at 60 MHz (CI: 51,964 cells, 69% util, +0.66 ns). An on-chip autonomous bug hunter is a unique capability.
3. **mrnathanhumphrey-droid (Resolve).** It has the strongest real-hardware evidence: a real Windows host, an ESC, and Ethernet through a switch. It "learns from the wire" and has Lean 4 timing bounds. CI: 51,867 cells, +3.31 ns @60 MHz.
4. **TeslaCoilerOW.** It has the strongest formal story in the field: per-image timing certificates, unbounded isolation proofs, and netlist equivalence in CI, all in Hardcaml. It is held back by being stale since Oct 1, by a placeholder pitch, and by having no line hardware.
5. **pragyaangaur/linecraft.** It is the most direct threat to Kairos's line-unit story. Its line codes are analysable FSM tables, with round-trip proofs, a clock-tolerance bound measured to 0.4%, and receivers synthesised from the TX table. It runs at only 25 MHz with 66.8% util.

Honourable mentions:
- **REFLEX**: formal 4-cycle reaction for every program.
- **TSE**: same feature set as Kairos, plus a spec compiler with proofs.
- **rohen97**: the best narrative write-up and an honest PIO comparison.
- **segfault610**: 8 lanes, with FPGA runs at 60 MHz.
- **Tarang**: the Observer, though it fails timing.

---

## 4. Ideas and features seen here that Kairos lacks

Kairos as planned: 2 deadline-timed PIO-style engines, 64x32 latch program memory per engine, a per-engine line unit (CRC, stuffing, NRZ/NRZI/Manchester, DPLL), a UART loader, 22 protocol pins, and a golden model generated from `isa.yaml`. Gaps against this slice:

1. **A blind or held-out flexibility test.** Protocols are drawn after RTL freeze by an outside rule and written only from the docs: tavelarocque's pre-registered census (drand-ordered, judged by sigrok), raghuavy's 6 random held-out protocols, skwuwu's 5 added after freeze, Tessera's ⭐ protocols, Resolve's blind signal naming. This is exactly JS's top criterion, "protocols the chip wasn't designed for". Kairos has nothing like it yet. `differentiators.md` §2.16 is a live demo, not a pre-registered census.
2. **Pad-level fault injection with firmware unchanged.** Examples: tavelarocque's injector, raghuavy's "seeded chaos", ChronoWire's CRC fault injection, rohen97's fault-reproduction framing, itsmeleow's corrupt replies. JS says the tool is for "hardware debugging and reverse engineering". Kairos's §2.9 is firmware-level; a small hardware flip-a-bit-at-edge-N block (~30 flops, inferred) would match the field.
3. **An observer / timestamped capture path, independent of the engine.** Examples: Tarang's Observer, TSE's Check/Trigger modes, qong022's TS capture, Resolve's record-then-synthesise, Four-Hart measuring the host's sampling window. Kairos has deferred its SRAM capture buffer; at least an elapsed-cycle `WAIT` result (Tarang) or a `CAP` timestamp instruction is cheap.
4. **Netlist-vs-RTL equivalence in CI** (TeslaCoilerOW, Tessera, which also has a mutated-netlist control) and **per-image timing certificates** (TeslaCoilerOW), or **compiler-checked deadlines** (REFLEX `deadline 900ns`, TSE refusing specs). Kairos §2.3 plans firmware timing theorems; it should also add Yosys `equiv`/eqy on the TT netlist, which is cheap.
5. **Line code as a data table with exhaustive proofs**: Linecraft (round-trip proof, run length, tolerance, receiver synthesis), Tessera (an atlas of 139,808 formats), raghuavy (`pgproof`). A mode-select line unit like Kairos's looks less general beside them. Either make the line unit table-driven, or prove that the NRZI/Manchester/stuffing modes round-trip for every config and publish a tolerance bound.
6. **Program capacity.** Competitors run 256-512 SRAM words: tavelarocque 256x16 per thread, skwuwu 256x64, Tarang 512x32, Tessera 1 KB per engine. skwuwu needs **130 rows for CAN and 94 for LS-USB**, and rohen97 hit its 32-word ceiling. Kairos's 64x32 per engine is at the low end. Plan to show CAN/USB fitting in 64 words, which the line unit makes possible, or add host-paged overlays or an SRAM option.
7. **Engine-to-engine data path without the host**: TeslaCoilerOW's mover, raghuavy's FIFO chaining and `mov prog` (self-reprogramming over any protocol), segfault610's bridges, Tessera's word handoff. Also on-chip data memory for host-free stacks: Tarang's 2 KB DRAM, REFLEX's 2 KB frame buffer, Tessera answering ping and USB HID alone.
8. **External judges.** Third-party decoders (sigrok/DSView) as the pass/fail oracle (tavelarocque, Tessera), or the **Linux kernel as the far end in CI** (Tessera: ping, lsusb). Both are stronger evidence than our own BFMs.
9. **Evidence-integrity tooling**: Resolve's `claims.json`, Four-Hart's 627-number SHA-256 receipt ledger, tavelarocque's census recomputed in CI. Kairos §2.6 is in this space, but two entrants have already shipped it.
10. **Interactive artifacts**: browser playgrounds that run the real firmware (tavelarocque, Tarang, Tessera), 3D GDS viewers (segfault610, TeslaCoiler, Tarang), and Tessera's interactive explainer. A short film (Resolve) and a narrative journal (rohen97) are strong write-up forms that JS has rewarded before.
11. **A PIO-compatible ISA subset** (raghuavy), so the existing pioasm corpus runs. This overlaps Kairos §2.2 (a pioasm translator); raghuavy has shown it is feasible on TT.

---

## 5. Common weaknesses we can beat

1. **Thin or failing timing margins.**
   - Thin at 60 MHz: Aalu +0.09 ns, segfault610 +0.10, REFLEX +0.19, rj-905 +0.18 @50, skwuwu +0.42, Tessera +0.66, qong022 +0.78.
   - Failing: Tarang **-2.93 ns** at its own stated 50 MHz.
   - Kairos's plan of 50 MHz signed off at the slow corner, with real margin, is a quiet win if we publish slack per corner from CI.
2. **High utilisation that leaves no room to grow**: Tessera 69%, Linecraft 67%, segfault610 62%, Resolve 61%, WilliamZhang20 61%.
3. **README vs CI drift.**
   - ChronoWire: the README says 40 MHz, CI fmax is 55.9.
   - Resolve: the README says +3.85 ns, CI +3.31; 512 B claimed vs a 1 KB macro.
   - parzi-val: +5.48 vs +2.61 (different branches).
   - dz3ai: the README says "skeleton" while CI builds a full SoC.
   - Many repos have unedited template `docs/info.md`: TBK9119, rj-905, RISC-M, knight-edes, Megha06.

   CI-rendered claims (Kairos §2.6) beat this directly.
4. **No hardware evidence.** Most T1s are sim + GL only: tavelarocque, TSE, REFLEX, Linecraft, rohen97, skwuwu, qong022. Only Resolve, Four-Hart (private RTL) and, partly, vrajeshkumar1 and segfault610 have run on real boards. Kairos does not need to beat Resolve here; an RP2350 or FPGA bring-up against a couple of real parts would put it in the top tier of this slice.
5. **Weak test-of-the-tests.** Mutation counts are tiny or missing: qong022 has 8 mutants, most have none. GL suites are shallow: 10/10 (ChronoWire), 17 (qong022), 19/19 (Four-Hart). tavelarocque (755 mutants, 168 GL tests) is the bar. The Kairos plan of real-bug mutants and a bug x check matrix (§2.5) beats everyone except tavelarocque.
6. **Single engine, or no hardware line/CRC assist.** Tarang, Resolve, rohen97, SiliconForge and Polywire do USB/CAN stuffing and CRC in firmware, or not at all. The Kairos line unit puts it ahead of these on fast protocols (LS-USB, 10BASE-T, CAN) at a lower clock.
7. **Stale or abandoned repos** that may not finish by 2027-01-18:
   - TeslaCoilerOW: no pushes since Oct 1, placeholder pitch.
   - TSE: last GDS 11-10.
   - itsmeleow: 11-09.
   - Raghuveer22: 10-10.
   - qong022: formal failing.
   - Many template stubs.

   The real competition in this slice is about 8 repos.
