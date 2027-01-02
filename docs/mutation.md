# RTL mutation testing

The question this answers: if a single line of the Kairos RTL were wrong, would the RTL test suite notice?
We make thousands of one-edit copies of the RTL ("mutants") and run the CI RTL suites on each one. A mutant
the suite fails on is *killed*. The mutation score is the share of mutants killed, not counting mutants that
cannot behave differently (proven equivalent) or do not compile.

## Result (final RTL, `e3b121f`)

The RTL under test is `main` at `e3b121f`, the final 45 MHz design (engine timing restructure with the
one-hot `pc_oh` fetch register, imem write interlock `wlock`, loader `CLKS_PER_BIT = 90`). The suite is the
one on this branch: `e3b121f` with `exp/census` and `exp/mutation` merged, plus two lockstep tests this run
added.

**2568 mutants; 0 compile errors; 2472 killed (81 of them by timeout); 56 proven equivalent and excluded;
40 survivors. Mutation score 98.41 % (2472 / 2512), up from 98.29 % before the tests this run added.**

* Without the 31 mutants that only the *reset defines every flop* design-rule checks kill, the score is
  97.17 % (2441 / 2512).
* If the 56 proven-equivalent mutants were not removed, the score is 96.26 % (2472 / 2568).
* All 40 survivors are listed and explained below. None of them is a functional bug the tests miss on a path
  a real host can reach. 17 are probably equivalent but unproven. 17 cannot be seen from the chip pins or
  under the documented host protocol, or are equivalent by construction. 6 are narrow cases (1-clock UART
  sample shift, reconfiguration in the middle of a frame, a byte starting a few clocks after reset,
  unspecified power-on memory contents). They are the previous run's 42 survivors (the same edits,
  renumbered; #924 is now #1050) less the two latch-imem write-port reset drops that the extended reset rule
  check now kills.
* One real test gap was found and closed (below): no test ever soft-reset an engine that was still
  enabled, and the reset rule check looked only after the first clock, so a missing reset of a flop that is
  rewritten every clock (the new `pc_oh`) could not show.

### Score per module, before (suite as merged, `ede9241`)

| module | mutants | compile error | killed | of which timeout | proven equivalent | survived | reset-rule-only kills | score |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `src/kairos_core.v` | 141 | 0 | 138 | 0 | 3 | 0 | 0 | 100.00 % |
| `src/kairos_engine.v` | 1271 | 0 | 1247 | 71 | 15 | 9 | 3 | 99.28 % |
| `src/kairos_imem.v` | 32 | 0 | 24 | 0 | 0 | 8 | 1 | 75.00 % |
| `src/kairos_line.v` | 511 | 0 | 487 | 0 | 23 | 1 | 6 | 99.80 % |
| `src/kairos_loader.v` | 609 | 0 | 570 | 10 | 15 | 24 | 19 | 95.96 % |
| `src/project.v` | 4 | 0 | 3 | 0 | 0 | 1 | 0 | 75.00 % |
| **total** | 2568 | 0 | 2469 | 81 | 56 | 43 | 29 | **98.29 %** |

### Score per module, after (the suite on this branch)

| module | mutants | compile error | killed | of which timeout | proven equivalent | survived | reset-rule-only kills | score |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `src/kairos_core.v` | 141 | 0 | 138 | 0 | 3 | 0 | 0 | 100.00 % |
| `src/kairos_engine.v` | 1271 | 0 | 1248 | 71 | 15 | 8 | 3 | 99.36 % |
| `src/kairos_imem.v` | 32 | 0 | 26 | 0 | 0 | 6 | 3 | 81.25 % |
| `src/kairos_line.v` | 511 | 0 | 487 | 0 | 23 | 1 | 6 | 99.80 % |
| `src/kairos_loader.v` | 609 | 0 | 570 | 10 | 15 | 24 | 19 | 95.96 % |
| `src/project.v` | 4 | 0 | 3 | 0 | 0 | 1 | 0 | 75.00 % |
| **total** | 2568 | 0 | 2472 | 81 | 56 | 40 | 31 | **98.41 %** |

