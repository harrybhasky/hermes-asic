# Field analysis, part 3: entrants.tsv rows 133-197

Written 2026-12-30. Slice: data rows 133-197 of `research/entrants.tsv` (65 repos). Method: `gh api` metadata and
trees for all 65, README for about 30, docs and test layouts for the strongest, latest GitHub Actions results for every
repo with a TT workflow, and `tt_submission` artifacts downloaded from the newest successful `gds` run of 20 repos.
Cell and slack figures come from `tt_submission/stats/metrics.csv` (`design__instance__count__stdcell`,
`design__instance__utilization`, `timing__setup__ws` at the slow corner) and `synthesis-stats.txt` (flops = `dfrbp*`, latches =
`dlh*`, SRAM macros = `RM_IHPSG13_*`). "README" marks what the authors claim. "CI" marks what we read from their
artifacts. No third-party code was run.

**Counts:** T1 = 20, T2 = 13 (+4 docs-only stubs), T3 = 13, NOT-ENTRANT = 15. Total 65.

**One thing to know about the CI numbers:** the two designs in this slice with thousands of latches (TRIPWIRE and Vernier)
both report `timing__setup__ws = 0.0` at every corner, with 0 setup violations and 0 TNS. The cause is probably latch
time borrowing: OpenSTA lets a path borrow time through a latch, so the reported slack stops at 0 (inferred). Kairos also
plans latch program memory, so expect the same 0.0 and explain it in the write-up, for example with a flop-only or
register-to-register slack report. A judge may read 0.0 as "no margin".

---

## 1. T1 / T2 entrants

Columns: Arch = architecture; Eng = engines/cores; ISA; PMem = program memory; HW codec = line-coding/CRC/stuffing/DPLL
hardware; Clk = target clock, then achieved (CI slow-corner slack); CI = gds/precheck/gl_test; Cells = real std cells
(CI) / utilisation; Protocols (level); Verif; Tools; Docs (1-5); Novel; Weak / spec-vs-RTL gap.

### 1a. T1, ranked roughly by strength

