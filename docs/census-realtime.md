# PIO census: can the translated programs run at their intended rate on Kairos at 45 MHz?

Tier A (docs/pio-census.md) asks whether a program's *instructions* translate. This page asks a different
question: when the program runs on Kairos, can it run at the *PIO clock rate its author intended*?

```
python tools/census_realtime.py --fetch    # download host code (resumable, cached; network, read-only)
python tools/census_realtime.py            # classify from the cache -> census/realtime.json + tables
python tools/census_realtime.py --check    # also print the 30-program hand-check sample (seed 20270102)
```

## Result (census/realtime.json; input `git show HEAD:census/results.json` at 73d5a83, because the working copy has no `coverage`)

The analysis runs in about 27 s from the cache. The first `--fetch` took about 50 min.

Unique valid programs: 7,321. Translated (Tier A ok): 6,294. Columns are the rate-error threshold T.

| bucket | T=0.5 % | T=1 % | T=2 % |
|---|---:|---:|---:|
| **meets** (rate ok, translation timing-preserving) | 296 | 300 | 320 |
| meets-rate, timing changed by translation | 51 | 52 | 57 |
| fails-too-fast (f_pio > 45 MHz) | 265 | 265 | 265 |
| fails-divider (integer-divider error > T) | 471 | 467 | 442 |
| values disagree (several resolved values, different buckets) | 33 | 32 | 32 |
| *subtotal: f_pio resolved* | *1,116* | *1,116* | *1,116* |
| default-div-1 (inferred), f_sys known: fails-too-fast | 147 | 147 | 147 |
| default-div-1 (inferred) + assumed-default-sysclk | 472 | 472 | 472 |
| assumed-default-sysclk | 808 | 808 | 808 |
| unknown-sysclk-ambiguous | 237 | 237 | 237 |
| unknown-runtime-parameter | 795 | 795 | 795 |
| unknown-expression | 96 | 96 | 96 |
| unknown-no-divider-found | 2,623 | 2,623 | 2,623 |
| unknown-fetch-failed | 0 | 0 | 0 |
| fails: pins (Tier A) | 707 | 707 | 707 |
| not translated (other Tier A failure) | 320 | 320 | 320 |
| **total** | 7,321 | 7,321 | 7,321 |

- **f_pio fully known** (a single value, with f_sys found or not needed): **1,050** programs. Another 66 have
  several values (in the resolved subtotal).
- Of the 2,623 `unknown-no-divider-found`, 1,403 are in the two generated-variant repos
  (scrapcomputing/MCEBlaster calibrates its divider at run time through a generated include; Tor1121/mimic
  drives a Python emulator). In 1,318 of them the repo's fetch bound was hit.
- **Assumed f_sys group** (1,280 = 808 + 472), at T=1 %:
  - if f_sys = 125 MHz: meets 150, timing-changed 33, too fast 833, divider 211, disagree 53;
  - if f_sys = 150 MHz: meets 156, timing-changed 37, too fast 853, divider 180, disagree 54;
  - chip determined for 683 (rp2040 480, rp2350 203): meets 92, too fast 433, divider 102.
  - 66 of the 1,280 are Arduino projects (`.ino` or platformio `framework = arduino`), whose core picks its
    own f_sys. The SDK default may not apply to them.
  - The other thresholds are in the script output.
- **f_pio needed by the 265 known too-fast programs:**

  | f_pio band | programs |
  |---|---:|
  | (45, 50] MHz | 24 |
  | (50, 62.5] MHz | 11 |
  | (62.5, 100] MHz | 50 |
  | (100, 125] MHz | 48 |
  | (125, 133] MHz | 10 |
  | (133, 150] MHz | 23 |
  | (150, 200] MHz | 24 |
  | > 200 MHz (overclocked f_sys, divider 1) | 82 |

- **Weighted by occurrences** (21,482), at T=1 %:

  | bucket | occurrences |
  |---|---:|
  | meets | 720 |
  | timing-changed | 150 |
  | too fast | 572 |
  | divider | 2,570 |
  | disagree | 42 |
  | default-div-1 too fast | 212 |
  | default-div-1 + assumed | 2,029 |
  | assumed | 2,329 |
  | sysclk-ambiguous | 399 |
  | runtime | 3,776 |
  | expression | 340 |
  | no-divider | 5,853 |
  | pins | 1,531 |
  | other Tier A | 959 |

