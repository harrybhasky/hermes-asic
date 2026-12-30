# Architecture proposal for the protocol engine

Written 2026-12-30. **Status: decided 2026-12-30 — Option A (see §0.1).**
Deadline 2027-01-18 23:59 AoE (19 days). Target: TT IHP SG13CMOS5L, 8x4 tile, LibreLane 3.1.0, `tt_um_harrybhasky_kairos`.

Source citations such as `prior-art §5.1` refer to files in this folder: `competition.md`, `toolflow-precheck-pdk.md` (cited as *toolflow*), `hardcaml-and-entrants.md`, `prior-art.md`, `protocols.md`, `demo-board-fpga.md`.

Every area and timing number below is an **estimate** built from the reference figures in prior-art §5.1 and toolflow §3–4
(Mimic, fipe, PRISM, tinyrv32e). None of them come from our own synthesis yet. The first harden of the chosen
skeleton (day 6 in §8) is what turns them into real numbers.

---

## 0. TL;DR

- **Recommendation: Option A, "Twin-engine deadline PIO with line units" (2 engines, 32-bit instructions,
  latch program memory, no SRAM in the critical path).** Make the engine count a parameter and decide on a third
  engine only after the first real harden.
- Why: it is the option most likely to be **finished, verified and documented in 19 days**. It also targets
  gaps the strong entries leave open:
  1. silicon robustness, because no core function depends on the unproven CMOS5L SRAM;
  2. all 8 `uio` pins plus most `ui`/`uo` pins kept for protocols, with per-pin open-drain;
  3. deadline-timed waits combined with a hardware line coder in one ISA;
  4. a single-source ISA spec that generates the RTL constants, the assembler and the docs, with an assembler
     that also runs on the RP2350.
- Option B (3 engines, each with its own SRAM) is stronger on paper but carries SRAM and routing risk that a
  19-day schedule can't absorb. Option C (a state-table engine) puts us head to head with PRISM and Splice and
  needs a compiler we don't have.
- **Be realistic:** the field already has 30–100-protocol entries, Lean proofs and FPGA runs (hardcaml-and-entrants §4, prior-art §4.3).
  We won't out-protocol PRISM. We compete on **a small number of protocols done very well, verification whose
  tests are themselves tested, robust silicon, and an excellent write-up**, which is what the judges say they
  weight most (competition "Submission and judging", hardcaml-and-entrants §2).

---

## 0.1 Decisions (2026-12-30)

| Question | Decision | Reason |
|---|---|---|
| Architecture | **Option A**: 2 deadline-timed PIO-style engines with line units, engine count/memory depth/SRAM buffer as parameters | fits the schedule, core does not depend on unproven SRAM, easiest to verify |
| HDL | **Verilog RTL + Python golden model**, all generated from one `isa.yaml` | fastest path; Hardcaml may be used later for one small block |
| Clock | **`clock_hz` 50 MHz**, signed off at the slow corner; switch to 60 MHz only if the day-6 harden closes 16.67 ns | safe sign-off; 10BASE-T stays a stretch goal |
| Name | **Kairos** (Greek: "the right moment"), top module `tt_um_harrybhasky_kairos` | fits the deadline-timed ISA; no clash found on GitHub or in the entrant list |
| SRAM capture buffer | **deferred** to the day-6 harden (parameter, default off) | only add it if area and precheck allow |

## 1. Constraints that shape every option

