# Differentiators: what could make Kairos stand out

Written 2026-12-30 (day 0 of 19). Input: `competition.md`, `hardcaml-and-entrants.md` §2 and §4,
`prior-art.md` §4.3 and §5.3, `research/entrants/*.md`, `architecture-proposal.md`, `docs/isa.md`,
`isa/isa.yaml`, `tools/kairos/model.py`, plus a keyword search of the competitor READMEs and docs under
`/home/hari/hermes-asic/refs/entrants/` (24 repos, Markdown only; no competitor code was run).

How to read the uniqueness labels:
- **Verified unique**: I searched the 24 cloned repos (all `*.md`, plus their web pages where relevant) and the 24
  digests in `research/entrants/` for the idea and its usual wording, and found no entrant doing it. That covers
  roughly 45 of the 150+ entrants, so "verified" means "not found in the entries we have", not "nobody did it".
- **Taken**: I found it, and the entrant is named.
- **Believed uncommon**: I did not find it, but the search terms were weak or the idea is hard to grep for.

Area figures are **estimates** built from the reference costs in prior-art §5.1 (enabled flop ≈ 67 µm²,
flop ≈ 49 µm², mux4 ≈ 38 µm²). None come from our own synthesis yet.

---

## 1. What the field already does (don't copy it; at most match it quietly)

| Technique | Who already does it (found in their README/docs) |
|---|---|
| Golden model in cycle lockstep with RTL on random programs | Mimic, Polyglot, Nuntius, Splice, HERMES, Wirelingo, Chameleon, MarcosAsh, linecraft, Tarang (pemu), qong022, metronome |
| Gate-level lockstep, SDF/slow-corner replay | Rotor (1.87 G clocks on GL), qong022 (GL fuzzer), Wirelingo (slow-corner SDF replay), fipe (post-layout netlist), Nuntius, metronome |
| RTL-vs-gate equivalence (EQY / Yosys) | fipe, Wirelingo, Chameleon |
| Mutation testing with a reported score | Nuntius (741/776), Mimic, Polyglot, qong022 (8/8), fipe (formal mutants), MarcosAsh, Chameleon, buscraft, HERMES, metronome |
| A clean-room second model written only from the docs | Sandeep (`clean_golden.py` from ARCHITECTURE.md, 106k random diffs); fipe and Chameleon have 3 independent models |
| Static timing certificates for firmware | MarcosAsh (on-chip kernel refuses unprovable programs, proved vs RTL), Wirelingo (OCaml DSL emits Lean deadline certificates), Rotor (`pwcheck.py`) |
| Lean 4 proofs | Wirelingo (288 theorems), metronome, jpe30, Resolve |
| Exhaustive ISA / decoder proofs | Chameleon (all 2^32 instruction words) |
| Blind / beacon-drawn protocol trials; AI agents writing firmware from docs only | Nuntius (drand), MarcosAsh (14 beacon protocols + 24 AI-invented exchanges), Chameleon (sealed 37 + 927/1000 random), Splice, Rotor (`heldout/`) |
| Browser playground | MarcosAsh (certificate checker), Splice, Wirelingo (full IDE + compiler in JS), Rotor (**Pyodide**, runs its assembler unmodified), IO Engine, piolite |
| On-board (MicroPython) assembler | Chameleon (`asm.py` "runs on a PC and on the demo board itself"). The proposal's claim in §2.4 that nobody does this is **wrong**. |
| Capture and replay / "learn from the wire" | Wirelingo (Pulse-Teach, I2C replay), Resolve, IO Engine recorder, Chameleon, metronome (learns UART rate) |
| Protocol bridges, sniffing, man-in-the-middle | Splice (UART→I2C on chip), Tessera (UART→UART), Chameleon (MITM) |
| Fault injection against other devices' drivers | buscraft (found a Linux driver bug), fipe (fault-injecting emulator), Nuntius M3 "certified faults", MatthewK84 |
| Margin / shmoo / eye scan / BER / loopback self-calibration | Nuntius `docs/margin.md` (M1–M5, "derived before measured"), linecraft (predicts clock-error tolerance) |
| Real host-software interop | Nuntius (Linux enumerates USB, OpenOCD JTAG), Resolve (answers Windows pings), buscraft |
| FPGA / board evidence | PRISM (23 protocols on Arty), MarcosAsh (42 runs on ECP5), Tessera, Resolve, Vernier |
| AI-usage log / bug ledger | EXPEM (`ai_usage.md`), Chameleon (`ai-log.md`), IO Engine, Sandeep (BUG-01..29 ledger) |
| Sub-cycle edge placement | Vernier (danieltyukov) |
| Independent observer/trace block | Tarang (pemu), Splice and Chameleon trace ports |
| Ports of the pico-examples PIO protocols (hand-written) | Vernier ("every protocol among them has a program here"), MarcosAsh uses pico-examples' `pio_i2c` as a peer (and found it holds START too short) |
| "Judge replay" scripts, evidence verifiers | Wirelingo (`docs/judge/replay.py`), buscraft (signed evidence verifier) |
| 3D die viewer, videos, datasheet site | MatthewK84, Splice (94 s video), MarcosAsh (YouTube) |

