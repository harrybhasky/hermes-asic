# PIO compatibility: running unmodified pico-examples programs on Kairos

`tools/pio2kairos.py` translates RP2040/RP2350 pioasm programs (`.pio`) into Kairos assembly. Each translated
program runs on the Kairos model (`tools/kairos/model.py`). The original program runs on `tools/pio_ref.py`, a
separate PIO interpreter written from the datasheet. Both get the same stimulus, and the pin waveforms, IRQ
flags and RX FIFO words are compared clock by clock.

Reproduce:

```
export PATH=$HOME/ttsetup/venv/bin:$PATH
python tools/pio_corpus.py              # results table (add --report for per-instruction mapping)
python tools/pio2kairos.py examples/pio/uart_tx.pio --report
python -m pytest tests/test_pio2kairos.py -q
```

## 1. Headline numbers

The corpus has 28 files in `examples/pio/`:
- 24 files copied unmodified from pico-examples (BSD-3-Clause)
- `logic_analyser.pio`, transcribed from the C code that builds that program at run time
- `usb_tx.pio` and `usb_rx.pio` from Pico-PIO-USB (MIT)
- `ser_10base_t.pio` from Pico-10BASE-T (MIT)

Together they hold 44 `.program` blocks. One of them, `set_scl_sda`, is not a program: it is a table of
instructions that the i2c host code feeds through `out exec`. That leaves **43 programs**.

| Result | Programs |
|---|---|
| Translated automatically, every instruction mapped | **35 / 43** |
| ... co-simulated against the reference, matching | **34**. The 35th, `usb_nrzi_decoder_debug`, is translated only; its sibling was simulated. |
| ... of these, cycle-exact (timing preserved and verified) | **22**. 20 are flagged "timing preserved"; 2 (differential_manchester_tx, hub75_data_rgb888) are flagged "may differ" but the differing situation never occurred in the test. |
| ... same waveform, Kairos 1 clock earlier (autopull start-up) | **8**: ws2812, ws2812_parallel, manchester_tx, onewire, hub75_row, apa102_mini, st7789_lcd, ser_10base_t |
| ... same protocol content, different timing | **4** SPI programs. Native speed (SCK = clk/4) fails on MISO, a known gap. At clkdiv 2 they pass. |
| Not translatable | **8**: i2c, quadrature_encoder_substep, usb_edge_detector (+ _debug), usb_tx_dpdm (+ 3 variants) |

Word counts: the 35 translatable programs grow from 248 PIO words to 275 Kairos words. Breakdown:
- 2 extra words for the two `jmp !osre` expansions
- 25 words of prologue, which replaces C-side init. That is one `jmp` to the start label in 4 programs, plus the
  `pio_sm_exec` instructions, initial pin levels and pin directions.
- No program grows beyond its PIO size plus its prologue. The largest is quadrature_encoder at 24 words, which
  fits easily in Kairos's 64.

pytest: `tests/test_pio2kairos.py` gives `66 passed`: 43 corpus cases (programs plus clkdiv/CPOL variants and expected-unsupported cases) and 23 translator and reference unit tests. The whole `tests/` suite gives `248 passed`.

The same translator was also run over every public `.pio` file GitHub code search returns, with a default setup
and random-stimulus differential checks: see [docs/pio-census.md](pio-census.md).

## 2. How the check works (and why it is independent)

- **The reference is separate code.** `tools/pio_ref.py` has its own pioasm assembler that produces real 16-bit
  PIO machine code. It then executes that machine code. It shares no code with the translator or the Kairos
  model. Its encoder is checked against known pioasm output (uart_tx = `9fa0 f727 6001 0642`).
- **Each test checks the reference itself first.** Every case has a protocol-level check on the reference
  output: the UART bytes decoded from the waveform equal the bytes sent, the NEC frame decodes, the carrier edge
  count is right, the SPI MOSI/MISO bytes are right, and so on. This means the two simulators cannot agree on
  a shared misreading of the program without the test noticing.