| Constraint | Value | Source |
|---|---|---|
| Placeable area | 1.208 mm² (3580 × 186 sites) | toolflow §2.3 |
| Practical fill | 43–49K cells at 66–72% utilisation; **routing is the wall** (Metal1–4 only) | prior-art §0, toolflow TL;DR |
| Engines that routed on 8x4 | 3 (Mimic). Mimic's 4-SM build did not route. Polyglot also stopped at 3 cores, but on 6x4. | prior-art §4.3 |
| Rule of thumb | post-PnR area ≈ 2× synthesised area (buffers, hold fixes, diodes) | prior-art §5.1 |
| Synthesised budget (derived) | about **400–450K µm²** of logic for comfortable routing. Mimic's 409K synthesised (3 SMs) routed. | prior-art §4.3 (estimate) |
| Flops | async-reset only; `dfrbpq_1` ≈ 49 µm²; enabled flop ≈ 67 µm² | toolflow §3.2, prior-art §5.1 |
| Latch bit | ≈ 31 µm² (the read mux usually costs more than the storage) | prior-art §5.1 |
| No ICG cells | use clock enables | toolflow §3.2 |
| Pins | 8 `ui`, 8 `uo`, 8 `uio` (per-pin OE), all at the top-left, x = 30–191 µm | toolflow §2.4 |
| Clock | 50 MHz slow-corner is safe; 60 MHz needs care. 10BASE-T needs 60 MHz (3 cycles per half-bit). | toolflow, protocols §0.1 |
| Program persistence | lost on every project select, so a reload script must run after each `enable()` | demo-board-fpga §1.4 |
| Loader link | RP2350 UART1: `ui_in[3]` = RX (GPIO20), `uo_out[4]` = TX (GPIO37) | demo-board-fpga §1.3 |
| SRAM | 30 IHP macros exist but are **not proven in CMOS5L silicon**. They need `ExtendPowerStripes`, and LibreLane #940 means synthesis can't see macro timing. | toolflow §3.3, prior-art §4.4 |

### 1.1 Gaps left by competitors (what to aim at)

From hardcaml-and-entrants §4 and prior-art §4.3/§5.3:

| Gap | Who leaves it open |
|---|---|
| Few protocol pins because `uio` is spent on QSPI memory | PRISM (7 in / 7–8 out, no bidir protocol pins) |
| Core function depends on unproven SRAM | Wirelingo (3 SRAM), MarcosAsh (3), Nuntius, Splice, PRISM tracer/FIFO |
| Slow-corner timing below nominal | PRISM (45 MHz guaranteed vs 60 MHz typ), Splice (48), MarcosAsh (48) |
| Deadline timing and a line coder rarely in one ISA | MarcosAsh/Tessera have deadlines; Polyglot/Mimic have line coders |
| Toolchain UX: one call to reload, on-board assembler | Most entries use a host-side assembler and a bespoke loader |
| Hardcaml-native verification (Quickcheck + SEC + expect-test waves) | Few entries use Hardcaml's own formal tools (hardcaml-and-entrants §4 "Open space") |
| "Limits" sections are honest and complete | PRISM's limits section is still a placeholder |

---

## 2. Shared building blocks (used by A and B, partly by C)

### 2.1 Pin plan (all options)