Conclusion: anything that is only "more of the above" will not be noticed. The remaining space is narrow:
evidence that is *structurally* hard to fake (single-source spec checked by perturbation, firmware claims
checked as RTL theorems, programs we did not write checked against real silicon that exists today), and
material the judges can poke at themselves.

---

## 2. Candidate ideas

Cost is in person-days (one person driving AI agents). "RTL" says whether the RTL must change; anything marked
**freeze-critical** must be decided before RTL work starts (day 3, Jan 2) or at the latest before the
2027-01-14 freeze.

### 2.1 Encoding-permutation test of the single-source claim
- **What.** A nightly job takes `isa.yaml`, randomly permutes every opcode number and every enum value (jmp
  conditions, mov sources, line fields, ...), regenerates the RTL package, assembler tables, model tables and
  docs, and reruns the whole suite (model tests, RTL lockstep, formal; one harden as a one-off). If anything
  still passes only with the original numbering, some file has a hand-written constant and the "one source of
  truth" claim is false.
- **Why judges care.** It checks a claim instead of stating it ("verification that cross-checks tools",
  hardcaml-and-entrants §2b). It shows we understand where hidden coupling lives.
- **Uniqueness.** **Verified unique**: no hits for opcode permutation/re-encoding of a spec in the 24 repos
  (the "re-encode" hits in HERMES/silverfox/pemu are decode→encode round trips, a different check). Only
  piolab generates from YAML at all, and it has no RTL.
- **Cost.** 0.5 day now (model + assembler), +0.5 day once RTL exists. **Risk:** low.
- **RTL.** No new hardware, but a **freeze-critical rule**: RTL may only use generated `localparam`s for
  encodings (no `5'd3` literals in the decoder). Cheap if enforced from the first RTL line, painful to retrofit.

### 2.2 pioasm corpus translator, checked against a real RP2350 PIO
- **What.** `pio2kairos.py` translates unmodified `.pio` sources (pico-examples, Pico-PIO-USB, community
  programs) into Kairos assembly. Each translated program runs on our model (later RTL and GL) and its pin
  trace is compared with the **original program running on the RP2350's own PIO**, on the same stimulus. The
  RP2350 is real, mature silicon that is on the TT demo board today, so this is a hardware oracle we can use
  before our chip exists. Report: N of M programs translated automatically, K pass cycle-for-cycle (after a
  documented clock-ratio mapping), and a table of every failure with its reason.
- **Why judges care.** Flexibility is the main criterion: "can it be reprogrammed for protocols it was not
  designed for". A corpus written by other people, years ago, for another chip, is the strongest form of
  "not designed for". Real-hardware evidence and honest failure tables are both stated values.
