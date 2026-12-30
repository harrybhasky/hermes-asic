# Prior art: programmable-IO / protocol-engine architectures

Research for the Jane Street protocol-emulator ASIC competition
(https://blog.janestreet.com/protocol-emulator-asic-competition/). Target: Tiny Tapeout IHP SG13CMOS5L, 8x4 tiles.


Local copies you can read (do not execute anything in them):
- `refs/datasheets/rp2350.txt`, `rp2040.txt`: datasheets converted with pdftotext. The PIO chapter is §11 in RP2350 and §3 in RP2040.
- `refs/datasheets/spruij2.txt`: TI PRU Assembly Instruction User Guide.
- `refs/datasheets/flexio_ftf.txt`: NXP's "Introduction to FlexIO" slides.
- `refs/pico-examples/pio/`: the canonical PIO programs.
- `refs/Pico-PIO-USB`, `refs/Pico-10BASE-T`.
- `refs/ihp-um-janestreet-prism`: PRISM, a full competition entry.
- `refs/tinyQV`.
- `research/entrants/*.md`: READMEs of 23 other public competition entries.
- `refs/ttihp-cmos5l-sram-example`: the IHP SRAM macro integration example.

---

## 0. Key findings

1. The field is crowded and the bar is high. A GitHub search on 2026-12-30 found about 40 repos tagged as entries; §4.3 lists them. The strongest entries show:
   - 30 to 100 protocols running as firmware
   - FPGA runs against real devices (USB enumeration, 10BASE-T DHCP, CAN against candleLight)
   - Lean, SymbiYosys or k-induction proofs
   - "blind" tests: protocols chosen at random after the hardware was frozen
   - browser playgrounds
   - signed-off GDS at 60 MHz

   A plain PIO clone will not stand out.
2. The real cell budget is about 43-49K standard cells, not 32K. Hardened 8x4 entries report the following (8x4 die = 1724.16 x 710.64 µm, about 1.225 mm², from the PolyPIO README):

   | Entry | Cells | Utilisation | SRAM macros |
   | --- | --- | --- | --- |
   | PRISM | 43,855 | 71.9 % | 2 |
   | Splice | 42.6K | 71 % | 2 |
   | Wirelingo | 42,981 | not stated | 3 |
   | MarcosAsh | 48,649 | 66.6 % | 3 |

   Routing on the limited metal stack is the real wall. Mimic dropped from 4 state machines to 3 because the 4-SM build did not route (§4.3).
3. Features that keep recurring in strong designs:
   - a programmable timing core (PIO-like or a state table)
   - shift registers with auto-push and auto-pull
   - side-set and a delay field (free pin changes and timing)
   - WAIT on pin, edge or IRQ, with a timeout
   - a hardware line coder (CRC, bit stuffing, NRZI, Manchester)
   - an edge sampler / clock-recovery unit
   - two or three independent engines that can signal each other
   - FIFOs or SRAM buffers to the host
   - a host load path over SPI from the RP2350
   - debug: single step, breakpoints, trace

   §5 has area costs for each.

---

## 1. RP2040 / RP2350 PIO

Primary sources:
- RP2350 datasheet, ch. 11 "PIO": https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf
- RP2040 datasheet §3: https://datasheets.raspberrypi.com/rp2040/rp2040-datasheet.pdf

Local text copy: `refs/datasheets/rp2350.txt`, lines ~50700-55600.

### 1.1 Block structure
- Blocks and state machines. RP2040 has 2 PIO blocks and RP2350 has 3. Each block has 4 state machines (SMs), and they share one 32-instruction memory. The memory is write-only from the bus and has 4 read ports (RP2350 DS §11.1).
- Per-SM resources (RP2350 DS §11.1):
  - two 32-bit shift registers, OSR and ISR ("either direction, any shift count")
  - two 32-bit scratch registers, X and Y
  - a 4×32-bit TX FIFO and a 4×32-bit RX FIFO, which can be joined into 8×32 in one direction
  - a fractional clock divider (16-bit integer, 8-bit fraction)
  - flexible GPIO mapping
  - a DMA interface ("sustained throughput up to 1 word per clock")
  - IRQ flag set, clear and status
- Area. "Each state machine, along with its supporting hardware, occupies approximately the same silicon area as a standard serial interface block, such as an SPI or I2C controller" (RP2350 DS §11.1).
- Clock divider. 16.8 fractional, with "first-order delta-sigma for the fractional divider". So the fractional divide adds jitter of ±1 cycle; it does not stretch evenly (RP2350 DS §11.5.5, line ~52873).
- Input synchronizers. Each GPIO input has a 2-flip-flop synchronizer, which adds 2 cycles of latency. `INPUT_SYNC_BYPASS` turns it off per pin, for example for SPI (RP2350 DS §11.5.6.3).
- Output priority. Each cycle, for each pin's level and direction separately, the write from the highest-numbered SM wins. Within one SM, side-set beats OUT/SET. A pin with no writer holds its value (RP2350 DS §11.2.6).

### 1.2 Instruction encoding (16-bit, every instruction runs in 1 cycle)
From RP2350 DS Table 1014 (§11.4.1):

```
bits 15..13 = opcode, 12..8 = Delay/side-set, 7..0 = operands
JMP   000 | dly/ss | Cond[7:5]  Addr[4:0]
WAIT  001 | dly/ss | Pol[7] Src[6:5] Index[4:0]
IN    010 | dly/ss | Src[7:5]   BitCount[4:0]  (32 encoded as 0)
OUT   011 | dly/ss | Dest[7:5]  BitCount[4:0]
PUSH  100 | dly/ss | 0 IfF Blk 00000
PULL  100 | dly/ss | 1 IfE Blk 00000
MOV   100 | dly/ss | 0 0 0 1 IdxI 0 Index   (RP2350: MOV rxfifo[], isr)
MOV   100 | dly/ss | 1 0 0 1 IdxI 0 Index   (RP2350: MOV osr, rxfifo[])
MOV   101 | dly/ss | Dest[7:5] Op[4:3] Src[2:0]
IRQ   110 | dly/ss | 0 Clr Wait IdxMode[4:3] Index[2:0]
SET   111 | dly/ss | Dest[7:5] Data[4:0]
```

- Delay/side-set field (5 bits). `SIDESET_COUNT` (0-5) of the most significant bits are side-set data. The rest are delay cycles (0-31 with no side-set). If `SIDE_EN` (optional side-set) is on, the top side-set bit is an enable. `SIDE_PINDIR` makes side-set drive pin directions instead of levels (RP2350 DS §11.4.1, §11.5.1).
- JMP conditions: always, `!X`, `X--` (non-zero then decrement), `!Y`, `Y--`, `X!=Y`, `PIN` (one configurable `JMP_PIN`), `!OSRE`.
- WAIT sources:
  - GPIO (absolute pin number)
  - PIN (relative to the IN base)
  - IRQ (polarity 1 clears the flag)
  - RP2350 only: `JMPPIN`, meaning JMP_PIN + 0..3
- IN sources: PINS, X, Y, NULL, ISR, OSR.
- OUT destinations:
  - PINS, X, Y, NULL, PINDIRS
  - PC (computed jump)
  - ISR (also sets the ISR shift counter)
  - EXEC (runs OSR data as an instruction)
- PUSH / PULL flags: `IfFull` / `IfEmpty` make the push or pull conditional on the threshold. `Block` stalls on a full or empty FIFO. A non-blocking PULL on an empty FIFO copies X into OSR.
- MOV:
  - Destinations: PINS, X, Y, PINDIRS (RP2350), EXEC, PC, ISR, OSR.
  - Operations: none, invert, bit-reverse.
  - Sources: PINS, X, Y, NULL, STATUS, ISR, OSR.
  - STATUS is all-ones or all-zeros, depending on a comparison selected by `EXECCTRL_STATUS_SEL` against TX level, RX level, or (RP2350) an IRQ flag.
- IRQ: set, clear, or set-and-wait for one of 8 flags per block. The `REL` mode adds the SM number (mod 4). RP2350 adds `PREV` and `NEXT` to reach neighbouring PIO blocks, with no extra latency.
- SET destinations: PINS, X, Y, PINDIRS. The immediate is 5 bits.
- Pseudo-instructions: NOP is `MOV Y,Y`.

### 1.3 Shift and FIFO mechanics
- Autopush. When the ISR shift count reaches `PUSH_THRESH` (1-32), the ISR is pushed into the RX FIFO in the same cycle.
- Autopull. When the OSR has shifted out `PULL_THRESH` bits, it refills from the TX FIFO.
- Configuration. Shift direction (left or right) is set per register in `SHIFTCTRL`. These are the `SHIFTCTRL_AUTOPUSH/AUTOPULL` fields (RP2350 DS §11.5.4, register table ~line 55452).
- FIFO join. `FJOIN_TX` / `FJOIN_RX` join the two FIFOs into one 8-deep FIFO. RP2350 adds:
  - `FJOIN_RX_GET`: the SM reads RX storage randomly, giving host-written "control registers".
  - `FJOIN_RX_PUT`: the SM writes randomly, giving "status registers" the host reads (RP2350 DS §11.1.1).
- Execution-control bits:
  - `OUT_STICKY` re-asserts the last OUT/SET continuously.
  - `INLINE_OUT_EN` uses one OUT data bit as a write enable.
  - `WRAP_TOP` / `WRAP_BOTTOM` give a zero-cost loop. `.wrap` is free: no JMP needed (RP2350 DS EXECCTRL register).
- EXEC. The host can inject an instruction through `SMx_INSTR`. The SM can run data as code through `OUT EXEC` / `MOV EXEC`. The pico-examples I2C program uses this to run START/STOP sequences sent from the CPU through the FIFO (`refs/pico-examples/pio/i2c/i2c.pio`).
- Pin mapping. There are four independent contiguous ranges per SM: OUT, SET, IN and SIDESET, each with a base and a count. JMP_PIN is set separately. On RP2350, `GPIOBASE` selects which 32 of 48 GPIOs a block sees (RP2350 DS §11.2.6, §11.1.1).

### 1.4 What RP2350 added (PIO version 1)
Verbatim list in RP2350 DS §11.1.1:
- `DBG_CFGINFO.VERSION`
- `GPIOBASE`
- `CTRL.NEXT/PREV_PIO_MASK` with `NEXTPREV_SM_ENABLE/DISABLE/CLKDIV_RESTART`, for starting and stopping SMs and resynchronising dividers across blocks
- `SHIFTCTRL.IN_COUNT`, which masks unused IN pins
- all 8 IRQ flags exposed to system interrupts
- random access to RX FIFO storage
- WAIT JMPPIN
- MOV PINDIRS
- MOV x, STATUS on an IRQ flag
- cross-block IRQ
- one cycle less DREQ latency

### 1.5 Known limitations
Compiled from the ISA above. Mimic's architecture document has a "PIO limitation" table that matches this list: https://github.com/dijonkitchen/mimic/blob/main/docs/architecture.md

- Memory. Only 32 instructions, shared by 4 SMs. Pico-PIO-USB alone uses "1 PIO, 3 state machines, 32 instructions" (https://github.com/sekigon-gonnoc/Pico-PIO-USB README).
- No ALU. There is no add, compare or logic, only `X--`, `Y--` and `X!=Y`. Counting, checksums and parity need tricks or the CPU.
- No CRC, bit stuffing, NRZI or Manchester hardware. Pico-PIO-USB does NRZI encoding, bit stuffing and CRC16 on the CPU (`pio_usb_ll_encode_tx_data`, `update_usb_crc16` in `src/pio_usb.c`). Pico-10BASE-T Manchester-encodes on the CPU with a 256-entry table (`tbl_manchester`) and computes CRC-32 with the RP2040 DMA sniffer (`src/udp.c`).
- WAIT has no timeout. It also has no edge detection; WAIT is level-sensitive, so an edge needs two WAITs.
- Small constants. SET immediates are 5 bits, so larger constants come from the CPU through the FIFO or are built from shifts.
- One JMP pin per SM.
- No hardware open drain. It is emulated by toggling pindirs. The pico-examples I2C program notes "The OE outputs should be inverted in the system IO controls!"
- SM-to-SM communication goes only through the 8 IRQ flags or real pins. Data cannot be routed from one SM's FIFO into another's.
- Shallow FIFOs. 4 or 8 words, so the high-rate interfaces depend on DMA.
- Side-set width trades against delay range in the same 5-bit field.
- Timing granularity is the SM clock. USB FS needs a system clock that is an exact multiple of 12 MHz: Pico-PIO-USB runs TX at 48 MHz, 4 cycles per bit (`src/pio_usb.c` comment at line ~330).

### 1.6 Canonical PIO programs and the features they use
Source: `refs/pico-examples/pio/*` (https://github.com/raspberrypi/pico-examples/tree/master/pio).

| Program | Size | PIO features used |
|---|---|---|
| `uart_tx` | 4 instr | `pull side 1 [7]` stalls with the line idle; `set x,7 side 0 [7]` is the start bit; `out pins,1` + `jmp x-- [6]` gives an 8-cycle bit. Optional side-set and delay; clkdiv = 8× baud. |
| `uart_rx` | 8 instr | `wait 0 pin` for the start bit; `set x,7 [10]` reaches mid-bit; `in pins,1` + `jmp x--`; `jmp pin` checks the stop bit; `irq 4 rel` flags a framing error; `push` (autopush is used in the mini version). |
| `spi_cpha0/1` | 2-3 instr | SCK on side-set; autopush and autopull give the frame width; stalls on an empty FIFO with SCK idle, because "sideset proceeds even if instruction stalls". `_cs` variants use 2-bit side-set for CS and `pull ifempty`. |
| `i2c` | ~20 instr | `side_set 1 opt pindirs` for open-drain SCL; `out pindirs` for SDA; `wait 1 pin` for clock stretching; `jmp pin` for ACK/NAK; `irq wait 0 rel` to call the CPU; `out exec` to run START/STOP/RSTART instructions the CPU sends in the FIFO. |
| `ws2812` | 4 instr | `out x,1 side 0 [T3-1]`; `jmp !x side 1`; delays set T1/T2/T3. Side-set + delay + autopull carry all the timing. |
| `manchester_tx/rx` | 6 / 6 | TX: side-set half-bits plus `out x,1`/`jmp !x`. RX: `wait` for the mid-bit transition, then `in y/x,1 [8]`, then `jmp pin`. It re-synchronises on every bit edge. |
| `differential_manchester` | ~10 | Same tools. |
| Others in the repo | | quadrature encoder, onewire, logic analyser (`in pins, N` + DMA), hub75, st7789, ir_nec, pwm, clocked_input |

Pico-PIO-USB (https://github.com/sekigon-gonnoc/Pico-PIO-USB; local `src/usb_rx.pio`, `usb_tx.pio`):
- TX. `usb_tx_dpdm` drives D+/D− through 2-bit side-set and uses `out pc, 2`: each 2-bit symbol the CPU pre-encoded is a jump target selecting J, K or SE0. `set pindirs` releases the bus. It runs at 4 cycles per bit (48 MHz for FS, 6 MHz for LS). The `irq` after SE0 signals EOP.
- RX edge detector. A 17-instruction program, `usb_edge_detector`, re-synchronises on edges with chains of `jmp pin`, then fires `irq DECODER_TRIGGER` once per bit time to a second SM.
- RX NRZI decoder. A 15-instruction program, `usb_nrzi_decoder`, does `wait 1 irq`, then NRZI decoding with X as the previous level. Y counts consecutive ones so it can skip stuff bits without checking them ("ignore stuff bit, without error check").
- CPU work. The CPU does CRC5/CRC16, bit-stuff encoding, NRZI encoding and packet handling.
- Lesson. USB on PIO needs (a) edge-triggered resync, (b) two cooperating SMs linked by IRQ, (c) a multi-level line driver (`out pc` / side-set) and (d) a lot of CPU help. A competition chip should do (d) in hardware.

Pico-10BASE-T (https://github.com/kingyoPiyo/Pico-10BASE-T; local `src/ser_10base_t.pio`):
- PIO program. Three instructions: `out pc, 2 side 0b00/01/10` (IDLE/LOW/HIGH) over a 2-pin differential side-set. The SM clock is 20 MHz (2× for Manchester half-bits) from a 120 MHz system clock. Autopull with shift right and a joined TX FIFO feed it.
- CPU work. The CPU expands each byte with a 256-entry Manchester table, computes the FCS with the DMA sniffer's CRC-32, and sends NLP link pulses on a software timer.
- Scope. "Currently transmission only" (README). It needs two 47 Ω resistors and one 470 Ω resistor, plus a pulse transformer for safety.
- Lesson. 10BASE-T TX on PIO is only a symbol player. RX (Manchester clock recovery at 10 Mb/s) is much harder with PIO alone. (unverified) whether a pure-PIO 10BASE-T RX exists publicly. PRISM, Mimic and Polyglot all add hardware for it.

Bus Pirate 5 (https://github.com/DangerousPrototypes/BusPirate5-firmware) runs its bus modes on RP2040/RP2350 PIO.
- PIO programs in the repo:
  - `src/pirate/hw1wire.pio`, `hw2wire.pio`, `hw3wire.pio`, `hwi2c.pio`, `hwuart.pio`, `spisnif.pio`, `ws2812.pio`, `apa102.pio`, `irio.pio`, `rc5.pio`
  - `src/mode/i2s_in/out.pio`, `pico_usb_sniffer_lite.pio`, `pico_ps2_sniffer.pio`
  - `src/lib/picorvd/ch32vswio.pio`, a WCH single-wire debug interface
  - `src/binmode/logicanalyzer.pio`
  - These come from a GitHub tree listing on 2026-12-30.
- Hardware. 8 buffered IO with per-pin level translators [UNVERIFIED: exact buffer part and voltage range].

---

## 2. TI PRU / PRU-ICSS

Sources:
- TI PRU Assembly Instruction User Guide SPRUIJ2: https://ti.com/lit/spruij2 (local `refs/datasheets/spruij2.txt`)
- AM335x PRU-ICSS reference (Berkeley EE192 copy of the TRM chapter): https://inst.eecs.berkeley.edu/~ee192/sp21/files/am335x-pru.pdf
- PRU-ICSS FAQ: https://software-dl.ti.com/processor-industrial-sw/esd/docs/indsw/PRU-ICSS_FAQ.html
- PRU-ICSSG IO modes: https://software-dl.ti.com/processor-industrial-sw/esd/motor_control_sdk/am243x/2025_00_00_06/docs/api_guide_am243x/DEVELOPER_GUIDE_PRUICSSG_IO_MODES.html
- Linux SDK PRU overview: https://software-dl.ti.com/processor-sdk-linux-rt/esd/AM62X/09_01_00_08/exports/docs/common/PRU-ICSS/Overview.html

### Core
- What it is. A "32-bit RISC processor core that is tightly integrated with an IO subsystem". It cannot run an OS (SDK overview).
- Clock. Typically 200 MHz on AM335x. TI's FAQ example runs "with the PRU running at 200 MHz", and a 4-instruction GPO loop gives a 50 MHz square wave. Newer ICSSG cores run at 250 MHz or more [partly UNVERIFIED per device].
- Registers. 32 × 32-bit, R0-R31. Instructions can address byte fields (`r1.b0..b3`) and 16-bit word fields (`r1.w0..w2`), and bits with `.tN` (SPRUIJ2 operand table). So one register file holds many small counters cheaply.
- R30 and R31. R30 is the output register: writing it drives the PRU's GPO pins directly, in one cycle. R31 is the input register: reading it samples the GPI pins, and bits 30/31 are host-interrupt status. Writing R31 generates system events to the interrupt controller (INTC) (SDK overview; SPRUIJ2 notes that R31 as a SET source reads as NULL).
- Memory. AM335x: 8 KB instruction RAM and 8 KB data RAM per PRU, plus 12 KB shared RAM (AM335x TRM feature list).
- Scratchpad. "3 banks of 30 32-bit registers", reached by XIN / XOUT / XCHG. These move up to the whole register file in one cycle, over the "broadside" interface: TI E2E calls it "1024 bit wide". The same instructions reach the MAC and CRC accelerators on newer PRUs (TI broadside doc; SPRUIJ2). SPRUIJ2 notes XCHG "is apparently not supported" on AM335x and behaves like XIN.
- ISA (SPRUIJ2):
  - ADD/ADC/SUB/SUC/RSB/RSC, LSL/LSR, AND/OR/XOR/NOT, MIN/MAX, CLR/SET (bit), SCAN, LMBD (left-most bit detect)
  - MOV/LDI/LDI32
  - LBBO/SBBO/LBCO/SBCO (memory burst load and store)
  - JMP/JAL
  - QBxx compare-and-branch, QBBS/QBBC (branch on bit set or clear)
  - WBS/WBC (wait for bit set or clear, "REG1 is almost certainly R31")
  - LOOP: hardware zero-overhead loop. It "work[s] by detecting when the instruction pointer would normally hit the instruction at the designated target label, and instead decrementing a loop counter"
  - HALT, SLP
  - MPY/MAC through the broadside interface
- Determinism. Every ALU and branch instruction is single-cycle. There is no cache, no branch predictor and no pipeline hazard visible to the programmer. Only memory loads have variable latency: LBBO takes 3 cycles for the first 4 bytes plus 1 per extra 4 bytes, and loads from outside the subsystem are longer and variable (TI E2E FAQ "PRU read/write latencies": https://e2e.ti.com/support/processors-group/processors/f/processors-forum/1625250/faq-pru-read-write-latencies). Programmers count instructions to get exact timing. Real-time IO goes through R30/R31, never through memory-mapped GPIO.

### Enhanced GPIO modes (hardware helpers next to R30/R31)
From the PRU-ICSSG IO modes page:
- Direct in/out. GPI[19:0] feeds R31 and R30 feeds GPO[19:0].
- 16-bit parallel capture on a CLOCKIN edge.
- 28-bit shift-in. DATAIN is shifted into a 28-bit register. There is a start-bit detect flag, and a "Cnt_16" flag goes to the INTC.
- Shift-out. R30[0] is the data and R30[1] the clock. It runs free or with a fixed clock count and has two 16-bit shadow registers, GPO_SH0 and GPO_SH1, used ping-pong.
- Peripheral-interface mode. A 3-channel encoder interface for EnDat/BiSS/Tamagawa and custom UART: 100 kHz-32 MHz, half-duplex, 32-bit TX/RX FIFO, configurable RX oversampling.
- Sigma-delta mode. 9 channels with hardware sinc accumulators, plus Manchester decode per channel.
- Subsystem peripherals. The ICSS also has the IEP (Industrial Ethernet Peripheral) timer with compare events, MII_RT for Ethernet, the INTC, and UART/eCAP (SDK overview).

Lessons for us. PRU's determinism comes from four things:
1. a single-cycle, non-pipelined ISA
2. pins mapped straight into registers, with no bus in between
3. a zero-overhead LOOP and a single-instruction "wait on input bit"
4. tiny hardware serializers that take over the bit-rate part of a protocol

A general register file with byte and word fields is what makes PRU more flexible than PIO, but it costs much more area.

---

## 3. Other programmable-IO engines

| Engine | Structure | Source |
|---|---|---|
| NXP FlexIO (Kinetis, i.MX RT, …) | Arrays of 32-bit shifters, 16-bit timers and pins. Shifter modes: transmit, receive, match-store, match-continuous, state mode ("any state machine with up to 8 states, 8 outputs and 3 selectable inputs per state") and logic mode. Timers count dual 8-bit baud/bit, 8-bit PWM or 16-bit, and trigger from timer outputs, shifter flags or pins. Shifters can chain (shifter N+1 output as input) and shift 4/8/16/32 bits in parallel. Buffers have byte-swap and bit-swap aliases. UART TX = 1 timer + 1 shifter + 1 pin, with start and stop bits automatic and no parity. SPI master = 2 timers + 2 shifters + 4 pins, max baud = clk/4. I2C master = 2 timers + 2 shifters, max baud = clk/6 (synchroniser delay). | NXP FTF-ACC-F1179 "Introduction to FlexIO" (https://www.nxp.com/docs/en/supporting-information/FTF-ACC-F1179_Introduction_to_FlexIO.pdf; local `flexio_ftf.txt`) |
| Cypress / Infineon PSoC UDB | Each Universal Digital Block has two 12C4 PLDs (12 inputs, 4 macrocells) and an 8-bit datapath: single-cycle ALU, two accumulators, two data registers, two 4-byte FIFOs, comparators. A small dynamic configuration RAM (8 words [UNVERIFIED: 8×16]) is indexed by routed signals and acts as a microcoded state machine. Datapaths chain for 16/24/32 bits. | Wikipedia PSoC; Habr UDB series (https://habr.com/post/432764); Cypress patent US9564902B2 |
| XMOS xCORE ports | Each port has a SERDES / shift register + transfer register (port width 1-32 bits, transfer width up to 32), a 16-bit port counter ticking on the port clock, timed I/O (`out @ t`: output when the port counter equals t), conditional input (wait until pin == value or != value), clock blocks (any 1-bit port or a divided reference as clock) and ready-in / ready-out strobes. The hardware-thread scheduler makes software timing deterministic. | Introduction to XS1 ports https://www.xmos.com/download/Introduction-to-XS1-ports(3).pdf; AN03001/AN03002/AN03003 (https://www.xmos.com/documentation/XM-015262-AN/pdf/AN03003_v1.0.0.pdf) |
| NXP LPC43xx SGPIO (used by HackRF, GreatFET) | 16 "slices", each a 32-bit shift register with double buffering, counters and pattern match, chainable. NXP's SPI emulation uses 5 slices. DMA support is poor: HackRF moves samples with interrupts. | HackRF docs https://hackrf.readthedocs.io/en/latest/LPC43XX_SGPIO_Configuration.html |
| Qualcomm QUP / GENI serial engine | Each "Serial Engine" (up to 8 per QUP) runs firmware loaded into its IRAM (`SE_GENI_CFG_RAMn`) plus configuration-register pairs, packed in an ELF with a 'SEFW' header and a protocol ID (SPI, UART, I2C, I3C, SPI slave). FIFOs and GSI DMA feed it. A real production "programmable serial engine". | Linux patch v6 https://lkml.iu.edu/2508.2/09594.html; DT binding https://kernel.org/doc/Documentation/devicetree/bindings/soc/qcom/qcom%2Cgeni-se.yaml |
| Espressif RMT | Symbol stream of {15-bit duration, 1-bit level} × 2 per 32-bit word; carrier modulation and demodulation; loopback + open drain for 1-Wire. In effect, timestamped edges. | https://docs.espressif.com/projects/esp-idf/en/v6.0/esp32/api-reference/peripherals/rmt.html |
| Glasgow Interface Explorer | iCE40HX8K FPGA + Cypress FX2 USB 2.0; 2 × 8 IO behind per-pin SN74LVC1T45 level shifters; software-set VIO. Each "applet" is Amaranth gateware plus Python asyncio host code, joined by FIFOs. Applets include uart, spi-controller, qspi, i2c-controller/target, jtag-probe/svf, swd-probe and analyzer. Glasgow shows a generic transport (FIFO in, FIFO out) with protocol-specific engines. | https://glasgow-embedded.org/latest/intro.html; revC3 hardware notes (https://www.pcbway.com/project/shareproject/Glasgow_Interface_Explorer_Rev_C3_61657d8e.html) |
| GreatFET | LPC4330 (SGPIO above) + host Python; protocol "gladiolus" APIs. [UNVERIFIED details] | - |
| Microchip CLC / Silicon Labs CLU / TI C2000 CLB / Infineon "Smart I/O" | Small LUT-and-flip-flop configurable logic next to fixed peripherals: glue logic, not sequencers. Microchip CLC: 4-input LUT/flip-flop cells; SiLabs EFM8 CLU: 4 cells; TI CLB: LUT + FSM + counter tiles. [UNVERIFIED specifics] | vendor docs (not fetched) |
| aesc-silicon elements-nafarr PIO (open SpinalHDL) | Very small: 13 commands (HIGH/LOW/FLOAT/TOGGLE, multi-pin `_SET` variants, WAIT, WAIT_FOR_HIGH/LOW, READ, LOOP); 32-bit words {data, pin, cmd}; 16-entry program memory; 20-bit clock divider; 8-entry read FIFO. Shows how small a usable engine can be. | https://aesc-silicon.github.io/elements-nafarr/hardware/peripherals/pio.html |

Features that recur across all of these:
1. shift registers with a programmable length and an auto-load or auto-store event
2. a bit-rate timer or divider per channel
3. pin-condition waits or edge triggers
4. FIFO or DMA to the host
5. chaining or linking between channels
6. small dedicated line-code helpers in the high-end parts: PRU sigma-delta and Manchester, FlexIO start/stop bits, RMT carrier
7. pin mapping through a crossbar or base offset

---

## 4. Tiny Tapeout prior art and competition entries

### 4.1 TinyQV (Michael Bell)
Source: https://github.com/MichaelBell/tinyQV (local `refs/tinyQV/README.md`).
- Core. RV32EC + Zcb + Zicond + a 32×16 multiplier. It processes 4 bits per cycle and runs from QSPI flash and PSRAM on the QSPI PMOD (uio[7:0]).
- Speed. About 8 cycles per simple 16-bit instruction (~8 MIPS at 64 MHz).
- Peripherals. UART, SPI and PWM; custom interrupts on in0/in1 edges.
- Use in the competition. TinyQV is the host CPU inside PRISM. PRISM notes TinyQV "executes an instruction in about 16 clocks", so it adds DMA for 10 Mb/s Ethernet. A RISC-V host on chip makes the device self-contained but uses all 8 bidirectional pins for QSPI.

### 4.2 PRISM: kdp1965/ihp-um-janestreet-prism (Ken Pettit, with Michael Bell's TinyQV)
Source: https://github.com/kdp1965/ihp-um-janestreet-prism, last commit 2026-12-27 (local clone). This is the most complete public entry and has set much of the community flow: its SRAM power-stripe plugin was adopted by the official TT SRAM example and other entries.

- Top level. `tt_um_pettit_js_prism`, 8x4, clock_hz 60,000,000.
- Concept. A table-driven state machine, not an instruction processor. A protocol ("chroma") is written as an ordinary Verilog FSM. The Yosys backend yosys-prism (https://github.com/kdp1965/yosys-prism) compiles it to a state table, and the chip makes one state transition per clock.
- State word. 32 states × 128-bit State Execution Word (STEW). Each STEW contains:
  - 6 input selectors (each picks 1 of 32 inputs)
  - two 3-input LUTs giving the `if` / `else if` decisions
  - per outcome, a next state plus 21 outputs. Most outputs are datapath commands (shift, count, push FIFO, IRQ) and 4 are pins.
  - two extra small LUTs for conditional outputs that follow inputs within a state, so a data bit reaches a pin without costing a state
- Shards. The 32 states can be "fractured" into two independent 16-state shards, for example TX and RX. Shards talk through a semaphore and two level signals.
- Datapath per shard:
  - count1: bit clock, or a 24/32-bit shift register
  - count2: bit and byte counts, ones counting for bit stuffing
  - count3: limit supplied at run time, for example a length byte
  - `comm`: 8-bit shifter moving 1-4 bits per shift (quad SPI, VGA)
  - constant table
  - CRC unit: CRC-8/16/32 with programmable polynomial, or a 32-bit up/down counter with compare
  - bit-stuff unit
  - bit recoverer for Manchester (10BASE-T RX), or NRZI with unstuffing and SE0 detection (USB)
  - NRZI transmitter
  - edge sampler: acts on a pin edge without a state transition, used to re-phase the bit clock
  - timer 2
  - 16-byte FIFO, or a 2 KB SRAM FIFO with replay
  - TX and RX DMA to PSRAM rings
- Configuration storage (CFGMEM). Latches placed as standard cells.
- Debug. Per shard: halt, single step, 2 breakpoints. A tracer records every clock's state and decision, 1024 entries per SRAM.
- Pins:
  - `ui_in[6:0]` PRISM inputs (raw, 1-flop or 2-flop sync per shard); `ui_in[7]` UART RX
  - `uo_out[7:1]` PRISM outputs
  - `uio[7:0]` = QSPI flash and PSRAM
  - So PRISM has only 7 inputs and 7-8 outputs for protocols, and no bidirectional protocol pins. Open-drain buses need external buffers.
- Results:
  - 51 chromas covering 30 protocols: UART, SPI/QSPI master, I2C master/slave, USB LS/FS device and host, 10BASE-T TX/RX, CAN 2.0A, JTAG, SWD, PS/2, HDLC, LIN, 1553B, SpaceWire, VGA, I2S mic, MFM floppy, sigma-delta, PRBS, WS2812, encoder, and more
  - 23 verified on an Arty A7 FPGA against real devices
  - 135 cocotb tests
  - gate-level simulation
  - 6 SymbiYosys properties
- Physical:
  - 43,855 standard cells, 7,793 flip-flops, 2 SRAM macros (512×32), 71.9 % utilisation
  - Timing: 60 MHz typical (Fmax 72 MHz) but 45 MHz guaranteed at the slow corner (1.08 V, 125 °C)
  - The worst paths are the host read-back mux and counter adders; 3,441 hold-fix delay cells
  - Source: `docs/evidence.md`, README "Verification" table.
- Ideas worth taking:
  - write protocols as FSMs and compile them
  - the "datapath feature added once is reused by later protocols" argument for flexibility: a README table shows 9 protocols needed no RTL change
  - one bit recoverer with two modes
  - the edge sampler
  - the CRC unit doubling as a counter
- Known weak spots, from its own README:
  - only 32 states, or 16 per shard
  - one shifter per shard
  - two concurrent protocols at most
  - few protocol pins because the QSPI memory uses the bidirectional pins
  - the README "limits" and "techniques" sections are still placeholders

### 4.3 Other public competition entries
Found with `gh search repos` on 2026-12-30. READMEs are in `research/entrants/`. All are unfabricated; claims are the authors' own.

| Entry | Architecture | Notable | Area / physical |
|---|---|---|---|
| Mimic (dijonkitchen/mimic) | PIO-derived. 3 SMs, shared 64×32-bit instruction memory, SPI-target host (≤10 MHz, 4 pins). Adds: ALU (add, sub, logic, shift, rotate) and `X<Y`; per-SM CRC/LFSR fed by IN/OUT; `wait rise/fall/change` with timeout; 16-bit immediates; JMP on any pin; per-pin open-drain; 8 internal pins; FIFO routing SM→next SM. Pipelined fetch; one shared Kogge-Stone adder and one rotator per SM. | UART, SPI, I2C, 10BASE-T TX/RX (needs a ±100 ppm external 60 MHz oscillator), USB LS RX, JTAG, WS2812, PS/2, IR | Most useful area data: imem 117,000 µm² (2048 latches at 31 µm² each, versus 67 µm² for an enabled flip-flop; the three 64:1 read muxes cost more than the storage); each SM 75,600 µm²; each FIFO pair 14,200 µm²; host and misc 22,000 µm²; total 409,000 µm² (34 % of 1.22 mm² before buffering). A 4-SM build did not route on the allowed layers. Area-oriented mapping was needed: the default delay mapping added 38K buffers. 60 MHz room temperature / 50 MHz hot. (https://github.com/dijonkitchen/mimic/blob/main/docs/architecture.md) |
| Polyglot (ArkaKhorchidian/tt-protocol-emulator) | 3 PIO/PRU-like cores, 6x4 tiles. Programmable line coder per core: `out line,1` / `in line,1` pass bits through CRC (1-32 bit, any polynomial), stuffing (USB runs of ones or CAN runs of either value), NRZI, Manchester and differential output; a `stuffdue` jump keeps timing when a stuff bit is inserted. 128×20 instruction memory in 4 banks, which can also stream data (`set dptr`, pull-from-imem). Virtual-pin crossbar; `wait … timeout`; wait edge; 32-bit timestamp; breakpoints. | UART, SPI, I2C, USB LS TX/RX, 10BASE-T TX, CAN TX, logic analyser | Latch instruction memory with ICG writes; one funnel shifter. A 4-core build had congestion 1.3, so it ships 3 cores. |
| Wirelingo (josusanmartin/wirelingo) | 3 × 32-bit timing cores, each with a private 256×32 SRAM; SPI/QSPI host bridge; "line unit"; latch FIFOs; hot-swap of one core while others run. | 96 firmware programs; OCaml DSL compiler with Lean 4 deadline certificates; 288 Lean theorems | 42,981 cells + 3 SRAM, 50 MHz post-route |
| Splice (dhruvauppaluri/…JaneStreetASIC) | No CPU: each protocol is a state graph in SRAM, one 64-bit record per state. 8 hardware lanes, barrel-scheduled. A "bit engine" on lanes 0-1 at clock rate does NRZ/NRZI/Manchester, stuffing and CRC ≤32. 2 KB shared "tape" memory; links from one lane's RX FIFO to another lane's TX FIFO. UART = 4 states. | 102 programs in 63 families; blind trial | 42.6K cells, 71 % utilisation, 2 SRAM, 48 MHz |
| MarcosAsh/protocol-emulator | Hardcaml. 2 cores, each with a 24-bit clock plus a deadline register t and a period p: `wait t+` releases on the exact deadline cycle, so frames never drift. An on-chip kernel checks a timing certificate and refuses programs it cannot prove. 3 × 512×16 SRAM. | Blind protocol test; Claude agents wrote firmware from the docs alone | 48,649 cells, 66.6 %, 48 MHz |
| Tessera (Het-Bhavsar/tessera) | 3 engines plus a shared global time counter ("wait until T"); a table-driven line coder (16-bit table covers Manchester, NRZI and WS2812); configurable CRC; 16 instruction types. | FPGA and Pico2 bridge CI | - |
| Nuntius (AKLN0401/Nuntius) | 2 engines, 1 instruction per clock at 60 MHz, each with a 256-word SRAM. | 50 protocol families; blind random test (Qi, HDMI-CEC, SD); runs as USB device under Linux and as an OpenOCD JTAG adapter in simulation; 60 MHz with +1.096 ns slack at the slow corner | 3,166 flip-flops, 14 mW, mostly clock |
| Resolve Research (mrnathanhumphrey-droid/…) | One engine with up to 5 concurrent lanes; worst-case response analysis; "learns from the wire" (record, then synthesise a program) | Lean 4 timing bounds | 60 MHz |
| IO Engine (Adityakk9031/tt-ioengine) | 2 engines plus a timestamped pin recorder (32 entries, or 1056 with a 1024×32 SRAM); 4-pin host link. | JTAG at 3.75 MHz | 48 % of 8x4 with 1 SRAM |
| Rotor (Kaushal-A-B/Rotor) | 4-thread barrel processor; a per-thread bit clock times pin IO. | Checked with sigrok decoders (41 protocols); static timing certifier | - |
| SiliconForge | 2 engines, each with a 64×16 store; 4-wire host. | 17 firmware images | - |
| PolyPIO (Ragul-22/PolyPIO) | 4 cores, 16-bit, PIO + PRU inspired; SPI loading | | die 1724.16 × 710.64 µm |
| fipe (jlsviper/fipe) | Fault-injecting; event-queue sequencer; Hardcaml. Flip-flop program memory, 64×16 | | 6x4: 13,445 cells / 221,520 µm²; ~95,000 µm² of a 125,410 µm² core is the flip-flop program memory (about 93 µm² per bit including muxing) |
| qong022 "Master Peak v2" | 2 lanes, each with 64×16 instruction memory, a 16.8 divider, CRC-5/8/15/16, a line coder and timestamps; shared 16-bit timer; sticky SYNC / PEER_IRQ between lanes; open-drain crossbar | | 60 MHz |
| jisung77 | 1 or 2 contexts on a 256×16 SRAM | | 8.8 % utilisation (very small) |
| nanoPIO (catalinlazar) | 5-instruction ISA, 16- or 32-word instruction memory | Minimal | - |
| ducttaperobotics piolite (GF180) | 8-instruction programs | UART, WS2812, SPI, I2C | - |
| Others (unread) | wonkyqubit139, Aravinth-k246, Bhawna99bolt, Sandeep271958, TheSiliconForge, uoftasic, knight-edes/Aalu, motabablu/tt-pio-core (16-bit RISC co-processor), Pagol1, TBK9119, WayneHsieh9, Henix212, RatChakraborty, tusharsingh09, DyDestroyer1027, hotchillispice, frolsa08, Rishadd, Cocomilk22, vrajeshkumar1, Megha06-byte, smoothjazzchazz, pivotvlsi, AKLN0401, Kaushal-A-B | | |

Patterns across the strongest entries:
- PIO-like cores plus a hardware line coder (CRC, stuffing, NRZI, Manchester)
- or a table/state-graph engine (PRISM, Splice)
- absolute-time or deadline waits instead of counting instructions (MarcosAsh, Tessera)
- a recorder or analyser mode to "learn from the wire" (IO Engine, Resolve, Wirelingo)
- formal timing guarantees
- "blind" flexibility tests chosen after the hardware freeze
- 2-3 cores is the practical limit on 8x4 (routing)

Earlier Tiny Tapeout PIO work. No full RP2040-PIO clone taped out on an earlier TT shuttle turned up. `LinusSkucas/tt_pio` is an empty template. [UNVERIFIED: exhaustive search of all shuttles not done.]

### 4.4 SRAM macros on CMOS5L
From `refs/ttihp-cmos5l-sram-example`; source https://github.com/TinyTapeout/ttihp-cmos5l-sram-example.
- Macro. `RM_IHPSG13_1P_256x16_c2_bm_bist` is 236.8 × 118.78 µm (about 28,100 µm²), single port, with BIST ports tied off.
- Power. It needs the `Project.ExtendPowerStripes` LibreLane plugin, adapted from PRISM: the tile's Metal4 power stripes must land on the macro's 11.24 µm-pitch power columns.
- Orientation. The macro must be N or FS. Stacked instances must share the same x.
- Silicon status. "Not proven in silicon yet. Until it has, treat the SRAM power scheme as experimental." fipe avoided SRAM for exactly this reason.
- Other macros used by entries: 512×32 (PRISM), 256×32 (Wirelingo, Nuntius), 512×16 (MarcosAsh), 1024×32 (IO Engine). These come from the IHP open PDK SRAM set.
- Risk. SRAM is untested on CMOS5L silicon, so keep a fallback where losing the SRAM only removes deep buffering, not the program store. Or use latch-based program memory (Mimic, Polyglot, PRISM's CFGMEM).

---

## 5. Synthesis: architectural features and their area cost on an 8x4 tile

### 5.1 Area reference figures (IHP SG13CMOS5L)
| Item | Cost | Source |
|---|---|---|
| Whole 8x4 tile | ~1.225 mm²; practical ~43-49K cells at 67-72 % utilisation | PRISM, Splice, Wirelingo, MarcosAsh |
| Latch storage bit | ~31 µm² | Mimic arch doc |
| Flip-flop with enable (storage bit) | ~67 µm² | Mimic arch doc |
| 64×32 instruction memory, latches, 3 read ports | ~117,000 µm² (read muxes dominate) | Mimic |
| 64×16 flip-flop program memory, 1-2 ports | ~95,000 µm² | fipe |
| One PIO-plus SM (ALU, CRC, 32-bit X/Y/ISR/OSR, divider, side-set) | ~75,600 µm² synthesised | Mimic |
| FIFO pair, 2+2 × 32-bit | ~14,200 µm² | Mimic |
| 256×16 SRAM macro | ~28,100 µm² footprint plus power-stripe constraints | TT SRAM example |
| PRISM 128-bit × 32 STEW table | latch CFGMEM; part of 43.9K cells | PRISM |
| Hold-fix delay cells | ~3.4K cells in PRISM | PRISM evidence.md |

Rule of thumb: expect your synthesised area to roughly double after placement buffering, hold fixing and antenna diodes. Mimic: 34 % synthesised. PRISM: 12,500 diodes, "a third of all cells". Routing congestion is the binding constraint, not raw area.

### 5.2 Feature list (what to have, why, and its cost)
| # | Feature | Why (protocol evidence) | Cost note |
|---|---|---|---|
| 1 | Single-cycle, deterministic instruction or state step, no stalls except explicit FIFO waits | Basis of PIO, PRU and every entry; 16.7 ns resolution at 60 MHz | Core decode is small; the instruction-memory read mux is the critical path. Pre-fetch a cycle early (Mimic: 57.5 → 60.4 MHz at the slow corner). |
| 2 | Delay field + side-set on every instruction | WS2812, UART TX and SPI clocking at zero instruction cost; Pico-PIO-USB line states | Small: a 5-bit down-counter and a side-set mux. Use a wider instruction (24-32 bits) so the two do not compete for bits. |
| 3 | ISR/OSR shift registers with autopush/autopull and programmable threshold, both directions, multi-bit shift (1-4 pins for QSPI) | SPI, UART, I2S, everything | One rotator plus masks per SM (Mimic). The 32-bit width dominates; 16-bit shifters halve it but hurt Ethernet and USB. |
| 4 | Clock divider (16.8 fractional) or deadline / absolute timer | Baud generation; deadline waits stop drift (MarcosAsh, Tessera) | 24-32 flip-flops per SM. A shared global timestamp is cheap and also gives logic-analyser timestamps. |
| 5 | WAIT on pin / edge / IRQ with timeout; JMP on any pin | I2C clock stretching, bus-error recovery, PS/2, USB EOP | Edge detection is 1 flip-flop per pin; the timeout reuses X or a counter. |
| 6 | Edge sampler / clock-recovery unit: re-phase the bit clock on each data edge | UART RX re-centring, USB NRZI DPLL, 10BASE-T Manchester RX, CAN resync (PRISM, Mimic) | Small counter + comparator; large flexibility gain (PRISM: 8 later protocols reused it). |
| 7 | Hardware CRC/LFSR, any polynomial ≤32, fed as bits shift | USB CRC5/16, Ethernet CRC-32, CAN CRC-15, 1-Wire CRC-8, SD CRC7/16, PRBS | ~32 flip-flops + 32 XOR/AND per SM. Can double as a counter or LFSR (PRISM). |
| 8 | Bit-stuff insert/remove (configurable run length and polarity) + `stuffdue` / stall-aware timing | USB (6 ones), CAN (5 of either), HDLC (5 ones) | ~3-bit counter + mux per SM. |
| 9 | Line coder: NRZI, Manchester, differential, SE0 / multi-level output | USB, 10BASE-T, 1553, DMX/IR | Small table- or mode-driven logic. Tessera's 16-bit lookup table covers many codes. |
| 10 | Multiple SMs (2-3) that signal each other (IRQ flags, semaphores, internal pins, FIFO routing SM→SM) | TX+RX pairs (CAN, Ethernet), USB line SM + packet SM, baud converter | Each SM is ~75K µm²; 3 is the practical maximum on 8x4 (Mimic, Polyglot). Internal pins and FIFO routing are cheap. |
| 11 | Open-drain per pin; full use of the 8 bidirectional pins with per-pin OE; input synchroniser with per-pin bypass | I2C, 1-Wire, PS/2, SWD turnaround, USB | Small. Do not spend uio on external QSPI memory if protocol pins matter (PRISM's trade-off). |
| 12 | FIFOs to the host (2-4 words), optional SRAM-backed deep buffer, random-access mode (RP2350 RX_GET/PUT style registers) | Host bandwidth over the SPI link from the RP2350 is the limit for 10 Mb/s frames | Latch FIFOs are cheap; SRAM (2 KB) costs ~28K µm² per 256×16 macro and carries power-grid risk. |
| 13 | Arithmetic: add/sub/compare and ≥16-bit immediates | Length fields (CAN DLC), parity, timeouts, checksums (LIN), protocols not planned for | One shared adder per SM (Kogge-Stone for timing). |
| 14 | Program load path: SPI target from the RP2350 (oversampled, single clock domain), write while running, `EXEC` / instruction injection | Reprogrammability is the judging core; one clock domain avoids clock-domain-crossing issues | Mimic and Polyglot spend 3-4 pins on the host port; the oversampled SPI costs a few hundred cells. |
| 15 | Debug: halt, single step, breakpoints, register readback, trace into SRAM | Judges value verification and debuggability (PRISM, Polyglot) | Breakpoint comparators are cheap; trace needs SRAM. |
| 16 | Pin recorder / logic-analyser mode with timestamps | "Learn an unknown protocol from the wire" story (IO Engine, Resolve, Wirelingo) | Reuses ISR + timestamp + FIFO, or a dedicated SRAM. |

### 5.3 Design-space takeaways
- PIO-style ISA (Mimic, Polyglot, Wirelingo): familiar to judges; the RP2040 toolchain and programs port almost directly; best for writing "protocols it wasn't designed for".
- Table / state-graph engines (PRISM, Splice): one transition per clock with multi-way decisions, so a byte costs fewer cycles; strong for compiling from an HDL FSM.
- Both converge on the same datapath helpers. Feature rows 6-9 above are what make USB and 10BASE-T feasible at 50-60 MHz.
- 10BASE-T RX at 50-60 MHz. The clock is only 5-6× the bit rate (2.5-3 samples per half-bit), so a dedicated Manchester recoverer is effectively required. Mimic notes Ethernet "needs a ±100 ppm clock from a dedicated 60 MHz oscillator, not the demo board's". PRISM notes 10BASE-T RX margin drops to 50 MHz at the slow corner.
- Clock at the slow corner. Plan for ~45-50 MHz guaranteed (PRISM 45 MHz, Mimic 50 MHz hot); 60 MHz is typical silicon.
- Differentiators still open, since the field has PIO clones, line coders, formal timing and blind tests:
  - a better toolchain or user experience
  - full use of the 8 bidirectional protocol pins
  - a deadline-timed ISA combined with a line coder
  - multi-protocol concurrency with guaranteed timing
  - first-silicon robustness: no SRAM dependence for core function, conservative timing
  - compelling "unplanned protocol" demos

---

## Source index
- Competition: https://blog.janestreet.com/protocol-emulator-asic-competition/
- RP2350 datasheet (PIO ch. 11): https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf
- RP2040 datasheet: https://datasheets.raspberrypi.com/rp2040/rp2040-datasheet.pdf
- pico-examples PIO: https://github.com/raspberrypi/pico-examples/tree/master/pio
- Pico-PIO-USB: https://github.com/sekigon-gonnoc/Pico-PIO-USB
- Pico-10BASE-T: https://github.com/kingyoPiyo/Pico-10BASE-T
- Bus Pirate 5 firmware: https://github.com/DangerousPrototypes/BusPirate5-firmware
- TI SPRUIJ2 PRU assembly guide: https://ti.com/lit/spruij2
- AM335x PRU chapter: https://inst.eecs.berkeley.edu/~ee192/sp21/files/am335x-pru.pdf
- PRU-ICSSG IO modes: https://software-dl.ti.com/processor-industrial-sw/esd/motor_control_sdk/am243x/2025_00_00_06/docs/api_guide_am243x/DEVELOPER_GUIDE_PRUICSSG_IO_MODES.html
- PRU latency FAQ: https://e2e.ti.com/support/processors-group/processors/f/processors-forum/1625250/faq-pru-read-write-latencies
- NXP FlexIO intro: https://www.nxp.com/docs/en/supporting-information/FTF-ACC-F1179_Introduction_to_FlexIO.pdf
- XMOS ports: https://www.xmos.com/download/Introduction-to-XS1-ports(3).pdf ; https://www.xmos.com/documentation/XM-015262-AN/pdf/AN03003_v1.0.0.pdf
- LPC43xx SGPIO: https://hackrf.readthedocs.io/en/latest/LPC43XX_SGPIO_Configuration.html
- Qualcomm GENI SE firmware loader: https://lkml.iu.edu/2508.2/09594.html
- ESP32 RMT: https://docs.espressif.com/projects/esp-idf/en/v6.0/esp32/api-reference/peripherals/rmt.html
- Glasgow: https://glasgow-embedded.org/latest/intro.html
- PSoC UDB: https://habr.com/post/432764 ; https://patents.google.com/patent/US9564902B2
- elements-nafarr PIO: https://aesc-silicon.github.io/elements-nafarr/hardware/peripherals/pio.html
- TinyQV: https://github.com/MichaelBell/tinyQV
- PRISM: https://github.com/kdp1965/ihp-um-janestreet-prism ; yosys-prism: https://github.com/kdp1965/yosys-prism
- TT CMOS5L SRAM example: https://github.com/TinyTapeout/ttihp-cmos5l-sram-example
- Entries: https://github.com/dijonkitchen/mimic ; https://github.com/ArkaKhorchidian/tt-protocol-emulator ; https://github.com/josusanmartin/wirelingo ; https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC ; https://github.com/MarcosAsh/protocol-emulator ; https://github.com/Het-Bhavsar/tessera ; https://github.com/AKLN0401/Nuntius ; https://github.com/mrnathanhumphrey-droid/protocol-emulator-asic ; https://github.com/Adityakk9031/tt-ioengine ; https://github.com/Kaushal-A-B/Rotor ; https://github.com/TheSiliconForge/SiliconForge-Protocol-Emulator ; https://github.com/Ragul-22/PolyPIO ; https://github.com/jlsviper/fipe ; https://github.com/qong022/ttihp-protocol-emulator ; https://github.com/jisung77/ttihp-protocol-engine ; https://github.com/catalinlazar/tt_um_catalinlazar_nanopio ; https://github.com/ducttaperobotics/ttgf-dtr-wire-protocol-engine
