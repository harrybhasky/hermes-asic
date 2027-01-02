# PIO census: how many public PIO programs run on Kairos unmodified

We collected every `.pio` file that GitHub code search returns and pushed each distinct program through three
checks. Tier A: `tools/pio2kairos.py` translates it. Tier B: the translation behaves like the original under
random stimulus. Tier C: the existing protocol-checked corpus. Every failure has a category.

Reproduce (the data directory holds the third-party sources; the repo holds only the manifest and results):

```
export PATH=$HOME/ttsetup/venv/bin:$PATH
python tools/pio_census.py fetch       # rebuild ~/hermes-exp/census-data/blobs from census/manifest.jsonl
python tools/pio_census.py evaluate    # Tier A + Tier B -> census/results.json (about 1 min on 120 cores)
python tools/pio_census.py report
python tools/pio_census.py rtl         # 30-program stratified sample through RTL lockstep
```

`evaluate` needs the official pioasm. The default path is `~/hermes-exp/toolsrc/pico-sdk/tools/pioasm/build/pioasm`; set `PIOASM=` to use another.
Build it from pico-sdk 2.3.1 `tools/pioasm` with
`cmake -DPIOASM_VERSION_STRING=2.3.1 .. && make`. `collect` re-runs the GitHub search. It needs `gh` and
issues read-only requests only. Its result depends on the day it runs. The census below was collected on
2027-01-01.

## 1. Headline

**86.0% of the distinct, valid public PIO programs found on GitHub translate to Kairos unmodified:
6,294 of 7,321.** Weighted by how often each program occurs, the figure is 88.4% (18,992 of 21,482
occurrences).

**78.7% (5,762 of 7,321) also pass the Tier B differential check.** On all four random-stimulus seeds, each
one either matched the reference clock for clock (5,485) or matched with the documented one-time autopull
offset (277). That is 91.5% of the translatable programs.

What these numbers do and do not say:
- **"Valid"** means the official pioasm 2.3.1 assembles the program (section 3).
- **"Translates"** means pio2kairos maps every instruction and the result fits in the 64-word program memory.
  This uses a default pin layout on Kairos's 22 usable pins and SM settings read from the file. It is not the
  author's board.
- **Tier B** compares against `tools/pio_ref.py`, which is our own interpreter, running pioasm's machine
  code. It is not silicon. See section 7.
- **Two repositories hold 1,469 of the 7,321 programs.** They are generated variant sets:
  scrapcomputing/MCEBlaster (914 programs) and Tor1121/mimic (555). Without them, Tier A is **83.4%**
  (4,882 of 5,852) and Tier B exact or one-time offset is 4,362.
- **Per repository**, the mean fraction of programs that translate is 88.5% over 4,837 repositories. In 3,785
  of them, every program translates.

## 2. Tiers

| Tier | What is checked | Result |
|---|---|---|
| Collected | raw files / unique files / repos | 14,230 / 7,355 / 4,930 |
| Programs | occurrences / unique / valid (pioasm accepts) | 22,266 / 7,689 / 7,321 |
| **A** translatable, fits 64 words | pio2kairos maps every instruction | **6,294 / 7,321 = 86.0%** (88.4% weighted) |
| A at 128 words | same, with 128 words of program memory | 6,294: no change. The largest translation is 33 words. |
| A, translator claims cycle-exact timing | no `timing` or `expanded` mapping | 5,573 |
| **B** exact, all 4 seeds | pins + pindirs + IRQ + RX FIFO equal every clock | **5,485** |
| B one-time offset, all 4 seeds | equal, except Kairos is 1-2 clocks ahead from one OUT on (autopull start-up stall) | 277 |
| B exact or one-time offset | | **5,762 = 91.5% of A, 78.7% of valid** (73.8% weighted) |
| B, steady-feed seeds only | the two seeds that keep the TX FIFO full and the RX FIFO empty | 6,122 / 6,294 |
| **C** curated corpus | hand-written C-side setup, device models, protocol checks (docs/pio-compatibility.md) | 35 / 43 translate; 34 co-simulate and match. Unchanged by this work; the `pio_corpus.py` output is byte-identical before and after. |
| RTL | kairos_core RTL vs the model, in lockstep | 30 / 30 of a stratified sample pass, and 6,294 / 6,294 of all translatable programs; see section 6 |