- **Uniqueness.** **Verified unique as implemented**: Vernier hand-ports the pico-examples protocols;
  MarcosAsh and buscraft use pioasm/pico-examples only for the *peer* side; silverfox's research note proposes
  "binary-compatible with RP2040 PIO v0 ... differential-test against a real Pico" but its roadmap/README show
  no implementation.
- **Cost.** 3 days (translator 1.5, harness 1, write-up 0.5). Capture side needs either a Pico 2 / demo
  board (RP2350 can capture its own pins with a second PIO state machine, no logic analyser needed) or, as a
  fallback, an open-source PIO emulator (a candidate exists on PyPI; **unverified** which one is accurate).
- **Risk.** Medium. Semantic gaps will exist: PIO `out exec`/`mov exec`, `mov status` config, `irq rel`,
  `jmp pin` with a separate `jmp_pin`, side-set `opt` bit, `wait gpio` absolute indices, 32-instruction
  programs vs our 64 (fine), 16-bit encodings vs our fields. A gap table is itself a result.
- **RTL.** None required. But **freeze-critical as an input**: the first translator pass (day 1–2) produces
  the list of PIO features we cannot express; decide then whether any is worth an ISA change (the obvious
  candidate is `EXEC`, i.e. running an instruction taken from OSR or the TX FIFO; 16 opcodes are free).

