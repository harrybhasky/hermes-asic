# pico-check: checking the PIO reference simulator against a real RP2040

`tools/pio_ref.py` is the reference the census and the co-simulation compare Kairos against, and it has
never been checked against silicon. This kit closes that gap with a Raspberry Pi Pico (RP2040) and a cheap
8-channel 24 MS/s logic analyser. It runs 40 census programs on the Pico under the census "fast-inputs"
stimulus, records the pins, and compares them, cycle by cycle, with what pio_ref predicts for the same
setup and stimulus.

**Status: no part of this kit has run on hardware.** We have no Pico yet. The firmware compiles to a `.uf2`.
The host script, the wire format, the capture readers and the compare logic pass the tests listed in
[Testing without hardware](#testing-without-hardware). Whether the firmware works on a real Pico, whether
real PulseView or Logic 2 exports parse, and whether the Pico agrees with pio_ref are all still unknown.

## 1. How it works

```
 host (Mac)                          Pico (RP2040)                          logic analyser
 pico_check.py run  --USB CDC-->  firmware: PIO0 reset, load case
                                  SM0 = program under test (pioasm machine code, unmodified)
                                  SM1 = stimulus player  --drives--> GPIO 5-11 (inputs of SM0) --+
                                        + cycle clock    --drives--> GPIO 4 -----------------------+--> CH0..CH7
                                  SM0 outputs on GPIO 5-11 ----------------------------------------+
                                  DMA: words -> SM0 TX, SM0 RX -> buffer, stimulus -> SM1 TX
                  <--RX words---  result frame
 pico_check.py compare  (capture .sr/.vcd/.csv + case .json + .run.json)  ->  match / mismatch / unusable
```

* **Program under test.** The program runs on PIO0 SM0 exactly as official `pioasm` assembled it from the
  unmodified third-party file. It is loaded at its `.origin`, or at offset 0 as pio_ref loads it. It uses
  the SM configuration that `pio_census.derive_setup` derives, with the pin pool changed (see section 5).
* **Stimulus player.** `firmware/stim_player.pio` is our own 2-instruction program on PIO0 SM1:
  `out pins, 8 side 1` / `out pins, 8 side 0`. It uses the same integer clock divider. Both SMs start
  together with `pio_enable_sm_mask_in_sync`, so their divided clocks tick on the same system-clock edge.
  Each PIO cycle the player shifts the next stimulus byte onto the stimulus pins. DMA feeds it one word per
  4 cycles, with autopull at threshold 32 and the OSR primed by an exec'd `PULL` before the enable.
  * SM0 reads these pins as its inputs. A PIO input always reads the pad, whichever function drives it, so
    a GPIO driven by SM1 can be read by SM0 with no extra wiring.
  * The player's side-set drives GPIO 4 as a **cycle clock**: low before the enable, high after even PIO
    cycles and low after odd ones. Its first rising edge marks the end of SM0's cycle 0, and every later
    edge marks one PIO clock. The compare script fits the cycle period to these edges, which absorbs
    crystal error and catches a wrong samplerate setting.
* **Clock.** Both SMs use divider 125: 1 µs per PIO cycle at the SDK's default 125 MHz system clock, so a
  24 MS/s analyser takes 24 samples per cycle. The firmware reports the actual system clock, and `compare`
  uses it.
* **FIFOs.** DMA keeps SM0's TX FIFO full from the case's word list and drains SM0's RX FIFO into a buffer
  that goes back to the host. All TX FIFOs are filled before the enable.
* **Pins.** One fixed wiring serves all cases. GPIO 4 carries the cycle clock. GPIO 5-11 carry every pin
  the program drives or reads. Pins the program leaves undriven read 0 (pull-down), as in the reference
  harness.

### Why this design differs from the original plan

1. **Input synchronizer vs clock divider.** The RP2040's 2-flop input synchronizer runs on the system clock,
   not the divided SM clock. At divider 125 its 2-system-clock delay is invisible at cycle granularity.
   pio_ref at clkdiv 1 instead models 2 full PIO cycles of delay. Comparing a divided Pico against
   pio_ref's clkdiv-1 timing would therefore show a mismatch on every program that reacts to inputs.
   * The expected trace is computed with pio_ref's synchronizer bypassed (`PioBlock(sync_bypass_mask=all)`).
     That is the correct model for a divided clock.
   * The claim is checked inside pio_ref itself: `boardsim` (section 7) re-simulates the whole board at
     system-clock granularity, with both SMs, the default 2-flop synchronizer and clkdiv 125. It reproduces
     the bypass-model expectation for all 40 cases.
   * The same check at clkdiv 1 or 2 does *not* reproduce it (`test_boardsim_is_sensitive_to_synchronizer_latency`).
   * The cost: **this kit cannot test pio_ref's 2-flop synchronizer latency.**
2. **Stimulus timing.** The player changes the stimulus on the same PIO clock edge as SM0 executes. A change
   made at edge *t-1* reaches SM0 through the synchronizer in 2 system clocks, far less than 125, so SM0
   sees it at edge *t*. This is causal, so it does not depend on analogue timing.
3. **Cycle clock, not a level trigger.** The first version held the trigger pin high. A test showed that
   with a steady trigger, a capture whose samplerate is mislabelled by an integer factor can fit a false
   cycle grid with zero residual. The alternating cycle clock makes every cycle visible, and the test now
   reports such a capture as unusable.
4. **Same PIO block.** The player sits in the same PIO block as the program (PIO0), so the two can start
   with one register write. The RP2040 cannot start SMs in different PIO blocks on the same cycle. The cost
   is that the player's OUT group (the span from the lowest to the highest input pin) must not contain any
   pin the program drives. Cases that break this rule are excluded.
5. **Host FIFO model.** The census host starts with an empty TX FIFO and pushes at most 1 word per cycle, and
   its pops lag one cycle. DMA cannot reproduce that start-up. The kit's reference harness
   (`refmodel.run_ref_pico`) therefore models the DMA harness: TX FIFO full before the enable, one push per
   cycle when there is room, RX popped every cycle. See section 4 for why the remaining level difference
   cannot change behaviour.
6. **No sigrok-cli needed.** `.sr` session files are zip archives. They are read directly, together with VCD
   and CSV.

## 2. What you need

* A Raspberry Pi Pico (RP2040; the Pico 2 / RP2350 is not supported) and a micro-USB data cable.
* An 8-channel logic analyser that can sample at 24 MS/s (the common "USBee/Saleae-clone" FX2 boards
  work with PulseView's `fx2lafw` driver) or a Saleae Logic. 8 jumper wires (female-female for a Pico
  with headers).
* On the Mac: Python 3 with `pyserial` (`python3 -m pip install pyserial`), and PulseView
  (sigrok.org downloads; for the FX2 clones) or Saleae Logic 2.
* This repo (branch `exp/pico-check` or wherever it was merged) and the prepared case bundle
  `pico-check-cases.tar.gz` (see section 6; the bundle holds assembled third-party code and is not in the repo).

## 3. Wiring

| Analyser channel | Pico GPIO | Pico header pin | Role |
|---|---|---|---|
| CH0 (D0 / Channel 0) | GP4 | 6 | cycle clock; **trigger on its rising edge** |
| CH1 (D1 / Channel 1) | GP5 | 7 | data |
| CH2 (D2 / Channel 2) | GP6 | 9 | data |
| CH3 (D3 / Channel 3) | GP7 | 10 | data |
| CH4 (D4 / Channel 4) | GP8 | 11 | data |
| CH5 (D5 / Channel 5) | GP9 | 12 | data |
| CH6 (D6 / Channel 6) | GP10 | 14 | data |
| CH7 (D7 / Channel 7) | GP11 | 15 | data |
| GND | GND | 8 or 13 | ground (required) |

* Channel *i* is GPIO 4+*i* for every case. Each case's `.json` lists which of GP5-GP11 the program drives
  (`sm0_pins`) and which carry stimulus (`stim_pins`). The other channels are ignored.
* If your channels are named differently (Logic 2 uses `Channel 0`; a renamed PulseView channel), the
  trailing number is used. Otherwise pass `--channel-map "NAME=GPIO,..."`.
* Nothing else is connected to the Pico. It is powered over USB.

## 4. Analyser settings and timing

* **Sample rate:** 24 MS/s recommended; anything from 8 MS/s up works, since `compare` needs at least 4
  samples per 1 µs PIO cycle. **Capture length:** at least 4 ms after the trigger (the window is 2,500 PIO
  cycles = 2.5 ms). 200 k samples at 24 MS/s is about 8.3 ms. **Pre-trigger:** about 5-10 %, so the
  pre-enable pin state gets checked too. **Trigger:** CH0 rising edge. **Threshold:** 3.3 V logic (the
  FX2 boards are fixed; on Logic 2 select 3.3 V).
* **PulseView:** pick the `fx2lafw` device, set 24 MHz and 200k samples, click the trigger icon on D0 and
  choose rising edge, then set the pre-trigger capture ratio in the device options. *Run*, then save with
  *File > Save As* as a `.sr` file. Or export with *File > Export > Value Change Dump* (`.vcd`) or *CSV*
  (`.csv`).
* **Saleae Logic 2:** 8 digital channels, 24 MS/s or more, trigger on Channel 0 rising, about 10 ms after
  the trigger. Export with *File > Export Data*, choosing *VCD*, or *CSV* with the default digital options.
  Logic 2's CSV lists changes only and does not record when the capture ended, so `compare` warns that it
  cannot check the capture length.

**DMA latency.** At divider 125 each PIO cycle is 125 system clocks. An SM takes at most one word from its
TX FIFO and puts at most one word into its RX FIFO per cycle. A DMA transfer with DREQ pacing needs a few
system clocks, and DMA is given bus priority in the firmware. In the worst case three channels compete, each
with at most one transfer per 125 clocks. The FIFOs therefore return to full (TX) or empty (RX) long before
the next PIO cycle:

* SM0 sees a TX level of at least depth-1 (3, or 7 when the TX FIFO is joined) and an RX level of at most 1.
  The FIFO cannot run empty unless the word list runs out. The list holds 256 more words than the reference
  consumed in the window.
* The reference harness sees a TX level of at least 3 and an RX level of at most 1. These figures were
  measured for all 40 cases and are in each case's `ref_fifo_levels`.
* So the difference is never 'empty' against 'not empty', or 'full' against 'not full'. The only
  instructions that could see the level are `MOV ... STATUS`, and those programs are excluded.
* This is an argument from the datasheet's DMA description. It has not been measured. The firmware reports
  the FDEBUG stall flags and the prefill levels in each `.run.json`.

## 5. The sample

`tools/pico_check/sample.json` (committed) holds 40 programs, chosen deterministically by
`pico_check.py sample`:

* **Order:** census programs sorted by `sha256("kairos-pico-check-2027:" + key)`.
* **Kept:** a program is kept if it passes every exclusion below, is the first with its machine code
  (`mc_key`), and its stratum still has room.
* **Strata (10 each):**
  * `in-rx`: reads stimulus inputs and pushes RX words
  * `in-pins`: reads inputs and drives pins, with no RX words
  * `out-tx`: drives pins and consumes TX words beyond the prefill
  * `out-other`: drives pins with no TX consumption beyond the prefill
* **Inputs:** 20 of the 40 read stimulus inputs.
* **Activity:** a program is kept only if, within the window, the reference shows a toggle on a recorded pin
  or an RX word.
* **No coverage field.** `census/results.json` has no `tier_b.coverage` or `pin_activity` fields, so coverage
  was not used. Activity comes from this kit's own reference run.

Exclusions, all checked automatically (`refmodel.build`, `pico_check._prefilter`):

* **Not run in the census:** not translated, or not run in Tier B (the sample is drawn from programs that
  translate).
* **RP2350 or oversized:** `pio_version 1` (RP2350 features), GPIO ≥ 32, or more than 30 instructions (the
  player needs 2 slots), or an `.origin` that leaves no room for it.
* **Needs the census harness:** `wait irq` / `irq wait` (needs the harness IRQ events), or `wait gpio`
  (absolute GPIO; relabelling it would change the machine code).
* **Reads or drives pins the kit cannot model:**
  * `MOV x, PINS` (32-bit read of unwired GPIOs)
  * an input that is also an output (open-drain buses)
  * an output inside the input span
  * pins that do not fit GP5-GP11
* **Timing or FIFO dependent:** `.clock_div` other than 1, `MOV ... STATUS`, a reference PC that leaves the
  program (random data through `OUT PC`), or a reference TX FIFO that runs empty.

The `exclusions_seen` counts in `sample.json` cover only the candidates scanned before the quotas filled,
not the whole census.

Sample (case number, stratum, program, repository, SM0-driven GPIOs, stimulus GPIOs):

| # | stratum | program | repository | SM0 pins | stimulus |
|---|---|---|---|---|---|
| 00 | out-tx | `hub75_row` | not-na/particlesim-pico | 6-11 | - |
| 01 | out-tx | `blink` | Apress/RP2040-Assembly-Language-Programming | 8 | - |
| 02 | out-tx | `audio_i2s` | biarkiw/ECE484-Project | 8, 9 | - |
| 03 | in-rx | `ps2_rx` | NotoriousArnav/tm1386-synaptics-rp2040-example | - | 5, 6 |
| 04 | in-rx | `quadrature_encoder` | alxliv/Wanderer | - | 5, 6 |
| 05 | in-rx | `aud_ram_in` | Tor1121/mimic | - | 5-10 |
| 06 | out-tx | `fpga` | ZXMicroJack/mist-firmware-rp2040 | 8, 9 | - |
| 07 | in-pins | `spi_cpha0_hs6` | drewpo28/pico-speccy | 8, 9 | 5 |
| 08 | out-tx | `n64send_dma` | Darkone83/dc-ogx-w | 5 | - |
| 09 | out-other | `dshot` | Marian-Vittek/raspberry-pi-dshot-pio | 8 | - |
| 10 | in-rx | `quadrature` | SirCrashAlot79/lathe_dro | - | 5, 6 |
| 11 | out-tx | `bridge_tx` | Enivseven/esl-v300-nebular-toolkit | 8, 9 | - |
| 12 | in-rx | `uart_rx_decoder` | AdamLaurie/raiden-pico | 8 | 5 |
| 13 | out-tx | `audio_i2s` | ZXMicroJack/mist-firmware-rp2040 | 8-10 | - |
| 14 | out-tx | `i2s_out` | devtank-ltd/osm_firmware_v2 | 8-10 | - |
| 15 | out-other | `hsync_768p_16x9` | DjokiTheKing/MyVGA_lib | 8 | - |
| 16 | in-pins | `sequencer_pio_clock_freerun_start_rising` | ErichZimmer/opensync | 8 | 5 |
| 17 | out-tx | `co5300_oled` | michaelps100/PicoDMG | 7-11 | - |
| 18 | in-pins | `io` | fortuna-computers/fortuna-box | 8-10 | 5 |
| 19 | out-tx | `daisychain_tx` | catphish/ti-daisychain-bms | 8, 9 | - |
| 20 | out-other | `set_scl_sda` | DangerousPrototypes/BusPirate5-firmware | 8, 9 | - |
| 21 | in-rx | `trigger_level_high` | dgatf/logic_analyzer_rp2040 | - | 5 |
| 22 | in-rx | `trigger_edge_low` | dgatf/logic_analyzer_rp2040 | - | 5 |
| 23 | in-rx | `ADC121S021` | luckymuniza/timetable | 8, 9 | 5 |
| 24 | out-other | `sn74hc595` | wowkster/floppier | 8-10 | - |
| 25 | out-other | `squarewave_wrap` | 100askTeam/pico-100ask-examples | 5 | - |
| 26 | in-rx | `spi_cpha0_cs` | 100askTeam/pico-100ask-examples | 8-10 | 5 |
| 27 | in-rx | `rotary` | michaelgroni/tr-pll | - | 5, 6 |
| 28 | out-other | `humidity` | Tor1121/mimic | 8, 9 | - |
| 29 | in-pins | `swd_write_ignore_error` | MichaelBell/swd-program | 6, 8, 9 | 5 |
| 30 | out-other | `ws2812` | samuelswedberg/sim-wheel | 8 | - |
| 31 | out-other | `fx_idle` | kingyoPiyo/RasPico_SHIBAKI_Board | 8 | - |
| 32 | in-pins | `customtx` | ChaturVasireddy/hydrophones | 8 | 5 |
| 33 | out-other | `hsync_1080p` | DjokiTheKing/MyVGA_lib | 8 | - |
| 34 | out-other | `n64_tx` | Jay-Day/RP-Sixty-Four | 8 | - |
| 35 | in-pins | `wiznet_spi_write_read` | aimee0000/WizFi360-SPI-PICO-C | 6, 8, 9 | 5 |
| 36 | in-pins | `stereo_detection` | picovox/picovox | 8 | 5 |
| 37 | in-pins | `i2s_rx` | 0x546/pico-inmp441 | 8, 9 | 5 |
| 38 | in-pins | `i2sin_left_32` | MakerClassCZ/cp-desktop-lab | 8, 9 | 5 |
| 39 | in-pins | `ft_fsi_tx` | kuba2k2/piconerd | 8, 9 | 5, 6 |

For programs that drive no recorded pin (03, 04, 05, 10, 21, 22, 27), the verdict rests on the stimulus
check and the RX words, so `compare` needs the `.run.json` for them.

### Differences from the census run

These are kept as small as the hardware allows, and each one is stated so a mismatch is not misread.

* **Setup.** The setup comes from `pio_census.derive_setup`, run unchanged but with the board pin pool
  (`PINS_OUT/PINS_IN/PINS_BIDIR/ALLOWED`) replaced by GP5-GP11 (`refmodel.pico_pool`). The SM configuration
  rules are the census's. Only the physical pin positions differ from the census's Kairos placement.
* **Initial pin directions.** Pins of output groups not written through `pindirs` start as outputs driving
  0, as the C init code (`pio_sm_set_consecutive_pindirs`) and the census's uo-pin forcing do. Pins of
  `pindirs` groups start as inputs, as on the census's uio pins.
* **Stimulus.** `pio_census._Stim` with the fast-inputs seed (index 0), key = census key, generated for the
  census's 3,000 cycles; the first 2,500 cycles are compared. The input levels and TX words are the
  census's. The stimulus pins differ in position, but the count and order are the same.
* **Timing.** The SM is enabled at cycle 0, with no Kairos prologue offset. The synchronizer is transparent
  at cycle granularity, and the FIFOs follow the DMA model (section 1).

## 6. Step by step on a Mac

On the census machine (Linux; already done once, repeat only if the sample changes):

```
cd ~/hermes-exp/pico-check            # or wherever the repo is checked out
~/hermes-exp/venv/bin/python tools/pico_check/pico_check.py prepare --out ~/hermes-exp/pico-check-cases
~/hermes-exp/venv/bin/python tools/pico_check/pico_check.py boardsim ~/hermes-exp/pico-check-cases
tar czf ~/hermes-exp/pico-check-cases.tar.gz -C ~/hermes-exp pico-check-cases
```

On the Mac:

```
git clone https://github.com/harrybhasky/hermes-asic-janestreet.git kairos && cd kairos && git checkout exp/pico-check
scp census-host:hermes-exp/pico-check-cases.tar.gz . && tar xzf pico-check-cases.tar.gz
python3 -m venv ~/pico-venv && ~/pico-venv/bin/pip install pyserial
alias pc='~/pico-venv/bin/python tools/pico_check/pico_check.py'

# 1. sanity check of this install (synthetic captures; no hardware involved)
pc selftest pico-check-cases/00_hub75_row.json

# 2. flash: hold BOOTSEL, plug the Pico in, then copy the firmware to the RPI-RP2 drive
shasum -a 256 tools/pico_check/firmware/prebuilt/pico_check.uf2   # compare with pico_check.uf2.sha256
cp tools/pico_check/firmware/prebuilt/pico_check.uf2 /Volumes/RPI-RP2/
ls /dev/cu.usbmodem*                                              # e.g. /dev/cu.usbmodem1101

# 3. per case (00 .. 39): arm the analyser, run, save the capture next to the case with the same name
pc run pico-check-cases/00_hub75_row.bin --port /dev/cu.usbmodem1101
#    -> prints "case loaded ... press Enter": start the capture (PulseView: Run), press Enter
#    -> writes pico-check-cases/00_hub75_row.run.json (RX words + PIO status)
#    save the capture as pico-check-cases/00_hub75_row.sr   (or .vcd / .csv)
pc compare pico-check-cases/00_hub75_row.json pico-check-cases/00_hub75_row.sr

# 4. all cases at once, once every capture is saved
pc report pico-check-cases
```

* The Pico's LED is on while a loaded case waits for the GO byte.
* With `sigrok-cli` installed, `run --sigrok-out FILE.sr` starts the capture itself: `fx2lafw` driver,
  trigger on D0 rising. That path is untested.
* **Expected time:** each case runs for 2.5 ms on the Pico. Arming, saving and comparing take roughly a
  minute per case by hand, so the 40 cases take about 40-60 minutes. `compare` takes under a second per
  case.

## 7. Reading the result

`compare` prints, per case:

* **MATCH:** every recorded SM0 pin equals the pio_ref prediction at every one of the 2,500 PIO cycles.
  The pre-enable state is checked too when the capture starts before the trigger. The stimulus pins carry
  the intended levels. The RX words the Pico returned start with exactly the words pio_ref pushed in the
  window; the Pico keeps running a little past the window, so extra words after them are expected.
* **MISMATCH:** the first differing PIO cycle, with the GPIOs and channels involved, the expected and the
  observed level, a ±8-cycle window around it, and how many cycles differ. An RX mismatch gives the first
  differing word. A mismatch means one of two things:
  * a bug in `tools/pio_ref.py`, which is what the kit looks for;
  * a difference between the kit's setup derivation or harness model (sections 1 and 5) and what the
    hardware does.

  Either way it is worth reading the program and the cycle before concluding. A constant one-cycle shift
  on every pin would point first at the harness timing model, not at pio_ref.
* **UNUSABLE:** the capture cannot judge the program. The reason is printed, for example:
  * a missing channel, or no trigger edge;
  * a broken cycle-clock pattern, or a cycle period more than 0.5 % off (wrong samplerate setting);
  * edges off the cycle grid, or a capture that is too short;
  * a stimulus pin that does not carry the intended levels (wiring or player problem; SM0 is not judged);
  * a firmware error status.
* **Undriven pins.** A pin the program releases (direction input) is pulled down weakly, so a 1-to-Z change
  can take a fraction of a microsecond to read as 0. Such samples within 2 cycles of a driven 1 are not
  judged, and their count is printed ("undriven-pin samples not judged").

## 8. Limits

* **RP2040 only.** RP2350 programs (`pio_version 1`) are excluded, and so is the Pico 2.
* **Untested pio_ref behaviours:**
  * the 2-flop input synchronizer latency (section 1)
  * `wait irq` and IRQ-harness programs
  * `wait gpio`
  * open-drain and bidirectional programs
  * `MOV ... STATUS`
  * fractional or non-1 program clock dividers
  * SM-to-SM interaction
  * behaviour at clkdiv 1 as such. The kit checks the instruction semantics at clkdiv 125, which are the
    same per cycle apart from the synchronizer.
* **RX timing.** RX words are compared by value and order, not by cycle (DMA).
* **DMA latency** is argued, not measured (section 4).
* **IRQ flags** are reported at stop (`irq_flags`) but not compared.
* **Sample size.** The sample is 40 programs, about 0.6 % of the 6,294 programs that translate. It gives
  evidence about pio_ref on common instruction mixes, not a proof.

## Testing without hardware

What was run here (2027-01-02), with the commands and their results:

* **Firmware build.** Built twice from clean directories; both produced the same `.uf2`, sha256
  `30d0dd586653c488c2154372fb35d80c16b9fbad750f4ad0dbea62064167f446` (committed as
  `tools/pico_check/firmware/prebuilt/pico_check.uf2`). `-Wall -Wextra -Werror` passed, and
  `arm-none-eabi-size` reports text 33,184 B, bss 183,596 B (RP2040 SRAM is 264 KB).

  ```
  export PATH=$HOME/opt/arm-gnu-toolchain-14.2.rel1-x86_64-arm-none-eabi/bin:$PATH
  cmake -S tools/pico_check/firmware -B build-pico \
        -DPICO_SDK_PATH=$HOME/hermes-exp/toolsrc/pico-sdk-2.3.1-full \
        -DPICOTOOL_FETCH_FROM_GIT_PATH=$HOME/opt/picotool-src
  make -C build-pico -j16            # -> build-pico/pico_check.uf2
  ```

  * **Toolchain:** Arm GNU Toolchain 14.2.Rel1 (`arm-none-eabi-gcc 14.2.1 20241119`), the official x86_64
    Linux tarball. It is unpacked at `~/opt/arm-gnu-toolchain-14.2.rel1-x86_64-arm-none-eabi` and its
    sha256 was checked against Arm's `.sha256asc`.
  * **pico-sdk:** 2.3.1 (commit 079c6f3), a full clone at `~/hermes-exp/toolsrc/pico-sdk-2.3.1-full`. The
    existing `~/hermes-exp/toolsrc/pico-sdk` is a sparse checkout with only `tools/pioasm` and was left
    untouched.
  * **TinyUSB:** the SDK's pinned commit 86ad6e5 (0.18.0), at `~/hermes-exp/toolsrc/tinyusb` and
    symlinked as the SDK's `lib/tinyusb`.
  * **picotool:** fetched and built by the SDK at configure time (commit 2041936), under
    `~/opt/picotool-src`.
  * **Build tools:** cmake 3.28.3, GNU Make 4.3.
  * **sigrok-cli:** not installed; conda-forge has no package for it, so `.sr` files are read directly.
* **Tests.** `~/hermes-exp/venv/bin/python -m pytest tests/test_pico_check.py`: 46 passed.
  * **Wire format:**
    * Python encode/decode round trip on 200 random cases, plus rejection of 13 kinds of malformed case.
    * `firmware/case_format.c` compiled with the host `cc` (`firmware/hosttest/`): it parses 60 random
      Python-encoded cases to identical fields and rejects malformed payloads.
    * The C result encoder's output decodes in Python, and the C CRC-32 equals `zlib.crc32`.
  * **Compare, on synthetic captures:**
    * A synthetic capture generated from the expectation compares as MATCH in all four formats (`.sr`,
      VCD, sigrok CSV, Logic 2 CSV), at 0 and ±300 ppm clock error, and at 8 MS/s.
    * **Corrupted captures:** a pin flipped at cycle 123 gives MISMATCH at cycle 123 on that GPIO and
      nothing else. A pin flipped before the enable gives cycle -1. One pin one cycle late, or all SM0
      pins one cycle late, gives MISMATCH at the first transition.
    * **Unusable captures:** a flipped stimulus bit, a truncated capture, no trigger, a samplerate
      mislabelled 2x, or a missing channel each gives UNUSABLE with the right reason.
    * **Undriven pins:** the rule is exercised in both directions, judged and not judged.
    * **RX:** an RX word mismatch or a short RX list gives MISMATCH at the right index.
  * **Host protocol:** `run`'s exchange code (`talk`) ran against a Python stand-in for the firmware. This
    checks the host side only, not the USB firmware.
  * **Sample:** `sample` regenerates `sample.json` identically, and the file satisfies the strata and the
    8-channel constraint.
* **Board-level re-simulation.** `pico_check.py boardsim ~/hermes-exp/pico-check-cases`: "40 of 40 cases
  reproduced".
  * Each `.bin` is decoded as the firmware would decode it and simulated in pio_ref at system-clock
    granularity: the program and the player, clkdiv 125, the default 2-flop synchronizer, DMA modelled as
    a host pushing and popping every system clock.
  * Its pins, stimulus, cycle clock and RX words reproduce the `.json` expectation.
  * This checks, within pio_ref's own model, the player design, the OSR prime, the stimulus byte packing,
    the pin masks in the `.bin`, and the claim that the synchronizer is transparent at clkdiv 125.
* **Determinism.** `prepare` was run twice into different directories; the outputs are byte-identical.
  `selftest` passed for all 40 cases.

**Untested**

* Everything on hardware:
  * whether the firmware enumerates over USB, parses a case, configures PIO and DMA as intended, and
    starts both SMs in sync;
  * whether `pio_sm_exec` of `PULL` on a disabled SM behaves as assumed;
  * whether the RX words come back, and whether the DMA latency argument holds;
  * whether undriven pins settle through the pull-down as assumed.
* Real PulseView, sigrok-cli and Logic 2 files: the readers follow the formats' public descriptions and were
  tested only on files this kit wrote.
* `run --sigrok-out`.
* The Mac steps as a whole.
* Whether pio_ref agrees with the RP2040: **that is the point of the kit, and it has not been run.**

## Wire format

Both directions use frames of the form `magic(4) | u32 length | payload | u32 CRC-32(payload)`, little-endian.

* **Host to firmware:**
  * `PCKH` (hello) → INFO frame;
  * `PCK1` + case payload → READY (or ERROR), then the single byte `G` → RESULT.
* **Firmware to host:** `PCR1` frames whose payload starts with a type byte: 1 INFO, 2 READY, 3 RESULT,
  0xEE ERROR.
* **Case payload:**
  * a 60-byte header: program length / origin / wrap / entry, side-set config, shift config, FIFO join,
    status config, all pin bases and counts, stimulus base and count, trigger pin, clock divider, the SM0
    pin / initial-direction / initial-value masks, the initial stimulus levels, cycles, word counts and
    RX capacity;
  * the u16 instructions, padded to 4 bytes;
  * the u32 TX words;
  * the u32 stimulus words (byte *k* of the stream = stimulus levels for PIO cycle *k*+1, LSB = `stim_base`).
* **Result payload:** status, system clock, RX count, TX and stimulus words not yet sent, FDEBUG, SM0 PC and
  IRQ flags at stop, run time, prefill levels, then the RX words.

The authoritative definitions are `tools/pico_check/case_format.py` and `firmware/case_format.[ch]`. The
tests check that the two agree.

## Files

| Path | What |
|---|---|
| `tools/pico_check/pico_check.py` | CLI: sample, prepare, run, compare, report, selftest, boardsim |
| `tools/pico_check/refmodel.py` | setup derivation (census functions), Pico reference harness, board-level simulation |
| `tools/pico_check/case_format.py` | wire format (Python) |
| `tools/pico_check/capture.py` | `.sr` / VCD / CSV readers and writers |
| `tools/pico_check/sample.json` | the 40-program sample |
| `tools/pico_check/firmware/` | firmware source (`main.c`, `case_format.[ch]`, `stim_player.pio`, CMake), host test driver, prebuilt `.uf2` |
| `tests/test_pico_check.py` | the tests above |
