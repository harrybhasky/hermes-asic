# Protocol specs for the reprogrammable protocol-emulator ASIC

Target context: Tiny Tapeout on IHP SG13G2 130 nm, digital only, 3.3 V IO through the TT demo board.
Core clock about 50-60 MHz from the RP2350 (60 MHz measured, +92 ppm on one board). IO round trip is about 10 ns and the fastest output toggle is about 66 MHz.
Anything analog, differential or 5 V goes on a Pmod.


---

## 0. Quick reference tables

### 0.1 Clock cycles per bit / unit interval

| Protocol / rate | Bit (UI) time | Cycles @ 50 MHz | Cycles @ 60 MHz | Verdict |
|---|---|---|---|---|
| UART 9600 | 104.17 µs | 5208.3 | 6250 | trivial |
| UART 115200 | 8.68 µs | 434.03 | 520.83 | trivial (integer divisor error < 0.04 %) |
| UART 921600 | 1.085 µs | 54.25 | 65.10 | OK (error 0.46 % / 0.16 % with an integer divisor) |
| UART 3 Mbaud | 333 ns | 16.67 | 20 | OK only for TX/RX with ≥ 8x oversampling; works best at 60 MHz |
| DMX512 (250 kbaud) | 4 µs | 200 | 240 | trivial |
| I2C 100 kHz SCL | 10 µs | 500 | 600 | trivial |
| I2C 400 kHz SCL | 2.5 µs | 125 | 150 | easy |
| I2C 1 MHz (Fm+) | 1 µs | 50 | 60 | OK, but rise time depends on the pull-ups |
| SPI controller SCLK = clk/2 … clk/8 | - | 25 … 6.25 MHz | 30 … 7.5 MHz | MISO round trip limits the useful rate to about 10-15 MHz (estimate) |
| SPI target (oversampled SCLK) | - | SCLK ≤ ~6-8 MHz | SCLK ≤ ~8-10 MHz | 2-FF sync + edge detect + output latency (estimate) |
| CAN 125 k / 500 k / 1 M | 8 / 2 / 1 µs | 400 / 100 / 50 | 480 / 120 / 60 | fine (see the time-quantum table in §8) |
| USB low speed 1.5 Mb/s | 666.7 ns | 33.33 | 40 | feasible: DPLL with an edge-resync counter |
| USB full speed 12 Mb/s | 83.3 ns | 4.17 | 5 | stretch-of-stretch, RX very marginal (estimate) |
| 10BASE-T 10 Mb/s Manchester | 100 ns (half-bit 50 ns) | 5 (2.5/half) | 6 (3/half) | needs 60 MHz (or 40/80). At 50 MHz the half-bit isn't an integer number of cycles. |
| 10BASE-T NLP pulse | 100 ns | 5 | 6 | fine |
| WS2812 800 kHz | 1.25 µs | 62.5 | 75 | easy |
| 1-Wire standard | ~60-120 µs slot | 3000-6000 | 3600-7200 | trivial |
| PS/2 10-16.7 kHz | 60-100 µs | ≥ 3000 | ≥ 3600 | trivial |
| JTAG controller TCK | - | up to ~12 MHz | up to ~15 MHz | limited by TDO round trip (estimate) |
| JTAG/SWD target (oversampled TCK/SWCLK) | - | ≤ ~6 MHz | ≤ ~8 MHz | (estimate) |
| MDIO MDC ≤ 2.5 MHz | 400 ns | 20 | 24 | easy |

General rule: an asynchronous input needs a 2-FF synchronizer (2-3 cycles of latency, ±1 cycle of jitter). If the ASIC is a target that has to answer an externally clocked edge, the response latency is about 3-4 core cycles + ~10 ns IO = ~60-80 ns at 60 MHz. That number caps every "target-mode clocked bus" (SPI, JTAG and SWD targets) (estimate).

### 0.2 Electrical and Pmod needs

| Protocol | Pins | Drive type | Native 3.3 V on TT IO? | External parts (Pmod) |
|---|---|---|---|---|
| UART (TTL) | TX, RX (+RTS/CTS) | push-pull | yes | none. RS-232: MAX3232. RS-485/DMX: MAX3485/THVD1450 + DE/RE pin + 120 Ω termination |
| SPI | SCLK, MOSI/COPI, MISO/CIPO, CS_n (×N) | push-pull (MISO tri-stated when CS_n is high, for a target) | yes | none (series 22-33 Ω for signal integrity is optional) |
| I2C | SCL, SDA | open-drain | emulate with `uio_oe`: drive 0 or Hi-Z | pull-ups: 4.7 kΩ for 100 kHz, 2.2 kΩ for 400 kHz, ~1 kΩ for Fm+ |
| SMBus/PMBus | + SMBALERT# | open-drain | as I2C | as I2C |
| JTAG | TCK, TMS, TDI, TDO, (TRST_n, SRST_n) | push-pull (SRST open-drain) | yes, for 3.3 V targets | level shifter (e.g. TXS0108E / 74LVC8T245) for 1.8 V targets |
| SWD | SWCLK, SWDIO (bidir), (nRESET) | push-pull, bidir SWDIO | yes, use `uio_oe` | none for 3.3 V targets |
| PS/2 | CLK, DATA | open-collector, 5 V | not 5 V tolerant (assume not) | BSS138-type bidirectional open-drain shifter + 5 V pull-ups (~4.7-10 kΩ), plus a 5 V supply for the device |
| CAN | TXD, RXD (logic) → CANH/CANL | differential bus | no (needs a transceiver) | SN65HVD230 (3.3 V) or TJA1051T/3 / MCP2562 (VIO pin) + 120 Ω termination |
| 1-Wire | DQ | open-drain | emulate with `uio_oe` | 4.7 kΩ pull-up to 3.3 V (an optional strong pull-up FET for parasitic power) |
| WS2812 | DIN/DOUT | push-pull | marginal (VIH = 0.7·VDD = 3.5 V at 5 V) | 74AHCT125 / SN74AHCT1G125 shifter to 5 V. Many strips work without one, but it isn't guaranteed |
| MDIO | MDC, MDIO | MDC push-pull, MDIO tri-state | yes (3.3 V PHYs) | 1.5 kΩ pull-up on MDIO (802.3 22.2.4.4 / typical PHY datasheets) (check spec) |
| USB LS/FS | D+, D− | differential, but LS/FS RX can use single-ended receivers | yes, through 3.3 V CMOS (the Pico-PIO-USB approach) | Device: 1.5 kΩ pull-up on D− for LS (D+ for FS) to 3.3 V. Host: 15 kΩ pull-downs on both lines. Series 22-27 Ω. ESD diode (e.g. USBLC6-2). Don't connect VBUS to the TT board's 3.3 V rail |
| 10BASE-T | TD+/TD−, RD+/RD− | differential, transformer-coupled | TX: two antiphase GPIOs + resistors. RX: needs a comparator | MagJack with integrated magnetics (e.g. HR911105A), TX resistor network (Pico-10BASE-T: 2 × 47 Ω + 470 Ω style), RX differential comparator / LVDS receiver (e.g. SN65LVDS2, TLV3501). See §11 |

The TT bidirectional `uio[7:0]` pins have a per-pin output enable, so open-drain emulation is: `out=0` always, toggle `oe`. The dedicated `uo_out` pins can't be tri-stated, so put every open-drain or bidir signal on `uio`. Check this against the TT IHP pin-mux docs (separate research file).

### 0.3 What must be hardware vs firmware at ~50-60 MHz

"HW" means a cycle-accurate datapath in RTL. "FW" means it can live in a soft CPU or microcode running at byte rate. "Either" means it depends on the engine design.