| # | Repo (name) | Arch / Eng / ISA | PMem | HW codec | Clk / tiles | CI | Cells / util (CI) | Protocols (level) | Verification | Tools | Docs | Novel | Weak spots / gaps |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **Kanishk234/protocol-emulator-asic (TRIPWIRE)** | 2 "lanes" of 12 *triggered instructions* each (condition→action rules, all 12 evaluated per clock, priority select, "urgent" class), plus routines run from SRAM. 4 pin units do bit timing. 18-bit tokens on shared channels | 1× `RM_IHPSG13_1P_512x16` shared by lanes + host; rule slots in latches (1,931-2,062 `dlh` cells in synth) | 4 pin units, 1 bit-sync engine (CAN/HDLC/USB/Eth RX), CRC in programs | 50 MHz / 8x4; ws 0.0 (latch borrowing, 0 viol) | Last successful gds 52488838736 (2026-12-29): gds, precheck, gl_test green. The latest gds runs were cancelled, `repo-audit` and `whole-parts` red. 20 workflows (formal, lint, lockstep, netlist replay, timing audit, protocol replay) | 44,920 / 58.7% (README: "58% full") | UART/SPI/I2C both ends (FPGA, real devices). 50 protocol cases on the routed netlist (GL). CAN, HDLC, SWD, JTAG, 1-Wire, SMBus, LIN, I2S, HDMI-CEC (real TV), DDC/EDID monitor emulation (Windows sees "TRIPWIRE"), 10BASE-T TX, USB-LS, PDM, BiSS-C (sim). 3 at once on FPGA (2,256/2,256 rounds). Random draw: 13/16 work | Formal netlist equivalence (9,453 points). Formal spec proofs per block with "21 known faults" listed. 1,930 random programs, 4.7 M clocks lockstep vs model. 500 planted faults, 450/450 effective ones caught. 7-clock (140 ns) pin-to-pin reaction proven. Only 6 short programs run with SDF delays | `tripc` compiler (`.trw`), `tripide` browser IDE (netlify) with replay JSON, host lib, reference protocol peers | 5 (plain language, a "Does it work?" table with a link per claim, PDF write-up chapters, videos, BUGS.md) | Triggered-instruction (dataflow rule) ISA instead of PIO sequencing. Videos of real-device demos. Public-randomness protocol draw. Hardware frozen on Dec 23, protocols added after the freeze | Only 4 pin units (an SPI controller takes 3). SPI target ~400 kHz. Reset required before reload. Iverilog 12 only. Latest gds runs cancelled. Little SDF GL |
| 2 | **danieltyukov/jane-street-protocol-emulator (Vernier)** | 4 threads sharing 8 pins. Time is an operand: `adv 50us`, then hardware places the edge at 1/256-clock resolution with **delay lines** (~0.23 ns steps out, ~0.41 ns input timestamps) | 2 SRAMs: 1× 256x32 + 1× 512x32 (CI). 512-instruction memory. 3,582 latches in synth (delay lines/edge placers, inferred) | Line codes, bit stuffing, checksums in hardware. 4 edge timers | 60 MHz / 8x4; ws 0.0 (latch borrowing, 0 viol, inferred). README: "60 MHz met" | gds 51704776091 (2026-12-25): gds, precheck, gl_test green | 47,558 / 72.2% (README 47,558, matches) | **115 programs.** The last 82 were written with no RTL change. USB mouse LS/FS, 10BASE-T TX+RX, CAN/CAN-FD with arbitration, I3C, QSPI 15 MHz, FlexRay, 1553, ARINC 429, AC'97, S/PDIF, MIPI DSI LP, ... Every sigrok bare-wire decoder that fits 8 pins. 5 protocols drawn by lot (PJON, Joybus, SMBus, SDQ, Luos). FPGA (PYNQ-Z2, 40 MHz) against a real codec and Zynq CAN/UART/I2C/SPI controllers | 172 chip tests. Model: 420 protocol runs + 300 bit-engine runs with random settings. Random programs on model and RTL. Proofs. **2,190 planted faults:** 1,848 caught, 42 don't compile, 300 explained one by one. Measurement checked against a known answer (CAN sample point, 13 settings, ≤3.3 ns off) | Assembler, reference model and host lib (`tools/vernier/`). TT demoboard and JTAG transports. Browser bench page that runs every program, plus a 3D layout flythrough | 5 (10-minute write-up, honest limits, measured figures) | **Sub-cycle edge placement and measurement.** The chip can measure a peer's real setup/hold (shmoo) while the program runs unchanged. Late actions raise a flag ("never late in silence"). Coverage checked against sigrok's decoder list and pico-examples | Pad jitter (a few ns, from TT) will swamp the 0.23 ns steps at the pin. Bits shorter than ~4 clocks don't fit. ws=0.0 needs explaining. Delay-line calibration depends on silicon |
| 3 | **aabhimittal/Jane-street-chip-design (Splice)** | 8 identical lanes, each one direction of one signal, bit-cell engine. `out = (in AND pass) XOR edit` unifies emulation and **inline bus editing** | 8× `RM_IHPSG13_1P_256x16` (one per lane, 256 words). 728 latches in synth | Per-lane CRC (≤32-bit), stuffing, arbitration-loss check, clock from timer or bus | 60 MHz (README tests 62.5) / 8x4; +0.80 ns slow | gds 52349990506: all green | 28,683 / 50.8% (README 28,683, matches) | UART, SPI ctl/dev, I2C ctl/dev, JTAG, SWD, CAN with arbitration+ACK, USB-LS IN, WS2812, 1-Wire, **inline SPI/I2C/Modbus CRC repair** (RTL + 46 GL tests) | Lockstep vs model on random programs. sigrok, cocotbext and published device models as independent judges. **Formal:** pass-through is a pure delay, CRC repair valid for every polynomial ≤32 bits, cut-I2C halves never deadlock, OD never driven high. 3 rounds of 40 planted bugs (38/38/35). Independent AI review found a real 400 kHz I2C bug | `tools/asm.py`, browser demo (Vercel + HF Space) | 5 (one-line idea, bank-balance analogy, limits, prior art credited) | **Man-in-the-middle with linear CRC repair, no frame buffer**. "Being a wire" and "being a device" are the same machine. Routing fix (GRT layer adjustments) documented | Can't edit lines that have stuff bits. 3-clock inline delay. No board/FPGA. No Ethernet |
| 4 | **Kaenyne/braavos-v0.2-lab (BRAAVOS v0.4)** | 4-context 32-bit VLIW barrel core on a programmable TDM wheel (L≤8), plus a pipelined 16-bit "Byte Engine", pin crossbar, 6-rule TCAM reflex, 4× LUT4 pin-CLCs, dual DMA, on-chip RLE logic analyser + glitch injector | 4× `RM_IHPSG13_1P_512x16` (CI). Code is 512x32 across 2 SRAMs (128 words/thread) | 2× PI-DPLL, 2× CRC-1..32, 10 FIFOs, majority filter, 24-bit timestamp | 60 MHz / 8x4; **+1.615 ns** slow (66.4 MHz) | gds 52624177553 (2026-12-29): all green. `v02_verify` green | 48,186 / 72.8%, 4,283 FF, 0 latches (README identical) | 59 `.bproto` protocols judged by 56 unmodified sigrok/tshark decoders, with spoil controls and 249/249 bit flips caught. Autonomous 10BASE-T ARP+ICMP (no host). 5/5 drand blind draw. 12 "invented" protocols (all RTL sim) | 39 Yosys SAT proofs. 13 RTL≡GL `equiv_induct` (9,556 equivs). 1,821 Z3 checks. 540-run whole-chip fuzzer (12.5 M cycles). 42/42 3-corner SDF GL | `.bproto` DSL compiler with Real-Time-Calculus admission, wheel solver, VLIW superoptimizer, RP2350 loader | 2 (complete but dense, jargon-heavy and hype-laden: "HFT kill-switch", "8-FSK acoustic") | Formal admission control (RTC) in the compiler. On-chip logic analyser and glitch injector. TDM wheel | Very complex: 4 threads share one issue slot, and README admits 4-way high-jitter RX drops. Hard for a judge to read. USB FS impossible |
| 5 | **kashif/jane-street-protocol-emulator** | 4 pin-owned tiles T0-T3 (disjoint `owner_mask`, enforced in hardware), elastic shared instruction pool (64+32+64+32 = 192 words, T0/T2 borrow) | 192×16 flops (no SRAM, CI shows no macros) | `SYM_STREAM` symbol streamer (Manchester/NRZ/WS2812), 12-bit prescaler, 4-bit inter-tile event bus, 16-bit edge timestamp | 50 MHz / 8x4; **+6.04 ns** slow (README +6.176) | gds 52258158847: all green | 39,651 / 54.4%, 4,834 FF (README 39,875) | UART, SPI 0-3, I2C, WS2812, 10BASE-T (64 B and 248 B frames), held-out SWD/CAN TX/PS2 (RTL+GL). 1-Wire and JTAG (model only) | 76 model/assembler tests. 9 Yosys-SAT invariant families with k-induction (pin ownership, bank exclusion, high-Z on reset). 18 RTL + 17 GL tests incl. 30-trial differential fuzzer | Assembler, RP2350 loader + 4-tile demo, **OR-Tools CP-SAT planner** (baud error 73× lower) | 4 (clear history: v1 at 14% util was rebuilt to use the die) | Elastic bank borrowing. Formal pin-ownership proofs. Constraint-solver configuration | Programs are small (192 words). No hardware CRC. No FPGA |
| 6 | **gsomani/protocol_emulator** | **Binary-compatible RP2040 PIO** re-implementation (all 9 instr, side-set, wrap, frac div, autopush/pull), 2 engines loaded over UART, plus a hard **10BASE-T PHY** (Manchester, link pulses, clock recovery, squelch) on an internal MII | `RM_IHPSG13_1P_64x16` ×2 + `2P_64x32` ×2 (programs + 64-word TX FIFOs) | PHY only; protocols are PIO programs | 60 MHz PHY, 30 MHz core / 8x4; +4.77 ns | gds 51825117009: all green. Also green: formal, fpga, synth, site | 35,587 / 52.6% | UART, SPI, I2C, PS/2, SWD, JTAG, USB-LS host (NRZI+CRC), 10BASE-T MAC: **the same .pio runs on a Pico 2, a Tang Primer 20K (board-tested) and the ASIC** | 40 SymbiYosys tasks (ISA spec, FIFO, divider, host link). EQY of src vs routed GL netlist. Ethernet round trip formal at 60/120 MHz. Hardware test plan T1-T19 | Uses standard pioasm `.pio`. Python host tools per protocol. Docs site built in CI with link/value checks | 4 (thorough multi-page site; README terse) | Full PIO compatibility lets the existing PIO ecosystem run unchanged. On-chip Ethernet PHY | Core at only 30 MHz. PIO's known limits (no CRC/stuffing hardware). Few "unseen protocol" claims |
| 7 | **dwan-ith/wirespec (WireSpec)** | Single deterministic core, 24-bit WS-24 ISA, 8 regs, 8-deep call stack, plus a **replay recorder** (every consumed input logged, 32-bit packets), plus an on-chip contract **monitor** (6 temporal rules × 96 bits) | `256x16`×2 + `512x16`×2 SRAM (CI) = 512×24 code/data | TX/RX bit shifters. Protocols fully in firmware | 50 MHz / 8x4; +2.03 ns | gds 51571397829: green | 18,936 / 34.7% | 10BASE-T answering ARP/ping, CAN 2.0A node with arbitration and error signalling, USB-LS mouse enumerates, UART to 921.6k, SPI, I2C ctl+target, 1-Wire, JTAG, SWD, PS/2 (RTL cosim, sigrok + Wireshark) | **Formal non-interference proof:** 2 cores with different unrecorded inputs stay identical, so the record is complete. 12 mutants fail. Record rebuilds full state every cycle (random programs). 564/564 record corruptions detected. Z3 timing certificates for `.ws` programs. GL replay | `.ws` language → firmware + temporal rules, rule inference, SMT checker, **time-travel debugger**, RP2350 loader (tested against a fake chip) | 5 (problem-first pitch, honest status) | **Deterministic record/replay ("debug backwards")**, with completeness proved on the RTL. On-chip waveform contract monitor | One core, so concurrency is cooperative. No board run |
| 8 | **CppWizard01/ChronIO** (Hardcaml) | 4-lane barrel TDM (F1-F2-ID-EX), 15 MIPS/lane, **absolute-time `.AT` I/O** (TCMP/TPER auto-step, TSTAMP, sticky LATE) | 1× `RM_IHPSG13_1P_1024x32` shared (4 KB) | **LUT line codec (4-state 2-phase TX LUT + RX table), 1..7 run-length stuffer, DPLL, 16/32-bit CRC** on lanes 0-1 | 60 MHz / 8x4; **+0.59 ns** (thin) | gds 52088231169: green | 43,348 / 61.9% | UART, SPI 0-3, I2C, CAN, Ethernet, JTAG, PS/2, SWD, USB-LS/FS, I2S, NES, WS2818 as `.chio` programs. Only ~5 ISS protocol tests plus CRV programs found (inferred: mostly model-level) | Module cocotb TBs (alu/decode/jump/crc/host_spi), CRV TB, top cocotb | **`isa.yaml` → `gen_isa.py` → Hardcaml + Python + docs**, `.chio` language, assembler, ISS | 3 (concise README, ISA ref generated) | **The closest match to Kairos** (deadline timing, LUT line codec, stuffer, DPLL, CRC, single-source ISA yaml). It also uses Hardcaml | Thin verification evidence. Slack 0.59 ns. Codec only on 2 of 4 lanes |
| 9 | **a-lalit/jpe30-hardcaml-asic (JPE-3.0)** (Hardcaml) | 2 PEEs (16-bit, PIO-like, side-set, delay) with mailbox/crossbar | 2× `RM_IHPSG13_1P_512x16`. Split: 0-383 code, 384-511 packet buffer | **8-entry LUT line coder** (NRZ/NRZI/Manchester ×2/Diff-Manch/BMC), polarity-agnostic stuffer (CAN), 1-32-bit CRC, collision-detect `JMP COLL`, NCO | 60 MHz / 8x4; +1.63 ns | gds 52619892649: all green. Also green: formal (Lean), spice | 13,459 / 24.4% | UART, SPI 0/3, I2C stretch, USB-LS, 10BASE-T, JTAG, 1-Wire, CAN arbitration, AES3/Diff-Manch (14 cocotb RTL tests) | Lean 4 spec proofs (`Jpe30Spec.lean`; spec-level, not linked to RTL, inferred). "PVT + Monte-Carlo SPICE" with a hand-written `ihp130_bsim4_corners.inc` (probably not real PDK models, inferred) | `jpe_asm.py` | 3 | LUT line coder (same idea as Kairos/ChronIO). Lean | Only 14 tests. Formal is not tied to the RTL. Low use of the die |
| 10 | a-lalit/jpe23-hardcaml-asic (JPE-2.3) | Predecessor of #9 (2 PEEs, MBOX, NCO, CRC, NRZI/Manchester, stuffer) | 2× 512x16 SRAM | as #9, less | 60 MHz / 8x4; +1.77 ns | all green | 11,509 / 22.8% | UART, SPI, I2C, USB-LS, 10BASE-T (RTL) | cocotb | asm | 3 | — | Duplicate of #9, so it splits attention |
| 11 | **DiffusionMachines/duet (Duet)** (mirror of danielsarne/duet, inferred) | 2 engines, 4 pins each, 2-clock instruction tick at 48 MHz. A **hardware relay** moves A RX to B TX | 2× `RM_IHPSG13_1P_256x16`: 2 pages × 64 instr per engine | Shift regs, timer, edge capture. No CRC/codec | 48 MHz / 8x4; no stats in artifact | "Tiny Tapeout" workflow: gds and precheck green (no gl_test job) | ~13,056 non-filler cells (from GL netlist), 1,506 FF | UART relay, SPI, SPI target, 1-Wire, CAN, I2C, JTAG, SWD, PS/2, Joybus (sim + FPGA replay) | Pin-level sim per protocol, FPGA replay/stress, **layout checks** (SRAM power, wire compare, device count) | Assembler (stdlib only), Pydantic protocol classes, host controller, **SPI-flash boot image** | 4 (design paper PDF, crisp datasheet) | **Boots on its own from SPI NOR flash** (CRC-checked image, outputs disabled until valid). Hardware relay | 2-clock tick (24 MIPS). Small programs (64/page). No gl_test |
| 12 | **arshadri/ips-janestreet-competition (IPS)** | 3-thread micro-coded serial engine, each with sequencer, clock gen, timer, shift regs, 8-deep FIFOs | 3× `RM_IHPSG13_1P_256x32` (one per thread; writes broadcast) | none listed | 50 MHz / 8x4; +7.63 ns | all green | 25,323 / 47.1% | SPI, I2C, I2S/PCM, UART master/slave (RTL+GL vs device models) | cocotb on RTL and GL | none visible | 3 | 8-bit multiplexed A_D host bus shared with protocol pins | Fixed set of 4 interfaces. Protocol pins double as the programming bus |
| 13 | **AKRAMHERE/Jane-street-protocol-emulator** | Single exact-cycle 16-bit CPU, 25 instr, 8×8-bit regs, 4-entry return stack | 256×16 **flops** (4,553 FF) | none (CRC in firmware, constant time) | 60 MHz / 8x4; +3.40 ns | all green | 26,019 / 43.9% | UART, SPI, I2C stretch, USB-LS TX/RX, Manchester, WS2812 (RTL + GL with decoders) | ISS lockstep, protocol decoders. **GL starts every flop at a random 0/1** (`glinit.py`) | asm, disasm, ISS, boot-waveform generator | 4 (clean, small) | Random flop init in GL. Separate pnr/signoff SDC | One thread. No hardware codec |
| 14 | **jhg45-ua/jane-street-protocol-emulator** | Single micro-core, 16-bit ISA, `1+DELAY` timing, CRC-8, built-in "OK\n" self-test ROM | README: 32-word IMEM. CI: 2,914 FF (grew, inferred) | CRC-8 (0x07) | 50 MHz / 8x4; +7.84 ns | all green | **22,205 / 29.7% (CI) vs README 6,011 / 7.66%**: README stale | UART, SPI 0-3, I2C, 1-Wire (RTL+GL, 8 programs) | 11 golden-model tests, 11 cocotb, 4 CRV (49 bins), 12 SBY, 6 GL | asm.py | 3 | BIST micro-ROM | README numbers don't match the current CI. Tiny IMEM |
| 15 | **jss08-cloud/ttihp-protocol-emulator** | Single engine, 16-bit ISA v3 (3-bit opcode) | 128×16 flops | CRC-16-CCITT (fixed), DIFF_MODE complementary out | **33.3 MHz** / 8x4; +8.83 ns | all green | 12,709 / 20.5% | UART, SPI0, I2C, WS2812. USB-LS and 10BASE-T examples are **timed for 60 MHz and admitted to be unverified at 33 MHz** | cocotb RTL + GL | asm (MicroPython output too) | 3 (honest) | — | Low clock. USB/Eth claims are not real |
| 16 | **fuzzylogique/weft (Weft)** | 16-bit 1-IPC CPU, 8 regs, bit timer `TSET/WAITT`, edge waits, cycle counter | 128×16 flops (2,621 FF total) | 16-bit CRC/LFSR with programmable polynomial | 50 MHz / **6x4**; +2.30 ns (Oct run) | Only successful gds 40775224776 (2026-10-28). Later gds runs cancelled. Stale since Oct 29 | 19,754 / 34.2% | UART TX/RX, SPI ctl, I2C ctl (ISS + RTL lockstep + GL) | 53 pytest (Hypothesis), 13 cocotb **lockstep every pin every cycle** vs ISS incl. 12 random programs, 9 SBY tasks (core invariants, FIFO, timer unbounded), **formal proof that the chip running the UART program is a correct UART** | isa.py single source → Verilog consts + docs, asm, ISS | 4 (determinism contract in one sentence, ADRs) | Proof about a whole program | Inactive for 2 months. Few protocols |
| 17 | **jisung77/ttihp-protocol-engine** (digest exists) | Single engine, solo (8 pins, 256 words) or dual-context (2×128 words, shared execution) | 1× `RM_IHPSG13_1P_256x16` | none | 50 MHz / 8x4; +6.63 ns | green (Nov 22) | 4,813 / 8.8% | UART TX/RX, SPI 0-3 concurrently, I2C write (RTL+GL) | ISS independent from RTL, cocotb, formal slot/pin ownership | asm, RP2350 loader | 3 (Korean README, English competition doc) | — | Very small. Inactive since Nov 22 |
| 18 | **Kleven2k/silverfox-tt (Silverfox)** (Hardcaml) | Single PIO-inspired core, 7 opcodes, X/Y/C regs | 64×16 flops | none | 40 MHz (info.md says 25 MHz) / 8x4; +5.74 ns | all green (Dec 27) | 11,721 / 13.8% | UART TX (RTL). README: SPI/I2C "stretch" | Hardcaml unit tests, **model lockstep test** | Hardcaml generator | 2 (datasheet says the program is "loaded at synthesis time", which contradicts the SPI host controller in RTL) | — | Spec/datasheet out of sync with RTL and clock. Only UART shown |
| 19 | **Chaitya5225/jane_street-protocol-emulator** | Single core | flops (1,215 FF) | ? | 50 MHz / 8x4; +8.88 ns | all green (Dec 6) | 7,816 / 12.4% | UART (tb_core_uart, lockstep TB) | lockstep TB vs UART model | — | 2 (big MASTER_PLAN/MILESTONES; datasheet says "work in progress") | — | Early. Mostly a plan |
| 20 | **emeskai/ttihp-yodha-protocore (Yodha)** | 2 engines, PIO-style 16-bit ISA (side-set, delay, wrap), 24-pin crossbar, 16.8 delta-sigma fractional dividers | README: 2× 256x16 SRAM (one per engine) | `shift_codec`: USB-LS NRZI + stuffing + SE0, Manchester, 1..16-bit CRC | 60 MHz / 8x4. README: 68.26 MHz typ, local signoff | **gds RED** (only run 49138676328 failed). test green. README signoff is local, not CI | README: 35,028 cells / 39.86% (unverified) | 13 programs: UART, SPI, I2C, USB-LS, 10BASE-T, JTAG, SWD, WS2812, PS/2, CAN, MDIO, 1-Wire (model + RTL, 4/4 GL local) | SBY proofs (OD never high, k-induction), "97.8% mutation", golden model | pasm assembler, SDK with transports, **Strata** CSR generator (author's own tool) | 3 | Strata declarative CSR fabric | **Claimed signoff not reproduced in CI.** Stale since Dec 13 |

### 1b. T2 (partial RTL, or no green layout)

| Repo | What it is | Status / evidence | Novel / notable |
|---|---|---|---|
| **cop4047/jane-street-protocol-asic** | 2 threads (64×32 programs, 8+8 FIFOs, timer, CRC, shifters, line codes, DPLL), plus a **protocol learner / CRC hunter** and an **8-rule race**: both threads decode the same wire under different rules and the one that decodes correctly takes over. Output goes out as time-stamped "data objects" on one pin | Substantial SV (`proto_learner`, `crc_hunter`, `rule_dict`, `proto_race`). Tests: lockstep, fuzz, **mutation**, random. README says "no layout yet". First gds runs today all failed | **Auto-identifies unknown signals** (clock pin, pairs, bit time, line code, CRC). Auto-baud UART to 6.6 Mbaud. 10BASE-T and USB-LS with CRC5/16 (sim). Worth watching: may be T1 within days |
| **CalumCheah/Jane-Street-Protocol-Emulator** | PIO-style engine with `fault_injector`, `profile_regs`, GPIO fabric, 512x32 SRAM, `isa/instructions.json` → `gen_isa.py`, pioasm-x | gds failed 16/16 runs. Datasheet unfilled. test green | Fault injector, PIO-compatible programs from pico-examples |
| **fjpolo/ProtocolEmulatorr (OmniBus)** | 6x4, "Impersonator/Detective/Chameleon": MITM, glitch injection, Omni-C compiler, USB SIE, chiptune APU | No TT CI. FPGA flows (Tang). Stale since Oct 2 | Very broad, scope-creep spec |
| **DyDestroyer1027/JaneStreetASIC** | **FPGA-like configurable fabric**: CLB_2in/3in + mux stages, serially configured, 2 contexts, computes an FSM's next-state | All CI red (Nov 26) | Reconfigurable-logic approach (unusual) |
| **CUB3D/jane-street-protocol-emu-challenge** | `out.v` (329 KB) generated by Amaranth (source not committed), Rust assembler | gds red | — |
| **Bhawna99bolt/ttihp-protocol-emulator-asic** | 6-opcode pin-banger, "64×16 imem" | gds green, but **1,571 cells / 2.5% and 244 FF in CI**, so a 64×16 imem cannot be present (spec-vs-RTL gap, inferred) | — |
| **Arcaderydoo/protoemu** | 16 KB ISA doc. RTL is basically a UART TX | 242 cells, 6x4, stale since Nov 1 | — |
| **aaarus/protocol-emulator-v2** | 20-bit ISA, 256×20 imem, 1-32-bit CRC, 4 GPIO | README: top level does not compile, no tests, no PnR | — |
| **aaruche/jane-street-protocol-emulator-ASIC** | Excalidraw diagrams, ISA strawman, UART blocks, FIFO with **UVM + SVA** | No TT flow. Stale since Nov 12 | UVM-style plan |
| **higuoxing/janestreet-asic** | UART TX + formal + Tang Nano 20K top | gds only. Not an emulator yet | — |
| **akemiyu/protocol-emulator** | `spi_target.sv`, `sync2.sv` + TBs, template top | template | — |
| **Gad101/scarab-130-asic**, **LightningItself**, etc. | (see §2: template only) | | |

Docs-only stubs (T2 by rule, negligible): **Cocomilk22/js-emulator** (architecture + per-protocol notes, IHP SRAM notes;
no RTL), **andychiem19/protocol-emulator-asic** (`pdd.pdf` only), **ArrogantElephant/ProtocolEmulator** (ARCH/SPEC docs,
0-byte `alu.sv`/`branch.sv`/`fifo.sv`), **b3elz3bub/ProtoEmu** (4-file C++ sim of a GPIO state machine).

---

## 2. T3 and NOT-ENTRANT

**T3 (empty / template / abandoned):**
- LightningItself/js-protocol-emulator-challenge: untouched TT template (project.v 912 B), Sep 22.
- jypkaa/Janestreet-asic-design-comp: template (project.v 1.2 KB).
- jenithion/ttihp-protocol-emu: template.
- IshanJoshi27/tt-flow-check: 8-bit counter flow check.
- hotchillispice/badman-emulator-asic: template, 103-byte README.
- Gad101/scarab-130-asic: grand description, template RTL (912 B).
- frolsa08/Engine: template RTL + 4 KB info.md plan.
- elcruzo/protocol-emulator: stub docs (isa.md 153 B), template RTL.
- Caper1399/protocol-emulator: template.
- cailean17/ditto-protocol-emulator-asic: template.
- bhavsar-dhruv/Jane-street-protocol-emulator: template.
- bhagwat-rahul/rahulbhagwat-protocol-emulator: template + 52-byte core.v.
- Aravinth-k246/ttihp-protocol-emulator, AbhishekPratap9/Pinforge: template. Adamm-Zhang/jane-Street-Protocol-Emulator: empty (1 file).

**NOT-ENTRANT:**
- lrgt2004/Advent-of-Hardcaml2025: AoC solutions in Hardcaml.
- LjuAdmir/franchise-protocol: unrelated HTML "franchise" page.
- JunnyCoder/CanEmulater: WPF CAN tool.
- jrrk2/hardcaml-lua: 2024 Hardcaml/Lua experiment.
- frameyl/protocols-emu: 2019 Go network emulator.
- dratini0/janestreet-asic-puzzle-2026: solution to JS's ASIC reverse-engineering puzzle.
- Dannysinno/hello_world: Hardcaml hello world.
- chrehall68/aoc-hardcaml: AoC in Hardcaml.
- chironaga/pemu: 2018 Ruby.
- cferreira21/Link-Layer-Emulator: Python link-layer sim (2025).
- bopurtell/hardcaml_asic_example and bopurtell/hardcaml_asic: **Hardcaml ASIC tooling** (OxCaml branch, "silver"). Not an entry, but a useful tool to know about if we generate RTL from Hardcaml.
- Belthazar-RS3/RS3Emulation: game server, 2014.
- ArnostDvorak/Innovate-emulator: ISP2 automotive sensor emulator, 2023.
- al-nf/my_rv32: RV32 core in Hardcaml.

---

## 3. Top 5 strongest in this slice

1. **TRIPWIRE (Kanishk234):** the most complete evidence package in the slice: real-device demos on video (TV via
   HDMI-CEC, Windows sees an EDID monitor, audio codec), 50 protocol cases on the routed netlist, netlist equivalence,
   1,930 random-program lockstep runs, 450/450 planted faults caught, a public-randomness protocol draw, and a browser IDE.
   Its architecture (triggered-instruction rules) is new to this field. Real metric: 44,920 cells / 58.7%, gds+precheck+GL
   green (Dec 29).
2. **Vernier (danieltyukov):** the most protocols (115, the last 82 with no RTL change), sub-cycle edge placement, and the chip
   measures its peers' timing. Checked against a known answer on FPGA. 2,190 planted faults. Real metric: 47,558 cells / 72.2%,
   all CI green.
3. **Splice (aabhimittal):** one clear new idea (inline editing with linear CRC repair), proved formally for every polynomial
   ≤32 bits, 8 lanes, 46 GL tests, an independent AI review that found a real bug, and a browser demo. Real metric:
   28,683 cells / 50.8%, 8 SRAMs, +0.80 ns at 62.5 MHz.
4. **WireSpec (dwan-ith):** record/replay with a *formal completeness proof on the RTL*, a time-travel debugger,
   Ethernet ping and USB enumeration in firmware, and Wireshark/sigrok as judges. Real metric: 18,936 cells, +2.03 ns at 50 MHz,
   all green.
5. **BRAAVOS (Kaenyne)** (by volume of evidence) or **kashif** (by clarity). BRAAVOS: 59 protocols checked by external decoders,
   RTL≡GL induction proof, +1.615 ns at 60 MHz, 72.8% util. But it is hard to read. kashif: 4 pin-owned tiles, formal
   pin-ownership proofs, +6.04 ns at 50 MHz, clean write-up. **gsomani** (binary PIO compatibility + Ethernet PHY +
   board-tested on FPGA with a Pico) is the runner-up.

---

## 4. Ideas and features seen here that Kairos lacks

| Idea | Who | Value for Kairos | Cost / note |
|---|---|---|---|
| **Real-device demo videos** with a "Does it work?" table, one link per claim | TRIPWIRE | High for the judges. Our current plan has no real-device demo | FPGA + cheap peers (codec, EEPROM, TV-CEC). Time-boxed |
| **Sub-cycle edge placement / peer timing measurement (shmoo)** | Vernier | Taken. Don't copy it. We can still offer a cheaper "margin sweep" with a per-pin whole-cycle skew register | Small RTL |
| **Inline / man-in-the-middle editing with CRC repair** | Splice (also fjpolo, spec only) | Taken by Splice. A two-engine relay (engine A RX → engine B TX) could give us a weak version | Medium |
| **Record/replay of consumed inputs + time-travel debugger** | WireSpec | Our Python golden model plus an input log could replay a run cheaply, with no RTL change, if the loader can stream input samples out (inferred) | Low-medium (software) |
| **Protocol identification / auto-learn / race of decoders** | cop4047 | Unusual. We could do a firmware auto-baud + DPLL demo only | Low as a firmware demo |
| **Standalone boot from SPI flash** (CRC-checked, outputs disabled until valid) | Duet | Kairos has a UART loader only. Flash boot makes the chip work without a host and suits the demo board | Small RTL in loader, **freeze-critical** |
| **Binary compatibility with RP2040 `.pio`** | gsomani, CalumCheah | Our ISA is not PIO-compatible. A `.pio` → Kairos translator for a subset would let us claim "runs pico-examples" | Software only |
| **On-chip ARP/ICMP responder, USB enumeration** (complete devices, not just frames) | BRAAVOS, WireSpec, Vernier | Raises the bar: frames alone are not enough for Eth/USB | Firmware + program memory size; 64 words may be too few |
| **Elastic program-memory borrowing between engines** | kashif | Lets one engine run a 128-word program while the other idles. It fits our 2×64 latch banks | Small RTL mux, freeze-critical |
| **Hardware relay / zero-host crossbar between engines** | Duet, JPE-3.0, kashif event bus | Bridges (UART↔SPI etc.) without the host | Small |
| **On-chip contract monitor / logic analyser / glitch injector** | WireSpec (6 rules), BRAAVOS (RLE LA + glitch) | Gives the chip observability. We have none on chip | Medium area |
| **Compiler-side timing admission (RTC / Z3 certificates)** | BRAAVOS, WireSpec | Our yaml-generated model could add a static WCET checker | Software |
| **GL with random flop init** | AKRAMHERE (`glinit.py`) | Cheap realism for reset bugs | Trivial |
| **External-decoder judging with spoil controls + bit-flip audits** | BRAAVOS, Splice, WireSpec | Use sigrok as an independent oracle; spoil tests show the oracle can fail | Software |
| **Constraint-solver config planner** (baud divisors, bank/pin assignment) | kashif (OR-Tools) | Small nicety for the toolchain | Software |
| **Frozen-RTL commit stamp + protocols added after freeze** | TRIPWIRE, Vernier, BRAAVOS | Essential for the "unplanned protocols" criterion. Freeze early, then keep adding programs | Process |

---

## 5. Common weaknesses we can beat

1. **Spec/README drift from the CI.** jhg45 (README 6,011 cells, CI 22,205), Silverfox (datasheet says the program is fixed at
   synthesis time, clock 25 vs 40 MHz), Bhawna (claimed 64×16 imem, 244 FF in total), Yodha (signoff claimed, CI gds red),
   jss08 (USB/Eth examples timed for 60 MHz, chip signed off at 33 MHz). Kairos should generate the metrics table in the
   README from the CI artifact, so the two cannot disagree.
2. **Thin or single-engine designs that use under 15% of an 8x4 die** (jisung77 8.8%, Chaitya 12.4%, Silverfox 13.8%,
   jss08 20.5%, JPE-2.3/3.0 ~23%). Judges will see little hardware for the area.
3. **Timing margins that are thin or not explained**: ChronIO +0.59 ns, Splice +0.80 ns. Latch designs show ws=0.0.
   Kairos should state its latch timing method and publish register-to-register slack.
4. **Formal that is not tied to the RTL** (JPE-3.0's Lean proofs are about a spec; its SPICE deck looks hand-made). Our
   yaml → model → RTL chain can do better with proofs on the Verilog itself (SBY) and equivalence to the netlist.
5. **Dense or hype-laden write-ups** (BRAAVOS, OmniBus). A plain write-up with a link per claim, like TRIPWIRE's and
   Vernier's, scores better. That bar is now high in this slice.
6. **Few demos outside simulation.** Only TRIPWIRE, Vernier and gsomani show FPGA or real-device evidence, and only
   TRIPWIRE has video. Even one FPGA run against a real peer device puts us in the top group.
7. **Small program memories with no CRC/codec hardware** (jss08 128 words, jhg45 32 words, Silverfox 64 words, AKRAMHERE
   CRC in firmware). Kairos's line unit (CRC/stuffing/NRZI/Manchester/DPLL) already beats these. The closest rivals on this
   point are ChronIO, JPE-3.0, Yodha and BRAAVOS. Our case against them has to rest on verification and protocols we did not
   plan for, not on the feature list.
