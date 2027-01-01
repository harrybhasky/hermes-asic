# RTL mutation testing

The question this answers: if a single line of the Kairos RTL were wrong, would the RTL test suite notice?
We make thousands of one-edit copies of the RTL ("mutants") and run the CI RTL suites on each one. A mutant
the suite fails on is *killed*. The mutation score is the share of mutants killed, not counting mutants that
cannot behave differently (proven equivalent) or do not compile.

## Result

**2488 mutants; 0 compile errors; 2388 killed (67 of them by timeout); 58 proven equivalent and excluded;
42 survivors. Mutation score 98.27 % (2388 / 2430), up from 94.28 % before the tests this campaign added.**

* Without the 21 mutants that only the new *reset defines every flop* design-rule check kills (below), the
  score is 97.41 % (2367 / 2430).
* If the 58 proven-equivalent mutants were not removed, the pre-campaign suite scored 92.08 % (2291 / 2488)
  and the current one scores 95.98 % (2388 / 2488).
* All 42 survivors are listed and explained below. None of them is a functional bug the tests miss on a path
  a real host can reach. 17 are probably equivalent but unproven. 19 cannot be seen from the chip pins or
  under the documented host protocol, or are equivalent by construction. 6 are narrow cases (1-clock UART
  sample shift, reconfiguration in the middle of a frame, a byte starting a few clocks after reset,
  unspecified power-on memory contents).

### Score per module, before (suite at `e514536`, the `exp/freeze` head)

| module | mutants | compile error | killed | of which timeout | proven equivalent | survived | score |
|---|---:|---:|---:|---:|---:|---:|---:|
| `src/kairos_core.v` | 141 | 0 | 138 | 0 | 3 | 0 | 100.00 % |
| `src/kairos_engine.v` | 1197 | 0 | 1117 | 57 | 9 | 71 | 94.02 % |
| `src/kairos_imem.v` | 26 | 0 | 17 | 0 | 0 | 9 | 65.38 % |
| `src/kairos_line.v` | 511 | 0 | 472 | 0 | 29 | 10 | 97.93 % |
| `src/kairos_loader.v` | 609 | 0 | 545 | 10 | 17 | 47 | 92.06 % |
| `src/project.v` | 4 | 0 | 2 | 0 | 0 | 2 | 50.00 % |
| **total** | 2488 | 0 | 2291 | 67 | 58 | 139 | **94.28 %** |

### Score per module, after (the suite on this branch)

| module | mutants | compile error | killed | of which timeout | proven equivalent | survived | score |
|---|---:|---:|---:|---:|---:|---:|---:|
| `src/kairos_core.v` | 141 | 0 | 138 | 0 | 3 | 0 | 100.00 % |
| `src/kairos_engine.v` | 1197 | 0 | 1180 | 57 | 9 | 8 | 99.33 % |
| `src/kairos_imem.v` | 26 | 0 | 18 | 0 | 0 | 8 | 69.23 % |
| `src/kairos_line.v` | 511 | 0 | 481 | 0 | 29 | 1 | 99.79 % |
| `src/kairos_loader.v` | 609 | 0 | 568 | 10 | 17 | 24 | 95.95 % |
| `src/project.v` | 4 | 0 | 3 | 0 | 0 | 1 | 75.00 % |
| **total** | 2488 | 0 | 2388 | 67 | 58 | 42 | **98.27 %** |

"killed" includes the timeouts. A timeout is a mutant whose simulation ran past its budget, nearly all of
them the chip test waiting forever for UART output from a broken engine. Crashes (simulator exit without
results) would also count as killed; there were none. `kairos_imem.v` and `project.v` have very few mutants
(26 and 4), and their survivors are explained below. They are mostly latch-array reset values that the
documented load sequence overwrites.

## Method

### Mutants (`tools/mutate/gen_mutants.py`)

The generator is a deterministic source-level generator, not Yosys `mutate`/mcy. The cocotb benches read
internal registers by hierarchical name (engine unit, lockstep), the chip simulates the latch program memory,
and `ifdef SYNTHESIS` code is not simulated. A Yosys-written netlist would break all three. A source edit
keeps every bench unchanged, and each mutant is a readable one-token or one-statement diff.

It parses `src/kairos_{core,engine,imem,line,loader}.v` and `src/project.v`. The generated `kairos_isa.vh` is
not mutated. It applies every operator at every place it fits:

