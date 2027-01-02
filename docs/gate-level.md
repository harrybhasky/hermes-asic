# Gate-level verification

Tiny Tapeout's CI runs one zero-delay cocotb test on the routed netlist (`test/test.py` with `GATES=yes`).
`gl/` adds a differential test that is much stronger. The routed netlist and the RTL top run side by side in
one Icarus simulation and get identical top-level stimulus. Random multi-engine programs are loaded through
the real loader UART and then run under random pad input and random host traffic. The bench compares the two
sides on every clock.

All numbers are in [`gl/results.json`](../gl/results.json). `gl/lockstep/summarize.py` rebuilds that file
from the run artifacts (`gl/lockstep/runs/*/cases.json`, `runs/mutants/summary.json`,
`gl/tt_gl_test/results.xml`). The numbers are never typed in by hand.

## What is simulated

- **Netlist:** `gl/netlist/tt_um_harrybhasky_kairos.v.gz` is the final LibreLane netlist from CI run
  53238902089 (commit 26de20b; `src/` there is byte-identical to main e3b121f). It is the same file as
  `nl/tt_um_harrybhasky_kairos.nl.v` and the `tt_um_harrybhasky_kairos.v` that TT's gl_test uses. Its sha256
  (uncompressed) is `2d4e40eb80e1c62c53ee60425b1ab93ec3513d8bc691c0ca5be72028670789fa`.
- **Cell models:** `sg13cmos5l_stdcell.v` and `sg13cmos5l_udp.v` from `$PDK_ROOT/ihp-sg13cmos5l`. They are
  compiled with the defines TT uses (`-DGL_TEST -DFUNCTIONAL -DSIM`, no `USE_POWER_PINS`). The simulator is
  Icarus 13.0.
- **RTL:** `src/*.v`. `src/project.v` is copied into `gl/lockstep/build/` with its module renamed to
  `rtl_tt_um_harrybhasky_kairos`, so the netlist keeps the real name. `src/` itself is never modified.

## One case (seed N)

`gl/lockstep/gen_case.py` drives only the chip's ports (`rst_n`, `ui_in`, `uio_in`, with `ena = 1`):

1. **Reset:** `rst_n` is held low for a few clocks, then the host sends STATUS.
2. **Load, over the loader UART:** the UART runs on `ui_in[3]` at 90 clocks per bit, the real divider. There is
   no test-mode shortcut. Each engine gets the random program from `tools/kairos/fuzz.py gen_program` (the
   same programs as `fuzz.gen_case(N)`). Each program is zero-filled to all 64 imem words, so no latch is left
   uninitialised. The chip does not reset its imem, and the RTL lockstep zero-fills it. Next come cfg0..3 with
   enable cleared, a CTRL soft reset, and then cfg1 with enable for each engine. This is the same order as
   `test/test.py`. Each packet waits for the whole response (stop-and-wait).
3. **Run:** random host packets for at least 60 000 clocks (`--run-cycles`). The last packet and its response
   run past that, so the run phase averaged 68 905 clocks. Packets are PUSH of 1-4 words, POP of 1-4 words,
   STATUS, and about 5% POPs with a corrupted CRC.

Throughout, `ui_in[7:4,2:0]` and `uio_in` toggle at random. Inputs change 1 ps after a rising edge, the way a
synchronous driver such as the loader or test.py does. A case is 958 683-982 512 clocks, of which about 898 700
are loading.

## What is compared, on every clock (sampled 21 ns after each rising edge)

- **`uo_out`, `uio_out`, `uio_oe`:** strict `!==`. Any difference fails, and so does any X or Z on the
  netlist side.
- **6460 internal nets:** these are all the named nets the netlist kept from the RTL (`gl/lockstep/gen_probes.py`).
  They include the PCs, X/Y/ISR/OSR, FIFO words and counts, line-unit state, loader registers, engine config,
  and all 4096 imem latch bits `mem[r][b]`. A probe fails when both sides are known (0 or 1) and differ. X on
  one side is tolerated for registers that have no reset. In the cases checked, all 6460 probes were known
  at the end of the case (`known_at_end` in each `sim.out`).
  - Excluded: clock-tree nets (`clknet_*`), the clock-gated latch enables `row_en`, and `loader.r_st` /
    `loader.p_st`. Synthesis re-encoded those two FSMs one-hot under the old names.
- **Loader responses:** the bench decodes the TX pin. The runner checks that there is exactly one response per
  packet, with the right op and an allowed code (WRITE/CTRL/STATUS must be OK). This shows that the programs
  really were loaded and started. Without it, a bench in which both sides were dead would also "match".

**Sensitivity check:** `gl/lockstep/mutation_check.py` inverts the D pin of one imem latch (mutant A) and of
one loader flop (mutant B) in a copy of the netlist. The bench must then fail: mutant A must be caught by the
probes and mutant B on the pins. See `gl/lockstep/runs/mutants/summary.json`.

## Results (from `gl/results.json`)

