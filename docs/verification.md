# Verification status

Rule for this file: a claim is ✅ only if a named test or proof checks it and that check runs in CI.
Everything else stays ⬜ (open) or 🟡 (partly checked, with what is missing). Updated with every change that
adds or removes a check.

Last updated: 2027-01-02 (mutation campaign rerun on the final RTL).

## Chip flow (Tiny Tapeout)

| Claim | Status | Evidence |
|---|---|---|
| The 8x4 tile hardens with LibreLane 3.1.0 / PDK e73adb40 | ✅ (placeholder RTL only) | CI `gds` run 52691091357 on c86172d: 0 DRC, 0 LVS, 0 antenna errors |
| The GDS passes Tiny Tapeout precheck | ✅ (placeholder RTL only) | CI `precheck` in the same run |
| Gate-level netlist passes the cocotb test | 🟡 placeholder only | CI `gl_test`: checks the UART TX placeholder, not the engine |
| Timing closes at 25 MHz at the slow corner | 🟡 placeholder only | setup WS +14.8 ns (111 cells; says nothing about the engine) |
| The real engine hardens, passes precheck, closes 25 MHz | ⬜ | first full-chip harden started in CI |
| Gate-level test runs a real protocol program through the loader | 🟡 RTL only | `test/test.py`: loads both engines over the UART loader, both transmit UART on uo0/uo1, independent decoder; gate-level run pending the harden |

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
| Engine RTL matches the model cycle for cycle | 🟡 passes locally; CI job `rtl` added, first run pending | `test/unit/engine`: every register, FIFO and pin compared each clock; 200 random programs x 300 clocks + 2100 more seeds, 0 mismatches; flop and latch imem |
| Line unit RTL matches the model | 🟡 passes locally; CI job `rtl` added, first run pending | `test/unit/line`: 2,008,000 random clocks, 0 mismatches; CRC vs zlib/USB values |
| Loader protocol works and rejects bad packets | 🟡 passes locally; CI job `rtl` added, first run pending | `test/unit/loader`: 13 tests incl. bad CRC, resync, ±4% baud, duplicate suppression |
| Random programs: model ≡ RTL ≡ gate-level netlist | 🟡 model ≡ RTL | `test/lockstep`: 1000 two-engine + 300 three-engine random programs, every pin every clock, 0 mismatches locally; CI job `rtl` runs 200 seeds; ⬜ gate level |
| Per-opcode formal checks and timing contract (SymbiYosys) | ⬜ | planned |
| Mutation score of the RTL test suite | 🟡 measured, not a CI job | [docs/mutation.md](mutation.md): on the final RTL `e3b121f`, 2568 source mutants of all six RTL files against the CI `rtl` suites; 56 proven equivalent (ABC `dprove`) and excluded, 0 compile errors; score **98.41 %** (97.17 % without the reset-rule-only kills), up from 98.29 % before the 2 lockstep tests (and one extended reset check) this run added; all 40 survivors explained. Previous run on `exp/freeze`: 2488 mutants, 98.27 %. Reproduce: `tools/mutate/campaign.sh` |

## Real hardware

| Claim | Status | Evidence |
|---|---|---|
| Runs on an FPGA | ⬜ | no FPGA confirmed yet |
| Same tests run on the demo board (microcotb) | ⬜ | planned |