- **Machine-code dedup** (6,749 mc_key groups over the valid programs; a group counts as `meets` only if every
  member does), at T=1 %:

  | bucket | groups |
  |---|---:|
  | meets | 252 |
  | timing-changed | 40 |
  | too fast | 248 |
  | divider | 355 |
  | mixed | 155 |
  | disagree | 29 |
  | default-div-1 too fast | 136 |
  | default-div-1 + assumed | 426 |
  | assumed | 715 |
  | sysclk-ambiguous | 220 |
  | runtime | 640 |
  | expression | 81 |
  | no-divider | 2,466 |
  | pins | 680 |
  | not translated | 306 |

- **Fetch:**
  - 1,983 repo@commit, 1,983 trees and 1,983 commit dates fetched, 0 failures;
  - 3 trees truncated by the API;
  - 54,950 files (462 MB) downloaded, 0 download failures, 256 files skipped as over 400 kB;
  - bound hit in 967 repos (953 on files, 14 on bytes).

**What this says about our claims.** "86 % translate unmodified" is about instructions only. Where the
intended rate could be resolved (1,116 programs), only 300 (27 %) meet it within 1 % with
timing-preserving translations, and 265 (24 %) need more than 45 MHz. Another 147 run at an overclocked f_sys
with the default divider, which is also too fast. Many integer-divider failures are WS2812-style
800 kHz x 10 = 8 MHz programs. The nearest Kairos rate, 7.5 MHz, is 6.25 % off. WS2812 itself may tolerate
that, but this analysis does not judge tolerance.


## Rules

- **Kairos rate.** Kairos runs one instruction per clock at f_K = 45,000,000 Hz. Each engine has a 16-bit
  integer divider (docs/isa.md `cfg2[15:0]`: "engine ticks every clkdiv clocks (0 and 1 both mean every
  clock)"). So the reachable rates are 45 MHz / D for D = 1..65535. There is no fractional divider.
- **Intended PIO rate f_pio.** On RP2040/RP2350 the rate is f_sys / div. If the host code computes div from a
  target (`clock_get_hz(clk_sys) / (freq * cycles)`), f_pio follows from the expression and does not depend on
  f_sys. The script tests this directly: it evaluates every divider expression under f_sys = 125 MHz and
  under f_sys = 150 MHz. If both give the same f_pio, f_sys is "not needed". Otherwise f_sys must be found.
  C semantics are kept: integer division truncates, and a value stored in an integer variable or passed to an
  integer parameter is truncated. The RP2040 16.8 fractional quantisation of div is **not** modelled.
- **Buckets** (one per program, per threshold T = 0.5 %, 1 %, 2 %, reported side by side):
  - `meets`: f_pio <= 45 MHz, the nearest Kairos divider (floor or ceil of 45 MHz / f_pio, whichever has the
    lower error) gives |45 MHz / D - f_pio| / f_pio <= T, and Tier A says the translation preserves timing
    (`tier_a.timing_preserved`).
  - `meets-rate, timing changed by translation`: same rate test, but the translation changes timing.
  - `fails-too-fast`: f_pio > 45 MHz.
  - `fails-divider`: f_pio <= 45 MHz but the integer-divider error is above T. This includes rates below
    45 MHz / 65535 = 686.7 Hz.
  - `values disagree`: the program has several resolved f_pio values (several call sites or several
    dividers) and they fall into different buckets.
  - `default-div-1: ...`: **an inference, reported separately and never merged.** No clkdiv call, `freq=`
    or `.clock_div` is found for the program. An init function is found that takes
    `<name>_program_get_default_config()` and reaches `pio_sm_init()`, directly or through one helper. No
    fetched file that names the program, and not the .pio file itself, contains the text `clkdiv`,
    `clock_divisor`, `freq=` or `frequency=`. The SDK's `pio_get_default_sm_config()` sets clkdiv 1, so
    f_pio = f_sys.
  - `assumed-default-sysclk`: the divider is known, but f_pio depends on f_sys and no f_sys setting is found
    in scope. These programs are classified under **both** 125 MHz and 150 MHz, in a separate table. When the
    chip can be determined, the chip's default is shown as a third column. The SDK defaults are in pico-sdk
    2.3.1 (commit 079c6f3): `src/rp2040/hardware_regs/include/hardware/platform_defs.h:89`
    (`#define SYS_CLK_HZ _u(125000000)`) and `src/rp2350/hardware_regs/include/hardware/platform_defs.h:123`
    (`#define SYS_CLK_HZ _u(150000000)`). The copies are cached under
    `~/hermes-exp/census-data/host/_pico-sdk-2.3.1/`. With `PICO_USE_FASTEST_SUPPORTED_CLOCK=1`, RP2040 uses
    200 MHz (line 87).
  - `unknown-sysclk-ambiguous`: the f_sys settings in scope disagree, or one of them cannot be resolved (for
    example a runtime argument or `clock_configure(clk_sys, ...)`). This bucket was added: the brief's list
    had no place for it.
  - `unknown-runtime-parameter`: a divider expression depends on something that is not a compile-time
    constant in the fetched files. Examples: a struct member, an array element, a function call, a parameter
    with no call site, a variable assigned more than once, or a `?:`.
  - `unknown-expression`: the expression cannot be parsed or is invalid (for example a divider below 1). This
    bucket was also added.
  - `unknown-no-divider-found`, `unknown-fetch-failed`: nothing was associated with the program. For
    `unknown-fetch-failed`, the repo's tree could not be fetched (deleted, renamed or private) and the .pio
    itself had no answer.
  - `fails: pins` (Tier A pin-limit failures, copied from results.json, not recomputed) and
    `not translated (other Tier A failure)`, so that every valid program is counted.