Unique by machine code instead of text: there are 6,749 distinct valid programs (pioasm hex, wrap, origin and
side-set config), and 5,763 of them translate (85.4%).

## 3. Failure histograms

### Not valid pioasm (368 unique programs, 784 occurrences; not counted in the denominators above)

| Category | Programs |
|---|---|
| pioasm: syntax error | 203 |
| pioasm: semantic/range error (e.g. non-optional side-set missing, value out of range, jump beyond the end) | 83 |
| pioasm: unknown directive (another assembler's dialect, e.g. `.set_execctrl`, `.pin`) | 55 |
| pioasm: needs PIO-version-1 features it rejects in this file | 15 |
| pioasm: undefined symbol | 12 |

Notes on this category:
- A file that pioasm rejects counts all of its programs as invalid.
- pioasm is run with `-v 0`, then with `-v 1` if that fails.

### Tier A failures (1,027 of 7,321 valid programs)

| Category | Unique | Weighted | What it is |
|---|---|---|---|
| **pin limit** | **707** | 1,531 | The program needs more contiguous pins than Kairos has (details below). |
| MOV ... STATUS | 142 | 324 | Kairos STATUS is a bit field; it has no "FIFO level < N" all-ones compare (ISA gap, compat doc rec. 6) |
| RP2350-only feature | 75 | 186 | `irq prev/next`, `mov rxfifo[]` (no second PIO block, no FIFO random access) |
| OUT EXEC | 57 | 309 | execute data as an instruction (compat doc rec. 2) |
| MOV EXEC | 17 | 41 | same, from a register |
| translator: parse error / exception / unrecognised operand | 13 | 29 | See below |
| `.word` | 5 | 59 | raw PIO machine code has no Kairos meaning |
| side-set wider than 4 pins | 5 | 5 | Kairos drives at most 4 side-set pins |
| computed jump + start address/init not at 0, or relies on 5-bit PC truncation | 5 | 5 | compat doc rec. 1 and 6 |
| clock divider > 65535 | 1 | 1 | Kairos divider is 16 bits |

Breakdown of the pin limit:
- 419 programs have an IN group of 9 or more pins. Kairos can read at most 8 contiguous inputs (uio0-7);
  ui3 is the loader RX pin, so it breaks the ui run.
- 204 programs have an OUT group of 13 or more pins. At most 12 contiguous pins are drivable (uio0-7, uo0-3);
  uo4 is the loader TX pin.
- 84 programs have groups that fit one at a time but not together.
- These are mostly parallel buses: ROM/RAM/bus emulators, 16-bit LCD/VGA, logic analysers.
- Group widths come from the `% c-sdk` pin counts where they are literals. Otherwise they come from the
  widest `in/out pins, n`. Only `in pins, n` makes an IN group contiguous; `wait pin k` needs only pin k.

Breakdown of the translator errors (13 programs):
- 8 are test files of assemblers or simulators that exercise edge syntax.
- 3 use a label before its definition inside an expression the translator evaluates eagerly (`.define`,
  `.origin st`).
- 1 uses `in status`.
- 1 (modem/bus.pio) was not investigated.

### Tier B outcomes (6,294 translatable programs)

| Class | Unique | Weighted |
|---|---|---|
| exact on all 4 seeds | 5,485 | 13,636 |
| one-time offset: Kairos 1-2 clocks ahead from one OUT on. The translator flagged autopull timing; this is the documented start-up stall. | 277 | 2,221 |
| matches on steady-feed seeds; differs only with TX underrun or RX backpressure. The translator flagged autopull; this is the documented stall, repeated at every underrun. | 265 | 2,117 |
| matches on steady-feed seeds; differs under starvation/backpressure in a program with FIFO join (PIO 8-deep, Kairos 4-deep) | 89 | 251 |
| mismatch, program has a translator-flagged timing difference (`!osre` expansion, PULL with autopull, autopull) | 79 | 612 |
| mismatch in a program with FIFO join (a joined-away FIFO exists on Kairos, e.g. RX pushes into a TX-joined SM) | 21 | 27 |
| mismatch in a program that reads uo or loader pins through a wide pin read (`mov x, pins`). Kairos returns uo levels unsynchronised, and pin 12 idles high; by design. | 50 | 70 |
| mismatch after random TX data sent an OUT/MOV PC outside the loaded program. Unloaded memory differs by construction. | 28 | 58 |
| **mismatch, not explained by any flagged difference** | **0** | 0 |
| timeouts / reference or model errors | 0 | 0 |

No mismatch is left unexplained. The last one was DjokiTheKing/MyVGA_lib `rgb_x4_1bpp_4x`:
- Its source writes `side 0 [9]` without a `.side_set`.
- pioasm encodes that as delay 25: with no `.side_set` its side-set state is "optional", so it sets the enable
  bit, bit 12, which an SM with side-set count 0 reads as delay bit 4.
- pio2kairos used to drop the side value and keep delay 9. It now emits what the SM runs (delay | 16, no pin
  effect) and notes it in the translation report. `rgb_x4_1bpp_4x` is now exact on all 4 seeds.
- The same fix moved kysilv/z80-rp2350b-zx-compatible `VRAM_VGA154` from "mismatch, translator-flagged timing"
  to "matches on steady-feed seeds" (autopull underruns only). Four other valid programs contain `side` without
  `.side_set` (`ADC_SCLK_gen`, `PhaseSwapLag`, `netmon_hdlc`, `rgb`); their Tier A/B results did not change.

What "explained" means: the classes above the last row are assigned by rules, not proven per program.
- The rule is "the translator flagged this kind of difference, and the mismatch pattern fits it". For example,
  autopull plus matching on the steady seeds is put down to underruns.
- Only a handful of the 79 "flagged" mismatches were inspected by hand; the rest are not proven one by
  one.

688 translatable programs showed no activity at all in any seed: no pin change, no IRQ change, no RX word.
Typical reasons are waiting for an IRQ from another SM, or a count loop longer than 3,000 clocks. Their
match is vacuous. Of the 5,762 exact or one-time-offset programs, 5,073 showed activity.

## 4. Method

### Collection (`collect`)

**Search.**
- The query is `extension:pio` through the code-search REST API, read-only, with the `gh` token.
- One query returns at most 1,000 results, so the size range 0..400000 bytes is bisected until each range
  reports at most 800. `total_count` is an estimate, so each range is paged until a short page comes back.
- No range hit the 1,000 cap.
- This gave 17,137 result items and 14,466 unique (repo, path, commit) triples. GitHub reported
  `total_count` = 13,616 for the whole query.

**Download.**
- Each file is fetched raw from `raw.githubusercontent.com/<repo>/<commit>/<path>` at the commit the index
  holds. No repository is cloned.
- 14,399 downloads succeeded and 67 failed.
- 169 files have no `.program` line (not pioasm) and are dropped. That leaves 14,230 manifest rows.

**Licenses.** The SPDX id of each repository comes from GraphQL `licenseInfo`:

| License | Rows |
|---|---|
| none | 6,545 |
| MIT | 2,556 |
| GPL-2.0 | 1,365 |
| GPL-3.0 | 1,360 |
| NOASSERTION | 798 |
| Apache-2.0 | 760 |
| BSD-3-Clause | 460 |
| other | remainder |

**Storage.**
- Sources are stored by sha256 under `~/hermes-exp/census-data/blobs`.
- `census/manifest.jsonl` has one row per file: repo, commit, path, license, sha256, size, fork.
- `census/collect_stats.json` has the counts.
- No collected code is executed. Files are read as text by pioasm (official tool), the translator and the
  census parser.

**Limits of the collection.**
- Code search indexes only default branches and skips most forks: the manifest has 0 fork rows.
- It also skips files over 384 KB and repositories it has not indexed.
- No other source was added, so GitLab, Codeberg, archives and SDK tarballs are not covered.

### Deduplication

- **Unique files:** identical sha256.
- **Unique programs:** each `.program` section is normalised as follows:
  - comments (`//`, `;`, multi-line `/* */`), `%`-blocks and blank lines removed
  - whitespace collapsed
  - the `.program NAME` line removed, so renamed copies merge
  - lines before the first `.program` (global `.define`s) prepended

  The key is the sha256 of the result.
- **Representative:** each unique program is evaluated once, from its first occurrence in (repo, path) order.
  That occurrence's `% c-sdk` block supplies the setup.
- **Headline percentages** are over unique programs. "Weighted" counts every (file row, program) occurrence.

### Tier A: translation with a default setup

A `.pio` file does not say which pins or shift settings the C code uses. The census derives them
(`derive_setup`):

1. **Pin groups used**, from the instructions:
   - IN offsets from `in pins, n`, `wait pin k` and `mov x, pins`
   - OUT width from `out pins|pindirs, n` and `mov pins`
   - SET width from the largest `set pins` value
   - side-set width from `.side_set`
   - `jmp pin` / `wait jmppin`
   - each absolute `wait gpio N`
   - A group written as pindirs needs bidirectional pins.
2. **Literal settings from `% c-sdk`**, read as text:
   - out/set pin counts
   - `sm_config_set_{out,in}_shift` (direction, autopull/push, threshold)
   - FIFO join
   - `sm_config_set_mov_status`
   - the start label in `pio_sm_init(..., offset + <prog>_offset_<label>, ...)`

   How the block is read:
   - Only calls on the variable that holds `<prog>_program_get_default_config()` count, and only functions
     that name this program.
   - Comments and `#if 0` blocks are stripped first.
   - When a block follows the last program of a file, its functions are matched to programs by name.
3. **Groups that share a base expression in `% c-sdk`** (e.g. `in_pins(pin)`, `jmp_pin(pin)`, or `pin` and
   `pin + 1`) are placed together. Everything else is placed apart, greedily and largest first, on Kairos's
   22 usable pins:
   - uio0-7: bidirectional
   - uo0-3 and uo5-7: output-only
   - ui0-2 and ui4-7: input-only
   - Outputs prefer uo, inputs prefer ui.
   - If the related layout does not fit, all groups are placed separately. If that fails too, the program is
     a pin limit.
4. **Defaults:**
   - shift right, no autopull/push, thresholds 32
   - clkdiv 1, or the integer-rounded `.clock_div` (pio_version 1)
   - start at the program origin
   - no `pio_sm_exec` init, no initial pin levels, no GPIO inversions, no sync bypass

   Nothing is read from the project's other C files.

The translation must pass the Kairos assembler and fit in 64 words. The Tier A category is the first
translator `unsupported` reason that matches a rule in `TIER_A_RULES`.

### Tier B: differential co-simulation without protocol knowledge

**The two sides.**
- **Reference:** `pio_ref.py` executes **pioasm's machine code** for the program, not pio_ref's own
  assembler. It uses the same default setup and the PIO sync and priority rules.
- **Kairos:** the translation runs on the Kairos model.

**Board wiring.** Absolute `wait gpio N` is rewired to the Kairos pin the layout chose. This is done in the
translator through `SmSetup.gpio_map`, and in the reference machine code by editing the WAIT index field.

**Stimulus.** Four seeds run per program, 3,000 clocks each. The stimulus is the same on both sides and
deterministic per (program, seed):

| Seed | Input toggle probability / clock | TX push | RX pop | TX words |
|---|---|---|---|---|
| fast-inputs | 0.5 | every clock | every clock | random 32-bit |
| slow-inputs | 0.05 | every clock | every clock | small (1-8 random bits) |
| starved | 0.01 | p = 0.02 | p = 0.02 | random 32-bit |
| mixed | 0.2 | p = 0.2 | p = 0.3 | half small, half 32-bit |

- Inputs are driven only on the pins of the IN, JMP and GPIO groups, and only while the chip leaves them
  undriven.
- IRQ flags that the program waits on get random sets. Flags it raises with `irq wait` get random clears.
  This stands in for other SMs and the CPU.

**What is compared.** Every clock, the same signals as `pio_cosim.py`:
- `(output enable, level)` of the 15 usable uio/uo pins. Both parts are compared, so a level hidden behind
  oe = 0 still counts.
- the 8 IRQ flags
- the sequence of (clock, RX word) host pops

**Alignment.** The reference is enabled at the clock where the Kairos prologue ends.

**Classification of each seed:**
- **exact:** equal on every clock.
- **offset:** Kairos is d clocks ahead (d = 1 or 2) from one clock t0 on, and equal before t0.
  - Kairos is re-run on stimulus shifted by d from t0, so that it meets the same world d clocks early.
  - t0 is searched in the 8 clocks before the first difference.
  - Only programs whose translation is flagged for autopull are tried.
  - This is the datasheet's "an OUT on an empty OSR stalls one cycle" at start-up (compat doc §3). Repeated
    underruns give several stall points, which this check does not accept.
- **mismatch:** anything else. The first differing clock and signal are recorded.

A program's class combines its four seeds (section 3). Each program has a 600 s wall-clock limit; none hit
it.

### Reference-assembler cross-check (`refasm`)

Tier B runs pioasm's machine code, so it does not depend on pio_ref's own assembler. That assembler is still
checked against pioasm, because Tier C and `pio_cosim.py` use it. `python tools/pio_census.py refasm` assembles
every valid program with both and compares: the 16-bit words, wrap, wrap target, origin, side-set config and
`usedGPIORanges`. `evaluate` records the same check per program (`ref_asm_agrees`).

| | agree | differ | pio_ref raised |
|---|---|---|---|
| before, Tier B programs only (as first reported) | 4,545 | 19 | 1,730 |
| after, Tier B programs | 6,294 | 0 | 0 |
| after, all 7,321 valid programs | 7,321 | 0 | 0 |

The 19 differences had two root causes:
- **16: RP2350 `wait gpio N` with N ≥ 32.** pioasm's JSON output puts bit 5 of N in a 17th bit
  (`0x12000` for `wait 0 gpio 32`). The C header stores only 16 bits, and the SDK loader rebases the index
  for GPIOBASE = 16. pio_ref's 16-bit word was already right. **Comparison quirk, not a pio_ref bug.** The
  check now masks the JSON value to 16 bits and compares `usedGPIORanges` instead, which pio_ref now reports.
- **3: `side N` in a program without `.side_set`** (`rgb_x4_1bpp_4x`, `VRAM_VGA154`, `netmon_hdlc`).
  pioasm's side-set state defaults to "optional", so it ORs in the enable bit, bit 12. With no side-set
  configured, the SM reads that bit as delay bit 4, so the instruction runs 16 cycles longer. **A pioasm quirk
  that pio_ref now matches**, because it is what runs on real chips. pio2kairos now translates it the same way
  (delay | 16, no side-set), which removed the one unexplained Tier B mismatch and `VRAM_VGA154`'s flagged
  mismatch (section 3). `netmon_hdlc` was already exact.

The 1,730 "None" were programs where pio_ref's old subset parser raised, so no comparison was made. Each is
counted once, by the first construct that failed:

| Construct the old parser lacked | Programs |
|---|---|
| operands without a comma (`set y 2`, `in pins 1`) | 1,344 |
| `/* */` comments | 254 |
| a tab after the mnemonic | 39 |
| RP2350 syntax: `wait jmppin`, `irq prev/next`, `mov rxfifo[]`, `in status` | 26 |
| blanks in `x != y` | 20 |
| symbolic WAIT polarity (`wait LOW pin 0`) | 19 |
| `sideset` / `side_set` / `.side_set n optional` spellings, `jmp, target` | 13 |
| eager expression evaluation (an unused operator divided by zero or shifted by a negative count) | 11 |
| upper-case mnemonics or `.PROGRAM` | 4 |

The valid programs outside Tier B also had empty programs and `.define`s that use a symbol defined later.

pio_ref's assembler is now a transcription of pioasm's lexer, grammar and encoder (pico-sdk 2.3.1
`lexer.ll`, `parser.yy`, `pio_assembler.cpp`). It still shares no code with the translator. One difference
could have been silent and was fixed too: operator precedence. In pioasm, `& | ^` bind tightest and `::`
binds loosest; the old evaluator used C's order (no census program hit it). No curated-corpus result depended on any of this. Every
program and `pio_sm_exec` instruction that `pio_corpus.py` assembles encodes to the same words as before, and
its output is byte-identical.

pio_ref is lenient where the code is not affected. It encodes only the selected program, and it does not
validate `.pio_version` gating or the SM-configuration directives. So it also accepts 24 of the 368
programs that pioasm rejects.

## 5. Translator changes made for the census (Step 3)

Every change makes pio2kairos accept syntax that the official pioasm accepts, or fixes a bug. None
special-cases a file. `tests/test_pio2kairos.py` gained one test (`test_translate_pioasm_syntax_variants`).
The whole suite passes, and the Tier C corpus output is byte-identical. Programs recovered were counted by
evaluating the pre-change translator (origin/exp/protocols `1ac6713`) on the same census. That run gave Tier A
4,583 of 7,321 (62.6%). After the changes it is 6,294 (86.0%). Each recovered program is attributed by its
old failure:

| Change (tools/pio2kairos.py) | Programs recovered |
|---|---|
| Operand comma is optional (`set x 0`, `mov isr x`, `in pins 1`). pioasm's grammar has `comma: COMMA \| %empty`. | 1,399 |
| Multi-line `/* ... */` comments. The old parser read licence text inside them as instructions, e.g. `in the Software...`. | 178 |
| Any whitespace (tabs) between the mnemonic and the operands | 40 |
| `.pio_version rp2040/rp2350`; a `.pio_version` argument that cannot be evaluated is now non-fatal | 35 |
| Blanks or `~` inside jmp conditions (`x != y`, `! x`, `~x`, `x --`); no blank needed in `jmp!osre` | 26 |
| WAIT polarity given as an expression (`wait LOW pin 0` with `.define LOW 0`) | 18 |
| Expression evaluator computed every operator eagerly, so `X + 0` raised ZeroDivisionError and `- 1` a negative shift. Division now truncates toward zero, like pioasm (C++). | 12 |
| `sideset` / `side_set` spellings of `side`; `.side_set n optional` (was `opt` only) | 2 + Tier B |
| other parse-dependent differences | 2 |
| **lost:** a clock divider > 65535 is now reported unsupported instead of failing later in the Kairos assembler | −1 |

Two changes affect Tier B correctness, not the Tier A count:

- **`.origin n > 0` with a computed jump (OUT/MOV PC).** The old translator padded addresses 0..n-1 with
  `jmp 0`, and Kairos starts at PC 0, so the engine looped at address 0 forever. It still reported success.
  - The padding now holds the prologue and a `jmp` to the entry point.
  - Computed jumps keep their addresses.
  - A start label or init instructions now also work for such programs when they fit in the padding.
  - No Tier C program uses `.origin` > 0 with a computed jump.
- **The `rxfifo[i]` operand** is no longer mistaken for a `[delay]`. The program is now correctly reported as
  RP2350-only.

Two census-side additions also changed shared files:
- `tools/pio_ref.py` gained `wait jmppin` (RP2350: JMP_PIN + index, mod 32). It raised
  NotImplementedError before.
- `test/lockstep/test_lockstep.py` gained a `census` cocotb test (section 6).

`src/` is untouched.

## 6. RTL sample

`python tools/pio_census.py rtl` checks a stratified sample in RTL:
- **The sample:** 30 translatable programs, deterministic. It goes round-robin over the Tier B classes and
  prefers programs that add uncovered features: autopull, expansions, IN/OUT/SET pins, pindirs, JMP pin, IRQ,
  `wait gpio`, `mov x, pins`, size ≥ 16 words.
- **How it runs:** each translation goes through `test/lockstep` (`COCOTB_TEST_FILTER=census`) on engine 0.
  The kairos_core RTL (latch imem, as shipped) is compared clock by clock with the Kairos model. Stimulus is
  3,000 clocks of random pads and host traffic (`kairos.fuzz.gen_stimulus`).
- **Result:** 30 of 30 pass in 10 s (`census/rtl_sample.json`).

So the RTL equals the model on these programs, and Tier B says the model equals the reference. This is
transitive evidence; the RTL is not run against pio_ref directly. The stimulus in the RTL run is the generic
fuzz stimulus, not the Tier B seeds.

`rtl --all` runs every translatable program the same way: **6,294 of 6,294 pass** in 1,833 s
(`census/rtl_all.json`).

## 7. Threats to validity

- **The reference is our own interpreter.**
  - `pio_ref.py` was written from the datasheet by this project. A misreading shared with the translator or
    the model would not be detected by Tier B.
  - Mitigations:
    - pio_ref shares no code with the translator or the model.
    - Tier B feeds it pioasm's machine code.
    - pio_ref's own assembler produces the same machine code as pioasm on all 7,321 valid programs (section
      4, `refasm`). Tier B does not depend on it.
    - Tier C's protocol checks validate the reference itself on 43 programs.
  - The `[ASSUME]` points in pio_ref.py (sync pipeline, clkdiv phase, host FIFO timing, OSR empty after
    restart) still apply. No silicon comparison has been made.