- **Stimulus comes from device models.** A device model computes the input pads every clock from what that
  simulator drives. This covers the open-drain 1-Wire bus with pull-up and slave responses, an SPI slave that
  follows SCK/CS, quadrature steps, a clocked serial source, UART, Manchester, differential Manchester, NEC, and
  USB NRZI streams. The host TX FIFO is fed whenever there is room. The RX FIFO is popped as soon as a word
  appears.
- **C-side setup is part of each case.** The setup (pin groups, shift direction, thresholds, jmp_pin, clkdiv,
  start label, `pio_sm_exec` init, initial pin levels, IO overrides) is transcribed from the program's
  `% c-sdk` block or C file into an `SmSetup`.
  - The reference runs the init instructions with `exec_now`, which is what `pio_sm_exec` does on a disabled SM.
  - Kairos runs them as a translator-generated prologue.
  - The reference SM is enabled at the clock where the Kairos engine reaches the original entry point, so both
    run the original program from the same clock.
  - Words the C code pushes before enabling are put into the TX FIFO before clock 0. On Kairos, this is the
    loader pushing while `cfg1.enable = 0`.
- **Three comparison modes.**
  - `exact`: equal every clock.
  - `shift`: equal with Kairos *d* clocks earlier, where *d* is reported.
  - `decoded`: equal protocol content, used where timing differs by design.

Reference assumptions that the datasheet text in research/prior-art.md does not settle. Each is marked
`[ASSUME]` in `pio_ref.py`:
1. **Input synchronizer.** Same 2-flop pipeline convention as the Kairos model.
2. **Integer clkdiv phase.** The SM ticks when a counter that starts at 0 reaches clkdiv, the same as Kairos.
3. **Host FIFO timing.** A host push is visible next clock.
4. **OSR after restart.** The OSR is *empty* after SM restart. Evidence: the pico-examples SPI init enables
   autopull with no drain, which only works if the first OUT stalls. Verify on silicon.

Rules implemented from the RP2040 datasheet (3.5.4, PULL description) that matter for the results:
- With autopull, the OSR is refilled **in the background** on any non-OUT cycle.
- An OUT that finds the OSR empty **stalls one cycle**: the datasheet says hardware "cannot fill an empty OSR
  and 'out' it on the same cycle".
- With autopull, **PULL is a no-op when the OSR is full**.

## 3. Feature table

Legend:
- **exact**: one Kairos word, same cycles
- **timing**: one word, timing differs in a stated situation
- **expanded**: several words
- **unsupported**
- **setup**: handled in the configuration or prologue, not per instruction