- **Conservatism.** If *any* divider site associated with a program is unresolved, the program is unknown,
  even if other sites resolved. No value is ever filled in by default. The one exception is the labelled
  `default-div-1` inference above, which rests on the SDK default.

## Where a divider comes from

1. The .pio file: a `.clock_div` directive inside the program's own `.program` section, and the
   `% c-sdk { }` blocks.
2. Host code in the same repo at the commit recorded in the manifest (the representative occurrence,
   `rep`). Recognised calls: `sm_config_set_clkdiv`, `sm_config_set_clkdiv_int_frac(8)`, `pio_sm_set_clkdiv`,
   `pio_sm_set_clkdiv_int_frac(8)` (int 0 = 65536), MicroPython `rp2.StateMachine(..., freq=N)` (no `freq` =
   system clock), CircuitPython `rp2pio.StateMachine(prog, frequency=N)`, and rp2040-hal
   `.clock_divisor_fixed_point(i, f)` / `.clock_divisor(x)`. Embassy, TinyGo and Zig dividers are not
   recognised.
3. **Association with a program.** A C/C++ site belongs to program N when its enclosing function names
   `N_program...`, or when it is called (one level) from a function that does. An `sm_config_set_clkdiv(&c, ...)`
   is dropped when `c` is assigned from a *different* program's `_get_default_config`. Python and Rust sites
   belong to N when the file names `stem.pio` or `select_program("N")`.
4. **Resolving identifiers.** The resolver tries, in order:
   - a single plain assignment earlier in the same function (rejected if modified later);
   - a function parameter, resolved through every call site in the fetched files (all of them; differing
     values give "values disagree"), recursively up to depth 5;
   - `#define`, `const`/`constexpr`/`static` globals, `enum` values, Python module constants, Rust
     `const`/`static`, and `NAME=value` in CMakeLists.txt / platformio.ini. The same file is tried first,
     then every fetched file.
   - `clock_get_hz(clk_sys)`, `SYS_CLK_HZ/KHZ/MHZ`, `F_CPU`, `rp2040.f_cpu()`, `machine.freq()` and
     `frequency_count_khz(CLOCKS_FC0_SRC_VALUE_CLK_SYS)` stand for f_sys.

   Each record in census/realtime.json lists each site's file, line and text, the association reason, and
   the resolution chain (file:line of every definition used).
5. **f_sys.** The script looks for `set_sys_clock_khz/hz/pll/48mhz`, `#define SYS_CLK_*`, build-file
   `SYS_CLK_*=`, `PICO_USE_FASTEST_SUPPORTED_CLOCK`, platformio `board_build.f_cpu`, `machine.freq(N)` and
   `clock_configure(clk_sys, ...)` (which counts as unresolvable). It searches only these *scope* files: the
   .pio file, fetched files that name the program, files in the .pio's directory and its parent, and build
   files at the repo root, in that directory and in its parent. A setting elsewhere in the repo (for example
   another example project) is not used. An expression that only restates the default (`SYS_CLK_KHZ`) is
   not counted as a setting.