| Function | HW required? | Why |
|---|---|---|
| UART bit timing, start-bit detection, mid-bit sampling | HW (simple counter) | trivial in HW; FW at 921 kbaud would need ~54 cycles/bit of FW-precise timing |
| UART parity, framing, FIFO | HW or FW | byte rate |
| SPI shift register (any mode) | HW | bit rate up to tens of MHz |
| I2C START/STOP detection, glitch filter (tSP 50 ns), SCL stretching readback, arbitration-loss detection | HW | edge-relative timing |
| I2C target address match + ACK | HW is preferred, FW is possible if the engine stretches SCL while FW decides | tVD;ACK 3.45 µs (Sm) / 0.9 µs (Fm) |
| JTAG TAP state machine (target) | HW | TMS sampled every TCK edge |
| JTAG controller TMS/TDI sequencing | Either (byte vectors from FW, shifted in HW) | |
| SWD request parity, turnaround, ACK, 32-bit data + parity | HW shifter. Parity and ACK decisions can be HW or fast FW | target must answer within 1 turnaround cycle |
| CAN bit timing (tq, sync, resync/SJW), bit stuffing/destuffing, CRC-15, arbitration, ACK slot | HW | per-bit decisions at the sample point; the ACK slot needs a response within one bit |
| CAN error counters, error frames | HW (simplified) or FW | |
| USB NRZI enc/dec, bit stuffing/unstuffing, SYNC detection, SE0/EOP detection, DPLL | HW | per bit, 33-40 cycles/bit |
| USB CRC5 / CRC16 | HW (serial LFSR, cheap) | must append at line rate |
| USB handshake turnaround (respond within ~7.5 bit times ≈ 5 µs LS) | HW for ACK/NAK; data payload staged in a buffer by FW | |
| USB enumeration (descriptors, SETUP handling) | FW / ROM | byte rate, multi-ms budget |
| 10BASE-T Manchester enc/dec, clock recovery, preamble/SFD detection | HW | 6 cycles/bit at 60 MHz |
| Ethernet CRC-32 | HW (byte-parallel or bit-serial at 10 Mb/s) | FCS has to be appended at line rate |
| 10BASE-T NLP generation (100 ns every 16 ms) and link-pulse detection | HW (timer) | |
| ARP/ICMP/UDP framing | FW | byte rate; ~0.8 µs/byte at 10 Mb/s = ~48 cycles/byte at 60 MHz, so FW must stream from a buffer |
| 1-Wire slot timing | Either (µs-scale) | |
| 1-Wire CRC-8, ROM search | FW | |
| WS2812 bit encoder | HW (simple PWM) | 75 cycles/bit, ±150 ns tolerance |
| Manchester enc/dec (generic) | HW | |

---

## 1. UART (TTL asynchronous serial)

Signals: TX, RX (idle high). Optional RTS/CTS (active low).
Electrical: 3.3 V TTL directly. RS-232 needs a MAX3232 (inverting, ±5-15 V). RS-485 needs a transceiver plus a DE pin.

Framing: idle = 1, start bit = 0, 5-9 data bits LSB first, optional parity (even/odd/mark/space), 1/1.5/2 stop bits = 1. A break is the line held at 0 for longer than a whole frame.

Common bauds and integer divisors:

| Baud | div @50 MHz | err | div @60 MHz | err |
|---|---|---|---|---|
| 9600 | 5208 | +0.006 % | 6250 | 0 |
| 19200 | 2604 | +0.006 % | 3125 | 0 |
| 38400 | 1302 | +0.006 % | 1562 | +0.03 % |
| 57600 | 868 | +0.004 % | 1042 | −0.03 % |
| 115200 | 434 | +0.007 % | 521 | −0.03 % |
| 230400 | 217 | +0.007 % | 260 | +0.16 % |
| 460800 | 108 | +0.47 % | 130 | +0.16 % |
| 921600 | 54 | +0.47 % | 65 | +0.16 % |
| 1 M | 50 | 0 | 60 | 0 |
| 3 M | 16.67 → 17 (−2 %) | | 20 | 0 |

A fractional (phase-accumulator) baud generator removes nearly all of this error. It also makes the +92 ppm clock offset irrelevant.

Tolerance (check spec): for 8N1 with mid-bit sampling, the total allowed mismatch between the two ends is about ±4-5 % in theory. In practice keep each side within ±2 %. With 16x oversampling, the sampling uncertainty is 1/16 bit.

Sampling strategy:
- Run RX through a 2-FF synchronizer.
- Detect the falling edge and restart the bit counter there.
- Sample at mid-bit. A 3-sample majority (e.g. at 7/16, 8/16 and 9/16) gives noise immunity.
- Check the stop bit and flag framing errors. Detect a break when the data and stop bits are all 0.

HW/FW split: all bit timing in HW. FIFOs and any parity choice can be config registers. Autobaud (measure the start-bit or 0x55 width) is a nice extra and is cheap in HW.

Test peers:
- RP2350 UART on the demo board. Note that the RP2350 already talks to the TT chip, so check which pins it can reach.
- Any USB-UART: FT232R, CP2102, CH340.
- sigrok `uart` decoder.

Reference / VIP:
- `cocotbext-uart` (Forencich; UartSource/UartSink) - https://pypi.org/project/cocotbext-uart / https://github.com/alexforencich/cocotbext-uart
- RTL reference: https://github.com/alexforencich/verilog-uart

### 1a. DMX512 (it's UART over RS-485, not Manchester) (check spec)
- 250 kbaud, 8N2, over RS-485.
- A packet is: BREAK (TX ≥ 92 µs, RX must accept ≥ 88 µs), Mark-After-Break (TX ≥ 12 µs, RX accepts ≥ 8 µs), start code 0x00, then up to 512 slots. Maximum break is about 1 s.
- Source: ANSI E1.11-2008 (DMX512-A).
- Needs an RS-485 transceiver plus a DE pin on the Pmod.
- sigrok `dmx512` decoder.

---

## 2. SPI (modes 0-3)

Signals: SCLK, MOSI (COPI), MISO (CIPO), CS_n (active low, one per target). 3-wire variants share SIO. Dual/Quad SPI uses IO0-IO3.

Modes:

| Mode | CPOL | CPHA | Idle SCLK | Data sampled on | Data shifted on |
|---|---|---|---|---|---|
| 0 | 0 | 0 | low | rising | falling (first bit valid before the first edge) |
| 1 | 0 | 1 | low | falling | rising |
| 2 | 1 | 0 | high | falling | rising (first bit valid before the first edge) |
| 3 | 1 | 1 | high | rising | falling |

Bit order is usually MSB first (make it configurable). The word length is arbitrary (8/16/24/32 plus odd lengths for some ADCs).

Controller (ASIC drives SCLK):
- SCLK = f_clk / (2·N).
- The MISO sample point has to absorb the round trip: SCLK pad out (~5 ns) + target tCO (typically 5-15 ns for flash, up to 50+ ns for slow parts) + pad in (~5 ns) + synchronizer.
- Best practice is a programmable sample delay (sample k cycles after the launching edge) rather than sampling on the nominal edge. This is how many FPGA QSPI controllers handle it.
- Practical maximum ≈ 10-15 MHz (estimate). Up to 25-30 MHz should work for short traces if delay compensation is added.