| PIO feature | Kairos translation | Status | Notes |
|---|---|---|---|
| `jmp` always, `!x`, `x--`, `!y`, `y--`, `x!=y` | same condition | exact | `x--`/`y--` test-then-decrement as in PIO |
| `jmp pin` (separate JMP_PIN) | `jmp pin <idx>` | exact | JMP_PIN is folded into the instruction's 5-bit pin field. A run-time `pio_sm_set_jmp_pin` needs a reload. Pico-PIO-USB does this. |
| `jmp pin` on an input-inverted pin | `jmp !pin <idx>` | exact | inversion folded statically |
| `jmp !osre`, no autopull | `jmp !osre` | exact | |
| `jmp !osre` with autopull | `jmp !osre L` + `jmp fifo_avail L` | expanded (2) | PIO's background refill makes !OSRE true when the FIFO has data. Kairos refills only at the next OUT. Timing: same while the OSR still has bits; +1 clock when taken on FIFO data or falling through. spi_cs: SCK period 5 instead of 4 at word boundaries, CS frame 3 clocks longer for 3 bytes. |
| `wait gpio n` | `wait high/low <pin>` | exact | absolute GPIO mapped to a Kairos pin index |
| `wait pin n` | `wait high/low <in_base+n>` | exact | IN_BASE-relative index resolved statically |
| `wait irq n [rel]` | `wait irq n', pol` | exact | `rel` resolved for the SM number given in the setup |
| `wait jmppin [+n]` (v1) | `wait high/low <jmp_pin+n>` | exact | folded statically. Not used in the corpus. |
| `wait irq prev/next` (v1) | none | unsupported | no other PIO block |
| `in pins/x/y/null/isr/osr, n` | same | exact | autopush at threshold in the same cycle, as in PIO |
| `in pins` with INPUT_SYNC_BYPASS | same | timing | Kairos always synchronizes: input is +2 clocks late. See SPI. |
| `in pins` from input-inverted pins | none | unsupported | no input inversion; data cannot be fixed statically (usb_edge_detector) |
| `out pins/x/y/null/pindirs/isr, n`, no autopull | same | exact | |
| `out ...` with autopull | same | timing | Kairos pulls and shifts in the same cycle. PIO stalls one extra cycle when the OSR is already empty at the OUT (start-up, and after every TX FIFO underrun). Effect: Kairos is 1 clock earlier, waveform otherwise identical (8 programs). |
| `out pc, n` | same | exact | needs every instruction at its PIO address: `.origin`, no expansions, start at PC 0. n ≤ 5, or data < 32. |
| `out exec, n` | none | **unsupported** | no execute-from-data (i2c) |
| `push`/`pull` (`iffull`, `ifempty`, `block`, `noblock`) | same | exact | `pull noblock` on an empty FIFO copies X in both |
| `pull` with autopull | same | timing | PIO: no-op when the OSR is full. Kairos: always loads. Equivalent in the corpus idiom (`out null, 32` then `pull` as a fence, hub75): PIO's refilled word is Kairos's FIFO head. |
| `mov` dst `pins/x/y/pindirs/isr/osr` | same | exact | ISR/OSR counters reset as in PIO |
| `mov` ops `!`/`~` (invert), `::` (reverse) | same | exact | |
| `mov x, pins` | same | exact | Reads 32 pins from IN_BASE in both. The bits above the mapped pins come from different pins. On Kairos, bit 12 is the loader TX pin, which idles high. |
| `mov pc, src` | same | exact | only if src < 32: PIO truncates PC to 5 bits, Kairos to 6 |
| `mov pc, ~src`, or a src loaded inverted | none | unsupported | relies on 5-bit PC truncation (quadrature_encoder_substep) |
| `mov ..., status` | none | **unsupported** | PIO STATUS is all-ones/zeros for "TX or RX level < N". Kairos STATUS is a bit field with no level compare. |
| `mov exec, src` | none | **unsupported** | |
| `mov rxfifo[]`, `mov osr, rxfifo[]` (v1) | none | unsupported | no FIFO random access. Not used in the corpus. |
| `irq [set/nowait/wait/clear] n [rel]` | `irq set/wait/clear n'` | exact | 8 flags shared by both engines, like one PIO block |
| `irq prev/next` (v1) | none | unsupported | not used in the corpus |
| `set pins/x/y/pindirs, v` | same | exact | Kairos immediate is wider (15 bits) |
| `nop` | `nop` | exact | |
| `side v` (1-4 bits) | `side v` | exact | Kairos side-set has its own field, so PIO delay always fits (max 31) |
| `.side_set n opt` | per-instruction `side_en` | exact | Kairos side-set is optional on every instruction |
| `.side_set n` (not opt), instruction without `side` | `side 0` | exact | what PIO hardware does with zero side bits |
| `.side_set n pindirs` | `.side_set n pindirs` | exact | |
| `side 0 [d]` with no `.side_set` at all | `[d \| 16]`, no side-set | exact | pioasm sets bit 12 (side-set defaults to optional); an SM with side-set count 0 reads it as delay bit 4. Noted in the report. |
| `.side_set 5` | none | unsupported | Kairos drives at most 4 side pins. Not used in the corpus. |
| `[delay]` | `[delay]` | exact | delay after completion, not during a stall, as in PIO |
| `.wrap_target` / `.wrap` | same | exact | zero-cost; a taken jump at wrap wins in both |
| `.define [public]`, expressions | evaluated by the translator | exact | `+ - * / \| & ^ << >> ~ ::` |
| `.origin n` | pinned to address 0 | setup | needed only for computed jumps; n > 0 is padded, and the padding holds the prologue and a jump to the entry point |
| labels, `public` | labels | exact | |
| `.pio_version`, `.lang_opt` | ignored | | |
| `.in/.out/.set/.fifo/.mov_status/.clock_div` (v1) | parsed. `.clock_div` → `.clkdiv`. | setup | IN_COUNT masking not mapped. Not used in the corpus. |
| **SM configuration** | | | |
| IN/OUT/SET/side-set bases and counts | `.in_base/.out_base/.set_base/.side_base` | setup | OUT count ≤ 16 on Kairos (32 on PIO) |
| shift direction, autopush/autopull, thresholds | `.shift in/out` | setup | |
| integer clkdiv | `.clkdiv` | setup | same phase convention |
| fractional clkdiv | rounded | timing | Kairos divider is integer (16-bit) |
| FIFO join (8-deep) | none | setup | Kairos FIFOs are 4 deep. No waveform effect while the host keeps up. |
| start address (`pio_sm_init` initial PC) | prologue `jmp entry` | setup | +1 clock before the program starts. Impossible with computed jumps. |
| `pio_sm_exec` before enabling | translated into the prologue | setup | |
| `pio_sm_exec` at run time (host-forced instruction) | none | **unsupported** | onewire reset, usb_tx start, i2c error recovery |
| `pio_sm_set_pins` initial levels | prologue `set pins` / `nop side` | setup | only if the SET or side-set group covers the pin. Kairos pins power up low, so an idle-high pin is low until the prologue's first clock. |
| `pio_sm_set_pindirs` on uio pins | prologue `mov pindirs, ~null` / `set pindirs` | setup | uo pins are always outputs |
| GPIO OE inversion (open-drain idiom, i2c) | `pindirs` → `pins` on `.od` uio pins | exact | Kairos open-drain: value 0 = drive low, 1 = release |
| GPIO output inversion (SPI CPOL=1) | SET immediates and side values inverted | exact | OUT/MOV data to an inverted pin: unsupported |
| GPIO input inversion | WAIT polarity / JMP PIN flipped | exact | IN/MOV PINS from an inverted pin: unsupported |
| INPUT_SYNC_BYPASS | none | timing | +2 clocks input latency |
| STATUS_SEL / N | none | unsupported | see `mov status` |
| OUT_STICKY, INLINE_OUT_EN | none | unsupported | not used in the corpus |
| IRQ flags seen or cleared by the CPU | none in the model's host API | unsupported? | uart_rx (`irq 4 rel` error flag), i2c (`irq wait 0 rel`), Pico-PIO-USB EOP flags. The harness pokes flags only where stated. Whether the loader exposes IRQ flags is not specified (docs/rtl-interfaces.md); this needs a decision. |

