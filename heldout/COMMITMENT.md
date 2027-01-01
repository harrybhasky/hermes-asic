# Held-out protocol trial: commitment

Committed on 2027-01-01, before the ISA freeze and before the draw.

## What is fixed by this commit

- **Pool:** `heldout/POOL.md`, 30 protocols, SHA-256 `cac83563ae8912a46b499a7ee8027788910fa0089c278b54b26ce444e5eaf404`.
- **Randomness:** drand quicknet (League of Entropy), chain hash
  `52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971`, **round 35434612**, emitted at
  2027-01-05 00:00:00 UTC. Nobody, including us, can know its value before then.
- **Draw:** `heldout/draw.py`: 10 protocols, the ones with the smallest SHA-256(randomness ‖ ":" ‖ id).
  Anyone can rerun it: `python heldout/draw.py`.

## Rules for the trial

1. The ISA is frozen at the git tag `isa-freeze` (planned 2027-01-04), before the draw. The firmware targets
   that ISA. Any later RTL change is listed in the results with its effect on the trial.
2. Each protocol is written by a fresh AI session on a separate machine (the author's Mac) with no repo
   history. It may read only `docs/isa.md`, `docs/loader-protocol.md`, `docs/info.md` and this directory, and
   run `tools/kasm.py` and `tools/kairos/model.py` as black boxes. It logs every file it opened in
   `heldout/<id>/ACCESS_LOG.md`.
3. Each protocol is checked by a decoder or peer written from the protocol's public specification, not from
   Kairos code.
4. **Every drawn protocol is reported**: pass, partial or fail, the number of attempts, and every ISA limit
   hit. No protocol is dropped or replaced after the draw.
5. Passing programs are then replayed on the RTL (lockstep) and on the gate-level netlist of the submitted
   design.
