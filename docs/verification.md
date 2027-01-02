# Verification status

Rule for this file: a claim is ✅ only if a named test or proof checks it and that check runs in CI.
Everything else stays ⬜ (open) or 🟡 (partly checked, with what is missing). Updated with every change that
adds or removes a check.

Last updated: 2027-01-02 (45 MHz sign-off, formal, census audit).

## Chip flow (Tiny Tapeout)

| Claim | Status | Evidence |
|---|---|---|
| The real design hardens with LibreLane 3.1.0 / PDK e73adb40 in the 8x4 tile | ✅ | CI `gds` run 53238902089 (26de20b, src identical to main): 0 DRC, 0 LVS, 0 antenna errors, 46.7 % utilisation; reproduced bit-exact by run 53218296670 (46c9691, comment-only difference); main e3b121f confirmation run 53254480459 green |
| Timing closes at 45 MHz at the slow corner | ✅ | same runs: fmax slow / typ / fast 45.72 / 73.12 / 110.67 MHz, 0 setup and 0 hold violations, hold WS +0.047 ns. Sign-off SDC disables only the latch D→Q arc, backed by the write interlock (proved: `formal/`, see below) |
| The GDS passes Tiny Tapeout precheck | ✅ | CI `precheck` in runs 53238902089 and 53254480459 |
| Gate-level netlist passes the chip test | ✅ (zero delay, one test) | CI `gl_test`: `test/test.py` loads both engines over the UART loader on the routed netlist, both transmit UART, decoded independently of the model. No SDF; SPI and I2C are not run at gate level |
| Random programs on the routed netlist match the RTL every clock | 🟡 measured, not a CI job | [docs/gate-level.md](gate-level.md): 220 of 220 zero-delay cases (212,866,074 clocks; pins strict plus 6460 internal nets), SDF typ 4/4 and slow 2/2 at 45 MHz (delays applied, timing checks not), 2/2 planted netlist faults caught; netlist sha256 2d4e40eb… from run 53238902089 |

## ISA, assembler, model

| Claim | Status | Evidence |
|---|---|---|
| Generated RTL constants, Python tables and docs match `isa/isa.yaml` | ✅ | `gen_isa.py --check` in CI `model` and `tests/test_isa_model.py::test_generated_files_up_to_date` |
| Every instruction encodes and decodes losslessly | ✅ | `test_encode_decode_roundtrip_random` (3000 random words) |
| The disassembler output reassembles to the same words | ✅ | `test_disassembler_roundtrip_random_words`, `test_disassembler_roundtrip_examples` |
| Out-of-range operands are rejected with a line number | ✅ | `test_field_overflow_is_rejected`, `test_assembler_errors_carry_line_numbers` |
| Instruction timing is exactly 1 + delay ticks | ✅ (model) | `test_delay_timing_is_exact`, `test_clkdiv_scales_ticks` |
| Deadline waits give exact edge spacing | ✅ (model) | `test_uart_tx_deadline_has_exact_bit_period` (every edge a multiple of 434 clocks) |
| UART TX/RX programs work | ✅ (model) | `test_uart_tx_pio_style`, `test_uart_rx`, independent decoder in the test |
| Line CRC-32 is correct | ✅ (model, register only) | `test_crc32_matches_zlib`; ⬜ CRC appended on the wire by firmware |
| USB CRC5 is correct | ✅ (model) | `test_crc5_usb_token` tied to the token bytes 0x2D 0x00 0x10 |
| NRZI + USB bit stuffing on the wire | ✅ (model) | `test_usb_style_nrzi_stuffing_on_the_wire` (independent decoder) |
| Manchester on the wire, 10BASE-T half-bit grid | ✅ (model) | `test_manchester_on_the_wire` (independent decoder) |
| CAN-style stuffing | 🟡 | `test_can_style_stuffing_loopback` checks model TX against model RX only |
| 2-flop input synchronizer latency = 2 clocks | ✅ (model) | `test_input_synchronizer_latency` |
| Pin priority, open drain, loader pin protection | ✅ (model) | `test_higher_engine_wins_pin_conflicts`, `test_open_drain_mapping`, `test_loader_pins_are_protected` |
| FIFO behaviour does not depend on engine order | ✅ (model) | `test_peer_push_does_not_depend_on_engine_order` (fails on the previous rule) |
| The test suite catches model bugs | 🟡 | 5 planted mutants all caught (manual run, 2026-12-30); ⬜ automated mutation campaign |

