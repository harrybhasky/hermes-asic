# Formal verification (SymbiYosys)

All proofs run on the frozen RTL in `src/` (commit recorded in `formal/results.json`), read unmodified. The
numbers below come from `formal/results.json`, which `formal/run_all.py` writes from the sby status files.

## How to rerun

```
python3 formal/run_all.py              # every .sby, all tasks in parallel; writes formal/results.json
python3 formal/mutants/run_mutants.py  # mutation check; writes formal/mutants/results.json
pytest tests/test_formal_results.py    # schema/consistency of results.json
```

Tools: OSS CAD Suite `sby` (SymbiYosys), yosys, solvers bitwuzla (engine) and yices (the rest).

## Results (from formal/results.json and formal/mutants/results.json)

- 35 of 36 properties PASS in prove mode (unbounded); 1 PASS as a bounded check
  (bmc, depth 64: `loader/uart_rx`); none fail. 5 of 5 cover tasks reached (vacuity guards, not counted).
- Tool: SymbiYosys v0.70-9-g79fc9ed / bitwuzla, yices. RTL commit: `e3b121f3a9d6dffbbb21f3921c3029890b2031c6` (src/ and isa/ unchanged: True).
- Full rerun wall time, last run: 280.9 s on a shared 128-thread machine under heavy load; the slowest task
  was `imem/row` (280 s). Per-task wall/CPU seconds are in results.json.
- Mutation check: 12 of 12 planted bugs caught with a counterexample trace.
- RTL bugs found: none (formal/FINDINGS.md).

## What is proved

"Proved" means sby PASS in `prove` mode (k-induction: unbounded, all reachable states). One bounded check is
marked `bmc` with its depth. Cover tasks only show the properties are not vacuous; they are not counted.

| Area | Tasks | Mode | What the property says |
|---|---|---|---|
| Per-opcode semantics | `engine/op_<name>` for all 16 opcodes, `engine/undef` (opcodes 16-31) | prove | From any state and any instruction word with that opcode (all fields free), one clock later PC, X, Y, ISR/OSR and their shift counts, T, P, LT/EQ/TO, the return register, delay, issued, halted and both FIFOs (count and every live entry, including concurrent host push/pop and peer push) equal a reference next-state function written from `tools/kairos/model.py`; in the same clock the pin value/direction writes (OUT/SET/MOV, side-set, line TX with their priorities), IRQ set/clear, peer push and the line-unit requests (OUT LINE bits in wire order, IN LINE pop, CFG, MOV CRC) are exactly as the model says, and unrelated state is unchanged. |
| Idle clocks | `engine/idle` | prove | A clock that executes nothing (delay countdown, clkdiv, halted, disabled) changes no architectural state except the delay count and host-side FIFO traffic, and retires nothing. |
| Ports, soft reset, config | `engine/outs`, `engine/sreset` | prove | FIFO status ports and the host read port; soft reset restores every engine register and empties both FIFOs; loader writes to 64..67 write cfg0..3 and nothing else changes them. |
| Invariants | `engine/inv` | prove (from reset) | `pc_oh == 1 << pc`; shift counts <= 32; FIFO counts <= 4; line TX/RX queues <= 32 bits. |
| Timing contract | `engine/timing` | prove | Nothing retires during a delay, on a non-tick clock or while stalled; after a retire with delay d the next instruction issues on exactly the (d+1)-th tick; an active engine ticks exactly every clkdiv clocks; a waiting WAITT releases exactly in the clock where NOW == T and changes neither T nor PC while it waits. |
| Fetch + write interlock | `engine/fetch` | prove (from reset) | Every imem row equals a reference memory that takes loader writes only while cfg1.enable = 0 and only in row wr_addr; while the engine is enabled no row changes; the executed word is imem[pc]. This backs the 45 MHz sign-off exception (latch D->Q arcs are not functional paths). |
| Program memory (flop) | `imem/row`, `imem/lock`, `imem/read` | prove | A write lands in row waddr only and only when wlock = 0; wlock = 1 leaves every row unchanged; the one-hot read port returns exactly the selected row. |
| Program memory (latch, on chip) | `imem_latch/latch` | prove, multiclock | The latch array (`LATCH = 1`) in half-cycle steps: a write in clock k is readable from clock k+1, in row waddr only; writes with wlock = 1 change nothing; rows never change otherwise. |
| Differential line output | `engine/comp` | prove | Whenever line TX drives, line_out gets the level and line_comp exactly its complement, at line priority. |
| Loader CRC | `loader/crc` | prove | The loader's CRC register equals an independent bit-serial CRC-16/CCITT-FALSE over the packet bytes; the reference gives the standard check value 0x29B1 for "123456789". |
| Loader commit | `loader/commit` | prove | A packet with a bad CRC never writes, pushes, pops or soft-resets: every core-bus action happens in P_EXEC, which is entered only after a body whose CRC residue is 0; WRITE addresses stay in 0..67. |
| Loader FSM | `loader/fsm` | prove | No stuck states, as bounded steps: valid encodings only; at most 2^TO_BITS clocks between bytes inside a packet, then back to P_HUNT; P_EXEC handles at most 4 words; P_RESP sends at most 22 bytes then returns to P_HUNT; a UART byte takes 10 bit times. |
| UART | `loader/uart_tx` (prove), `loader/uart_rx` (bmc) | | TX: idle high, start 0, 8 data bits LSB first, stop 1, each exactly CLKS_PER_BIT clocks. RX: a well-formed frame of any byte, starting at any of 16 offsets, is received once, exactly, without framing error (bounded: depth 64 covers all 16 offsets). |
| Line unit | `line/queues`, `line/encode`, `line/stuff` | prove | Queues never exceed 32 bits and status outputs agree with them; every bit is driven for exactly `period` clocks with the NRZ/NRZI/Manchester/Manchester-inv level rule of the model; TX stuffing never lets more than stuff_len ones (mode 0) or identical bits (mode 1, stuff_len >= 2) onto the wire. |