## 4. Per-program results

Column guide:
- **Timing (translator)**: what the translator promises. "yes" means preserved in every situation. "no" lists
  what can differ.
- **Result**: what the co-simulation showed.

| Program | Source | PIO words | Kairos words | Timing (translator) | Result |
|---|---|---|---|---|---|
| squarewave | pico-examples | 4 | 4 | yes | PASS, exact |
| squarewave_wrap | pico-examples | 3 | 3 | yes | PASS, exact |
| squarewave_fast | pico-examples | 3 | 3 | yes | PASS, exact |
| uart_tx | pico-examples | 4 | 5 (+1 prologue: idle-high level) | yes | PASS, exact. Ref decodes 5 bytes. |
| uart_rx_mini | pico-examples | 4 | 4 | yes | PASS, exact. Ref receives 4 bytes. |
| uart_rx | pico-examples | 9 | 9 | yes | PASS, exact: RX words, and the `irq 4 rel` framing-error flag (SM 1 → flag 5) on the bad-stop byte |
| spi_cpha0 | pico-examples | 2 | 2 | no: autopull start-up; MISO sync bypass | KNOWN GAP at SCK = clk/4: MOSI/SCK correct, MISO sampled one bit late |
| spi_cpha0 at clkdiv 2 | " | 2 | 2 | no | PASS, decoded MOSI + MISO bytes |
| spi_cpha1 | pico-examples | 3 | 3 | no | KNOWN GAP (MISO) at clk/4 |
| spi_cpha1 at clkdiv 2 | " | 3 | 3 | no | PASS, decoded |
| spi_cpha1, CPOL=1 (outover), clkdiv 2 | " | 3 | 4 | no | PASS, decoded. Side-set values inverted statically. |
| spi_cpha0_cs | pico-examples | 9 | 14 (+1 `!osre` expansion, +4 prologue) | no | KNOWN GAP (MISO) at clk/4. Decoded MOSI and CS framing (1 frame) equal. |
| spi_cpha0_cs at clkdiv 2 | " | 9 | 14 | no | PASS, decoded. Timing: SCK period 10 instead of 8 clocks at each word boundary. |
| spi_cpha1_cs (+ clkdiv 2) | pico-examples | 9 | 14 | no | as spi_cpha0_cs |
| ws2812 | pico-examples | 4 | 4 | no: autopull | PASS, Kairos 1 clock earlier. Ref decodes 3 pixels. |
| ws2812_parallel | pico-examples | 4 | 4 | no: autopull | PASS, 1 clock earlier |
| manchester_tx | pico-examples | 6 | 7 (+1 `jmp start`) | no: autopull | PASS, 1 clock earlier. Ref decodes 96 bits. |
| manchester_rx | pico-examples | 6 | 9 (+3 init exec) | yes | PASS, exact. Ref receives the words. |
| differential_manchester_tx | pico-examples | 10 | 11 | no: autopull | PASS, exact (init `pull block` pre-fills the OSR) |
| differential_manchester_rx | pico-examples | 10 | 12 | yes | PASS, exact |
| onewire (write 0xCC, read 0xA5) | pico-examples | 17 | 18 | no: autopull | PASS, 1 clock earlier. Open-drain bus with a slave. |
| onewire (reset_bus path) | " | 17 | 17 | no | PASS, exact (presence detected). Started at `reset_bus` in place of the host's run-time `pio_sm_exec(jmp)`. |
| quadrature_encoder | pico-examples | 24 | 24 | yes | PASS, exact (computed `mov pc, isr` table at `.origin 0`). Count correct. |
| quadrature_encoder_substep | pico-examples | 32 | - | - | UNSUPPORTED: `MOV PC, ~STATUS` (STATUS level compare, 5-bit PC) and `MOV PC, OSR` after `MOV OSR, ~ISR` (5-bit PC truncation) |
| pwm | pico-examples | 7 | 9 (+2 init exec) | yes | PASS, exact |
| logic_analyser | pico-examples (C-built) | 1 | 2 (+1 exec'd `wait gpio`) | yes | PASS, exact |
| clocked_input | pico-examples | 3 | 3 | yes | PASS, exact. Ref decodes 3 bytes. |
| hub75_row | pico-examples | 3 | 4 (+1 pindirs) | no: autopull | PASS, 1 clock earlier |
| hub75_data_rgb888 | pico-examples | 16 | 17 | no: autopull, PULL fence | PASS, exact |
| i2c | pico-examples | 18 | - | - | UNSUPPORTED: `out exec, 16`. The other 17 instructions translate (12 exact, 5 timing via autopull), and pindirs map to open-drain pins. |
| set_scl_sda | pico-examples | 4 | 6 | yes | translated (an exec table, not a program) |
| nec_receive | pico-examples | 9 | 9 | yes | PASS, exact. Ref decodes the 32-bit frame. |
| nec_carrier_burst + nec_carrier_control | pico-examples | 5 + 11 | 5 + 11 | yes | PASS, exact. Two SMs/engines linked by IRQ 7, clkdiv 1 and 43. 49 × 21 carrier pulses. |
| apa102_mini | pico-examples | 2 | 2 | no: autopull | PASS, 1 clock earlier |
| apa102_rgb555 | pico-examples | 15 | 16 | yes | PASS, exact |
| st7789_lcd | pico-examples | 2 | 2 | no: autopull | PASS, 1 clock earlier |
| blink, hello, addition | pico-examples | 8, 3, 9 | 8, 3, 9 | yes | PASS, exact |
| ser_10base_t | Pico-10BASE-T | 3 | 3 | no: autopull | PASS, 1 clock earlier (`out pc, 2` symbol player) |
| usb_nrzi_decoder | Pico-PIO-USB | 10 | 11 | yes | PASS, exact. Inverted inputs folded. IRQ 4 from the harness stands in for the edge-detector SM. Ref decodes SYNC + 4 bytes with bit stuffing. |
| usb_nrzi_decoder_debug | Pico-PIO-USB | 10 | 11 | yes | translated, not run |
| usb_edge_detector (+ _debug) | Pico-PIO-USB | 17 | - | - | UNSUPPORTED: `in pins, 1` from an input-inverted pin (GPIO inover) |
| usb_tx_dpdm, usb_tx_pre_dpdm, usb_tx_dmdp, usb_tx_pre_dmdp | Pico-PIO-USB | 5 each | - | - | UNSUPPORTED: `out pc, 2` table and start at address 1. Kairos always starts at PC 0. The host also uses run-time `pio_sm_exec(jmp start side ...)` per packet. |

## 5. Recommended ISA / RTL changes (ranked by corpus programs unblocked)

Counts are over the 43 programs above. Cost is relative to the current engine.

1. **Host-forced instruction or "set PC" from the loader**, so a start PC can be given before enable.
   - Unblocks **4**: usb_tx ×4. Their `out pc` table needs PC ≠ 0 at start, and the host forces `jmp start` with
     side-set for every packet.
   - Makes 2 more fully usable at run time: onewire's `reset_bus`, and i2c error recovery (which also needs
     item 2).
   - Removes the 1-clock start-up `jmp` from 4 translated programs (manchester_tx, spi_cpha0_cs, spi_cpha1_cs,
     onewire) and from i2c.
   - Cost, minimal version ("set PC of engine N" while disabled or enabled): a 6-bit write port into the PC plus
     one loader command, roughly 10-20 cells.
   - Cost, full host exec (run one loader-supplied 32-bit word): the item-2 datapath plus a loader register.
