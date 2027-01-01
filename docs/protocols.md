# Native protocol library

Programs in `examples/*.kasm` written directly for Kairos, as opposed to the PIO translations in
`examples/pio/kairos` (see `docs/pio-compatibility.md`). They use the Kairos features PIO does not have:
deadline waits (`waitt`), the line unit (NRZ/NRZI/Manchester, bit stuffing, CRC), ALU instructions, open-drain
pins and the second engine. Each file has a header with pins, host word formats, timing at 25 MHz and its
word count (checked by `test_example_word_budgets_are_accurate`). All fit in 64 words.

## How they are tested

- **Model** (`tests/test_protocols.py`, cases in `tests/proto/cases.py`): each case runs the program on the golden
  model against a reference peer or decoder in `tests/proto/peers.py`, written from the protocol
  specification and not from the program: SPI target/controller, I2C bus analyser with UM10204 timing limits,
  I2C target (24Cxx-style, optional clock stretching) and controller, DS18B20-like 1-Wire device, WS2812 pulse
  decoder, UART/DMX decoders, a CAN decoder with its own destuffing and CRC-15, a USB low-speed receiver with
  CRC-16/USB, an IEEE 1149.1 TAP, an ADIv5 SW-DP, a PS/2 host and an NEC decoder. The checks cover data and
  timing (bit periods, edge grids, setup times, spec minimums). The reference checksums are tied to published
  check values (`test_reference_checksums_match_published_values`).
- **RTL** (`make -C test/lockstep COCOTB_TEST_FILTER=protocols [PROTO_CASES=prefix,...]`): the stimulus recorded
  from the model run (pads every clock and host FIFO traffic) is replayed on `kairos_core`. The model and RTL
  are compared every clock (all pins, halted, per-engine PC, host FIFO data). Then the same protocol checks run
  on the RTL pin trace, and the reference peers are re-run on the RTL outputs to confirm that they would have
  produced the same stimulus. In engine-to-engine cases over virtual pins, the v pins are not visible at the
  core ports. There the RTL check covers the data both engines hand to the host (compared word for word) and
  the external pins.
- `make -C test/lockstep` also runs every example in the `examples` test with random pads and host traffic.

"Tested" below means a named case in `tests/proto/cases.py` checks it, and it passed on the model and in RTL
lockstep in the run recorded in the commit that added this file.

## Table