## RTL

| Claim | Status | Evidence |
|---|---|---|
| The ISA is really single-source (nothing hard-codes an encoding) | ✅ | `tests/test_isa_shuffle.py`: opcodes, enums and field positions randomly renumbered, everything regenerated, full suite passes; found and fixed 2 hidden hard-codings and 1 model crash |
| Engine RTL matches the model cycle for cycle | ✅ | `test/unit/engine`: every register, FIFO and pin compared each clock; 200 random programs x 300 clocks + 2100 more seeds, 0 mismatches; flop and latch imem |
| Line unit RTL matches the model | ✅ | `test/unit/line`: 2,008,000 random clocks, 0 mismatches; CRC vs zlib/USB values |
| Loader protocol works and rejects bad packets | ✅ | `test/unit/loader`: 13 tests incl. bad CRC, resync, ±4% baud, duplicate suppression |
| Random programs: model ≡ RTL ≡ gate-level netlist | ✅ model ≡ RTL; 🟡 gate level measured locally (see chip flow) | `test/lockstep`: 1000 two-engine + 300 three-engine random programs, every pin every clock, 0 mismatches locally; CI job `rtl` runs 200 seeds; ⬜ gate level |
| Per-opcode formal checks and timing contract (SymbiYosys) | 🟡 proved locally, not a CI job | [docs/formal.md](formal.md): on the unmodified RTL e3b121f, 35 of 36 properties proved unbounded (k-induction), 1 bounded (loader UART RX, depth 64): every opcode, delay/clkdiv/WAITT timing, write interlock, both imem types, loader CRC/commit, line-unit encoders. 12/12 planted RTL bugs give counterexamples. Limits in the doc. Reproduce: `python3 formal/run_all.py` (about 5 min) |
| Mutation score of the RTL test suite | 🟡 measured, not a CI job | [docs/mutation.md](mutation.md): on the final RTL `e3b121f`, 2568 source mutants of all six RTL files against the CI `rtl` suites; 56 proven equivalent (ABC `dprove`) and excluded, 0 compile errors; score **98.41 %** (97.17 % without the reset-rule-only kills), up from 98.29 % before the 2 lockstep tests (and one extended reset check) this run added; all 40 survivors explained. Previous run on `exp/freeze`: 2488 mutants, 98.27 %. Reproduce: `tools/mutate/campaign.sh` |

## PIO census (third-party programs)

| Claim | Status | Evidence |
|---|---|---|
| Public PIO programs translate unmodified | 🟡 measured, not a CI job | `tools/census_audit.py`: 6294 of 7321 valid programs (86.0 %) by normalized text; 5760 of 6749 (85.3 %) by machine code. Instruction-level only: see the real-time row |
| Translated programs behave like PIO clock for clock | 🟡 measured, not a CI job | same script: 4426 of 7321 (60.5 %) match the reference with observable activity and every instruction retired; 91.6 % of instructions retired overall. The reference `tools/pio_ref.py` is ours and has not been checked against silicon (kit: branch exp/pico-check) |
| The co-simulation catches translator bugs | 🟡 measured, not a CI job | `tools/census_mutants.py`: 11/11 planted translator bugs caught; 1761 of 1782 programs whose behaviour a bug changes are flagged |
| Translated programs meet their intended speed at 45 MHz | 🟡 measured, mostly unknown | `tools/census_realtime.py`: intended rate known for 1116 of 6294; of those 300 meet it (1 % rate error, timing preserved), 265 need more than 45 MHz, 467 fail on the integer divider |
| Every translated census program runs on the RTL as on the model | 🟡 measured, not a CI job | `pio_census.py rtl --all` on the final RTL (src = main fc5e44d, latch imem): 6294 of 6294 programs, 3000 clocks each, RTL equals the model every clock (`census/rtl_all.json`, 7319 s) |

## Real hardware

| Claim | Status | Evidence |
|---|---|---|
| Runs on an FPGA | ⬜ | no FPGA confirmed yet |
| Same tests run on the demo board (microcotb) | ⬜ | planned |