2. **EXEC: run an instruction from OSR/X** (`mov exec, osr`).
   - Unblocks **1**: i2c, the canonical "CPU sends START/STOP/RSTART as instructions" idiom.
   - It still needs a host-side change. The i2c host sends 16-bit PIO opcodes via halfword FIFO writes; a
     Kairos instruction is 32 bits, so the host must send pio2kairos-translated words. The translator already
     produces the Kairos `set_scl_sda` table.
   - Encoding: `mov_dst` has 5 free codes, so MOV EXEC fits. `out_dst` is full (8/8 used), so OUT EXEC would need
     a new opcode.
   - Cost: an instruction-source mux in front of the decoder (imem[pc] vs a 32-bit exec latch), plus "do not
     advance PC" for the exec'd word. That is about 32 flops and 32 2:1 muxes.
3. **`jmp !osre` true also when autopull is on and the TX FIFO is not empty.** In other words:
   `osr_cnt < thresh || (autopull && !txf_empty)`.
   - Makes **2** programs (spi_cpha0_cs, spi_cpha1_cs) 1:1 and cycle-exact at word boundaries. Today they need
     a 2-word expansion with +1 clock per boundary.
   - Cost: one AND and one OR on an existing condition. No encoding change.
   - This is the cheapest change on the list and it matches PIO semantics. No current Kairos example uses
     `!osre` with autopull.