### 2.3 Firmware timing claims proved as RTL theorems
- **What.** The assembler already prints a cycle count per instruction. Extend it to emit, per program, a
  small claims file ("in loop `bitloop`, pin `tx` changes exactly every P cycles for any FIFO data"; "from
  label `start` to `stop` takes exactly N cycles on every path"; "no path from A to B is longer than M
  cycles"). A generator turns each claim into SVA over a retire port and the pins, with that program preloaded
  into the instruction memory, and SymbiYosys proves it on the RTL (BMC to a few frames, k-induction where it
  closes). The mutation step: change one delay field in the program and the proof must fail.
- **Why judges care.** The listing's numbers stop being the assembler's opinion and become checked facts about
  the hardware. It connects toolchain, ISA timing model and RTL in one artefact, and it is "tests that are
  tested".
- **Uniqueness.** **Believed uncommon.** MarcosAsh proves a *generic* certificate checker against the RTL;
  Wirelingo proves DSL-level deadlines in Lean; Rotor certifies statically without RTL. I found no entry
  proving per-program claims on the RTL with the program baked in, but "program-specific proof" is hard to
  grep for.
- **Cost.** 3 days (claims emitter 1, SVA generator + SBY 1.5, 3 programs + write-up 0.5). **Risk:** medium
  (state explosion on long loops; mitigate by abstracting FIFO data as free inputs and keeping BMC depth to
  one frame plus induction).
- **RTL.** Small, **freeze-critical**: a `retire` trace bundle per engine (valid, pc, insn, stall cause) and an
  `ifdef FORMAL` / parameter path that preloads instruction memory from a hex file. Zero silicon area (unused
  outputs are removed by synthesis), see §4.

### 2.4 "Plant a bug" page: the judge mutates the model and watches the tests react
- **What.** A static page (GitHub Pages) loads `tools/kairos/*.py` in Pyodide: assembler, model, a fast test
  subset. Besides the usual editor + waveform, a panel lists the mutants from our mutation campaign
  ("NRZI inverts on 0 instead of 1", "WAITT adds P one cycle late", ...) and lets the reader write their own
  (a one-line patch to the model). Pressing run shows which tests kill it, with the failing waveform next to
  the correct one. A second tab shows the RTL campaign's score, with each surviving mutant explained.
- **Why judges care.** The favourite entry in the ASIC puzzle results was an interactive visualisation
  (hardcaml-and-entrants §2b). This lets a judge test our tests personally instead of trusting a number.
- **Uniqueness.** Pyodide playground: **taken** (Rotor). Interactive mutation of the *verification*:
  **verified unique** in the repos we have (MarcosAsh's playground "Mutation" box mutates the firmware's
  timing, not the tests; no other web page mentions mutants).
- **Cost.** 2 days (Pyodide shell + SVG waveform 1.25, mutant panel 0.5, polish 0.25). **Risk:** low;
  the model is pure Python with no imports outside `tools/kairos`.
- **RTL.** None.

### 2.5 Real-bug mutants and a bug × check matrix
- **What.** Every real bug found during the 19 days gets a ledger entry (date, what, who introduced it:
  human or which AI agent, which check caught it, how long it lived). Its fix is reverted as a patch and added
  to the permanent mutant set. At the end, every historical bug is replayed against every verification layer
  (model unit tests, lockstep, formal, GL, protocol tests, translator corpus) and the result is a matrix:
  which layers would have caught which bug, and which bugs only one layer caught.
- **Why judges care.** It answers "is each layer worth having?" with data, and it measures AI-introduced
  defects instead of disclosing AI use in general terms. Both match "AI used not as a black box" and "honest
  write-ups".
- **Uniqueness.** Bug ledgers: **taken** (Sandeep BUG-01..29, EXPEM). Real bugs replayed as mutants across
  all layers, with a layer matrix: **believed uncommon** (not found).
- **Cost.** 0.5 day setup + 10 minutes per bug + 1 day at the end. **Risk:** low; depends on discipline.
  Note: the ledger lives in `docs/`, not in commit trailers (the project rule is no AI attribution in
  commits).
- **RTL.** None.

### 2.6 Claims rendered from evidence, CI fails on drift
- **What.** Every number in the README and write-up (cell count, slack, mutation score, lockstep program
  count, corpus pass rate) is written as `{{ev:lockstep.programs}}` and rendered from `evidence/*.json`
  produced by the jobs that measured it. CI re-renders and fails if the committed text differs. Each rendered
  number links to the job log that produced it.
- **Why judges care.** Write-up clarity is weighted heavily; stale numbers are a common write-up defect
  (several entries' READMEs disagree with their own evidence files). It is checkable in one command.
- **Uniqueness.** **Believed uncommon.** buscraft's verifier checks evidence integrity, Wirelingo's
  `replay.py` replays demos; neither templating prose from evidence was found.
- **Cost.** 1 day. **Risk:** low. **RTL:** none.

### 2.7 Area cost per capability
- **What.** Using the engine-count / memory-depth / line-unit parameters, harden 5–6 variants on antpc
  (no line unit, no stuffer, no DPLL, 1 engine, 32-word memory) and publish a table: "USB-LS support costs
  X µm² and Y ps of slack; the deadline timer costs Z". Ties every feature to the protocols it enables.
- **Why judges care.** Benchmarking was praised in the Advent of FPGA results; it also shows the design
  choices were measured, not guessed.
- **Uniqueness.** Per-module area: **taken** in several (Wirelingo flow ablation, Chameleon, pemu). Framed as
  cost per protocol capability from real hardens: **believed uncommon**.
- **Cost.** 1 day scripting; compute runs overnight (~20–60 min per run, estimate). **Risk:** low.
- **RTL.** Needs the parameters to really remove logic (`generate` blocks), which is already the plan.

### 2.8 Cross-engine timing contracts
- **What.** Because both engines wait on one shared timestamp, a two-engine program can promise "engine 1's
  edge on pin b always comes exactly k cycles after engine 0's edge on pin a". Prove such relations with SBY
  for two demos (for example USB-LS split into line engine + packet engine, and an I2S-style clock/data pair
  produced by two engines).
- **Why judges care.** Multi-engine determinism is what PIO users struggle with (state machines started at
  different times drift apart). It uses a feature we have and most entries do not.
- **Uniqueness.** **Believed uncommon.** Deadline waits exist (MarcosAsh, Tessera) but per core; I found
  cross-engine ownership proofs (kashif, Chameleon), not cross-engine timing proofs.
- **Cost.** 1.5 days on top of 2.3. **Risk:** medium. **RTL:** none beyond 2.3's hooks.

### 2.9 Line-level fault injection for USB/CAN stacks
- **What.** A one-shot fault field in the line unit: invert the next transmitted bit, skip the next stuff
  bit, insert an extra stuff bit, stretch the current bit by k clocks. Firmware can already corrupt CRCs and
  data, but stuffing happens in hardware, so stuffing violations need a hook. Demo: a CAN or USB-LS frame
  with exactly one rule broken per test, decoded by sigrok, showing the expected error classification.
- **Why judges care.** "Unique capabilities"; a protocol emulator that can lie in controlled ways is a test
  instrument.
- **Uniqueness.** **Taken** in spirit (Nuntius M3 certified faults, buscraft, fipe). Only the hardware
  stuffing-fault angle is new, which is a weak differentiator alone.
- **Cost.** 0.5 day RTL + model, 1 day demo. **Risk:** low.
- **RTL.** Yes, small, **freeze-critical** (§4 hook 3).

### 2.10 Deadline-miss telemetry in silicon
- **What.** A WAITT marked "must be on time" that arrives late sets a sticky per-engine LATE flag and bumps a
  saturating counter the host can read (and a JMP condition can test). The static claims (2.3) say the miss
  cannot happen; the counter is the in-field check that it did not.
- **Why judges care.** Honest instrumentation: the chip reports when its own timing promise is broken.
- **Uniqueness.** **Taken** in a stronger form by MarcosAsh (engine halts and releases pins on a miss, proved).
  Ours is a cheap counter, useful mainly as a hook for 2.3 and for margin demos.
- **Cost.** 0.25 day. **RTL:** small, **freeze-critical** (§4 hook 2).

### 2.11 First-silicon bring-up kit and loader-independent triage mode
- **What.** (a) A reset-time strap: if `ui_in[7:5] = 101` at reset, the chip ignores the loader and drives a
  fixed pattern (timestamp bits on `uo_out`, `ui_in` mirrored to `uio`), so a dead loader can be told apart
  from a dead clock or pad. (b) A MicroPython script for the demo board that clocks the chip manually from the
  RP2350 (the loader UART is clocked by the chip clock, so it still works at a slow manual clock if the
  RP2350 scales its baud) and runs the golden model on the RP2350 in lockstep, comparing pins every clock.
- **Why judges care.** Real hardware is valued, and silicon arrives after judging (chips expected
  2027-07-12), so a ready, tested bring-up plan is the closest we can get.
- **Uniqueness.** Bring-up docs and self-tests: **taken** (many: buscraft, Chameleon, Nuntius, pemu have
  self-test material). Spec-model lockstep against silicon on the RP2350 itself: **believed uncommon**.
- **Cost.** 1.5 days (strap 0.25, script 1, test against Verilator via the same board API 0.25).
  **Risk:** the MicroPython model may be too slow for long runs; it only has to cover short programs.
- **RTL.** Strap is small, **freeze-critical** (§4 hook 5).

### 2.12 ASCII-waveform expect tests for every example program
- **What.** Every program in `programs/` has a committed `*.wave.txt`: the model's pin trace rendered as
  ASCII waveforms (Hardcaml `waveterm` style). Tests regenerate and diff; a reviewer sees the timing change
  in the PR diff itself.
- **Why judges care.** This is Jane Street's own testing culture (their "ASCII waveforms" and "joy of
  expect tests" posts). For a Python/Verilog entry it signals we read their work.
- **Uniqueness.** **Taken** among Hardcaml entries (Chameleon, EXPEM, silverfox use waveterm). Uncommon among
  non-Hardcaml entries, but not a differentiator on its own.
- **Cost.** 0.75 day. **Risk:** low. **RTL:** none.

### 2.13 Hardcaml SEC on one block
- **What.** Write the CRC/LFSR (or stuffer) in Hardcaml, generate Verilog, and prove it equal to our Verilog
  version with `hardcaml_verify` SEC (or re-import the Yosys netlist with `hardcaml_of_verilog` and SEC it).
- **Why judges care.** Jane Street builds Hardcaml; "few entries use Hardcaml's own formal tools"
  (hardcaml-and-entrants §4, "Open space").
- **Uniqueness.** **Believed uncommon** (SEC use not found; Hardcaml itself is common).
- **Cost.** 2–3 days including opam setup. **Risk:** high for the schedule (toolchain on macOS unverified).
  **RTL:** none, if it stays a side proof.

### 2.14 Docs-only second model as a measure of documentation
- **What.** A fresh agent writes a second model from `docs/isa.md` alone; lockstep it against ours; every
  disagreement is classified as "doc ambiguous", "doc wrong" or "model wrong", and the doc is fixed.
- **Why judges care.** Write-up clarity measured, not asserted.
- **Uniqueness.** **Taken** (Sandeep's clean-room model). Only the "disagreement ledger as a doc-quality
  metric" framing is ours.
- **Cost.** 1 day. **Risk:** low. **RTL:** none.

### 2.15 Assembler "explain" listing
- **What.** `kasm --explain` prints, per instruction: the plain-English effect on pins and registers, the
  cycle window it occupies on each path, and the waveform excerpt from the model. Used directly in the docs.
- **Why judges care.** "Understanding over answers"; makes the examples readable.
- **Uniqueness.** **Believed uncommon** in this form; annotated listings in general are common.
- **Cost.** 1 day. **Risk:** low. **RTL:** none. Pairs with 2.3 (the listing quotes the proved claims).

### 2.16 Live "protocol from the judging table"
- **What.** A protocol card generator (beacon-seeded) plus a timed recording of us (and a fresh agent with the
  docs only) implementing it in the playground.
- **Uniqueness.** **Taken** (Nuntius, MarcosAsh, Chameleon, Rotor all have blind trials). Already in the
  proposal §3.7; no further differentiation value.
- **Cost.** 1 day. **RTL:** none.

Ideas considered and dropped because the field already owns them: eye scan / BER / shmoo (Nuntius), capture
and replay (Wirelingo, Resolve, IO Engine), bridges and MITM (Splice, Tessera, Chameleon), exhaustive decoder
proof (Chameleon), on-board assembler as a headline (Chameleon), Lean proofs (Wirelingo, metronome).
An on-chip ring oscillator for process measurement was also dropped: a combinational loop is likely to upset
synthesis/STA and the precheck, which is not worth the risk.

---

## 3. Ranked shortlist

Ranking weighs (main criterion fit × uniqueness × judge-visible) against cost and schedule risk.

| Rank | Idea | Cost | Main reason |
|---|---|---|---|
| 1 | 2.2 pioasm corpus vs real RP2350 PIO | 3 d | Flexibility on programs we did not write, with a silicon oracle that exists now; verified unique |
| 2 | 2.3 Firmware timing claims proved on RTL | 3 d | Turns the toolchain's numbers into theorems; uses our timing model; believed uncommon |
| 3 | 2.4 "Plant a bug" page | 2 d | Judges test our tests themselves; interactive; verified unique (mutation part) |
| 4 | 2.1 Encoding-permutation test | 1 d | Cheapest strong evidence that the single-source design is real; verified unique |
| 5 | 2.5 + 2.6 Evidence integrity (real-bug mutants, bug × check matrix, claims rendered from evidence) | 2.5 d | Quantified AI and verification honesty; write-up numbers cannot go stale |

Total ≈ 11.5 person-days of work, most of it done by agents in parallel with the RTL track. Runners-up if time
is left: 2.7 (area per capability, mostly compute) and 2.8 (cross-engine contracts, reuses 2.3).

Schedule slots refer to the proposal §10 (day 1 = Dec 31).

### 3.1 pioasm corpus vs RP2350 PIO — **can start now**
- Day 1–2 (Dec 31–Jan 1): `tools/pio2kairos.py`; run it over pico-examples `pio/` and Pico-PIO-USB; produce
  `docs/pio-gap-table.md` (feature, programs that need it, how we map it or why we cannot). **Decision input
  for the ISA freeze**: add `EXEC` or not, by end of day 2.
- Day 3–5 (Jan 2–4, parallel to RTL): harness that runs translated programs on the model with the same
  stimulus as the original; RP2350 capture script (second PIO SM sampling the pins into a DMA buffer), or the
  emulator fallback if no board is at hand.
- Day 10–12 (Jan 9–11): rerun the corpus on RTL and GL in the lockstep job.
- Day 15 (Jan 14): write-up section with the pass/fail table and every failure explained.
- Deliverables: translator, gap table, corpus results JSON (feeds 2.6), one figure (original PIO trace vs
  Kairos trace).

### 3.2 Firmware timing claims proved on RTL
- Day 1–2: add claim emission to `asm.py` (pure software, model-checked first: the model must agree with every
  claim on random stimulus). **Can start now** in this form.
- Day 3: RTL hooks (retire bundle, FORMAL imem preload) go into the first engine RTL.
- Day 10–12 (formal slot): SVA generator, SBY runs for UART TX, SPI mode 0, WS2812; delay-field mutation must
  break each proof.
- Day 15–16: write-up page "the listing is a theorem", with the exact assumptions (what is not proved).

### 3.3 "Plant a bug" page — **can start now**
- Day 1–3: Pyodide shell loading `tools/kairos`, editor, SVG waveform, example programs (agent task,
  independent of RTL).
- Day 13–14 (mutation campaign): import the curated model mutants and the RTL campaign score.
- Day 16: polish, link from the README's first screen.

### 3.4 Encoding-permutation test — **can start now**
- Day 1: `tools/permute_isa.py` + CI job over model and assembler tests.
- Day 3 onward: lint rule in CI rejecting numeric encoding literals in `src/`.
- Day 6: add RTL lockstep to the permuted run. Day 13: one permuted harden (compute only), result reported.

### 3.5 Evidence integrity — **can start now**
- Day 1: `docs/bug-ledger.md` format and the rule "every fix commit adds a ledger line and a revert patch";
  `evidence/` directory and the `{{ev:...}}` renderer with a CI check.
- Day 3–14: ledger filled as bugs appear (10 minutes each).
- Day 14: replay all real-bug mutants against every layer; generate the bug × check matrix.
- Day 15–17: write-up numbers all rendered from evidence.

**Start now without touching the RTL:** 3.1 (translator + gap table), 3.2 (claim emitter, model-checked),
3.3 (playground), 3.4 (model/assembler part), 3.5 (ledger + renderer). Each is a separate agent task that only
reads `isa.yaml` and `tools/kairos/`.

---

## 4. Hooks to add now (cheap today, expensive after the RTL exists)

All areas are synthesised-area **estimates** (prior-art §5.1 unit costs); post-PnR roughly doubles them
(proposal §1). The ISA has room for all of them without a format change: 16 of 32 opcodes, 16 of 32 jmp
conditions, 20 of 32 line fields, 6 of 16 mov sources are free, and WAITT's 17 operand bits are unused.

| # | Hook | Exact change | Enables | Area (estimate) | Decide by |
|---|---|---|---|---|---|
| 1 | Retire trace bundle + FORMAL imem preload | Per engine: `retire_valid`, `retire_pc[5:0]`, `retire_insn[31:0]`, `stall_cause[2:0]` as module outputs (not pins); `ifdef FORMAL` / `parameter IMEM_INIT` loads imem from a hex file | 2.3, 2.8, riscv-formal-style per-opcode checks, GL lockstep at instruction level | ≈ 0 µm² in silicon (unconnected outputs are removed); only if routed to the host, see hook 4 | day 3 (first engine RTL) |
| 2 | Deadline-miss monitor | WAITT operand bit 0 = `chk`; a late `waitt chk` sets sticky `late` (new `status` bit 8) and increments an 8-bit saturating per-engine counter; new jmp cond `late`; cleared by host or `mov status` write | 2.10, margin demos, in-field check of 2.3 | per engine: 9 enabled flops ≈ 600 + incrementer ≈ 250 → ≈ 0.9K; ×2 ≈ 1.8K µm² | day 3; model change first |
| 3 | Line-unit fault inject | New `line_field` 12 `tx_fault` (one-shot): 0 none, 1 invert next bit, 2 skip next stuff bit, 3 insert stuff bit, 4–7 stretch current bit by 1/2/4/8 clocks | 2.9 (stuffing faults firmware cannot make) | per line unit ≈ 6 flops + muxes ≈ 0.8–1.2K; ×2 ≈ 2–2.5K µm² | day 7 (line unit slot), before freeze |
| 4 | Host debug readback | Loader `RD_REG` returns per engine {pc, halted, stall_cause, late, late_count} and a 32-bit `NOW` snapshot latched at command time (avoids tearing across UART bytes) | bring-up, playground "attach to chip", RP2350 clock-rate measurement (compare NOW with the RP2350 timer) | snapshot 32 enabled flops ≈ 2.1K + read mux inputs ≈ 1K → ≈ 3K µm² | day 4 (loader slot) |
| 5 | Loader-independent triage strap | Sample `ui_in[7:5]` at reset release; if `101`: `uo_out` ← NOW[23:16] (except bit 4 stays loader TX), `uio_out` ← `ui_in`, `uio_oe` = 0xFF; engines held in reset | 2.11; tells dead loader from dead clock/pads on first silicon | 3 flops ≈ 150 + 16 output mux2 ≈ 250 → ≈ 0.4–0.6K µm² | day 4; must default off and be in the GL tests |
| 6 | Spec hash in `ID` | `gen_isa.py` writes the first 32 bits of SHA-256 of `isa.yaml` as a constant returned by the loader `ID` command, next to the build hash | ties a chip to its exact spec version; 2.1 permuted builds are distinguishable | ≈ 32 tie cells, < 0.2K µm² | day 4 |
| 7 | Illegal-encoding trap | Unused opcodes and enum values decode as BRK (halt + flag host) in both model and RTL, generated from `isa.yaml` | cleaner fuzzing and mutation (no silent "don't care" behaviour); makes 2.1 stricter | ≈ 0 (decoder terms) | day 3 |
| 8 | No literal encodings in RTL | CI lint: reject numeric literals in decode/execute files; use generated localparams only | 2.1 | 0 | day 3 (rule, not hardware) |
| 9 | Optional: `EXEC` | Opcode 16: execute the instruction word in OSR (or popped from TX FIFO) for one cycle | PIO `out exec`/`mov exec` programs in 2.2; host-injected instructions for debug | ≈ 32-bit mux in front of decode ≈ 1–1.5K µm² per engine; adds a mux to the critical fetch→decode path | end of day 2, only if the gap table shows it matters |

Hooks 1–8 together: roughly **8–10K µm² synthesised (estimate)**, about 2–2.5% of the proposal's 400–450K
budget. Hook 9 adds ≈ 2–3K and some timing risk. Not recommended: autobaud on the loader. It is only needed
when the clock frequency is unknown; for manual clocking the RP2350 can scale its UART baud with the clock
instead.

Hooks that already exist and need no change: internal loopback (the line unit's `line_in`/`line_out` can name
virtual pins v0–v7, so TX→RX self-tests need no wire), and the shared timestamp `NOW` (already readable with
`mov x, now`).

---

## 5. Open points for the user
1. Is a Pico 2 or the TT demo board available now? It decides whether 2.2 uses the real RP2350 PIO as the
   oracle (strong) or an emulator (weaker; say so in the write-up).
2. Approve hooks 1–8 for the day-3 RTL start; decide on hook 9 (`EXEC`) after the gap table on day 2.
3. Fix the proposal's §2.4 sentence claiming no entry runs its assembler on the board: Chameleon does.