"killed" includes the timeouts. A timeout is a mutant whose simulation ran past its budget, nearly all of
them the chip test waiting forever for UART output from a broken engine. Crashes (simulator exit without
results) would also count as killed; there were none. `kairos_imem.v` and `project.v` have very few mutants
(32 and 4); their survivors are explained below and are mostly latch-array reset values that the documented
load sequence overwrites.

### What changed against the previous run

The previous run (below) scored the `exp/freeze` RTL (`e514536`). Against it:

* **Mutant set.** 2568 mutants instead of 2488, renumbered. `kairos_engine.v` has 1271 instead of 1197 (the
  timing restructure: one-hot `pc_oh` and its next-state logic, precomputed zero/equal flags, per-class write
  enables) and `kairos_imem.v` 32 instead of 26 (`wlock` on the flop write and on `we_n`). `kairos_core.v`,
  `kairos_line.v` and `kairos_loader.v` are unchanged apart from a comment, so their mutants are the same
  edits (ids shifted by 0 / 80 / 80); `project.v` changed only the `CLKS_PER_BIT` value (not mutated: it is a
  parameter override). 91 of the 99 baseline survivors are the same edit as a survivor of the previous run.
  The 8 new ones are all in new engine code: 5 proven equivalent (#529-532, the WAITT `t_zero` flag, which
  the WAITT path never uses for a decision; #1033, the replication count of `PC_OH_RESET`, truncated to the
  same value), #1050 (OSR count power-on value, as #924 before), and the two `pc_oh` reset drops #1071
  (proven equivalent: `pc_oh` is rewritten in the first clock after rst_n) and #1108 (killed by the new
  `soft_reset_while_enabled`).
* **New RTL features are covered.** Every generated mutant of the imem write interlock (`wlock`) is killed
  (engine unit `test_write_interlock` for the flop imem, chip test for the latch imem). No mutant of the
  restructured decode, flags or write enables survives. The operator set cannot delete one term of
  `we & ~wlock`, and only the flop imem had a write-while-enabled test, so this run added a chip-level one
  for the shipped latch imem (`imem_write_interlock`, below; it fails on a hand-made `we_n <= we` mutant).