- **The default setup is not the author's board.**
  - Pins, shift settings and start labels are inferred. Init sequences (`pio_sm_exec`), initial pin levels,
    GPIO inversions, sync bypass and clkdiv are not inferred.
  - A program can translate here and still fail with its real setup, e.g. an inverted input that the
    translator rejects.
  - The opposite also happens: a pin-limit failure under this layout may fit a smarter manual layout.
  - Tier A is "translatable with a plausible setup", not "runs on the author's hardware".
- **Tier B has no protocol knowledge.**
  - Random stimulus exercises the ISA semantics, not the protocol. A match means the two machines behave the
    same under this stimulus for 4 × 3,000 clocks.
  - 688 programs showed no activity, and others cover only part of their code.
  - Single SMs run in isolation: other SMs are replaced by random IRQ events.
- **"Explained" classes are rule-based.** Mismatch classes other than "not explained" come from the
  translator's own timing flags and from static features (FIFO join, wide pin reads, PC leaving the program).
  Only a few were inspected by hand; none is proven per program.
- **Corpus bias.**
  - GitHub code search is incomplete, so the sample is whatever it indexes.
  - Two repositories hold 20% of the unique programs (section 1).
  - Vendored copies of pico-sdk and pico-examples dominate the weighted counts. For example, the pioasm test
    file `amethyst.pio` appears 71 times.
  - Coursework repositories are common.
  - Dedup by normalised text still counts near-duplicates (a changed constant) as different programs. By
    machine code the count is 6,749.
- **Attribution of the translator changes is by old failure message.** The before/after totals are exact.

## 8. Files

- `tools/pio_census.py`: collect / fetch / evaluate / report / rtl / refasm
- `census/manifest.jsonl`: 14,230 rows (repo, commit, path, license, sha256, size, fork)
- `census/results.json`: summary plus per-file pioasm status and per-program Tier A/B results, with the
  representative occurrence, setup, categories and per-seed outcomes
- `census/collect_stats.json`, `census/rtl_sample.json`, `census/rtl_all.json`