| Protocol | Program | Words | Rate at 25 MHz (tested) | Model cases | RTL lockstep | Status | Limits |
|---|---|---|---|---|---|---|---|
| SPI controller, modes 0-3 | `spi_ctrl` | 11 | SCK 3.125 MHz (D=3) against a target with 1 clock (40 ns) clock-to-out; 4.17 MHz (D=2) to the Kairos target over v pins | `spi_ctrl_mode0..3` | yes | tested | MISO is read through the 2-flop synchronizer at the sampling edge, so the target must answer within D-2 clocks; D=2 fails against a 1-clock target. CS_n is only checked at byte boundaries. |
| SPI target, modes 0-3 | `spi_target` | 13 | half SCK period >= 5 clocks (2.5 MHz) from an external controller; fails at 4 | `spi_target_mode0..3` | yes | tested | Deselecting in the middle of a byte is not detected. A reply is loaded per byte from the FIFO, 0xFF if empty. |
| SPI engine-to-engine | `spi_ctrl` + `spi_target` on v0-v3 | 11 + 13 | 4.17 MHz | `spi_e2e_mode0..3` | yes (host data) | tested | none extra |
| I2C controller | `i2c_ctrl` | 19 | 294 kHz meeting Fast-mode minimums (clkdiv 5); 91.9 kHz Standard-mode (clkdiv 16) | `i2c_ctrl_100k`, `_100k_stretch`, `_300k`, `_300k_stretch` | yes | tested: START, repeated START, STOP, ACK/NACK, reads/writes, clock stretching, tLOW/tHIGH/tSU;STA/tHD;STA/tSU;STO/tBUF/tSU;DAT | No arbitration. No timeout on a stuck bus. 400 kHz (clkdiv 4) would give tLOW = 1.28 us, just under the 1.3 us minimum. |
| I2C target (7-bit address) | `i2c_target` | 49 | SCL low >= 12 clocks (0.48 us, ~1 MHz); fails at 10 | `i2c_target_100k`, `_400k`, `_1m` | yes | tested: address match/ignore, write, read with ACK/NACK, repeated START, STOP | Never stretches SCL. START/STOP are detected at byte boundaries only. |
| I2C engine-to-engine | `i2c_ctrl` (uio0/1) + `i2c_target` (uio2/3) | 19 + 49 | 294 kHz | `i2c_e2e` | yes | tested | Needs uio0-uio2 and uio1-uio3 tied on the board. Two engines cannot share one open-drain pin inside the chip: pin values are last-writer-wins registers, not a wired AND. |
| 1-Wire controller | `onewire` | 24 | standard speed: reset 481 us, slot 71 us (~14 kbit/s) | `onewire_read_rom`, `onewire_scratchpad`, `onewire_no_device` | yes | tested: reset/presence, write-0/write-1/read slots, device CRC-8. Timing checked: reset low 480-960 us, slot low 1-15 us or 60-120 us, slot starts >= 61 us apart, read sampled within 15 us of the falling edge (the reference device releases a 0 after 15 us, the datasheet minimum), writes sampled by the device at 30 us. Presence-detect timing (tPDH/tPDL windows at the master) and recovery time are not checked separately. | No overdrive. Search ROM is left to the host (it needs 2 reads and 1 write per bit). |
| WS2812 | `ws2812` | 13 | 806 kHz, T0H 0.40 us, T1H 0.80 us, pixels back to back on the same deadline grid | `ws2812` | yes | tested | The loader delivers ~7000 words/s, but the FIFO (4 pixels) lasts 120 us. More than 4 LEDs per refresh needs a local data source. |
| UART 8E1 / 8O1 / 9N1 TX | `uart9_tx` | 24 | BIT >= 3 clocks (8.3 Mbaud), frames back to back | `uart9_tx_8e1`, `_8o1`, `_9n1`, `_8e1_fast` | yes | tested | none known |
| UART 8E1 / 8O1 / 9N1 RX | `uart9_rx` | 31 | back-to-back frames at BIT = 3; +-3 % baud error at BIT 8 and 217 | `uart9_rx_*`, `uart9_e2e_9n1_fast`, `uart9_e2e_8o1` | yes | tested, incl. parity and framing error flags | none known |
| DMX512 TX | `dmx512_tx` | 25 | 250 kbaud, BREAK 92.2 us, MAB 12.2 us | `dmx512_tx` | yes | tested | Slots arrive at the host link's rate (DMX allows marks between slots). |
| CAN 2.0 frame TX | `can_tx` | 31 | 1 Mbit/s; works down to BIT = 10 (2.5 Mbit/s), 9 fails | `can_tx_1m`, `can_tx_fast`, `can_tx_crc_stuff`, `can_tx_bit10` | yes | tested: stuffing from SOF through the end of the CRC (including a stuff bit owed after a CRC ending in 00000 or 11111), CRC-15, recessive tail, 3-bit intermission before the next SOF, every edge on the bit grid | No arbitration or ACK-slot monitoring, no error frames. A frame must arrive in one loader PUSH (<= 4 words). The line receiver is unused (free for RXD monitoring). |
| USB low-speed packet TX | `usb_ls_tx` (one engine: D+ = line_out, D- = line_comp) | 45 | 1.5 Mbit/s exact only with a 24 MHz project clock (BIT 16); BIT = 17 at 25 MHz is -1.96 % (outside +-1.5 %); works down to BIT 12 | `usb_ls_tx_bit16_24mhz_timing` (BIT 16 clocks: the timing a 24 MHz clock gives; the sim counts clocks), `usb_ls_tx_bit17_25mhz`, `usb_ls_tx_bit13`, `usb_ls_tx_bit12` | yes | tested: SYNC, PID, NRZI, stuffing, CRC-16/USB, SE0 EOP, exact D+/D- complement (no SE1) | TX only, device-side packets (DATA0/1 up to 8 bytes, handshakes). D+ must be the pin after D- (one SET writes SE0/J). Not tested against a real USB host. |
| USB low-speed packet TX, two engines | `usb_ls_tx_2eng` on both engines | 51 | as above; works down to BIT 13 | `usb_ls_tx_2eng_bit16`, `usb_ls_tx_2eng_bit13` | yes | tested: as above | Kept for comparison; uses both engines (an IRQ barrier and a dummy NRZI bit). |
| Manchester TX (IEEE / G.E. Thomas) | `manchester_tx` | 21 | 500 kbit/s tested, edges on the half-bit grid | `manchester_tx_ieee`, `_thomas` | yes | tested | Frame = 0x55 0x55 0xD5, length, payload. |
| Manchester RX | `manchester_rx` | 19 | 500 kbit/s with +-2 % clock error; 6.25 Mbit/s engine to engine (BIT 4) | `manchester_rx_fast_sender`, `_slow_sender`, `manchester_e2e_*` | yes | tested | The length must be >= 1. |
| NEC IR TX | `nec_tx` | 32 | 37.99 kHz carrier, 562.52 us unit, bursts on an exact grid | `nec_tx` (full scale, model only), `nec_tx_scaled` | scaled only (carrier 20, unit 440 clocks): 67.5 ms frames are too long to simulate at RTL | tested | Repeat codes are left to the host. |
| PS/2 device | `ps2_device` | 44 | 12.2 kHz clock | `ps2_device` | yes | tested: device-to-host frames with odd parity, host request-to-send, device ACK, 5 us data setup | Waits rather than aborts when the host inhibits mid-frame. Does not check host parity (the host gets it). |
| JTAG TAP driver | `jtag` | 7 | TCK 3.57 MHz (D=2); D=1 fails against a 1-clock TDO delay | `jtag` | yes | tested: TLR reset, IR/DR shifts, IDCODE, BYPASS, a USER register write/read | The host builds TMS sequences (14 cycles per word). |
| SWD host | `swd` | 14 | SWCLK 3.125 MHz (D=3); D=2 fails against a 1-clock target | `swd` | yes | tested: line reset, DP IDCODE read, CTRL/STAT write and read-back, ACK, parity, no bus contention (the host never drives while the target does), host data stable before every SWCLK rising edge. The turnaround cycle itself is not checked: a host that drove SWDIO during it, while the target was not driving, would not be caught. | The host builds packets and checks parity. No WAIT/FAULT retry logic yet. |