Target (external SCLK): two options.
1. Oversample SCLK with the core clock (2-FF sync + edge detect). MOSI is sampled at the detected edge. MISO is updated after the detected shifting edge, so MISO valid ≈ 3-4 cycles + IO ≈ 60-80 ns after the SCLK edge. That must fit within half an SCLK period before the controller samples, so mode 0 ≈ ≤ 6-8 MHz at 60 MHz (estimate). It's simple and robust, and it's the recommended starting point.
2. Clock the shifter directly from SCLK (a separate clock domain, CDC to the core per byte). This reaches 20+ MHz, but it adds clock-tree and STA complexity in the TT flow and the pin has to be usable as a clock. [L, check TT guidance]

CS_n deassertion resets the bit counter. MISO must be tri-stated when CS_n is high (use `uio_oe`).

Test peers:
- RP2350 SPI (controller or target; PIO can do any mode).
- Bus Pirate 5 (RP2040-based).
- SPI flash (W25Q) for controller mode.
- sigrok `spi` decoder.

VIP: `cocotbext-spi` - https://pypi.org/project/cocotbext-spi. There's more than one package/fork using that name, so check the owner. It has SpiMaster and some target device models.

---

## 3. I2C (100 kHz / 400 kHz, controller and target)

Signals: SCL, SDA. Both are open-drain with external pull-ups.
Spec: NXP UM10204 rev 7 - https://www.nxp.com/docs/en/user-guide/UM10204.pdf

Timing (UM10204 Table 10) [H/M]:

| Parameter | Standard (100 kHz) | Fast (400 kHz) | Fast+ (1 MHz) |
|---|---|---|---|
| tHD;STA (START hold) | ≥ 4.0 µs | ≥ 0.6 µs | ≥ 0.26 µs |
| tLOW | ≥ 4.7 µs | ≥ 1.3 µs | ≥ 0.5 µs |
| tHIGH | ≥ 4.0 µs | ≥ 0.6 µs | ≥ 0.26 µs |
| tSU;STA (rep. START setup) | ≥ 4.7 µs | ≥ 0.6 µs | ≥ 0.26 µs |
| tHD;DAT | 0 (max 3.45 µs = tVD) | 0 (max 0.9 µs) | 0 |
| tSU;DAT | ≥ 250 ns | ≥ 100 ns | ≥ 50 ns |
| tr (rise) | ≤ 1000 ns | 20-300 ns | ≤ 120 ns |
| tf (fall) | ≤ 300 ns | ≤ 300 ns | ≤ 120 ns |
| tSU;STO | ≥ 4.0 µs | ≥ 0.6 µs | ≥ 0.26 µs |
| tBUF (bus free STOP→START) | ≥ 4.7 µs | ≥ 1.3 µs | ≥ 0.5 µs |
| tVD;DAT / tVD;ACK | ≤ 3.45 µs | ≤ 0.9 µs | ≤ 0.45 µs |
| tSP (spike suppression) | n/a | 0-50 ns | 0-50 ns |
| Cb (bus capacitance) | ≤ 400 pF | ≤ 400 pF | ≤ 550 pF |

Note that tLOW + tHIGH for Fast mode adds up to 1.9 µs. The rest of the 2.5 µs period goes to rise and fall times. A controller should use about 1.3 µs low and 1.2 µs high, i.e. 78/72 cycles at 60 MHz.

Framing:
- START is SDA falling while SCL is high. STOP is SDA rising while SCL is high. Repeated START is a START with no STOP before it.
- Byte = 8 bits MSB first, then 1 ACK bit (ACK = 0 driven by the receiver, NACK = 1).
- Address byte = 7-bit address + R/W̄ (1 = read). 10-bit addressing uses the `11110xx` prefix. General call is 0x00.
- Data changes only while SCL is low.

Hardware needs:
- Input filtering: a 2-FF sync, then a glitch filter of ≥ 50 ns. At 60 MHz that's ≥ 3 consecutive equal samples; use 4-8 for margin. Without it, slow edges give double-clocking.
- START/STOP detection on SDA edges while the filtered SCL is high. This must run continuously, even in the middle of a byte, because a STOP or START mid-byte has to abort.
- Controller clock stretching (synchronization): after releasing SCL, wait until SCL *reads back high* before starting the tHIGH count. This also handles slow rise times and multi-controller clock synchronization.
- Arbitration (multi-controller): whenever this controller releases SDA (sends 1) and reads 0 at SCL high, it has lost arbitration. It must then stop driving immediately and become a target or idle.
- Target clock stretching: the target holds SCL low after the ACK (or before it) when FW isn't ready. This lets a slower FW engine handle address match and data.
- Target ACK timing: drive SDA within tVD;ACK after the SCL falling edge, and hold it through SCL high. A hardware address comparator is strongly recommended. Clock stretching is the fallback.
- Bus-busy detection: busy after a START, free after a STOP + tBUF. Bus-stuck recovery is 9 SCL pulses + STOP.

Electrical: pull-ups on the Pmod (jumper-selectable 4.7 kΩ / 2.2 kΩ is a good idea). With tr = 0.8473·Rp·Cb: 4.7 kΩ × 100 pF gives 400 ns, OK for Sm but not Fm. 2.2 kΩ × 100 pF gives 186 ns, OK for Fm.

Test peers:
- Controller mode: any I2C sensor/EEPROM (24C02, BME280).
- Target mode: RP2350 I2C as controller, Bus Pirate, a Linux SBC with `i2cdetect`.
- sigrok `i2c` decoder.

VIP / reference:
- `cocotbext-i2c` (Forencich: I2cMaster, I2cMemory) - https://pypi.org/project/cocotbext-i2c
- RTL: https://github.com/alexforencich/verilog-i2c
- OpenCores i2c_master.

---

## 4. JTAG (IEEE 1149.1)

Signals: TCK, TMS, TDI, TDO (tri-stated when not shifting), optional TRST_n, plus the board-level SRST_n (open-drain).

Timing: TMS and TDI are sampled on the rising edge of TCK. TDO changes on the falling edge of TCK, and the controller samples it on the next rising edge (or a fast controller samples on the falling edge plus a delay).

TAP FSM (16 states): next state given TMS = 0 / TMS = 1.

| State | TMS=0 | TMS=1 |
|---|---|---|
| Test-Logic-Reset | Run-Test/Idle | Test-Logic-Reset |
| Run-Test/Idle | RTI | Select-DR |
| Select-DR-Scan | Capture-DR | Select-IR |
| Capture-DR | Shift-DR | Exit1-DR |
| Shift-DR | Shift-DR | Exit1-DR |
| Exit1-DR | Pause-DR | Update-DR |
| Pause-DR | Pause-DR | Exit2-DR |
| Exit2-DR | Shift-DR | Update-DR |
| Update-DR | RTI | Select-DR |
| Select-IR-Scan | Capture-IR | Test-Logic-Reset |
| Capture-IR … Update-IR | same pattern as DR | |