* **Formal.** The loader miter now uses the chip's `CLKS_PER_BIT = 90` (was 50). #2287 of the old run
  (power-on value of the inter-byte timeout counter, now #2367) needed the second, 30-minute pass to be
  proven again; #1920 (now #2000) had a counterexample at frame 1017 with 50 and is now only bounded at 60
  clocks with 90. The larger engine miter makes the engine proofs slower; #1109 (now #1185) needed the
  second pass to find its counterexample again.
* **Timing.** 64 parallel simulations on the 128-thread machine: the baseline run took 34 minutes, the
  final re-run of the 99 survivors 6 minutes, the formal pass 15 minutes at -j 50 and the second pass on the
  24 undecided mutants 43 minutes at -j 24.

### Previous run (`exp/freeze`, `e514536`)

2488 mutants, 0 compile errors, 2388 killed (67 by timeout), 58 proven equivalent, 42 survivors: **98.27 %**
(94.28 % before the tests that campaign added; 97.41 % without the reset-rule-only kills). Its mutant list,
per-mutant results, equivalence verdicts, analysis and `results.json` are kept in `mutation/previous/`.

## Method

### Mutants (`tools/mutate/gen_mutants.py`)

The generator is a deterministic source-level generator, not Yosys `mutate`/mcy. The cocotb benches read
internal registers by hierarchical name (engine unit, lockstep), the chip simulates the latch program memory,
and `ifdef SYNTHESIS` code is not simulated. A Yosys-written netlist would break all three. A source edit
keeps every bench unchanged, and each mutant is a readable one-token or one-statement diff.

It parses `src/kairos_{core,engine,imem,line,loader}.v` and `src/project.v`. The generated `kairos_isa.vh` is
not mutated. It applies every operator at every place it fits:

| operator | edit | mutants | killed in the baseline run |
|---|---|---:|---:|
| `const` | sized literal +1 / -1 (1-bit literals flip) | 522 | 463 |
| `drop` | delete one procedural assignment (`x <= e;` / `x = e;`) | 415 | 394 |
| `stuck0` / `stuck1` | right-hand side of a continuous assignment -> all zeros / all ones | 354 + 354 | 353 + 353 |
| `logic` | binary `&`<->`\|`, `&&`<->`\|\|`, `^`->`\|` | 330 | 329 |
| `eq_ne` | `==` <-> `!=` | 158 | 155 |
| `mux_swap` | `c ? a : b` -> `c ? b : a` | 131 | 128 |
| `cond_neg` | `if (c)` -> `if (!(c))` | 91 | 90 |
| `unary_rm` | remove a unary `~` or `!` | 92 | 92 |
| `arith` | binary `+` <-> `-` | 71 | 68 |
| `rel` | `<`->`<=`, `<=`->`<`, `>`->`>=`, `>=`->`>` (comparisons only, never non-blocking `<=`) | 29 | 24 |
| `shift` | `<<` <-> `>>` | 21 | 20 |

Never mutated:

* comments and port/parameter headers;
* `parameter` defaults (the instantiation overrides them);
* anything inside `[...]` (widths, indices, part selects);
* for-loop headers and `_unused` sinks;
* the `ifdef SYNTHESIS` branch (never simulated; the `else` branch, which every simulation runs, is
  mutated);
* the async reset test `if (!rst_n)` (inverting it cannot be synthesized and kills trivially).

Identical edits are removed. Mutants are numbered in a fixed order (file, offset, operator). The list,
`mutation/mutants.json`, stores the sha256 of each source file, and the runner refuses a stale list.

### Kill check (`tools/mutate/run_mutants.py`)

Each mutant gets its own sandbox: a copy of `src/ test/ tools/ tests/ examples/ isa/` with its own build
directories. The runner applies the edit and first compiles the whole chip (`test/tb.v` and every source)
with Icarus 13. A compile error is recorded as such and excluded from the score; there were 0. Then it runs
the CI job `rtl` suites that compile the mutated file (`.github/workflows/rtl.yaml`), cheapest first, and
stops at the first failing suite:

| mutated file | suites |
|---|---|
| `kairos_engine.v`, `kairos_imem.v` | chip test, engine unit (flop imem), lockstep (seeds 0-199, latch imem) |
| `kairos_line.v` | chip test, line unit, lockstep |
| `kairos_core.v` | core unit, chip test, lockstep |
| `kairos_loader.v` | chip test, loader unit |
| `project.v` | chip test |

The engine unit bench uses a line stub and the core unit bench an engine stub, so they cannot see mutants
of those files. Pass or fail is read from cocotb's `results.xml`, as CI does. Each suite has a time budget
(5 to 10 times its unloaded run time). A suite over budget is killed through its own process group (only
processes the runner started) and the mutant counts as a timeout.

The runner used 64 parallel simulations on the 128-thread workstation. The baseline run took 34 minutes
for 2568 mutants (the slowest mutant, a lockstep run, 344 s). Every sandbox is a copy; the worktree's `src/`
is never edited.

The "after" run re-ran only the 99 survivors of the baseline run. That is valid because this run only added
tests and extended one check: it removed none and weakened none. Mutants the baseline suite killed are still
killed (the lockstep seed set and every existing test are unchanged). `tools/mutate/campaign.sh` re-runs
everything from scratch (baseline with `test/` from `ede9241`, the merge before the new tests).

### Equivalent mutants (`tools/mutate/equiv.py`)

Every survivor of the baseline run got a sequential equivalence check of original against mutant:

1. Yosys builds a miter of the mutated file's module with both copies on the same inputs, flattened
   (engine with the flop imem, core with 2 engines, loader with the chip's `CLKS_PER_BIT = 90`). Output `bad` is 1
   when any output port differs.
2. The initial state is the state after one reset clock (`sim -w`). A flop the reset leaves undefined (a
   mutant that dropped its reset assignment) gets a free initial value of its own (`write_aiger -zinit`), as
   in silicon.
3. ABC `dprove` decides the AIGER: CEC, BMC, signal correspondence, induction, interpolation and PDR, in a
   300 s budget.
4. If it is undecided, `bmc3` looks for a counterexample up to 60 clocks (300 s).
5. A second pass re-checks every still-undecided mutant with 1800 s for `dprove` and 600 s for `bmc3`
   (the later verdict wins).

Comparing the ports of the mutated module is stricter than comparing chip pins, so **proven** means
equivalent in the chip too. Those mutants leave the denominator. **cex** means the module ports can differ;
the survivor table says whether the chip pins can. **bounded** (no counterexample, no proof) mutants stay
in the denominator. Latch-array code (the imem latch branch, `project.v`) has no common start state and was
analysed by hand (**skipped**).

Verdicts for the 99 baseline survivors: **56 proven**, 16 cex, 21 bounded, 6 skipped (the second pass on
the 24 bounded ones proved 1 and found 2 counterexamples).

Cross-check: no model comparison fails on any of the 56 proven mutants. One of them (#1071, dropped rst_n
reset of `pc_oh`) fails only the extended reset rule check. It stays counted as equivalent, not killed, so the
rule check cannot raise the score through it.

## Tests added by this run

All three are in the existing CI `rtl` job (lockstep make target). They pass on the unmutated RTL with the
rest of the suite (`run_mutants.py --pristine`: core 12, chip 1, line 9, engine 7, loader 19, lockstep 12
tests) and `pytest tests` (265 passed).

| test | gap it closes | mutants it killed |
|---|---|---:|
| `test/lockstep` `soft_reset_while_enabled` (new), `programs/srst_running.kasm` | No test ever soft-reset an engine whose `cfg1.enable` was still 1: the documented load flow and `soft_reset_mid_run` always disable first. The loader accepts CTRL in any state, and the model restarts the program at pc 0. With the soft reset of `pc_oh` dropped, `pc_q` went back to 0 but the fetch still read the old word; with the engine disabled, `pc_oh` catches up one clock later, so nothing showed. The program loops at pc 4-5; the soft reset lands at 8 offsets, on engine 0 and the last engine. | 1 (#1108) |
| `test/lockstep` `reset_defines_every_flop` (extended) | The check now also runs while rst_n is still low (clock running), and lists `pc_oh`. Checked only after the first clock, it could not see a missing reset of a flop that is rewritten every clock: `pc_oh`, and the latch-imem write port `we_n` / `waddr_n` (captured every falling edge). The `we_n` / `waddr_n` ones are real: without a reset, the first falling edge after power-on can open a random latch row. | 3 (#1071 proven equivalent, so still excluded; #1423, #1425 counted, reset-rule only) |
| `test/lockstep` `imem_write_interlock` (new) | The write interlock was tested only with the flop imem (engine unit). Here the host overwrites a word of a running engine's latch imem (engine 0 and the last engine, 4 offsets); the model keeps the old word. | 0 generated; kills the hand-made `we_n <= we` (interlock removed from the latch write port) |

**Lockstep harness limit found on the way.** The first version of `soft_reset_while_enabled` used random
fuzz programs. It failed on the *unmutated* RTL (fuzz seed 8: a uio pin level one clock after the soft
reset). The cause is the harness, not the RTL: `Lockstep.step` models a soft reset as "clock the chip, then
`Engine.reset()`", so the model engine still executes one instruction in the soft-reset clock, while the RTL
holds it (`active = !soft_reset`). For a disabled engine (the documented flow) the two agree. The committed
test uses a directed program whose loop is idempotent, so that step is invisible. If a soft reset of a
running engine ever becomes part of the host contract (see loader-protocol.md §9.2), the model/harness should
skip the engine's step in the soft-reset clock.

## Tests added by the previous campaign (still in the suite)

All new tests compare against the golden model in lockstep, except the two reset design-rule checks (marked
*rule*) and two loader timing checks. They all run in the existing CI `rtl` job (same make targets). 

| test | gap it closes | mutants it killed first |
|---|---|---:|
| `test/lockstep` `power_on` | The normal load sequence always soft-resets, so no test ever saw the **rst_n** values. It loads with no soft reset and leaves zero config words unwritten. `programs/power_on_regs.kasm` shows every register before writing it, `power_on_defaults.kasm` runs with cfg0/2/3 at power-on values, an IRQ SETWAIT pair checks `issued`, and 50 random cases load the same way. | 34 |
| `test/lockstep` `soft_reset_mid_run`, `soft_reset_directed` | Soft reset only ever hit an engine straight after rst_n, so a soft reset that forgot a register went unnoticed. `soft_reset_mid_run` soft-resets 50 dirty random cases and re-runs them. `soft_reset_directed` follows the documented reload flow: `programs/dirty.kasm` / `dirty_eq.kasm` leave every register away from reset, then `power_on_regs.kasm` and the IRQ pair must see reset values. | 19 |
| `test/lockstep` `status_bits` | The rxf_full, line_busy and stuff_err STATUS bits were never read while set. `programs/status_bits.kasm` shows every STATUS bit in both states. | 4 |
| `test/unit/engine` `test_random_raw_words` | Programs built by the assembler never contain unassigned encodings. Here every operand bit is random, so unassigned JMP conditions, WAIT sources, MOV/IN sources and don't-care bits must match the model's rules. | 4 |
| `test/unit/line` `test_power_on_defaults` | Every line test configures all fields first. Here each default (stuff_mode, polynomial/width, crc_enable, nrzi_idle) is used alone, also after rst_n hits a configured, running unit. | 7 |
| `test/unit/line` `test_push_upper_bits_ignored` | A 31-bit push with bit 31 set must not leave a stray bit in the TX queue. | 1 |
| `test/unit/loader` `test_baud_fast_4p5pct`, `test_baud_slow_5pct` | Pins the receiver's sampling point at the edges of its measured tolerance (-4.5 % .. +5 %; -5 % and +5.5 % fail). | 1 |
| `test/unit/loader` `test_response_bytes_back_to_back` | Response bytes are 8N1 with no idle time (start bits 10 bit times + 1 clock apart). A transmitter sending two stop bits passed every other test. | 3 |
| `test/unit/loader` `test_abort_in_every_state` | A framing error or timeout aborts a partial packet after SYNC, after CMD and after LEN, not only in the body. | 1 |
| `test/unit/loader` `test_dedup_forgets_on_new_command` | Duplicate suppression covers only an immediate retry, even when the new command then fails its CRC. | 1 |
| `test/test.py` (chip) | The STATUS halted field reads 0 after reset, including the bits of engines the chip does not have. | 1 |
| `test/lockstep` `reset_defines_every_flop`, `test/unit/loader` `test_reset_defines_every_flop` (*rule*) | After rst_n every flop (core, engines, line units, imem write port, loader) holds 0/1, never X. A dropped reset assignment reads as X, which Verilog `if` treats as false, so the model comparison did not notice (LT, TO, the return register, the loader state). This is the Tiny Tapeout rule (async-reset flops only; silicon powers up random). | 21 only by this check |

Three of the 21 rule-only kills are real silicon bugs the model tests cannot see in simulation (engine LT,
TO and return register without reset: a `jmp lt` right after power-on could go either way). The others drop
the reset of a register that is always written before it is read (UART shift registers, packet counters).
Those would be harmless in silicon. That is why the score without them is also given.
 (42)

## Survivors (40)

formal: the verdict of `tools/mutate/equiv.py` (cex = the *module ports* can differ; see the reason for the
chip pins).

| id | file:line | operator | original → mutant | formal | why it survives |
|---:|---|---|---|---|---|
| 1050 | `kairos_engine.v:543` | const | `6'd32` → `6'd33` | bounded | *likely equivalent (unproven)*: OSR count powers up as 33 instead of 32; every user saturates at 32 or compares against a threshold <= 32. The engine miter is too big for ABC to prove it (BMC reached depth 3, also in the 30-minute second pass). |
| 1172 | `kairos_engine.v:586` | rel | `<` → `<=` | cex | *unobservable in chip*: Engine-side guard on an incoming peer push. kairos_core only asserts peer_in_push when the target has room (peer_room), so the guard is redundant. ABC's counterexample uses a peer push the core never makes. |
| 1174 | `kairos_engine.v:586` | const | `4'd4` → `4'd5` | cex | *unobservable in chip*: Engine-side guard on an incoming peer push. kairos_core only asserts peer_in_push when the target has room (peer_room), so the guard is redundant. ABC's counterexample uses a peer push the core never makes. |
| 1185 | `kairos_engine.v:592` | const | `32'd0` → `32'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1204 | `kairos_engine.v:605` | const | `32'd0` → `32'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1209 | `kairos_engine.v:612` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1213 | `kairos_engine.v:613` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1324 | `kairos_engine.v:656` | const | `17'd0` → `17'd1` | cex | *unobservable in chip*: Bit 15 of the SET value path. op_m (at most 7 bits for SET) masks it on every real pin write. It shows on pin_wv only where pin_we = 0, which the core ignores. |
| 1416 | `kairos_imem.v:55` | cond_neg | `LATCH == 0` → `!(LATCH == 0)` | cex | *alternative implementation*: Swaps the flop and latch program memories (engine unit runs flops, lockstep and chip run latches). Both implement the same memory; they differ only in power-on contents (the latch array is undefined), and no program reads an unloaded word. |
| 1417 | `kairos_imem.v:55` | eq_ne | `==` → `!=` | cex | *alternative implementation*: Swaps the flop and latch program memories (engine unit runs flops, lockstep and chip run latches). Both implement the same memory; they differ only in power-on contents (the latch array is undefined), and no program reads an unloaded word. |
| 1418 | `kairos_imem.v:59` | const | `32'd0` → `32'd1` | cex | *unspecified behaviour*: Power-on contents of the flop imem (LATCH=0, a test-only configuration). Every bench loads the whole memory first, and the shipped latch array has undefined power-on contents by design (kairos_imem.v header). |
| 1424 | `kairos_imem.v:71` | const | `1'b0` → `1'b1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1426 | `kairos_imem.v:72` | const | `6'd0` → `6'd1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1432 | `kairos_imem.v:80` | const | `32'd0` → `32'd1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1640 | `kairos_line.v:137` | const | `1'b0` → `1'b1` | cex | *needs a reconfiguration mid-reception*: Manchester RX declares sync lost one clock later (> 2p+1 instead of > 2p). This only matters if bit_period is rewritten while the receiver is in sync, which is what ABC's counterexample does. No test reconfigures mid-frame. |
| 1999 | `kairos_loader.v:93` | drop | `rx_sync <= 2'b11;` → `;` | bounded | *likely equivalent (unproven)*: rx_sync without reset: for 2 clocks after reset the receiver may see a false start bit. The mid-start-bit recheck rejects it. BMC found no difference in 60 clocks; no proof. |
| 2000 | `kairos_loader.v:93` | const | `2'b11` → `2'b10` | bounded | *observable only right after reset*: rx_sync resets to 10: a one-clock false start right after reset, which the start-bit recheck filters out. The previous run's counterexample (CLKS_PER_BIT = 50, frame 1017) needs a real start bit inside that window, a few clocks after reset. No bench sends that early. With the chip's CLKS_PER_BIT = 90 the formal check no longer reaches that depth (bounded at 60 clocks). |
| 2012 | `kairos_loader.v:108` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 2014 | `kairos_loader.v:108` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 2016 | `kairos_loader.v:108` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 2029 | `kairos_loader.v:116` | const | `1'b0` → `1'b1` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit in the loader unit bench at CLKS_PER_BIT = 50; 1.1 % in the chip at 90). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 2036 | `kairos_loader.v:120` | const | `1'b0` → `1'b1` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit in the loader unit bench at CLKS_PER_BIT = 50; 1.1 % in the chip at 90). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 2037 | `kairos_loader.v:121` | drop | `r_bit <= 3'd0;` → `;` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit in the loader unit bench at CLKS_PER_BIT = 50; 1.1 % in the chip at 90). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 2060 | `kairos_loader.v:150` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 2062 | `kairos_loader.v:150` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 2064 | `kairos_loader.v:150` | const | `4'd0` → `4'd1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 2078 | `kairos_loader.v:156` | drop | `t_cnt  <= {CW{1'b0}};` → `;` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 2344 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | cex | *unobservable in chip*: cmd or arg powers up as 1, so the loader bus shows eng = 1 or wr_addr = 1 while idle (wr_en, host_push and host_pop are 0). The core ignores the bus then. |
| 2346 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2348 | `kairos_loader.v:296` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2350 | `kairos_loader.v:296` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2352 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | cex | *unobservable in chip*: cmd or arg powers up as 1, so the loader bus shows eng = 1 or wr_addr = 1 while idle (wr_en, host_push and host_pop are 0). The core ignores the bus then. |
| 2356 | `kairos_loader.v:297` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2359 | `kairos_loader.v:297` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2361 | `kairos_loader.v:297` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2363 | `kairos_loader.v:298` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2397 | `kairos_loader.v:321` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: 'Forget the last command' stores 0x01 instead of 0x00. A CMD byte of 0x01 has seq = 0, and seq = 0 is never treated as a duplicate, so the two values behave the same. BMC found no difference in 60 clocks; no proof. |
| 2528 | `kairos_loader.v:404` | eq_ne | `==` → `!=` | cex | *unobservable in chip*: The STATUS word is also shifted into the buffer outside EXEC while the current op is STATUS. The response reads the same word, so the bytes sent do not change. |
| 2537 | `kairos_loader.v:410` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: Response/payload buffer reset value. Every byte the response reads was written in the same packet first. |
| 2564 | `project.v:53` | arith | `-` → `+` | skipped | *equivalent (by construction)*: Padding width 4+NENG instead of 4-NENG. The concatenation is truncated to the 4-bit port, so the low bits are the same halted vector. No formal config (top level uses the latch imem). |


## Reproduce

Tools: cocotb 2.1.0 with Icarus Verilog 13.0 (as in CI), Yosys/ABC from OSS CAD Suite (Yosys 0.70+385),
Python 3.12. `OSS_CAD_SUITE` defaults to `~/opt/oss-cad-suite`.

```
export PATH=$HOME/ttsetup/venv/bin:$PATH        # cocotb 2.1, pytest; iverilog/vvp 13 on PATH
tools/mutate/campaign.sh 64 50                  # everything below, from scratch (~45 min sim + ~1 h formal)

# or step by step
python tools/mutate/gen_mutants.py                                          # -> mutation/mutants.json
python tools/mutate/run_mutants.py --run baseline -j 64 --tests-rev ede9241 # suite before this run's tests
python tools/mutate/run_mutants.py --run final -j 64 --ids <baseline survivors>  # current suite
python tools/mutate/equiv.py --run baseline -j 50                           # -> mutation/runs/baseline.equiv.jsonl
python tools/mutate/equiv.py --run baseline --ids <bounded> --rerun --prove-timeout 1800 --bmc-timeout 600
python tools/mutate/report.py --before baseline --after final               # -> mutation/results.json + tables
python tools/mutate/run_mutants.py --ids 1108 --run scratch --keep          # one mutant, keep its sandbox
```

The mutant list depends only on the sources (`mutants.json` stores their sha256, taken at `e3b121f`).
`gen_mutants.py --show 1108` prints one mutant. The committed `mutation/runs/*.jsonl` hold the per-mutant
results behind every number on this page: suite, failing test, first failure message and time.
`mutation/analysis.json` holds the survivor reasons. The previous run's files are in `mutation/previous/`
(its ids refer to `mutation/previous/mutants.json`).
