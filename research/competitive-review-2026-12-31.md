# Competitive review, 2026-12-31 (day 1 of 19)

Source: refreshed digests of 21 entrants (gh API, read-only; numbers are the entrants' own claims unless a run id
is given). Baseline digests from 2026-12-30 are in `research/entrants/`. Judging: flexibility first, then
protocols shown, unique capabilities, design + verification, write-up clarity (weighted heavily).

## 1. Where the field is

| Entrant | GDS (real design) | Clock (slow corner) | Protocols | Held-out / blind trial | Formal / tested tests | Unique angle |
|---|---|---|---|---|---|---|
| Escapement | green + EQY + GDS read-back | 50 (61.8 fmax) | 107 programs / 61 protocols, FPGA vs real devices | 24 held-out, committed hash | unbounded proofs, all 53 insns by induction, 258 planted bugs | "understudy" copy takes over mid-byte |
| Vernier (conboy) | green | 60 | 45/45 held-out on RTL + FPGA, sigrok-checked | yes | ISA model proven = engine; 1359/1379 faults | 1/64-clock edges |
| Chameleon (Hardcaml) | green | 60 | sealed 37 + 927/1000 random, 10BASE-T on cable, Linux drivers on FPGA | sealed list (load/store added after opening, disclosed) | all 2^32 insn words proved, EQY | learns protocols from the wire |
| MarcosAsh (Hardcaml) | green + EQY + SDF GL in CI | 48 | 72 firmwares, 14 held-out on FPGA | beacon + sealed | 35 SBY, mutation 126/128 | on-chip timing-certificate kernel |
| Vernier (danieltyukov) | green | 60 | 115 programs, real codecs on PYNQ | drawn by lot | 1848/2190 faults, SDF GL 3 corners | 1/256-clock edges |
| Loom | green 12-16 | 45 | 186 claimed, all on SDF GL | 176 post-freeze | SBY 16, mutation 1191/1363 | hardware 10BASE-T |
| Splice | green, GL protocol suite in CI | 48 | 102 programs / 63 families | 18 beacon-drawn | SBY liveness | no CPU: state graphs |
| Buscraft | green (custom flow) | 50 | 40+ roles, Linux USB/CAN interop | 30-role post-freeze draw | EQY, no SBY | found real Linux driver bugs |
| Wirelingo | green | 50 | 96 programs | none | 288 Lean theorems, 35 SBY | hot-swap one core live |
| Rotor | green + equiv | 66.7 (+0.064 ns) | 39 programs, 190 GL replays | 6 blind + 8 held-out | mutation 93.2 %, stuck-at 83.8 %, 1.87 G GL clocks | static firmware timing checker |
| 2AMLogic, PEX, Metronome, Nuntius, Mimic, Tarang, PRISM, qong022, HERMES, Polyglot, fipe | mostly green | 33-60 | 7-54 | weak or none | varies | - |

The bar the top ten set: a real-design GDS with GL (often SDF, often EQY) in CI; 50-115 protocol programs; a
committed-hash held-out protocol trial written by fresh-context agents; per-instruction formal equivalence;
mutation scores above 90 %; FPGA or real-device runs; a browser playground; a claims-to-evidence write-up.

## 2. Where Kairos is (honest)

| Area | Kairos today | Gap vs top ten |
|---|---|---|
| GDS / precheck / GL on the real design | not yet green: run 52940870945 in flight (25 MHz, latch imem, write race fixed) | **blocking** |
| Clock | 25 MHz (engine loop 31.5 ns slow corner) | field signs off 45-66 MHz; 25 MHz is the lowest seen except 1 |
| Engines / program memory | 2 engines x 64 words (latch) | field: 2-4 engines, 256-1024 words (SRAM macros) |
| Native protocols | UART TX/RX examples; line-unit NRZI/stuffing/Manchester/CRC tested in model | **large gap**: no SPI/I2C/USB/CAN/1-Wire program at RTL or GL |
| Flexibility evidence | 34/43 unmodified pico-examples PIO programs co-simulated vs an independent PIO interpreter (model) | **unique** (nobody else runs other people's code for another chip), but model-only today |
| Held-out trial | none | gap |
| Formal | none | gap |
| Mutation / tested tests | 5 manual model mutants; ISA-shuffle test (unique) | gap |
| Lockstep | model = RTL, 1300 random multi-engine programs, every pin every clock | at par |
| FPGA / real hardware | none | gap (no board confirmed) |
| Playground / write-up | none / partial docs | gap |

## 3. What Kairos can own

1. **"Runs code written for another chip."** Unmodified RP2040/RP2350 PIO programs translated and checked clock by
   clock against an independent PIO reference, then on RTL and on the routed netlist. Extend the corpus (all of
   pico-examples, Pico-PIO-USB, community PIO libraries) and report the score. Nobody in the field has this; it
   is flexibility evidence the author did not write.
2. **Single-source ISA checked by perturbation** (`test_isa_shuffle.py`): unique, already done; surface it.
3. **A held-out trial done right:** committed hash of the protocol list before drawing, drawn from a public
   beacon, firmware written by fresh-context agents from `docs/isa.md` only, run on RTL and GL.

## 4. Plan to close the gaps (18 days left)

| Priority | Work | Needs user decision? |
|---|---|---|
| P0 | Green GDS + precheck + GL on the real design (in flight) | no |
| P0 | Native protocol library with RTL + GL tests and independent decoders: SPI ctrl/target, I2C ctrl/target, 1-Wire, WS2812, JTAG/SWD, CAN, USB-LS, Manchester | no |
| P1 | PIO corpus on RTL and GL, not just the model; widen the corpus | no |
| P1 | SBY: per-opcode engine vs spec checks; EQY RTL vs netlist; mutation campaign with score | no |
| P1 | Held-out trial (committed hash, beacon draw, fresh agents) after ISA freeze | no |
| P1 | Clock: pipeline the fetch to get back to ~50 MHz | **yes** (reverses today's 25 MHz call) |
| P2 | Program memory: larger (IHP SRAM macro or 128-word latches) | **yes** (architecture) |
| P2 | Browser playground (Pyodide, model + assembler), write-up, video | no |