| | Cases | Pass | Clocks compared |
|---|---|---|---|
| Zero-delay, seeds 0-219, 2 engines | 220 | 220 | 212 866 074 |
| SDF typ (nom_typ_1p20V_25C), seeds 0-3, 45 MHz | 4 | 4 | 3 875 351 |
| SDF slow (nom_slow_1p08V_125C), seeds 0-1, 45 MHz | 2 | 2 | 1 935 715 |
| TT `test/test.py` on the same netlist (local rerun) | 1 | 1 | |
| Mutants (must be detected) | 2 | 2 detected | |

The bench found no RTL-vs-netlist mismatch on any pin or probe in any case. In every zero-delay case all
6460 probes were known at the end, and all 9390 host packets got the expected response.

## Rerun

```
cd gl/lockstep
make build                         # 3 s
make run SEEDS=0-219 JOBS=110      # zero-delay; writes runs/zd/{results.xml,cases.json} and ../results.json
make one SEED=17 VCD=1             # one case with stimulus, RX log and VCD kept under runs/zd/seed17/
python mutation_check.py           # the two mutants must fail
python summarize.py                # rebuild ../results.json from runs/ (run_gl_lockstep.py also does this)
cd ../tt_gl_test && make           # TT's own test/test.py on the same netlist (results.xml)
```

**Cost:** about 1 M clocks per case, almost all of it spent simulating the netlist.
- On a quiet machine, a 4-case pilot took 870-942 s per case (about 1 k clocks/s per core).
- Under load the time grows sharply. The 220-case run used `JOBS=110` on a 64-core / 128-thread machine
  shared with other jobs. Each case then took up to 19 658 s, and the whole run took 24 533 s (6.8 h) of
  wall time (`zero_delay.wall_s`). For about 2 h of that run, a helper kept only 64 of the 110 processes
  runnable (SIGSTOP/SIGCONT), so some per-case times include pauses. Aggregate throughput was about the same with 64 and with 110 running
  jobs, so the simulation appears to be memory-bound.
- `make one SEED=n` reproduces a single case in about 15 minutes on an idle core.

## Limits

- **Zero-delay only for the counted cases.** This is functional equivalence, not timing. Timing is covered
  by the STA signoff in the LibreLane run. See the SDF section below for what Icarus could and could not do.
- **Coverage is random, not exhaustive.** This is not a formal equivalence check. Loading dominates each case,
  so each case runs its programs for about 60-80 k clocks (68 905 on average) with only a few host packets.
- **Loader RX:** `ui_in[3]` carries only well-formed frames, plus deliberate bad-CRC frames. Random framing
  noise on the loader line is not generated.
- **Internal probes** are only as good as the names synthesis kept. Outputs and the response check do not
  depend on names.

## SDF-annotated simulation

Icarus 13 can annotate this netlist, with two caveats.

1. **Escaped instance names crash Icarus.** The SDF reader aborts (`vpi_scan` assertion) on escaped instance
   names. The netlist has 1280 of them: the 128 explicit latch row-gate AND cells and the CTS buffers on their
   outputs. `gl/lockstep/fix_sdf.py` renames exactly those instances, consistently, in a copy of the netlist
   and of the SDF. No cell, net, pin or delay changes. After that, annotation completes. The only SDF messages
   are about the header VOLTAGE/PROCESS triples and about TIMINGCHECK.
2. **No timing checks.** Icarus does not support SDF `TIMINGCHECK` entries, so the 6349 setup, hold,
   recovery, removal and width checks are ignored. An SDF run therefore shows that the netlist still computes
   the same thing with the annotated IOPATH and INTERCONNECT delays at a 22.222 ns clock, including the latch
   imem's clock-gated write path. It does not check setup or hold margins: that is STA's job.

**Setup for SDF runs:**
- Inputs change 5 ns after the rising edge; outputs and probes are compared 21.5 ns after it.
- Annotation takes roughly 45-70 minutes of CPU per process, because Icarus's lookup on this flat
  35 635-instance netlist is slow. Each case then took 12 009-13 264 s (3.3-3.7 h) of wall time.
- That is why only 4 typ and 2 slow cases were run. The fast corner was not run.

**Evidence that the delays are applied:** `gl/lockstep/sdf_check/` holds the time from the rising clock edge
to the toggle of the netlist flop `core.g_eng[0].u_eng.now[0]`. It is 0.000 ns without SDF, and
1.509/1.589 ns (fall/rise) with the typ SDF and 2.359/2.449 ns with the slow SDF (`delay_zd.txt`,
`delay_typ.txt`, `delay_slow.txt`; built and run as described in `sdf_check/delay_probe.v`).

```
make build-sdf CORNER=typ           # also CORNER=slow / fast
python run_gl_lockstep.py --sdf typ --seeds 0-3 --jobs 4
```

The top-level `"sdf"` in results.json stays `false`, because the 220 counted cases are zero-delay. The SDF
results are under `sdf_corner_results`.