| operator | edit | mutants | killed by the old suite |
|---|---|---:|---:|
| `const` | sized literal +1 / -1 (1-bit literals flip) | 516 | 428 |
| `drop` | delete one procedural assignment (`x <= e;` / `x = e;`) | 434 | 346 |
| `stuck0` / `stuck1` | right-hand side of a continuous assignment -> all zeros / all ones | 329 + 329 | 329 + 329 |
| `logic` | binary `&`<->`\|`, `&&`<->`\|\|`, `^`->`\|` | 301 | 298 |
| `eq_ne` | `==` <-> `!=` | 154 | 152 |
| `mux_swap` | `c ? a : b` -> `c ? b : a` | 120 | 117 |
| `cond_neg` | `if (c)` -> `if (!(c))` | 107 | 106 |
| `unary_rm` | remove a unary `~` or `!` | 82 | 82 |
| `arith` | binary `+` <-> `-` | 66 | 63 |
| `rel` | `<`->`<=`, `<=`->`<`, `>`->`>=`, `>=`->`>` (comparisons only, never non-blocking `<=`) | 29 | 24 |
| `shift` | `<<` <-> `>>` | 21 | 17 |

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

The runner used 64 parallel simulations on the 128-thread workstation. The baseline run took 25.5 minutes
for 2488 mutants.

The "after" run re-ran only the 197 survivors of the baseline run. That is valid because this campaign only
added tests: it removed none and weakened none. Mutants the old suite killed are still killed (the lockstep
seed set and every existing test are unchanged). `tools/mutate/campaign.sh` re-runs everything from scratch.

### Equivalent mutants (`tools/mutate/equiv.py`)

Every survivor of the baseline run got a sequential equivalence check of original against mutant:

1. Yosys builds a miter of the mutated file's module with both copies on the same inputs, flattened
   (engine with the flop imem, core with 2 engines, loader with `CLKS_PER_BIT = 50`). Output `bad` is 1
   when any output port differs.
2. The initial state is the state after one reset clock (`sim -w`). A flop the reset leaves undefined (a
   mutant that dropped its reset assignment) gets a free initial value of its own (`write_aiger -zinit`), as
   in silicon.
3. ABC `dprove` decides the AIGER: CEC, BMC, signal correspondence, induction, interpolation and PDR, in a
   300 s budget.
4. If it is undecided, `bmc3` looks for a counterexample up to 60 clocks (300 s).

Comparing the ports of the mutated module is stricter than comparing chip pins, so **proven** means
equivalent in the chip too. Those mutants leave the denominator. **cex** means the module ports can differ;
the survivor table says whether the chip pins can. **bounded** (no counterexample, no proof) mutants stay
in the denominator. Latch-array code (the imem latch branch, `project.v`) has no common start state and was
analysed by hand (**skipped**).

Verdicts for the 197 baseline survivors: **58 proven**, 72 cex, 59 bounded, 8 skipped.

Cross-check: no model comparison, old or new, fails on any of the 58 proven mutants. 8 of them fail only the
new reset rule check (below). They drop the reset of a register that is always written before it is read
(line TX/RX state, the UART transmit shift register, the loader NAK flag). They stay counted as equivalent, not killed, so the rule check
cannot raise the score through them.