Rules:
- Five TCK cycles with TMS = 1 reach Test-Logic-Reset from any state.
- Capture-IR loads `...01` (LSB = 1, next = 0). IR and DR shifting is LSB first.
- Mandatory instructions: BYPASS (all ones, 1-bit DR = 0 on capture), IDCODE (32-bit, LSB = 1, optional but expected; it's the default DR after reset when present), EXTEST, SAMPLE/PRELOAD.

Roles:
- Controller (probe): FW provides TMS/TDI vectors and HW shifts them out (like the FTDI MPSSE). TCK is bounded by the TDO round trip, so roughly 10-15 MHz with a sample-delay knob (estimate).
- Target (emulated TAP): an oversampled TCK FSM with an IDCODE plus a user DR. TDO must change on the falling edge of TCK, which gives half a TCK period minus ~70 ns latency, so ≤ ~6-8 MHz (estimate). Easy to test with OpenOCD set to a low `adapter speed`.

Test peers:
- OpenOCD + a CMSIS-DAP / Raspberry Pi Debug Probe (debugprobe firmware on an RP2040/RP2350) driving the emulated TAP. Use `jtag newtap` with the IDCODE.
- The ASIC as a probe, against an STM32 or another MCU board.
- sigrok `jtag` decoder.
- For simulation: OpenOCD's `remote_bitbang` or `jtag_vpi` driver can drive the cocotb/Verilator model directly. That gives a real-software-in-the-loop testbench (check spec).

---

## 5. SWD (ARM Serial Wire Debug, ADIv5 / ADIv6)

Signals: SWCLK (driven by the host), SWDIO (bidirectional, about 100 kΩ pull-up), optional nRESET.
Spec: ARM IHI 0031 (ADIv5.2) - https://developer.arm.com/documentation/ihi0031/latest

Packet: fields in order, LSB first.

| Field | Bits | Driver | Notes |
|---|---|---|---|
| Start | 1 | host | always 1 |
| APnDP | 1 | host | 0 = DP, 1 = AP |
| RnW | 1 | host | 1 = read |
| A[2:3] | 2 | host | register address bits 2 and 3 |
| Parity | 1 | host | even parity over APnDP, RnW, A2, A3 |
| Stop | 1 | host | always 0 |
| Park | 1 | host | always 1 (driven, then released) |
| Trn | 1 (default, DLCR configurable 1-4) | none | turnaround |
| ACK | 3 | target | LSB first: OK = 0b001, WAIT = 0b010, FAULT = 0b100. All 1s = no target |
| (write) Trn | 1 | none | then the host drives |
| Data | 32 | host (W) / target (R) | LSB first |
| Parity | 1 | same | even parity over the 32 data bits |
| (read) Trn | 1 | none | back to the host |

The host drives SWDIO on the falling edge of SWCLK. The target samples on the rising edge and drives on the rising edge. The host samples on the rising edge. Idle cycles are SWDIO low with the clock running.

Line reset / selection [H/M]:
- Line reset: ≥ 50 SWCLK cycles with SWDIO high, then ≥ 2 idle (low) cycles.
- JTAG-to-SWD switch: 16-bit sequence 0xE79E (sent LSB first), then a line reset. The legacy older sequence is 0xEDB6.
- SWJ-DP v2 / dormant state: a 128-bit selection alert (`0x19BC0EA2 E3DDAFE9 86852D95 6209F392`), 4 cycles low, activation code 0x1A for SW-DP (8 bits), then a line reset.
- RP2040 and RP2350 use multi-drop SWD (DPv2): they need the dormant wakeup sequence plus a TARGETSEL write. Their TARGETSEL write has no ACK response. A first DPIDR read follows. Test on a simpler target first (STM32F103/F4).

Roles:
- Host (probe): FW supplies the request byte and data word. HW handles parity, turnaround and the ACK decision, with retry-on-WAIT in FW.
- Target emulation: the ASIC must put the ACK on SWDIO right after the turnaround cycle (within one SWCLK period). Oversampling bounds SWCLK to about ≤ 4-8 MHz (estimate). OpenOCD and pyOCD let you set a low clock.

Test peers:
- Raspberry Pi Debug Probe / Pico running debugprobe + OpenOCD (as host when the ASIC emulates the target).
- STM32 "blue pill" or Nucleo as the target when the ASIC is the host.
- sigrok `swd` decoder.
- OpenOCD's `remote_bitbang` supports SWD (OpenOCD ≥ 0.12) (check spec), so it can drive the RTL sim.

---

## 6. PS/2 keyboard / mouse

Signals: CLK, DATA. Both open-collector, 5 V bus, pull-ups in the 1-10 kΩ range on the host.
Reference: Adam Chapweske's protocol write-up (archived) - https://web.archive.org/web/2003/http://www.computer-engineering.org/ps2protocol/

Electrical: use a bidirectional open-drain level shifter (BSS138 + 10 kΩ pull-ups each side) and 5 V for the device. Don't drive 5 V into TT pads (assume they aren't 5 V tolerant).

Device-to-host [H/M]:
- The device generates CLK at 10-16.7 kHz (high and low each 30-50 µs).
- Frame: 11 bits = start 0, 8 data bits LSB first, odd parity, stop 1.
- The device changes DATA while CLK is high. The host reads DATA on the falling edge of CLK.

Host-to-device:
1. Host pulls CLK low for ≥ 100 µs (inhibit).
2. Host pulls DATA low (request-to-send), then releases CLK.
3. The device clocks 8 data bits + parity + stop. The host changes DATA while CLK is low and the device samples on the rising edge.
4. After stop, the device sends an ACK (DATA low for one clock).

Timeouts: device response ≤ 15 ms after the inhibit release; packet within 2 ms.

Roles: emulate a keyboard (generate the clock; set-1 / set-2 scan codes, typematic, 0xAA BAT after reset, respond to 0xFF/0xED/0xF2) or act as the host. All µs-scale, so a FW-driven bit engine is fine. The core needs only open-drain IO, filtering and a timer.

Test peers:
- A PC with a PS/2 port or a USB-PS/2 converter (many passive adapters only work with dual-protocol devices).
- A real PS/2 keyboard for host mode.
- sigrok `ps2` decoder.

---

## 7. 1-Wire (Maxim / Analog Devices)

Signals: DQ, open-drain with a 4.7 kΩ pull-up to 3.3 V (or 5 V; 3.3 V is fine for DS18B20).
Reference: Maxim AN126 "1-Wire Communication Through Software" - https://www.analog.com/en/technical-articles/1wire-communication-through-software.html

Standard-speed timing (check spec), from the AN126 recommended values in µs:

| Operation | Timing |
|---|---|
| Reset | master low H = 480, release, sample presence at I = 70, then wait J = 410 |
| Write 1 | low A = 6, release, wait B = 64 |
| Write 0 | low C = 60, release, wait D = 10 |
| Read | low A = 6, release, sample at E = 9 (≤ 15 µs from the falling edge), wait F = 55 |
| Presence (target side) | target waits 15-60 µs after the reset release, then pulls low for 60-240 µs |

Overdrive mode is about 10x faster (reset 70 µs, A ≈ 1 µs, etc.).

Data: LSB first. The 64-bit ROM ID is an 8-bit family code, a 48-bit serial and an 8-bit CRC.
CRC-8 (Dallas/Maxim): polynomial x⁸+x⁵+x⁴+1 = 0x31 (reflected 0x8C), init 0x00. ROM commands: 0x33 Read, 0x55 Match, 0xCC Skip, 0xF0 Search, 0xEC Alarm Search.

HW/FW: slot generation and sampling are cheap in HW (a timer with programmable thresholds). ROM search and the CRC are easy in FW. As a target (emulating a DS18B20) you need presence-pulse generation and read-slot response within about 15 µs, which is easy.

Test peers:
- DS18B20, DS2401.
- RP2350 PIO 1-Wire (pico-examples has a onewire example) (check spec).
- sigrok `onewire_link` + `onewire_network` decoders.

---

## 8. CAN (Classical CAN 2.0A/B, ISO 11898-1)

Signals (logic side): TXD (ASIC → transceiver) and RXD (transceiver → ASIC). Dominant = 0, recessive = 1.
Electrical: a transceiver is mandatory. SN65HVD230/231/232 is native 3.3 V. TJA1051T/3 and MCP2562 have a VIO pin and a 5 V bus side. Add 120 Ω termination at each end of the bus. The ASIC never touches CANH/CANL.