## How

- **Binding without touching src/.** Open-source yosys has no SV `bind` and no hierarchical references. Each
  harness declares wires `e_*`; after `flatten`, `connect -nounset -set e_x u_eng.x_q` (scripts generated by
  `formal/gen_bind.py`) drives them from the internal nets. The packet-level loader tasks use `cutpoint` on the
  UART receiver outputs, so the packet engine sees any byte stream (an over-approximation, sound for safety).
- **Per-opcode checks** follow the riscv-formal pattern: one task per opcode, the fetched word and all state
  free, one-clock relation checked against an independent reference written from the Python golden model.
- **Mutation check** (`formal/mutants/`): one obvious bug is planted in a copy of the RTL (never in src/) and
  the relevant tasks are rerun; a mutant counts as killed only on a real FAIL with a counterexample trace.
  Results are in `formal/mutants/results.json`.

## Assumptions and limits (read these before quoting the numbers)

- **Engine proofs use the flop program memory (`IMEM_LATCH = 0`).** The chip uses the latch array. The latch
  array is proved separately (`imem_latch/latch`, multiclock, zero-delay latches, the behavioural AND in place
  of the `sg13cmos5l_and2_1` cell that is only instantiated under `SYNTHESIS`); the latch engine itself is
  covered by the lockstep and gate-level simulations, not by these proofs.
- **Assume-guarantee.** The 1-step engine tasks assume `rst_n = 1` and the invariants of `engine/inv` (which is
  proved from reset). They do not assume reachability otherwise: all other state, memory contents and inputs
  are free. As a consequence a bug that only breaks an invariant shows up in `engine/inv`, not in the per-op task.
- **One engine.** The engine is checked alone with free neighbours: pins, IRQ flags, `now`, peer room and peer
  pushes are arbitrary inputs. The core (pin arbitration between engines, the synchronizer, open-drain mapping,
  `now`) has no proof here; it is covered by lockstep simulation.
- **Line unit.** The engine tasks treat line-unit outputs as free inputs; `line/*` proves TX framing, coding,
  stuffing and queue bounds, assuming the engine's contract (no push beyond tx_room, no pop beyond rx_count) and
  that configuration is written while TX is idle. RX decoding (DPLL) and the CRC LFSR of the line unit are not
  proved.
- **Loader.** Proved with CLKS_PER_BIT = 4 and TO_BITS = 4 (the chip uses 90 and 17); the packet logic does not
  depend on these except through the counter widths. Response payload contents and duplicate suppression are
  not proved. `loader/uart_rx` is bounded (bmc), not a full proof.
- **The reference is ours.** The next-state function in `formal/engine/engine_fv.sv` was written by hand from
  `tools/kairos/model.py`; a mistake shared by the model reading and the RTL would not be caught. The mutation
  check shows the properties do reject planted bugs.