The first pass zero-initialized unreset flops. It was re-run with free initial values, and every proof held
except one mutant (#2273, dropped CRC reset). That one is no longer counted as equivalent; the new reset
rule check kills it.

## Tests added (what the survivors showed)

All new tests compare against the golden model in lockstep, except the two reset design-rule checks (marked
*rule*) and two loader timing checks. They all run in the existing CI `rtl` job (same make targets). Each
one passes on the unmutated RTL, together with the whole existing suite and `pytest tests` (261 passed).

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

## Survivors (42)

formal: the verdict of `tools/mutate/equiv.py` (cex = the *module ports* can differ; see the reason for the
chip pins).

| id | file:line | operator | original → mutant | formal | why it survives |
|---:|---|---|---|---|---|
| 924 | `kairos_engine.v:485` | const | `6'd32` → `6'd33` | bounded | *likely equivalent (unproven)*: OSR count powers up as 33 instead of 32; every user saturates at 32 or compares against a threshold <= 32. The engine miter is too big for ABC to prove it (BMC reached depth 3). |
| 1096 | `kairos_engine.v:552` | rel | `<` → `<=` | cex | *unobservable in chip*: Engine-side guard on an incoming peer push. kairos_core only asserts peer_in_push when the target has room (peer_room), so the guard is redundant. ABC's counterexample uses a peer push the core never makes. |
| 1098 | `kairos_engine.v:552` | const | `4'd4` → `4'd5` | cex | *unobservable in chip*: Engine-side guard on an incoming peer push. kairos_core only asserts peer_in_push when the target has room (peer_room), so the guard is redundant. ABC's counterexample uses a peer push the core never makes. |
| 1109 | `kairos_engine.v:558` | const | `32'd0` → `32'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1128 | `kairos_engine.v:571` | const | `32'd0` → `32'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1133 | `kairos_engine.v:578` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1137 | `kairos_engine.v:579` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: FIFO storage above the entry count (shift-in filler or reset value). It is only visible on host_rdata while rxf_empty = 1, and the loader reads host_rdata only on a pop when rxf_empty = 0. TX FIFO entries above the count are never read. |
| 1250 | `kairos_engine.v:622` | const | `17'd0` → `17'd1` | cex | *unobservable in chip*: Bit 15 of the SET value path. op_m (at most 7 bits for SET) masks it on every real pin write. It shows on pin_wv only where pin_we = 0, which the core ignores. |
| 1340 | `kairos_imem.v:47` | cond_neg | `LATCH == 0` → `!(LATCH == 0)` | cex | *alternative implementation*: Swaps the flop and latch program memories (engine unit runs flops, lockstep and chip run latches). Both implement the same memory; they differ only in power-on contents (the latch array is undefined), and no program reads an unloaded word. |
| 1341 | `kairos_imem.v:47` | eq_ne | `==` → `!=` | cex | *alternative implementation*: Swaps the flop and latch program memories (engine unit runs flops, lockstep and chip run latches). Both implement the same memory; they differ only in power-on contents (the latch array is undefined), and no program reads an unloaded word. |
| 1342 | `kairos_imem.v:51` | const | `32'd0` → `32'd1` | cex | *unspecified behaviour*: Power-on contents of the flop imem (LATCH=0, a test-only configuration). Every bench loads the whole memory first, and the shipped latch array has undefined power-on contents by design (kairos_imem.v header). |
| 1345 | `kairos_imem.v:63` | drop | `we_n    <= 1'b0;` → `;` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1346 | `kairos_imem.v:63` | const | `1'b0` → `1'b1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1347 | `kairos_imem.v:64` | drop | `waddr_n <= 6'd0;` → `;` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1348 | `kairos_imem.v:64` | const | `6'd0` → `6'd1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1352 | `kairos_imem.v:72` | const | `32'd0` → `32'd1` | skipped | *unobservable under the documented protocol*: Reset values of the latch imem write port. In the first clock after reset this can write one word (row waddr_n, data wdata_q). The host always loads programs after a reset (docs/loader-protocol.md), which overwrites it. No formal check (latch array, no common start state). |
| 1560 | `kairos_line.v:137` | const | `1'b0` → `1'b1` | cex | *needs a reconfiguration mid-reception*: Manchester RX declares sync lost one clock later (> 2p+1 instead of > 2p). This only matters if bit_period is rewritten while the receiver is in sync, which is what ABC's counterexample does. No test reconfigures mid-frame. |
| 1919 | `kairos_loader.v:93` | drop | `rx_sync <= 2'b11;` → `;` | bounded | *likely equivalent (unproven)*: rx_sync without reset: for 2 clocks after reset the receiver may see a false start bit. The mid-start-bit recheck rejects it. BMC found no difference in 60 clocks; no proof. |
| 1920 | `kairos_loader.v:93` | const | `2'b11` → `2'b10` | cex | *observable only right after reset*: rx_sync resets to 10: a one-clock false start right after reset, which the start-bit recheck filters out. ABC's counterexample (frame 1017) needs a real start bit inside that window, a few clocks after reset. No bench sends that early. |
| 1932 | `kairos_loader.v:108` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 1934 | `kairos_loader.v:108` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 1936 | `kairos_loader.v:108` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: UART receiver power-on counters: r_cnt is forced to 0 in IDLE, r_bit is set at the start bit, and r_sh is fully shifted before use. BMC found no difference in 60 clocks; the UART's depth defeats the proof. |
| 1949 | `kairos_loader.v:116` | const | `1'b0` → `1'b1` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 1956 | `kairos_loader.v:120` | const | `1'b0` → `1'b1` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 1957 | `kairos_loader.v:121` | drop | `r_bit <= 3'd0;` → `;` | bounded | *within the UART tolerance margin*: The receiver restarts its bit counter from all-ones (or keeps r_bit), which moves the sample point 1 clock (2 % of a bit). The new +/-4.5/5 % edge tests catch a 2-clock shift, not 1. No bounded counterexample either. |
| 1980 | `kairos_loader.v:150` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 1982 | `kairos_loader.v:150` | const | `1'b0` → `1'b1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 1984 | `kairos_loader.v:150` | const | `4'd0` → `4'd1` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 1998 | `kairos_loader.v:156` | drop | `t_cnt  <= {CW{1'b0}};` → `;` | bounded | *likely equivalent (unproven)*: UART transmitter power-on or start-of-byte values (t_busy, t_cnt, t_bit). They only affect a byte in flight at reset, or a value that is already 0 when idle. A response cannot be due within 10 bit times of reset, since a request takes at least 5 bytes. |
| 2264 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | cex | *unobservable in chip*: cmd or arg powers up as 1, so the loader bus shows eng = 1 or wr_addr = 1 while idle (wr_en, host_push and host_pop are 0). The core ignores the bus then. |
| 2266 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2268 | `kairos_loader.v:296` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2270 | `kairos_loader.v:296` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2272 | `kairos_loader.v:296` | const | `8'h00` → `8'h1` | cex | *unobservable in chip*: cmd or arg powers up as 1, so the loader bus shows eng = 1 or wr_addr = 1 while idle (wr_en, host_push and host_pop are 0). The core ignores the bus then. |
| 2276 | `kairos_loader.v:297` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2279 | `kairos_loader.v:297` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2281 | `kairos_loader.v:297` | const | `3'd0` → `3'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2283 | `kairos_loader.v:298` | const | `5'd0` → `5'd1` | bounded | *likely equivalent (unproven)*: Packet engine power-on values (last_cmd, len, pidx, k, rlen, rcnt, tidx). Each is assigned before its first use. last_cmd = 0x01 cannot make a packet a duplicate (seq = 0). BMC found no difference in 60 clocks. |
| 2317 | `kairos_loader.v:321` | const | `8'h00` → `8'h1` | bounded | *likely equivalent (unproven)*: 'Forget the last command' stores 0x01 instead of 0x00. A CMD byte of 0x01 has seq = 0, and seq = 0 is never treated as a duplicate, so the two values behave the same. BMC found no difference in 60 clocks; no proof. |
| 2448 | `kairos_loader.v:404` | eq_ne | `==` → `!=` | cex | *unobservable in chip*: The STATUS word is also shifted into the buffer outside EXEC while the current op is STATUS. The response reads the same word, so the bytes sent do not change. |
| 2457 | `kairos_loader.v:410` | const | `128'd0` → `128'd1` | cex | *unobservable in chip*: Response/payload buffer reset value. Every byte the response reads was written in the same packet first. |
| 2484 | `project.v:52` | arith | `-` → `+` | skipped | *equivalent (by construction)*: Padding width 4+NENG instead of 4-NENG. The concatenation is truncated to the 4-bit port, so the low bits are the same halted vector. No formal config (top level uses the latch imem). |

## Reproduce

Tools: cocotb 2.1.0 with Icarus Verilog 13.0 (as in CI), Yosys/ABC from OSS CAD Suite (Yosys 0.70+385),
Python 3.12. `OSS_CAD_SUITE` defaults to `~/opt/oss-cad-suite`.

```
export PATH=$HOME/ttsetup/venv/bin:$PATH        # cocotb 2.1, pytest; iverilog/vvp 13 on PATH
tools/mutate/campaign.sh 64 24                  # everything below, from scratch (~1 h sim + ~1.5 h formal)

# or step by step
python tools/mutate/gen_mutants.py                                          # -> mutation/mutants.json
python tools/mutate/run_mutants.py --run baseline -j 64 --tests-rev e514536 # old suite -> mutation/runs/baseline.jsonl
python tools/mutate/run_mutants.py --run final -j 64 --ids <baseline survivors>  # current suite
python tools/mutate/equiv.py --run baseline -j 24                           # -> mutation/runs/baseline.equiv.jsonl
python tools/mutate/report.py --before baseline --after final               # -> mutation/results.json + tables
python tools/mutate/run_mutants.py --ids 1474 --run scratch --keep          # one mutant, keep its sandbox
```

The mutant list depends only on the sources. `gen_mutants.py --show 1474` prints one mutant. The committed
`mutation/runs/*.jsonl` hold the per-mutant results behind every number on this page: suite, failing test,
first failure message and time. `mutation/analysis.json` holds the survivor reasons.