Frame (base format):
- SOF (1 dominant)
- ID[10:0]
- RTR
- IDE (dominant = base)
- r0
- DLC[3:0]
- Data (0-8 bytes, MSB first)
- CRC[14:0]
- CRC delimiter (recessive)
- ACK slot (transmitter sends recessive; every receiver with a correct CRC drives dominant)
- ACK delimiter (recessive)
- EOF (7 recessive)
- IFS (3 recessive)

Extended frames use SRR + IDE = recessive + an 18-bit ID extension.

Bit stuffing: after 5 consecutive identical bits, insert the complement. It applies from SOF through the end of the CRC sequence. The CRC delimiter, ACK and EOF aren't stuffed. Six identical bits seen by a receiver mean a stuff error.

CRC-15: polynomial x¹⁵+x¹⁴+x¹⁰+x⁸+x⁷+x⁴+x³+1 = 0x4599, init 0. It's computed over the de-stuffed SOF through the end of the data field.

Arbitration: wired-AND. Each transmitter compares RXD with TXD at the sample point. If it sent recessive and read dominant, it lost arbitration and becomes a receiver immediately. A lower ID wins.

Bit timing:
- One bit = Sync_Seg (1 tq) + Prop_Seg + Phase_Seg1 + Phase_Seg2. That's typically 8-25 tq.
- The sample point sits at the end of Phase_Seg1. CANopen recommends about 87.5 %; 75-87.5 % is common.
- Hard sync happens on the SOF recessive-to-dominant edge. Resync on other recessive-to-dominant edges shifts the phase by up to SJW (1-4 tq).
- Prop_Seg must cover twice the bus + transceiver loop delay. For example, TJA1051 loop delay is ≤ 255 ns, plus 2 × ~10 ns TT IO, plus ~2-3 cycles of synchronizer.

| Bitrate | f_clk | Prescaler | tq | tq/bit | Example split (sync/prop+ph1/ph2) | Sample point |
|---|---|---|---|---|---|---|
| 1 Mb/s | 60 MHz | 4 | 66.7 ns | 15 | 1 + 11 + 3 | 80 % |
| 1 Mb/s | 50 MHz | 5 | 100 ns | 10 | 1 + 7 + 2 | 80 % |
| 500 kb/s | 60 MHz | 6 | 100 ns | 20 | 1 + 16 + 3 | 85 % |
| 500 kb/s | 50 MHz | 5 | 100 ns | 20 | 1 + 16 + 3 | 85 % |
| 250 kb/s | 60 MHz | 12 | 200 ns | 20 | 1 + 16 + 3 | 85 % |
| 125 kb/s | 50/60 MHz | 20/24 | 400 ns | 20 | 1 + 16 + 3 | 85 % |

(estimate) The splits above are illustrative. Use a CiA bit-timing calculator (e.g. bittiming.can-wiki.info) for the final values.

Error handling (spec-required for a compliant node):
- Error types: bit, stuff, CRC, form and ACK errors.
- Error flags: 6 dominant (active) or 6 recessive (passive) bits, plus an 8-recessive-bit delimiter.
- TEC/REC counters: error passive when TEC or REC > 127; bus-off when TEC > 255; recovery takes 128 × 11 recessive bits.
- A listen-only / sniffer mode is a good, cheap first milestone. A full controller is substantial RTL (the SJA1000 clone is about 1-2k LUTs) (estimate).