Not done from the original list: biphase-mark (BMC/S-PDIF style) coding. The line unit has no BMC mode. It can
be built as NRZI at half the bit period with two half-bits (0, not b) per data bit, but that is not written yet.

## Findings (ISA, RTL, system)

1. **Open-drain pins pulled low from the cfg2 write until the program first wrote them (fixed).** The pin's
   output value powered up 0, so writing `cfg2.od_mask` drove it low until the program's first `set pins, 1`
   (5 clocks in the lockstep load sequence, about 0.3 ms with the real loader): a bogus low pulse on an I2C or
   PS/2 bus. Now a write of cfg2 sets the output value of every uio pin whose `od_mask` bit it writes as 1, in
   the same clock (over any engine write of that clock), in both `model.py` (`Chip.write_cfg`) and
   `src/kairos_core.v`. A pin made open-drain is released (`uio_oe` = 0) from the cfg2 write until the program
   drives it low. Checked by `test_cfg2_od_write_releases_pin` (model) and, in RTL lockstep, by every
   open-drain case (the load phase is compared clock by clock, and `test_od_pins_released_during_load`
   asserts the model trace). Still true: uo pins power up low, so an active-low CS_n on a uo pin is asserted
   during reset and loading. Put CS_n on a uio pin with a pull-up.
2. **No "TX queue empty" condition for the line unit (fixed).** `jmp line_busy` includes the bit on the wire,
   and `status` had no queue level, so can_tx and usb_ls_tx found the moment the last bit left the queue by
   reading their own pin back through the line receiver and counting decoded bits (`in line, 1` in lockstep
   with `out line, 1`). That cost the RX half of the line unit and limited the rate (CAN BIT >= 13).
   `mov src status` now has a `tx_empty` bit (position in `isa/isa.yaml` `status_bits`, currently bit 8; the
   assembler defines the mask `status_tx_empty`). It is 1 when the TX queue holds no data bits, i.e. from the
   clock after the last queued bit started on the wire, when that bit is already in the CRC (crc_enable = 1).
   `line_busy` stays 1 until the bit in flight and any owed stuff bit are done. A stuff bit owed after the last
   bit is decided when that bit starts, so `cfg stuff_len, 0` written after `tx_empty` still sends it. jmp_cond
   has no free value, so programs poll: `mov y, status` / `and y, status_tx_empty` / `jmp !y, loop` (3 clocks
   per poll). can_tx now appends the CRC and ends stuffing this way without the line receiver and works down to
   BIT = 10 (`can_tx_bit10`; 9 fails). Model: `LineUnit.tx_empty()`; RTL: `kairos_line.tx_empty`. Checked by
   `test_tx_empty_vs_line_busy_timeline`, `test_status_tx_empty_lets_firmware_append_without_a_gap` and the
   other status tests in `tests/test_isa_model.py`, `test_tx_empty_and_nrzi_idle` plus a per-clock `tx_empty`
   compare in `test/unit/line`, and fuzz programs that test the status bits in RTL lockstep. A CRC-append
   command in the line unit would still be faster; it was not added.