4. **INPUT_SYNC_BYPASS**, per pin or one bit per engine for its IN group.
   - Lets **4** SPI programs (cpha0, cpha1, cpha0_cs, cpha1_cs) receive at their native SCK = clk/4. Today they
     need clkdiv ≥ 2 (verified).
   - Cost: 16 2:1 muxes and 16 config bits, or 1 bit per engine.
   - Risk: only safe for inputs that are synchronous to our clock (MISO answering our SCK). An asynchronous
     input on a bypassed pin is a metastability hazard. This needs a documented rule, as the RP2350 has.
5. **Per-pin input inversion.**
   - Unblocks **2**: usb_edge_detector and its _debug variant.
   - Cost: 16 XOR gates and 16 config bits.
   - Low value: Kairos has its own line unit (NRZI, stuffing, DPLL) for USB, so this only matters for the "run
     Pico-PIO-USB unmodified" claim.
6. **MOV STATUS as an all-ones/zero FIFO-level compare (STATUS_SEL, N), and a 5-bit computed-jump mode.**
   - Both are needed together, by **1** program: quadrature_encoder_substep.
   - Cost: a 3-bit level comparator plus a config field, and a PC mask bit.
   - Recommendation: **do not add**. Only one program needs it, and the ALU makes a native version short.
7. **No change recommended** (0 corpus programs need these, or there is no functional effect):
   - the autopull "empty-OSR OUT costs one clock" stall. Kairos is 1 clock earlier at start-up / after an
     underrun, and the waveform is otherwise identical. Align by the first edge when comparing with RP2350
     captures.
   - FIFO join
   - fractional clkdiv: the corpus tests used integer dividers. For UART at 45 MHz the integer error is
     ≤ 0.5 % (115200 baud at 8 ticks per bit: clkdiv 49, -0.35 %).
   - 5-bit side-set, OUT_STICKY, INLINE_OUT_EN, IRQ prev/next, `mov rxfifo[]`, WAIT JMPPIN (folded statically
     anyway)
   - OUT count > 16