Test peers:
- USB-CAN adapter: CANable / candleLight (gs_usb, works with Linux SocketCAN), PEAK PCAN-USB.
- RP2350 running can2040 (Kevin O'Connor's PIO CAN, https://github.com/KevinOConnor/can2040) plus a second transceiver. That's a test peer on a demo board.
- sigrok `can` decoder (operates on RXD/TXD).

Reference RTL:
- OpenCores `can` (SJA1000-compatible).
- CTU CAN FD (https://gitlab.fel.cvut.cz/canbus/ctucanfd_ip_core). Large, but has an excellent test suite.
- Bosch CAN 2.0 spec PDF (http://esd.cs.ucr.edu/webres/can20.pdf).

---

## 9. WS2812 / WS2812B (NeoPixel)

Signal: DIN (and DOUT when emulating a pixel chain). 5 V logic. A 3.3 V high is below VIH = 0.7 × VDD = 3.5 V, so use a 74AHCT125 (or a 74HCT) on the Pmod.

Timing (WS2812B datasheet) (check spec):

| Symbol | Nominal | Tolerance | @60 MHz cycles |
|---|---|---|---|
| T0H | 0.40 µs | ±150 ns | 24 |
| T1H | 0.80 µs | ±150 ns | 48 |
| T0L | 0.85 µs | ±150 ns | 51 |
| T1L | 0.45 µs | ±150 ns | 27 |
| Bit period | 1.25 µs | ±600 ns | 75 |
| RESET (latch) | ≥ 50 µs (WS2812B-V5 / newer: ≥ 280 µs) | | ≥ 16 800 |

Real parts are lenient. In practice the 0/1 discrimination threshold sits at about 0.55-0.65 µs high time (Josh Levine, "NeoPixels revealed" - https://wp.josh.com/2014/05/13/ws2812-neopixels-are-not-so-finicky-once-you-get-to-know-them/) (check spec).

Data: 24 bits per pixel, GRB order, MSB first. Each pixel consumes the first 24 bits and re-shapes and forwards the rest.

Emulating a pixel (receiver): measure the high time against a threshold (~0.6 µs = 36 cycles), shift in 24 bits, then forward the rest. Detect the latch by a low time over the reset threshold.

Test peers:
- An LED strip.
- RP2350 PIO ws2812 example (pico-examples/pio/ws2812).
- sigrok `rgb_led_ws281x` decoder.

---

## 10. USB 1.1 Low Speed (1.5 Mb/s) - stretch goal

Spec: USB 2.0 spec, chapters 7 (electrical) and 8 (protocol) - https://www.usb.org/document-library/usb-20-specification
Readable guides:
- "USB in a NutShell" - https://www.beyondlogic.org/usbnutshell/
- usbmadesimple - https://www.usbmadesimple.co.uk/

Signals: D+, D−. LS/FS use 3.3 V single-ended signalling (VOH 2.8-3.6 V, VOL ≤ 0.3 V), so TT 3.3 V IO is electrically compatible. This is the same approach V-USB and Pico-PIO-USB use.

Line states (LS):

| State | D+ | D− | Meaning |
|---|---|---|---|
| J (idle) | 0 | 1 | LS idle (the opposite of FS) |
| K | 1 | 0 | |
| SE0 | 0 | 0 | EOP / reset / disconnect |
| SE1 | 1 | 1 | illegal |

Pull-ups:
- An LS device has a 1.5 kΩ pull-up on D− to 3.0-3.6 V.
- A host has 15 kΩ pull-downs on both lines.
- Connect detect happens when D− is high for ≥ 2.5 µs.

Encoding:
- NRZI: a 0 is a transition and a 1 is no transition.
- Bit stuffing: after 6 consecutive 1s, insert a 0 (which forces a transition). The receiver drops the bit after six 1s. A seventh 1 is a stuff error.
- SYNC: 8 bits `00000001`, i.e. KJKJKJKK on the wire.
- PID: 4-bit PID + 4-bit complement, LSB first.
- EOP: SE0 for 2 bit times, then J for 1 bit time.
- All fields are LSB first.

CRCs:

| CRC | Poly | Init | Residual (good) | Coverage |
|---|---|---|---|---|
| CRC5 | x⁵+x²+1 (0x05) | 11111 | 01100 | token ADDR + ENDP (11 bits), transmitted inverted, MSB first |
| CRC16 | x¹⁶+x¹⁵+x²+1 (0x8005) | 0xFFFF | 0x800D | data payload, transmitted inverted |

Timing / tolerance:
- LS data rate is ±1.5 % (15 000 ppm). That's loose, so the RP2350 clock is irrelevant here.
- LS jitter budget is large (about ±25 ns consecutive transitions; host-side details are in chapter 7) (check spec).
- Keep-alive: for LS, the host sends a bare EOP (SE0 for 2 bit times) every 1 ms instead of a SOF. If a device sees 3 ms of idle, it enters suspend.
- Reset: the host drives SE0 for ≥ 10 ms. A device treats SE0 longer than 2.5 µs as reset.
- Inter-packet: a device must answer (handshake or data) within 7.5 bit times of the EOP. The host times out after 16-18 bit times (check spec).
- LS devices: control and interrupt endpoints only, max packet 8 bytes. Interrupt polling interval is ≥ 10 ms.

Hardware at 50/60 MHz (33.33 / 40 cycles per bit):
- RX:
  1. Run each line through a 2-FF sync.
  2. Classify J/K/SE0 with an SE0 filter (SE0 must persist for at least 1 bit; reject SE0 glitches under about 210 ns on LS) (check spec).
  3. A DPLL: on each J/K transition, reset a phase counter to 0. Sample at ~half a bit (≈ 17/20 cycles). At 50 MHz use a fractional accumulator, or alternate 33/34-cycle periods.
  4. NRZI decode, then destuff, then SYNC detect.
  5. Shift bytes into a FIFO and check PID/CRC.
- TX: shift register, then stuffer, then NRZI, then drive both lines. Generate SE0 for the EOP and tri-state when done.
- Handshake engine: hardware state for ACK/NAK/STALL and DATA0/1 toggle per endpoint, so it meets the 7.5-bit-time turnaround (~5 µs, ~300 cycles). FW can pre-load the IN buffer and decide NAK vs data.
- FW: enumeration (GET_DESCRIPTOR, SET_ADDRESS, SET_CONFIGURATION), HID report descriptors. Keep descriptors in ROM or registers.
- Host mode (emulating a host to a LS keyboard): also needs a 1 ms keep-alive generator and reset generation. Pico-PIO-USB proves this is doable in a simple PIO-like engine.

Full speed (12 Mb/s):
- At 60 MHz that's 5 samples per bit. TX is easy if the clock were 48/60 MHz, but 60/12 = 5 is an integer, so TX works.
- RX with 5x oversampling plus a 2-FF sync is very tight against the ±0.25 % / jitter budget.
- Pico-PIO-USB runs FS at a 120 MHz sysclk (10x) (check spec).
- Treat FS as not a goal (estimate).

Test peers:
- PC USB host. Linux `dmesg` / `lsusb -v`. Wireshark with usbmon shows the descriptors. Plug in through a USB hub; a hub is often more tolerant and shields the root port.
- RP2350 running Pico-PIO-USB as a host or device (it supports LS).
- A real LS keyboard or mouse for host mode.
- Logic analyzer at ≥ 12 MS/s for LS (≥ 24 is better). sigrok `usb_signalling` → `usb_packet` → `usb_request` decoders.
- Cynthion / Great Scott Gadgets (with LUNA) as a protocol analyzer, if available.

Reference implementations:
- V-USB (AVR bit-banged LS device) - https://github.com/obdev/v-usb. Its timing comments are invaluable.
- Pico-PIO-USB - https://github.com/sekigon-gonnoc/Pico-PIO-USB (PIO NRZI/stuffing, host and device, LS and FS).
- TinyUSB for descriptor and stack logic - https://github.com/hathach/tinyusb
- RTL:
  - no2usb (smunaut, FS) - https://github.com/no2fpga/no2usb
  - LUNA (Amaranth) - https://github.com/greatscottgadgets/luna
  - ValentyUSB / tinyfpga_bx_usbserial - https://github.com/davidthings/tinyfpga_bx_usbserial
- VIP:
  - No `cocotbext-usb` package was found.
  - The closest is Antmicro's cocotb_usb / usb-test-suite (FS-oriented, USB 1.1) - https://github.com/antmicro/usb-test-suite-cocotb-usb, docs at https://usb-test-suite.readthedocs.io/
  - Expect to adapt it for LS (bit time, J/K polarity) or write a small Python NRZI/stuff model (check spec).

---

## 11. 10BASE-T Ethernet (IEEE 802.3 Clause 14) - stretch goal

Spec: IEEE 802.3 Clause 14 (10BASE-T MAU) and Clause 3/4 (frame/MAC). The IEEE GET program offers it free - https://standards.ieee.org/ieee/802.3/

Signals: TD+/TD− (transmit pair) and RD+/RD− (receive pair). They are transformer-coupled (1:1 magnetics, 100 Ω cable).

Line coding:
- Manchester at 10 Mb/s, so the half-bit cell is 50 ns.
- IEEE 802.3 convention: data 1 = low→high transition mid-bit, data 0 = high→low. On the wire it's the *second* half that equals the bit value.
- Bytes are sent LSB first.

Frame:
- Preamble: 7 × 0x55
- SFD: 0xD5 (on the wire 10101011, LSB first)
- Destination MAC (6)
- Source MAC (6)
- EtherType/Length (2)
- Payload (46-1500, pad to 46)
- FCS (4)

The minimum frame without the preamble is 64 bytes. The IFG is 96 bit times = 9.6 µs.

CRC-32:
- Poly 0x04C11DB7 (reflected 0xEDB88320), init 0xFFFFFFFF, final XOR 0xFFFFFFFF.
- It covers DA through the end of the payload.
- The FCS is transmitted least-significant byte first, bit-reflected per the standard.
- The residual over a good frame + FCS is 0xC704DD7B (or 0xDEBB20E3 in the reflected representation).

End of frame (TP_IDL) (check spec):
- After the last bit, the transmitter holds a positive differential level for ≥ 250 ns (≈ 2-3 bit times) and then goes to 0 V differential (idle, no transitions).
- Receivers detect end-of-packet as a missing mid-bit transition.
- Exact limits: Clause 14.3.1.2.1, flagged to verify.

Link integrity - NLP [H/M]:
- When idle, transmit a Normal Link Pulse: a single positive pulse of about 100 ns width, every 16 ms ± 8 ms (8-24 ms).
- Receiver link_test: a pulse must be seen within link_test_max (50-150 ms), and pulses closer than link_test_min (2-7 ms) are ignored (check spec).
- If no NLPs (or frames) arrive, the link partner reports link down and drops your frames.
- Data frames also count as link activity, so a device sending a packet more often than every 16 ms doesn't strictly need NLPs, though sending them is still recommended.
- Autonegotiation (FLP) is optional. FLP bursts are 17-33 pulses spaced 62.5 µs ±7 µs (clock pulses every 125 µs). An NLP-only device is detected via parallel detection as 10BASE-T half-duplex. A switch will then run 10 Mb/s half duplex, so the ASIC should avoid transmitting while receiving (no CSMA/CD collision handling is needed for basic tests on a lightly loaded switch port, but expect occasional late-collision weirdness) (check spec).

Electrical (TX) (check spec):
- The spec wants 2.2-2.8 V peak differential into 100 Ω.
- Pico-10BASE-T drives TX+ and TX− from two GPIOs in antiphase, through series resistors, into the magnetics. The hardware listed is 2 × 47 Ω + 470 Ω plus an RJ45 (check spec).
- Many switches accept this lower swing. Tom's Hardware notes a different turns ratio may help at 3.3 V (check spec).
- A pre-emphasis / 3-level idle (both pins low = 0 V differential) is needed for TP_IDL. That's why two independent GPIOs are used rather than one plus an inverter.

Electrical (RX) [L/M]:
- The received differential is about 300 mV to 2.8 V after the cable. The squelch rejects < 300 mV peak and accepts > 585 mV (check spec).
- TT digital inputs can't do this directly. Use a differential comparator or LVDS receiver (e.g. SN65LVDS2/DS90LV028 with an AC-coupled, biased input, or a TLV3501-class comparator) on the Pmod, giving a clean 3.3 V Manchester bitstream to one TT input. A second comparator / threshold for squelch is optional.
- holysnippet's pico_eth RX approach uses a small passive network into the RP2040 input [M, check the schematic].
- Recommendation: TX-only first (UDP transmit like Pico-10BASE-T v1), then add RX.

Clocking:
- 10 Mb/s Manchester needs 20 MHz edges. At 60 MHz that's 3 cycles per half-bit, which is clean. At 50 MHz it's 2.5, which is impossible without jitter, so run at 60 MHz (or 40/80).
- ±100 ppm is required for the transmit clock. The measured +92 ppm board is within spec but has almost no margin; it may be fine on other boards.
- A link partner won't care much in practice (receivers recover the clock per packet).
- RX worst-case drift is ±200 ppm across 1518 bytes: 12 144 bits × 200 ppm ≈ 2.4 bits cumulative. So the RX must track edges (resync on every mid-bit transition), not free-run.

RX decoding at 60 MHz (6 samples per bit, 3 per half-bit) (estimate):
1. Detect carrier (activity).
2. Lock on preamble transitions.
3. Find the mid-bit transitions: transitions that occur 4-8 samples after the previous mid-bit transition (nominal 6). A transition at 3 samples is a bit-boundary transition, which is ignored.
4. The sampled value just after a mid-bit transition is the bit.
5. Detect the SFD (…10101011).
6. Shift bytes and run CRC-32.
7. End-of-frame = no transition for more than about 9 samples.

Jitter allowance from Clause 14 is about ±13.5 ns at the receiver input (check spec). At 16.7 ns per sample this is marginal. Consider sampling the RX input on both clock edges (DDR flop, 120 MS/s effective) if the TT IHP flow allows it. Simulate this with jitter injection.

Test peers:
- A managed switch with port statistics showing 10M half-duplex link up, an RX-error counter and port mirroring.
- A PC NIC forced to 10 Mb/s half-duplex (Linux `ethtool -s eth0 speed 10 duplex half autoneg off`) running Wireshark; `tcpdump -e` shows raw frames. Broadcast UDP is easiest to see.
- RP2350 running Pico-10BASE-T as a second "known-good" transmitter to validate your RX path.
- Logic analyzer / scope at ≥ 100 MS/s; 200+ is better. Cheap 24 MHz FX2 analyzers can't capture this.

Reference implementations:
- Pico-10BASE-T (kingyoPiyo; RP2040 PIO 10BASE-T TX, UDP) - https://github.com/kingyoPiyo/Pico-10BASE-T
- pico_eth (holysnippet; RP2040 PIO 10BASE-T + lwIP, includes RX) - https://github.com/holysnippet/pico_eth_doc
- fpga4fun 10BASE-T (classic FPGA TX/RX with schematic) - https://www.fpga4fun.com/10BASE-T.html
- Pico-100BASE-TX (steve-m) - for comparison only.
- VIP: `cocotbext-eth` (Forencich) - https://github.com/alexforencich/cocotbext-eth. It models MII/GMII/RGMII/XGMII and provides `GmiiFrame` CRC helpers; it has no 10BASE-T Manchester line model. Reuse its frame/CRC classes and write a small Manchester driver/monitor in Python (check spec).

---

## 12. MDIO / MDC (IEEE 802.3 Clause 22 / 45)

Signals: MDC (station → PHY, ≤ 2.5 MHz per Clause 22; many PHYs accept more), MDIO (bidir, open-drain-ish with a ~1.5 kΩ pull-up).

Clause 22 frame:
- PRE: 32 × 1
- ST: 01
- OP: 10 = read, 01 = write
- PHYAD: 5 bits
- REGAD: 5 bits
- TA: write = `10` driven by the station. Read = `Z0` (the station releases and the PHY drives 0 in the second bit)
- DATA: 16 bits, MSB first
- IDLE: Z

Clause 45:
- ST = 00.
- OP: 00 = address, 01 = write, 11 = read, 10 = post-read-increment.
- PRTAD and DEVAD are 5 bits each, followed by 16-bit address or data.

Timing (check spec): the station drives MDIO with ≥ 10 ns setup and hold around the rising edge of MDC. The PHY drives the read data 0-300 ns after the rising edge of MDC, and the station samples on the next rising edge.

HW/FW: trivial in HW (a 64-bit shift sequence). FW can bit-bang it at µs rates.

Test peers:
- Any PHY breakout (LAN8720, DP83848, KSZ8081). Read register 2/3 for the PHY ID.
- sigrok `mdio` decoder.
- Emulating a PHY's management interface (the target side) is also easy.

---

## 13. Generic Manchester and other line codes

- IEEE 802.3 Manchester: 1 = low→high. G.E. Thomas is the inverse. Make polarity a config bit.
- Encode: output = bit XOR clk_half.
- Decode: the same mid-bit-transition DPLL as §11, with programmable samples per bit.
- Uses:
  - DALI (1200 b/s, bi-phase).
  - Many RF/IR remotes. IR NEC is pulse-distance, not Manchester; RC5 is Manchester at 1.778 ms per bit.
  - Biphase-mark (S/PDIF, AES3) is a different code: it has a transition at every bit boundary, plus one mid-bit for a 1.
- sigrok has `ir_rc5`, `ir_nec`, `spdif` decoders. I couldn't confirm a generic `manchester` decoder (check `sigrok-cli -L`).

---

## 14. Cross-cutting implementation notes

1. One generic engine family covers most of this. A programmable "bit engine" (like RP2040 PIO), with:
   - a shift register with configurable direction and width,
   - a baud/tq phase accumulator,
   - edge-resync (DPLL),
   - pin OE control,
   - a pluggable stuffer (N-of-same insert: CAN = 5 any value, USB = 6 ones),
   - an NRZI/Manchester encoder,
   - a configurable CRC LFSR (poly, width, init, reflect, xorout),

   covers UART, SPI, I2C (with START/STOP detection added), JTAG, SWD, PS/2, 1-Wire, WS2812, MDIO, CAN, USB-LS and 10BASE-T.
2. CRC parameters to support:
   - CRC5-USB (0x05/5)
   - CRC16-USB (0x8005/16, init 1s, reflected)
   - CRC15-CAN (0x4599/15, init 0)
   - CRC8-Maxim (0x31/8 reflected)
   - CRC32-Ethernet (0x04C11DB7/32, init 1s, reflected, xorout 1s)
   - optional CRC-CCITT (0x1021)

   A single serial LFSR of up to 32 bits with a poly register and a width mask covers all of them. It runs at 1 bit per cycle, which is far above any of these line rates.
3. Synchronizer budget: every input goes through a 2-FF sync. The TT IHP IO round trip is about 10 ns, and the output toggle ceiling is about 66 MHz. A 20 MHz Manchester half-bit edge rate is fine for TX.
4. Fractional clocking: use phase accumulators (e.g. a 24-bit NCO) for UART, USB-LS at 50 MHz and WS2812. That also allows ppm trimming to compensate for the RP2350 clock error.
5. Polarity and pin muxing: every protocol should allow per-pin inversion and choice of uio vs uo, since open-drain and bidir signals need `uio`.

---

## 15. Test equipment summary

| Tool | Useful for | Notes |
|---|---|---|
| RP2350 on the TT demo board (MicroPython / C SDK + PIO) | UART, SPI, I2C, 1-Wire, WS2812, PS/2, CAN (can2040 + transceiver), USB LS host/device (Pico-PIO-USB), 10BASE-T TX (Pico-10BASE-T) | it already generates the clock; check which RP2350 GPIOs reach the TT pins / Pmods |
| Separate Raspberry Pi Pico / Pico 2 | same as above, plus debugprobe for JTAG/SWD | cheap and independent |
| Bus Pirate 5/6 | UART, I2C, SPI, 1-Wire, WS2812, (JTAG) | interactive |
| Glasgow Interface Explorer | many applets incl. JTAG, SWD, I2C, SPI, UART | FPGA-based, very flexible |
| USB-UART (FT232/CP2102), FT2232H (MPSSE) | UART, SPI/I2C/JTAG controller | OpenOCD's ftdi driver |
| CANable / candleLight / PCAN-USB | CAN | SocketCAN + `candump` / `cansend` |
| PC + Wireshark/usbmon | USB LS device | |
| Managed switch + PC NIC forced to 10HD | 10BASE-T | |
| Logic analyzer: Saleae Logic Pro / DSLogic (≥ 100 MS/s) | everything incl. 10BASE-T | cheap FX2 24 MS/s clones are OK for everything except 10BASE-T and marginal for USB-LS |
| sigrok/PulseView decoders | uart, spi, i2c, jtag, swd, ps2, can, onewire_link/onewire_network, rgb_led_ws281x, mdio, dmx512, usb_signalling/usb_packet/usb_request | full list: `sigrok-cli -L`, https://sigrok.org/wiki/Protocol_decoders |
| Oscilloscope ≥ 100 MHz | 10BASE-T eye, I2C rise times, USB edges | |

## 16. Simulation / verification components

| Protocol | VIP | URL | Notes |
|---|---|---|---|
| UART | cocotbext-uart | https://github.com/alexforencich/cocotbext-uart | UartSource/UartSink |
| SPI | cocotbext-spi | https://pypi.org/project/cocotbext-spi | check which fork |
| I2C | cocotbext-i2c | https://github.com/alexforencich/cocotbext-i2c | I2cMaster, I2cMemory |
| Ethernet frames | cocotbext-eth | https://github.com/alexforencich/cocotbext-eth | MII/GMII only; write a Manchester shim |
| USB 1.1 | antmicro usb-test-suite-cocotb-usb | https://github.com/antmicro/usb-test-suite-cocotb-usb | FS-oriented; adapt for LS |
| JTAG / SWD | OpenOCD remote_bitbang / jtag_vpi into the sim | https://openocd.org/doc/html/Debug-Adapter-Configuration.html | real host software in the loop |
| CAN | CTU CAN FD testbench (VHDL, VUnit) as a model; or write a Python bit-level model | https://gitlab.fel.cvut.cz/canbus/ctucanfd_ip_core | (check spec) |
| 1-Wire, PS/2, WS2812, MDIO | write small cocotb coroutines (≤ 100 lines each) | - | simple |

---

## 17. Open questions and uncertainty flags

1. TT IHP pad characteristics. Input hysteresis (Schmitt?), max input toggle rate, whether `uio` OE switching is fast enough for SWD/MDIO turnaround (it is µs-scale, so almost certainly yes). Also whether any pin can be used as a clock input for SPI/JTAG target modes. → Check in TT docs.
2. 10BASE-T RX jitter margin at 6 samples per bit, and whether DDR input sampling is possible in the TT flow. → Simulate with Clause 14 jitter numbers. Check the exact TP_IDL and link_test values in Clause 14.
3. 10BASE-T TX amplitude with 3.3 V CMOS plus a resistor network: switch acceptance varies by vendor. → Test with 2-3 different switches.
4. ±100 ppm: the +92 ppm board is in spec, but other boards may not be. Measure each demo board, and consider a ppm-trim NCO for TX timing (a trim doesn't fix the reference itself, but the NCO approach works when the TX is NCO-driven at a multiple).
5. USB LS response time (7.5 bit times) vs the FW engine latency. Pre-staged handshake logic is required.
6. RP2350/RP2040 as SWD targets need DPv2 multidrop/dormant handling. Use a simpler STM32 target first.
7. WS2812 3.3 V drive: works on many strips without a shifter but isn't guaranteed. Put an AHCT buffer on the Pmod.
8. No cocotbext-usb package exists under that name (as of this search). Adapt Antmicro's or write your own.

## Sources

- Jane Street competition post: https://blog.janestreet.com/protocol-emulator-asic-competition/
- NXP I2C UM10204: https://www.nxp.com/docs/en/user-guide/UM10204.pdf
- ARM ADIv5.2 (SWD): https://developer.arm.com/documentation/ihi0031/latest
- USB 2.0 spec: https://www.usb.org/document-library/usb-20-specification
- USB in a NutShell: https://www.beyondlogic.org/usbnutshell/
- IEEE 802.3 (free via the GET program): https://standards.ieee.org/ieee/802.3/
- TI DP83822 NLP description (100 ns every 16 ms): https://www.ti.com/document-viewer/lit/html/SNLA266B/GUID-28B42160-71A8-4118-8A23-1A57315F876C
- TI DP83848 NLP detection: https://ti.com/document-viewer/DP83848-EP/datasheet/normal-link-pulse-detection-and-generation-snls3414772
- Bosch CAN 2.0: http://esd.cs.ucr.edu/webres/can20.pdf
- can2040: https://github.com/KevinOConnor/can2040
- Maxim AN126 (1-Wire): https://www.analog.com/en/technical-articles/1wire-communication-through-software.html
- WS2812 timing analysis: https://wp.josh.com/2014/05/13/ws2812-neopixels-are-not-so-finicky-once-you-get-to-know-them/
- Pico-PIO-USB: https://github.com/sekigon-gonnoc/Pico-PIO-USB
- V-USB: https://github.com/obdev/v-usb
- Pico-10BASE-T: https://github.com/kingyoPiyo/Pico-10BASE-T
- pico_eth: https://github.com/holysnippet/pico_eth_doc
- Hackaday on Pico-10BASE-T: https://hackaday.com/2022/08/26/bit-banged-ethernet-on-the-raspberry-pi-pico
- Elektor on Pico-10BASE-T parts: https://www.elektormagazine.com/news/10base-t-ethernet-bit-banged-on-a-raspberry-pi-pico
- Tom's Hardware on Pico Ethernet: https://www.tomshardware.com/news/raspberry-pi-pico-ethernet-hack
- fpga4fun 10BASE-T: https://www.fpga4fun.com/10BASE-T.html
- TP_IDL discussion: https://forums.cabling-design.com/ethernet/about-link-test-pulse-836-.htm
- Antmicro USB test suite: https://usb-test-suite.readthedocs.io/en/latest/
- cocotbext-uart: https://pypi.org/project/cocotbext-uart
- cocotbext-i2c: https://pypi.org/project/cocotbext-i2c
- cocotbext-spi: https://pypi.org/project/cocotbext-spi
- cocotb extensions doc: https://docs.cocotb.org/en/v1.9.2/extensions.html
- sigrok decoders: https://sigrok.org/wiki/Protocol_decoders
