# Formal findings

RTL commit checked: e3b121f (src/ and isa/ unmodified; `formal/run_all.py` records this in results.json).

## RTL bugs

None found. Every property in `formal/results.json` passes on the unmodified RTL. No counterexample trace
points at the RTL.

## Observations (not bugs; behaviour matches the golden model and docs)

- **CAN-style stuffing with stuff_len = 1.** The model says the stuff bit "restarts the run and is never itself
  checked". With `stuff_mode = 1` and `stuff_len = 1` a stuff bit and the following data bit can therefore be
  equal, so the wire can carry 2 identical bits in a row. For `stuff_len >= 2` (CAN uses 5) the wire never
  carries more than `stuff_len` identical bits, and in mode 0 (USB/HDLC) never more than `stuff_len` ones
  (`line/stuff`). The `stuff_len = 1` case in mode 1 has no real protocol, so this is only a note for docs/isa.md.
- **Configuration timing is an assumption.** The line encoder/stuffing proofs assume the program writes line
  configuration while TX is idle and sets the stuffing rule before the first bit after a reset or line_reset,
  as docs/isa.md asks. A CFG write in the middle of a bit is not covered.

## Harness bugs found on the way (fixed in formal/, listed so the history is honest)

- `connect -set` without `-nounset` silently cut harness wires that were also used in continuous assigns,
  which left spec inputs free and produced a false counterexample. All bind scripts use `connect -nounset -set`.
- Several first-try k-induction failures were unreachable states (for example a 6-bit delay monitor holding
  33, a loader WRITE with a length of 3). They were fixed by adding strengthening assertions, which are
  proved as part of the same task, never by assuming them.