8. **Decision needed, not counted above: host access to IRQ flags** (read and clear through the loader).
   - uart_rx reports framing errors through `irq 4 rel`. i2c stops with `irq wait 0 rel` until the CPU clears
     it. Pico-PIO-USB uses flags for EOP and for start.
   - The model's host API has FIFOs only. In the tests the harness never had to clear a flag for a passing case,
     but a real host could not see uart_rx's error flag.
   - Cost: an 8-bit read mux plus clear strobes on the loader bus.

## 6. Kairos model observations (no bugs found)

No behaviour of `tools/kairos/model.py` contradicted the ISA documentation during this work. These are
behaviours worth knowing, all as documented:
- **`MOV x, PINS` reads the loader TX pin.** It reads 32 pins from IN_BASE, uo pins return the driven value,
  and pin 12 (loader TX) idles high. So `mov isr, pins` with IN_BASE = uio0 has bit 12 set. onewire's reset
  path pushes this word to the host. The host only looks at bit 0.
- **Pins cannot be preset.** Pins power up low and there is no way to set them before the engine runs. A pin
  that must idle high (UART TX, SPI CS, CPOL=1 SCK, open-drain release) is low until the program's first clock
  drives it.
- **`pull` ignores autopull.** It always loads from the FIFO, unlike PIO's "no-op when the OSR is full". This
  is a design choice; see the feature table.
- **The input synchronizer cannot be bypassed.** See recommendation 4.

## 7. Files

- `tools/pio2kairos.py`: the translator (CLI and library: `translate(src, program, SmSetup)` returns the
  translation with `.kasm`, `.program`, `.mappings` and `.report()`).
- `tools/pio_ref.py`: the independent PIO reference: assembler plus a cycle-level interpreter of 4 SMs per
  block.
- `tools/pio_cosim.py`: runs both simulators on the same stimulus and compares them.
- `tools/pio_corpus.py`: the cases (C-side setup, stimulus, device models, protocol checks); `--write-kasm`
  regenerates `examples/pio/kairos/`.
- `examples/pio/*.pio`: the third-party sources, each with a provenance and license header.
- `examples/pio/kairos/*.kasm`: the translations, each with its mapping report.
- `tests/test_pio2kairos.py`: the pytest suite.