6. **Chip**, used only for the chip-specific column of the assumed group:
   - RP2350 if the .pio has `.pio_version 1`, or if build files set `PICO_PLATFORM rp2350*`, `PICO_BOARD pico2*`
     or a platformio `board` containing `pico2`/`rp2350`;
   - RP2040 if build files set `PICO_PLATFORM rp2040`, `PICO_BOARD pico|pico_w` or platformio
     `board = pico|rpipico|rpipicow`, **or** if the commit date (GitHub git-commits API) is before 2024-08-08,
     the pico-sdk 2.0.0 release that first supported RP2350 publicly;
   - undetermined if the evidence conflicts or is absent.

## Which files are fetched

For each repo@commit of a representative occurrence, the script makes one `gh api repos/R/git/trees/C?recursive=1`
call and one `repos/R/git/commits/C` call (for the date). It then downloads files from
raw.githubusercontent.com at that commit, with User-Agent `census-fetch/1.0`.

**Candidates:** `.c .cpp .cc .cxx .h .hpp .hh .ino .py .rs .zig .go .ts`, CMakeLists.txt and platformio.ini.
They are taken in this priority order, over all representative .pio files of the repo:
1. the .pio's directory;
2. root build files;
3. subdirectories of the .pio's directory, up to 3 levels deep;
4. the parent directory;
5. files whose name contains the program name or the .pio stem;
6. the remaining files, nearest directory first (by the length of the common directory prefix).

Selection version 2. Version 1 had no subdirectory step and put `main.*`/build files before step 6. The
hand-check found a case where that missed the host code (see below).

**Bounds:** 40 files or 2 MB per repo. Files over 400 kB are skipped. A content search of files that were
not downloaded is not possible, so "files that mention the program" means fetched files that do. Everything
is cached under `~/hermes-exp/census-data/host/<owner>/<repo>/<commit>/` (tree.json, commit.json,
fetch.json with the per-file status and `bound_hit`, and `f/<path>`). A rerun of `--fetch` resumes.
Downloaded files are only read as text. Nothing is executed, built or imported, and no third-party file is
edited.

## Limits

- Only the representative occurrence's repo is read. Other occurrences of the same program (`occurrences`)
  may use other dividers. The occurrence-weighted table repeats the representative's bucket.
- The parser is regex and brace based, not a C preprocessor. `#if` branches other than `#if 0` are all
  visible, and conflicting `#define`s become "values disagree" or unknown.
- The intended rate is the one the code computes. An author's tolerance, and whether a program can be
  re-timed with different delays, are not considered.
- The Kairos rate test is per engine. It does not check whether programs that must share one divider can.

## Hand-check

A deterministic sample of 30 translated programs (`random.Random(20270102).sample` over the records sorted by
key; `--check` prints it). For each one, the cited file and line were read by hand.