| Pins | Use |
|---|---|
| `ui_in[3]` / `uo_out[4]` | **Loader and console UART** (fixed). An engine can borrow them after `RELEASE`, for example to run its own UART to the RP2350. |
| `ui_in[7:0]` except 3 | 7 protocol inputs |
| `uo_out[7:0]` except 4 | 7 protocol outputs (push-pull only, can't tri-state) |
| `uio[7:0]` | 8 protocol bidir pins. Per-pin OE, per-pin open-drain mode (out = 0, OE toggled), per-pin invert. |

That gives 22 protocol pins, against PRISM's roughly 14. Each engine sees **virtual pins** through a small crossbar
(any engine reads any input; output ownership is set by a mask, and a conflict is an error flag that the hardware
checks, as kashif's design does). Each input gets a 2-FF synchroniser with a per-pin bypass, plus an optional
glitch filter (needed for I2C tSP, protocols §3).

### 2.2 Line unit (per engine)

This is the hardware that makes USB-LS, CAN and 10BASE-T possible at 50–60 MHz (protocols §0.3, prior-art §5.2 rows 6–9). It sits
between the engine's shift registers and the pins. The engine moves bits through it with `OUT line,n` / `IN line,n`.

| Block | Function | Estimated synth area |
|---|---|---|
| CRC/LFSR | Serial, up to 32 bits. Polynomial register, width mask, init, reflect, xor-out. Covers CRC5/16-USB, CRC15-CAN, CRC8-Maxim, CRC32-Ethernet and PRBS (protocols §14.2). Doubles as a counter (PRISM's trick). | ~6–8K µm² |
| Bit stuffer/destuffer | Run length N (5 = CAN, 6 = USB, 5 ones = HDLC). Polarity: ones only or any value. Exposes `stuffdue` so the program's timing stays exact (Polyglot). | ~1.5K |
| Encoder | NRZ, NRZI, Manchester (802.3 or Thomas polarity), differential pair, 3-level (J/K/SE0, TP_IDL) on two pins | ~1.5K |
| Edge recoverer (DPLL) | Re-phases the bit timer on every data edge. Modes: UART mid-bit, NRZI/USB, Manchester mid-bit (10BASE-T RX, protocols §11). Programmable samples per bit. | ~3–4K |
| **Total per engine** | | **~12–15K µm²** (estimate) |

### 2.3 Loader / host interface (one per chip, always alive)

- A UART on `ui_in[3]`/`uo_out[4]`, 8N1. The baud divisor comes from a fractional NCO. The default is 1 Mbaud
  (divisor 50 at 50 MHz, exact), and an autobaud-on-0x55 mode is a cheap extra. protocols §1 lists the divisors.
- Packet: `SYNC 0xA5 | CMD | ADDR16 | LEN8 | DATA… | CRC16-CCITT`. Every packet gets `ACK|NAK + CRC16` back.
- Commands: `WR_IMEM`, `RD_IMEM` (readback), `WR_REG`, `RD_REG`, `RUN mask`, `HALT mask`, `STEP mask`,
  `BREAK addr`, `FIFO_PUSH/POP`, `RELEASE` (hands the two pins to an engine until reset), `ID` (returns version
  and build hash).
- Reload cost (estimate): 2 engines × 64 words × 4 B = 512 B ≈ 5–6 ms at 1 Mbaud. That is negligible next to
  the roughly 1 s project-select sequence (demo-board-fpga §1.4). `load.py` (MicroPython) does
  `enable()` → reset → stream → read back and compare CRC → `RUN` in a single call.
- Synthesised area ≈ 15–22K µm² (estimate; Mimic's host and misc logic was 22K).

### 2.4 Toolchain (all options)

`isa.yaml` is the single source. `gen_isa.py` generates `isa_pkg.vh` (RTL constants), `asm/isa_tables.py` and
`docs/isa.md`. `asm.py` uses pioasm-like syntax (`label: op args side x [delay]`) and writes `.hex` (simulation),
`.bin` (loader) and `.lst` (listing with a cycle count per instruction). The assembler has no dependencies, so it
also **runs under MicroPython on the RP2350**, and the board can assemble and load on its own. That's a neat
demo, and none of the entries we read does it (demo-board-fpga §4.3).

---

## 3. Option A — Twin-engine deadline PIO with line units  ★ recommended

### 3.1 Concept
Two (parameterisable to 3) PIO/PRU hybrid engines run one instruction per cycle, deterministically. They keep
PIO's side-set/delay/autopush model, which judges know and which makes porting pico-examples easy. On top of that
they add:
- **deadline waits** on a shared free-running 32-bit timestamp, so frames never drift (MarcosAsh, Tessera);
- a **per-engine line unit** (§2.2);
- a **small ALU** with 16-bit immediates (what PIO lacks, prior-art §1.5);
- **engine-to-engine FIFO routing** and IRQ flags, for TX/RX pairs and USB line/packet splits.

### 3.2 ISA (sketch, 32-bit fixed width)

```
[31:27] opcode  [26:22] side-set/enable  [21:17] delay (0–31)  [16:0] operands
```
Side-set and delay get separate fields, so they no longer compete as they do in PIO (prior-art §1.5).

| Group | Instructions |
|---|---|
| Pins | `SET pins/pindirs, imm`, `OUT pins/pindirs/line, n`, `IN pins/line, n`, `MOV pins, src` |
| Shift | ISR/OSR 32-bit, either direction, 1–4 bits per shift (QSPI). Autopush/autopull with a threshold. `PUSH`/`PULL` with block/ifempty flags. |
| Flow | `JMP cond, addr` with conditions: always, `X--`, `Y--`, `X!=Y`, `X<Y`, pin[n] (any pin), `!OSRE`, `stuffdue`, `crc_ok`, `fifo_level`, `timeout`. `.wrap` gives a zero-cost loop. `CALL`/`RET` with 1 level (cheap). |
| Wait | `WAIT pin/edge(rise/fall/any)/irq, n [timeout X]`; **`WAIT_T until`** (deadline): stalls until `timestamp ≥ T`, then `T += period` atomically |
| ALU | `ADD/SUB/AND/OR/XOR/SHL/SHR X|Y, src|imm16`, `CMP` (sets `lt/eq`). One shared adder per engine. |
| Line | `CFG line, field, imm` (CRC polynomial, width, stuff length, encoder mode, DPLL samples per bit), `MOV X, crc` |
| Sync | `IRQ set/clr/wait n` (8 flags shared), `MOV fifo[other], ISR` (engine-to-engine FIFO) |
| Debug | `BRK` (halts and signals the host) |

Timing model: every instruction takes `1 + delay` cycles, except `WAIT*`/`PULL block` stalls, which are explicit
and appear in the listing. This is simple enough to prove per opcode (§3.6).

### 3.3 Program memory
- **Private 64 × 32 latch memory per engine** with one write port (from the loader) and one read port. Fetch is
  done one cycle early, as Mimic does to fix its critical path.
- No SRAM is in the critical path. **One optional `RM_IHPSG13_1P_256x32` macro** (416.64 × 118.78 µm, about
  49.5K µm²) is offered only as a deep FIFO, trace or capture buffer, behind a parameter. If the macro is late,
  breaks precheck or fails in silicon, only logic-analyser depth is lost.

### 3.4 Area estimate (synthesised µm², estimates)

| Block | Each | ×N (N = 2) | Basis |
|---|---|---|---|
| Engine core (decode, X/Y, ISR/OSR + funnel shifter, delay counter, adder, side-set) | 60–75K | 120–150K | Mimic SM 75.6K including CRC |
| Program memory 64×32 latch: storage 2048 × 31 ≈ 63K, plus a 64:1 × 32 read mux ≈ 25K | ~90K | 180K | prior-art §5.1; mux4 = 38 µm² |
| Line unit | 12–15K | 24–30K | §2.2 |
| FIFO pair (4+4 × 32) | 14K | 28K | Mimic |
| Loader/host + timestamp + IRQ | — | 20–25K | Mimic host 22K |
| Pin crossbar, synchronisers, filters, OD logic (22 pins) | — | 8–12K | estimate |
| **Total, N = 2** | | **~380–425K µm²** | ≈ Mimic's 409K, which routed |
| Optional 256×32 SRAM | | +49.5K (macro) | toolflow §3.3 |
| N = 3 (if the first harden leaves room) | | ~570–630K | **too much with private memories.** A third engine would need a shared memory (Mimic-style) or a smaller 32-word memory. |

Cell estimate: about 25–32K synthesised cells, about 40–46K post-PnR including buffers, hold fixes and diodes
(estimate, scaled from PRISM/Mimic). That is inside the 43–49K band other 8x4 designs reached, with some
headroom at N = 2.

### 3.5 Timing (estimate)
- Critical paths: the program-memory read mux (fixed by early fetch), the 32-bit adder (use a Kogge-Stone or
  carry-select adder), and the crossbar from pins on the left to engines up to ~1.5 mm away. **Floorplan the
  pin/crossbar/loader logic at the top-left.**
- Mimic closed 50 MHz hot and 60 MHz at room temperature with the same structure. tinyrv32e closed 56 MHz at the
  slow corner, but on a 4x2 die (weak evidence for 8x4 wire lengths). **Target: 50 MHz signed off at the slow corner (`CLOCK_PERIOD 20`), aiming for 60 MHz typical.**
  If `CLOCK_PERIOD 16.67` closes at the slow corner by the day-6 harden, change `clock_hz` to 60 MHz so that
  10BASE-T is signed off rather than "typical silicon only".

### 3.6 Verification fit (strong)
- A Python golden model generated from `isa.yaml` runs in lockstep with RTL (cocotb/Verilator) and with the GL
  netlist (Icarus + IHP cells) on **Hypothesis-generated random programs**. That is the differential triple from
  hardcaml-and-entrants §5 idea 4.
- SBY formal checks follow the **riscv-formal pattern**: a `retire` trace port, one check per opcode, plus a
  **timing contract** (instruction k retires exactly `1 + delay` cycles after k−1, and `WAIT_T` releases exactly
  on its deadline cycle). Bounded proofs on the loader's CRC and packet FSM.
- Independent oracles: sigrok decoders (uart, spi, i2c, usb_*, can) on captured waveforms; cocotbext-uart, -spi
  and -i2c peers.
- **Testing the tests:** a mutation campaign (we plant bugs, AI proposes more, each must be killed), with the
  score reported.
- One cocotb test set runs under full cocotb (RTL and GL) and under microcotb on the board (demo-board-fpga §1.9).

### 3.7 Protocol plan
- Must have: UART (any baud, autobaud), SPI controller and target in modes 0–3, I2C controller and target
  (100/400 kHz, stretching, arbitration-loss detect).
- Should have: 1-Wire, WS2812, JTAG controller, CAN listen-only, then TX, USB-LS RX + TX framing.
- Stretch: USB-LS device enumeration, 10BASE-T TX (60 MHz), 10BASE-T RX via an external comparator.
- Flexibility evidence: a **blind trial** of N protocols drawn after RTL freeze by a public random beacon (as
  Nuntius and MarcosAsh do), plus "AI as a naive user" writing firmware from the docs alone (hardcaml-and-entrants §5 idea 1).

### 3.8 What it hits

| Judging criterion | How |
|---|---|
| Flexibility | General ISA plus a configurable line unit. Programs for unplanned protocols need no RTL change. Blind trial. |
| Protocols demonstrated | UART/SPI/I2C solid; USB-LS/CAN/1-Wire/WS2812 likely |
| Unique capability | deadline + line coder in one ISA; 22 protocol pins with OD per pin; SRAM-independent core; on-board assembler |
| Design and verification | lockstep triple, per-opcode formal + timing contract, mutation score, same tests on board |
| Write-up | small, explainable ISA; honest limits table |

Compared with named entries: more protocol pins than PRISM; lower silicon risk than Wirelingo, Nuntius, MarcosAsh
and Splice (no SRAM in the core); line coder plus deadline, which Mimic and Polyglot lack in one design. **Weaker
than** PRISM and Chameleon on protocol count, and weaker than Wirelingo and metronome on proof depth (Lean). We
won't match those in 19 days.

---

## 4. Option B — Tri-engine SRAM PRU (more capacity, more risk)

### 4.1 Concept
Three engines, each with its own `RM_IHPSG13_1P_256x32` SRAM (256 instructions) and the same line unit. The ISA is
closer to TI PRU: a 16 × 32 register file with byte and word fields, a single-cycle ALU, `WBS`/`WBC` (wait for a
bit), a hardware `LOOP`, and the same deadline wait. Longer programs fit, so on-chip protocol logic such as USB
descriptors or ARP replies can run without host help.

### 4.2 ISA
32-bit: `[31:26] op | [25:21] rd | [20:16] rs | [15:0] imm/rt+fields`, plus an optional side-set suffix word. The
richer register file makes unplanned protocols easier to write (a PRU-style argument), at the cost of area.

### 4.3 Program memory and SRAM risk
- 3 × 256×32 macros at 49.5K µm² footprint each (148.5K total). Each must be placed at x = 3.36 + n·11.24 µm,
  orientation N/FS, with `ExtendPowerStripes`, LVS and IR-drop checks (competition "SRAM").
- **Risk:** the macros are not proven in CMOS5L silicon. If they fail, **the whole chip is dead.** A 16-word latch
  "boot loop" memory per engine can be added as a fallback (+~25K µm² per engine), but then the fallback becomes a
  second program path that has to be verified.
- LibreLane #940: synthesis sees no macro timing, so hold and timing problems around the SRAM only show up late,
  in STA.

### 4.4 Area estimate (synthesised, estimates)

| Block | Total |
|---|---|
| 3 engines without program memory (register file 16×32 latch ≈ 16K + core ≈ 70K) | ~255K |
| 3 line units | ~40K |
| 3 FIFO pairs | ~42K |
| Loader, crossbar, timestamp | ~35K |
| **Logic total** | **~370K** + 148.5K of macros |

Wirelingo (3 engines + 3 SRAM) landed at 42,981 cells at 50 MHz, so this is feasible, but at the top of the band.
**Routing risk is high**, because three engines plus three macro blockages leave less Metal2–4 for routing.

### 4.5 Timing
SRAM clk→Q is 5.2 ns at the slow corner (toolflow §3.3), plus decode and register-file read, plus ALU. 50 MHz is
plausible and 60 MHz is doubtful at the slow corner (estimate). Wirelingo: 50 MHz.

### 4.6 Verification fit
The same plan as A, plus SRAM model swaps in GL simulation, more state to cover formally (a register file), and
the SRAM integration checks (`irdrop.rpt`, LVS). More work across the board.

### 4.7 What it hits
Capacity (longer programs), three concurrent protocols, a PRU-like register file for flexibility. **But it lands
in Wirelingo's niche** (3 cores + 3 SRAM + strong proofs) and inherits the SRAM risk that most of the field
already carries. That's a weak differentiator.

---

## 5. Option C — Dual-shard state-table engine (PRISM/Splice style)

### 5.1 Concept
No instruction processor. A protocol is a state graph stored as wide state words (for example 64 states × 96 bits
in latches), and the engine makes one transition per clock with multi-way decisions (3-input LUT conditions, next
state, outputs, and datapath commands to the line unit). Two shards run TX/RX or two protocols.

### 5.2 ISA / state word (sketch)
96-bit word: 4 input selectors (5 bits each), 2 × LUT3 (8 bits each), 2 × {next state 6 + outputs 16 +
datapath cmd 8}. Written from a Python FSM DSL, or compiled from a Verilog FSM as yosys-prism does.

### 5.3 Area (estimates)
State memory 64 × 96 = 6144 latch bits ≈ 190K + read mux ≈ 60K, so ≈ 250K for memory alone. Shard datapaths and
line units ≈ 100K, loader and crossbar ≈ 35K. **≈ 385K.** It fits, but most of the area is configuration storage.

### 5.4 Timing
LUT evaluation plus the next-state mux each cycle is a short path; PRISM reached 72 MHz typical and 45 MHz slow at
128 bits × 32 states. 50 MHz at the slow corner is plausible.

### 5.5 Verification fit
Exhaustive per-state formal checks are easy, because each state word is a small combinational function. But the
**compiler** (from DSL to state words) becomes a second thing to verify, and it doesn't exist yet.

### 5.6 What it hits
Fewer cycles per byte and FSM-native authoring. **But PRISM (an insider entry with 51 chromas and an FPGA) and
Splice (102 programs) already own this space.** We'd be a later, smaller copy in 19 days.

---

## 6. Comparison

| | **A: Twin deadline PIO** ★ | B: Tri SRAM PRU | C: State-table |
|---|---|---|---|
| Engines | 2 (3 if room) | 3 | 2 shards |
| Instruction / word | 32-bit PIO+ with deadline | 32-bit PRU-like, register file | 96-bit state word |
| Program store | 64×32 latch / engine | 256×32 SRAM / engine | 64×96 latch |
| SRAM dependence | none (optional buffer only) | **total** | none |
| Synth logic (est.) | ~380–425K µm² | ~370K + 148K macros | ~385K µm² |
| Post-PnR cells (est.) | ~40–46K | ~43–49K | ~40–46K |
| Routing risk | medium (Mimic precedent) | **high** | medium |
| Slow-corner clock (est.) | 50 MHz safe, 60 MHz possible | 50 MHz | 50 MHz |
| Long programs (USB enum, ARP) | host-assisted | **on-chip** | host-assisted |
| Toolchain effort | assembler (small) | assembler (medium) | **compiler (large)** |
| Verification effort | **lowest** | high | medium + compiler |
| Differentiation vs field | robustness, pins, deadline + line coder, UX | weak (Wirelingo niche) | weak (PRISM/Splice niche) |
| Fits 19 days | **yes, with margin for write-up** | tight | risky |

---

## 7. Recommendation

**Choose Option A at N = 2 engines, with the engine count, memory depth and optional SRAM buffer as parameters.**

Reasons:
1. **Schedule.** It is the smallest design that still covers USB-LS, CAN and 10BASE-T through the line unit. That
   leaves about a third of the 19 days for verification and the write-up, which the judges weight most.
2. **Silicon robustness as a real differentiator.** Most strong entries put their program store in an SRAM that
   has never worked in CMOS5L silicon. We can say plainly: "If the SRAM fails, our chip still works."
3. **Pins.** 22 protocol pins with per-pin open-drain beats PRISM's ~14 and makes I2C, 1-Wire, SWD and other
   bidirectional buses native.
4. **Verifiable.** A small fixed-width ISA with an explicit timing model supports per-opcode formal checks, a
   timing contract and lockstep random testing, which is "tests that are tested".
5. **Scalable.** If the day-6 harden shows headroom (for example utilisation under 55% and no congestion), add a
   third engine with a shared memory, or the SRAM capture buffer, without changing the ISA.

What we accept: fewer protocols than PRISM or Chameleon, no Lean proofs, and long programs (USB enumeration) need
host or FIFO help.

---

## 8. Risks and mitigations

| Risk | Likelihood | Mitigation |
|---|---|---|
| Area or routing overflow at N = 2 | low–medium | Harden a skeleton by day 6. Use `SYNTH_STRATEGY "AREA x"` (Mimic needed area mapping). Shrink memory to 48 words if needed. |
| LibreLane #1099 (ABC `mfs` abort) | medium | Keep the AREA 1 script without `mfs` ready (toolflow §6.5) |
| 50 MHz slow corner fails | low | Fetch early, use a fast adder, floorplan pins top-left, `PL_TIMING_DRIVEN` |
| 10BASE-T RX jitter margin at 6 samples per bit | high | Mark it a stretch goal; TX first; simulate with injected jitter |
| GitHub Actions > 6 h | low at this size | Harden locally (antpc) and fall back to `custom_gds@ttihp27a` |
| Scope creep vs write-up time | **high** | Feature freeze on 2027-01-14 (§10) |
| Name clash | certain | Rename before submission (§9) |

---

## 9. Open questions for you to decide

1. **Approve Option A** (or choose B or C)? N = 2 engines with a parameter for a third?
2. **Project rename.** "HERMES" is taken (jaxongrove/HERMES). Candidates not found in `20_entrant_repos_raw.tsv`
   (that list is incomplete, so check GitHub too): *Cadenza*, *Kairos* (Greek "the right moment", which fits
   deadline timing), *Baton*, *Metron*, *Strobe*. The top module would become `tt_um_harrybhasky_<name>`.
3. **HDL: Verilog or Hardcaml?** Hardcaml is appreciated by the judges (hardcaml-and-entrants §2–3) and makes the
   Quickcheck/SEC/expect-test story native. But we'd be learning OCaml tooling in 19 days, and the workstation and
   Mac would need opam setup. *My lean:* Verilog RTL with a Python golden model, keeping Hardcaml for a small
   piece if time allows (for example the line unit's CRC verified with `hardcaml_verify` SEC). Your call.
4. **`clock_hz`: 50 MHz or 60 MHz?** 50 MHz is safe at the slow corner. 60 MHz is required for signed-off
   10BASE-T. *Proposal:* design for 60 MHz typical, sign off at 50 MHz, and switch to 60 only if the day-6 harden
   closes 16.67 ns at the slow corner.
5. **Optional SRAM capture buffer:** include it (adds a precheck and integration risk, but gives a logic-analyser
   demo) or leave it out entirely?
6. **Hardware for evidence:** is there an FPGA (ULX3S, Arty, Tang Nano 20K) and a logic analyser available?
   That decides whether "real-hardware evidence" (heavily valued) is possible before the deadline.
7. **Author name** for `info.yaml` and the datasheet (currently `harrybhasky`), and whether you have the
   **submission form** from the sign-up email.
8. Are you entering alone or with teammates? That decides how much of the plan below fits.

---

## 10. Rough schedule (19 days, Dec 31 → Jan 18 AoE)

| Days | Dates | Work | Exit criterion |
|---|---|---|---|
| 1–2 | Dec 31–Jan 1 | Approve architecture; freeze `isa.yaml`; generator; Python golden model; assembler skeleton | assembler builds the UART TX example; the model runs it |
| 3–5 | Jan 2–4 | RTL: engine core, latch memory, loader UART + packet FSM, pin crossbar; cocotb unit tests | UART TX/RX program loaded over the loader, passing in RTL sim |
| 6 | Jan 5 | **First 8x4 harden** of the skeleton at N = 2 on antpc | real cell count, utilisation, slack → go/no-go on a 3rd engine, SRAM, 60 MHz |
| 7–9 | Jan 6–8 | Line unit (CRC, stuffer, encoder, DPLL); FIFOs; engine-to-engine routing; SPI and I2C programs | UART/SPI/I2C controller + target pass with cocotbext peers |
| 10–12 | Jan 9–11 | SBY per-opcode + timing contract; Hypothesis lockstep model vs RTL vs GL; USB-LS and CAN programs | formal green; random lockstep ≥ 10⁴ programs with no mismatch |
| 13–14 | Jan 12–13 | 1-Wire, WS2812, JTAG; 10BASE-T TX (stretch); mutation campaign; CI fully green (gds, precheck, gl_test, test, docs) | **RTL feature freeze end of Jan 14** |
| 15–17 | Jan 14–16 | Blind protocol trial; AI-as-naive-user trial; write-up (architecture, ISA, verification, limits, AI-use log); diagrams; datasheet | write-up complete; final harden from the frozen RTL |
| 18 | Jan 17 | Board scripts (`load.py`, microcotb subset); review pass; re-run everything from a clean clone | clean reproduction |
| 19 | Jan 18 | Buffer; submit before 23:59 AoE | submitted |

Running all the time: keep an AI-usage log (EXPEM style, hardcaml-and-entrants §3.6) and rerun the local harden at least daily after
day 6.