3. **Single-pin line output (fixed).** Differential outputs (USB D+/D-) needed both engines running identical
   line units, an IRQ barrier to align them, and a dummy first bit to flip the D+ NRZI level because
   `line_reset` always set it to 1. Two additions:
   - cfg3 `line_comp` / `line_comp_en` (assembler `.line_comp <pin>`): the line TX also drives `line_comp` with
     the complement of the `line_out` level, in exactly the clocks it drives `line_out`, at line priority. If
     both name the same pin, `line_out` gets the true level. While TX is idle neither pin is driven and both
     keep their last values. There is no forced-SE0 mode: USB EOP is `jmp line_busy` until the last bit is
     done, then one SET that covers both pins writes SE0 for 2 bits, then J (as the two-engine program did).
   - line field `nrzi_idle` (`cfg nrzi_idle, v`): sets the TX and RX NRZI levels to v at once and makes v the
     level `line_reset` restores (power-on and soft reset: 1).
   usb_ls_tx now runs on one engine: D+ on `line_out` with `nrzi_idle = 0`, D- on `line_comp`; it also uses
   `tx_empty` for the CRC preset and append, and works down to BIT = 12 (`usb_ls_tx_bit12`; 11 fails). The
   two-engine program is kept as `usb_ls_tx_2eng` (cases `usb_ls_tx_2eng_bit16`, `_bit13`). Checked by
   `test_line_comp_*` and `test_nrzi_idle_*` in `tests/test_isa_model.py`, `test/unit/line`, and RTL lockstep
   (the usb_ls_tx protocol cases and fuzz programs with `.line_comp` and `cfg nrzi_idle`).
4. **Integer bit periods at 25 MHz.** USB low speed needs 16.67 clocks per bit. 17 gives -1.96 %, outside the
   +-1.5 % tolerance, so USB needs the TT clock at 24 MHz. Others are close enough: 115200 baud = 217 (+0.006 %),
   38 kHz NEC = 658, WS2812 = 31 (806 kHz).
5. **MISO/TDO/SWDIO read-back latency.** Inputs pass a 2-flop synchronizer, so a controller that samples on
   the clock edge sees the pad level 2 clocks earlier. That caps SPI at 3.1 MHz, JTAG at 3.6 MHz and SWD at
   3.1 MHz against targets with 40 ns clock-to-out. Sampling half a cycle later would need an extra
   instruction per bit.
6. **Host-link throughput.** About 7000 FIFO words/s through the 500 kbaud loader with 4-word FIFOs. That
   rules out host-streamed WS2812 strips (>4 LEDs) and continuous DMX/UART streams at full rate. Gaps are legal
   in DMX and UART, not in WS2812.
7. **The line unit's power-on `enc_mode` was raw 0, not NRZ by name (fixed).** `model.py` and
   `src/kairos_line.v` now reset it to the generated NRZ value (`E["enc_mode"]["nrz"]` / `KE_ENC_MODE_NRZ`),
   and the RTL line receiver chooses NRZ-style or Manchester sampling by enum name instead of by `enc[1]`.
   `tests/test_isa_shuffle.py` runs a line-unit program that never sets `enc_mode` under every re-encoding.
   can_tx, dmx512_tx and uart9_* still set `cfg enc_mode, nrz` explicitly; it is now redundant.
8. **Small ISA gaps:** the immediate expression syntax has no `%` (use `a - a/b*b`). Polarity in `wait high/low`
   was fixed by the mnemonic. The assembler now has `wait level <pin>, <pol>` for a .define-chosen polarity,
   and accepts .define symbols in `jmp pin` and `.od`, plus `enc_<name>` constants so a .define can pick a
   line encoding without hard-coding its number.
