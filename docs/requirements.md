# Requirements checklist

Every rule from the Jane Street competition post/FAQ (`research/competition.md`) and the Tiny Tapeout flow
(`research/toolflow-precheck-pdk.md`), with how it is checked. **Auto** rows are enforced by
`tests/test_requirements.py`, which runs in the CI `model` workflow on every push.

Status: ✅ met and checked · 🟡 partly met / pending a run · ⬜ not done yet.
Last updated: 2026-12-30.

## Competition rules

| # | Requirement | How checked | Status |
|---|---|---|---|
| C1 | IHP SG13CMOS5L via Tiny Tapeout, template `ttihp-verilog-template` | Auto: workflows pinned to `@ttihp27a`, `pdk: ihp-sg13cmos5l` | ✅ |
| C2 | `tiles: "8x4"` (maximum) | Auto | ✅ |
| C3 | Open source; repo public at submission | Auto: Apache-2.0 `LICENSE`; repo is public (GitHub API, 2026-12-30) | ✅ |
| C4 | General-purpose, reprogrammable after fabrication: protocols live in firmware | Design: 2 programmable engines loaded over UART at run time; `test/test.py` loads programs into both engines through the loader | ✅ |
| C5 | ISA can read pins, write pins, count cycles and keep precise timing | `docs/isa.md` (IN/WAIT, OUT/SET/side-set, delay + WAITT deadline on a 32-bit timestamp); timing tests in `tests/test_isa_model.py` | ✅ |
| C6 | Baseline protocols UART, SPI, I2C demonstrated | Auto (UART required; SPI/I2C xfail until merged) | 🟡 UART ✅, SPI/I2C being written |
| C7 | Stretch: USB-LS, 10BASE-T (others: JTAG, SWD, PS/2, CAN) | Line-unit protocol agent | ⬜ in progress |
| C8 | Deadline 2027-01-18 23:59 AoE | Schedule in `research/architecture-proposal.md` §10 | 🟡 on track |
| C9 | Sign up / submission form (emailed to the sign-up list) | **Manual — the author must confirm they have the form** | ⬜ unknown |
| C10 | Unique project name | HERMES was taken; project renamed Kairos (`top_module tt_um_harrybhasky_kairos`). The GitHub repo is still called `hermes-asic-janestreet` — renaming it is optional but recommended before submission | 🟡 |

## Submission contents ("a public repo containing …")

| # | Deliverable | Where | Status |
|---|---|---|---|
| D1 | RTL | `src/*.v` (Auto: present, listed in `info.yaml` and `test/Makefile`) | ✅ |
| D2 | Tests | `tests/` (pytest), `test/unit/*`, `test/lockstep`, `test/test.py` (CI `model`, `rtl`, `test`) | ✅ |
| D3 | Passing GDS from the TT flow (real design) | CI `gds` on the full chip | 🟡 placeholder passed (run 52691091357); full-chip run in progress |
| D4 | Passing precheck (real design) | CI `precheck` | 🟡 placeholder passed; full chip pending |
| D5 | Gate-level simulation (strongly recommended) | CI `gl_test` runs `test/test.py` (loader + two engines) on the netlist | 🟡 pending the full-chip harden |
| D6 | Architecture document | `research/architecture-proposal.md`, `docs/rtl-interfaces.md`, write-up in progress (`docs/writeup/`) | 🟡 |
| D7 | ISA document | `docs/isa.md` (generated from `isa/isa.yaml`) | ✅ |
| D8 | Assembler / toolchain | `tools/kasm.py`, `tools/kairos/disasm.py`, `tools/host/kairos_host.py`, `tools/host/load_rp2350.py` | ✅ (board script untested on hardware) |
| D9 | Example programs | `examples/` (Auto: all assemble) | ✅ |
| D10 | Verification write-up | `docs/verification.md` now; full chapter in `docs/writeup/` | 🟡 |
| D11 | Describe own verification tools and AI tools used | AI-use chapter in the write-up | ⬜ being drafted |
| D12 | Video (optional) | — | ⬜ optional |

## Tiny Tapeout flow rules

| # | Rule | How checked | Status |
|---|---|---|---|
| T1 | `info.yaml` v6 fields: title/author/description/language, integer `clock_hz`, full 24-pin pinout | Auto | ✅ |
| T2 | Top module `tt_um_<github>_…`, defined in `src/project.v`, unique names for every module | Auto (`kairos_` prefix) | ✅ |
| T3 | `docs/info.md` with How it works / How to test / External hardware; images < 512 kB each, < 1 MB total | Auto | ✅ |
| T4 | No `initial`; every flop has an async reset (IHP has no flop without reset); latches only where intended | Auto (heuristic: clocked blocks must use `negedge rst_n`; latches only in `kairos_imem`) | ✅ |
| T5 | No clock-gating cells (`lgcp`/`slgcp` are excluded by the PDK flow) | Auto | ✅ |
| T6 | Routing Metal1–4 only, pins/power per template DEF, KLayout DRC clean, LVS clean | CI `gds` + `precheck` | 🟡 full chip pending |
| T7 | GitHub Actions job under 6 h (otherwise harden locally + `custom_gds@ttihp27a`) | CI run time | 🟡 placeholder took 54 min; full chip pending |
| T8 | `uio_oe` active high; all outputs driven | `src/kairos_core.v`, chip test checks `uio_oe == 0` after reset | ✅ |
| T9 | Design loses state when deselected → program must be reloadable by script | Loader + `tools/host/load_rp2350.py` | ✅ (board run pending) |
| T10 | Clock target: 45 MHz (22.222 ns) signed off at the slow corner (25 MHz until 2027-01-01; exp/f1 flow repair + exp/f2 engine restructuring + latch-aware sign-off SDC `src/kairos_signoff.sdc`) | CI `gds` slack at `nom_slow_1p08V_125C`: run 53218296670 fmax 45.72 MHz slow (gds, precheck, gl_test green) | ✅ |

## What still has to happen before submission

1. Full-chip `gds`, `precheck`, `gl_test` green in CI (D3–D5, T6, T7, T10).
2. SPI and I2C programs merged and tested (C6), stretch protocols as far as they go (C7).
3. Write-up finished, including verification and AI-use chapters (D6, D10, D11).
4. **Author actions:** confirm the submission form (C9); decide whether to rename the GitHub repo away from "hermes" (C10).