| # | program (repo) | script output | checked | verdict |
|---|---|---|---|---|
| 0 | trigger_wave (mdombro/wavespace) | runtime: `clkdiv` reassigned | discrete-pdm-capture/main.c:216-219 (`if (clkdiv < 1.0f) clkdiv = 1.0f`) | right |
| 1 | read (iolo/a2pico) | default-div-1, f_sys 200 MHz | a2pico2.c:105 `set_sys_clock_khz(200000,...)`, no clkdiv | right |
| 2 | pps_capture (richardjkendall/rp2040-1588) | default-div-1, assumed | all 21 candidates fetched, grandmaster/gps.c:169, no clkdiv/set_sys_clock | right |
| 3 | pio_uart_rx (AESilky/ack-ack) | first run: runtime, "`pio_uart_rx_BIT_CLK_MULT` undefined" | uart.pio:15 `.define PUBLIC BIT_CLK_MULT 20`; sensbank.c:395/441/651 | **wrong**: `PUBLIC` is upper case. The fix then resolved only one baud, because a caller filter dropped sensbank.c:395 (115200). Both fixed; now 192 kHz and 2.304 MHz, "values disagree". |
| 4 | invert (dltdojo/rp2350-yi26) | first run: no divider found | host code in the subdirectory shell/, which was not fetched | **wrong** (file selection). Fixed: subdirectories are fetched. shell/shell.c:50-53 writes PIO registers directly (no CLKDIV write), which is not recognised, so it is still unknown. |
| 5,16,17,22,25,29 | 6 x scrapcomputing/MCEBlaster | no divider found | firmware/src/TTLReader.cpp:49 `sm_config_set_clkdiv_int_frac(&Conf, ClkDivInt, ClkDivFrac)`, program chosen via a generated `*_config_cpp` include, divider calibrated at run time | right (unknown) |
| 6 | bridgeDriverPWM (HughEPotts) | default-div-1, assumed | .pio init without clkdiv; bridgeDriverPWM.cpp:46 | right |
| 7 | i2s_exdf_b (BambooMaster/pico-i2s-pio) | no divider associated | i2s_core.c:332-341 runtime `sample_rate_hz` in `i2s_change_clock()` | right (unknown) |
| 8 | bus_send (makeo/PicoLoader) | default-div-1, 200 MHz | picoloader/picoloader.c:9, dvd_drv.c:173 | right |
| 9 | clock (dshadoff/PC_Engine_RP2040_Projects) | default-div-1, assumed | PCEMouse/src/main.c:332, no clkdiv/set_sys_clock | right |
| 10 | generator_slowbit (Gand46/PicoLibSDK...) | no divider associated | FREQGEN/src/main.cpp:798 `PioSetClkdiv(..., (10000/freq)*256)` (PicoLibSDK, runtime) | right (unknown) |
| 11 | st506_wrrm (kuba2k2/pico506) | default-div-1, 200 MHz | src/pico506.c:6 | right |
| 12 | jtag_transfer (richardklingler/rpjtag) | runtime `jtag_requested_tck_hz()` | fw/src/dap_jtag_io.c:106-108 | right |
| 13 | spi_cpha0_cs (alexanderlindquis/...) | div 1, assumed | SPIPIO.pio `int clkdiv` param; TFTMaster.c:120 passes 1 | right |
| 14 | covox (picovox) | 576 kHz | devices/covox.c:28, config.h:4 `SAMPLE_RATE 96000` | right |
| 15 | fluxin_capture (aotta/X68KFDPi2W) | 48 MHz, too fast | X68KFDPi2W.ino:1241-1242 `2 * FLUXIN_COUNT_HZ`, :207 24 MHz | right |
| 18 | integrity (Tor1121/mimic) | no divider (bound hit) | same-dir driver.py (fetched by hand) line 43 `cfg.set_clkdiv_int_frac(1)`: a Python emulator API | right (unknown; not a real-time target) |
| 19 | customrx (ChaturVasireddy/hydrophones) | div 1, assumed; chip rp2350 | TDOA/customrx.pio:33, TDOA/CMakeLists.txt:26 `PICO_BOARD pico2` | right |
| 20 | ws2815_parallel (Jaremekgw/...) | 20 MHz | ws2815.pio:13-15 T=6+6+13, both call sites pass 800000 | right |
| 21 | quadrature_encoder (jedld/...) | runtime (`sm_hz` branches) | quadrature_encoder.pio:104-113 | right |
| 23 | bus_read_deluxe (MZPico) | div 1 at 180 MHz | src/bus_io.pio:179, src/device.cpp:57/595 | right |
| 24 | ws2812 (brandonbraun653/HollyJolly) | 8.333 MHz | src/ws2812.cpp:151: all-integer `clock_get_hz/(800'000*10)` truncates to 15 (125 MHz) or 18 (150 MHz), giving 8.333 MHz either way | right |
| 26 | fcppu_r (impact-soft/fc-pico) | default-div-1, assumed | sys/rp_system.cpp:86-99, no clkdiv/set_sys_clock | right |
| 27 | acsi_first (atarijookie/cosmo2ex) | 50 MHz, too fast | ce_pico_hdd/acsi_first.pio:55 | right |
| 28 | i2s_left_in (illia63/CAM---proj) | 24.576 MHz | pico2w_audio_monitor_2.c:519-520, :77 | right |

**Errors: 2 of 30 on the first run** (#3, #4). Both were systematic and are fixed:
- `.define` matching is now case-insensitive;
- the file selection now includes subdirectories (selection version 2);
- call sites of a wrapper are no longer filtered by caller.

These fixes are in the numbers above. The other 28 matched the source. 9 of them are "unknown" outcomes
whose true divider is a run-time value or lives in code the rules do not read (generated includes,
PicoLibSDK, a Python emulator). Those are correct under the rules but show the limits of the method.
