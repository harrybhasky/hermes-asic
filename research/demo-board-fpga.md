# Demo board (ETR / RP2350) host side, FPGA pre-silicon path, bring-up tools, assembler toolchains

Researched 2026-12-30. Repos read (shallow clones in refs/):
`tt-micropython-firmware` (last commit 2026-12-11), `tt-demo-pcb`, `breakout-pcb`, `microcotb`, `tt-commander-app`,
`tt-support-tools`, `tt-gds-action`, `pico-sdk` (sparse: `tools/pioasm`), plus the existing `ihp-um-janestreet-prism`
(Ken Pettit's competing 8x4 entry, a useful worked example of everything below).


---

## 1. The ETR demo board (TT Demoboard v3.x, RP2350B)

Sources: https://github.com/TinyTapeout/tt-demo-pcb (README, `doc/tt-etr-dbv3.pdf`, `doc/img/tt-etr-dbv3p2-pinout.png`),
https://tinytapeout.com/specs/pcb-etr/, https://tinytapeout.com/guides/get-started-demoboard-etr/,
https://github.com/TinyTapeout/tt-micropython-firmware (`src/ttboard/pins/gpio_map_dbv3.py`, `src/ttboard/util/platform/rp2350.py`).

### 1.1 Hardware facts
- MCU: RP2350B (the QFN-80 part with 48 GPIO), 12 MHz crystal. It runs MicroPython plus the TT SDK ("ttboard"), which is flashed at the factory. [V]
- Power: USB-C provides 5 V. A TLV1117-3.3 LDO supplies 3V3, and a 350 mA resettable fuse protects VBUS. The breakout regulates the ASIC core supply itself (1.2 V for IHP). The board draws about 180-200 mA at 5 V. You can back-power it by feeding 3.3 V into a 3v3 pin. [V]
- I/O level: 3.3 V everywhere. The demo board has no level shifting. [V]
- On-board user I/O:
  - 8-way DIP switch on `ui_in`. Each switch pulls its input to 3V3 through 1 kΩ (R3-R10). When the RP2350 drives `ui_in`, keep every DIP switch OFF. Otherwise the RP fights the switch through 1 kΩ. Inputs driven at boot (DIPs on, or something on the INPUT Pmod) also break shuttle/ROM detection. [V]
  - 7-segment display on `uo_out[7:0]` through 510 Ω resistors and solder jumpers JP1-JP8. The LEDs load the outputs. For fast or clean edges on `uo_out` (for example when probing with a logic analyser, or for 10BASE-T), cut or open those jumpers. [V for circuit; impact on edge rate [?]]
  - Debounced push-buttons for project RESET and CLOCK. On v3.3+ the manual clock button goes to an RP GPIO (GPIO15) that the SDK polls with a Timer, so it no longer sits in the clock line. Disable that with `tt.manual_project_clock.monitoring = False`. [V]
  - Analog header with 10 MΩ pull-downs. It is not relevant here: competition designs are digital-only with no analog pads.
  - The ADC header exposes 5 RP2350 ADC inputs (GPIO41-45).
- Breakout: the ASIC sits on a breakout PCB on two Hirose DF12 connectors. To remove it, lift at opposite corners. There is an IHP-specific breakout in `breakout-pcb/breakout-ihp-qfn`. [V]

### 1.2 RP2350 GPIO ↔ ASIC pin map (ETR demoboard v3) [V: firmware `GPIOMapTTDBv3` and tt-demo-pcb README agree]

| TT signal | RP2350 GPIO | HW peripheral options (from README table) |
|---|---|---|
| ctrl_ena (mux) | GPIO0 | |
| ctrl_sel_rst_n (mux) | GPIO1 | |
| ctrl_sel_inc (mux) | GPIO2 | |
| mng00..mng07 (management header / breakout "management" pins) | GPIO3..GPIO10 | mng00/02/03 = FPGA breakout SPI config (MOSI/SS/SCK); mng07 pulled high = FPGA breakout present |
| RP LED | GPIO11 | |
| analog current source | GPIO12 | |
| rst_n (project reset) | GPIO14 | |
| manual clock button sense | GPIO15 | |
| clk (project clock) | GPIO16 (47 Ω series) | PWM |
| ui_in[0] | GPIO17 | SPI0 CSn |
| ui_in[1] | GPIO18 | SPI0 SCK |
| ui_in[2] | GPIO19 | SPI0 TX |
| ui_in[3] | GPIO20 | UART1 TX (also SPI0 RX, per the RP2350 function table) |
| ui_in[4] | GPIO21 | SPI0 CSn |
| ui_in[5] | GPIO22 | SPI0 SCK |
| ui_in[6] | GPIO23 | SPI0 TX / UART1 RTS |
| ui_in[7] | GPIO24 | |
| uio[0] | GPIO25 | I2C0 SCL / SPI1 CSn / UART1 RX |
| uio[1] | GPIO26 | I2C1 SDA / SPI1 SCK / UART1 CTS |
| uio[2] | GPIO27 | I2C1 SCL / SPI1 TX / UART0 RTS |
| uio[3] | GPIO28 | I2C0 SDA / SPI1 RX / UART0 TX |
| uio[4] | GPIO29 | I2C0 SCL / SPI1 CSn / UART0 RX |
| uio[5] | GPIO30 | I2C1 SDA / SPI1 SCK / UART0 CTS |
| uio[6] | GPIO31 | I2C1 SCL / SPI1 TX / UART0 RTS |
| uio[7] | GPIO32 | |
| uo_out[0] | GPIO33 | UART0 RX |
| uo_out[1] | GPIO34 | UART0 CTS |
| uo_out[2] | GPIO35 | |
| uo_out[3] | GPIO36 | SPI0 RX |
| uo_out[4] | GPIO37 | UART1 RX |
| uo_out[5] | GPIO38 | UART1 CTS |
| uo_out[6] | GPIO39 | |
| uo_out[7] | GPIO40 | SPI0 RX (also ADC-capable on RP2350B) |

The layout is important for a fast loader: clk (16), ui_in (17-24), uio (25-32) and uo_out (33-40) are contiguous. An RP2350B PIO block sees a 32-GPIO window with `GPIOBASE` set to 0 or 16. With base 16, one PIO state machine can reach clk, all of ui_in, all of uio and all of uo_out. rst_n (GPIO14) falls outside that window, so drive it with plain GPIO. [V for the pin numbers; L for the PIO window]

Older RP2040 demo boards (TT04-TT08) use a different pin map, and SDK v3 supports RP2350 boards only (`demoboard_detect.py`). Write against the v3 map.

### 1.3 The "ui_in[3] / uo_out[4]" UART path
- TT's recommended pinout (https://tinytapeout.com/specs/pinouts/) says: "UART to USB (RP2040 on demo board)": RX = `ui_in[3]`, TX = `uo_out[4]` (the alternative is RX = `ui_in[1]`, TX = `uo_out[0]`). These names are from the ASIC's point of view. [V]
- On the ETR board, `ui_in[3]` = GPIO20 = RP2350 UART1 TX and `uo_out[4]` = GPIO37 = UART1 RX. The RP2350's hardware UART therefore connects straight to your design's RX/TX. [V from README table]
- MicroPython sketch [L, untested]:
  ```python
  from machine import UART, Pin
  u = UART(1, baudrate=1_000_000, tx=Pin(20), rx=Pin(37))
  u.write(program_bytes); resp = u.read()
  ```
  The PL011 UART can reach about sysclk/16 (≈7.5-9 Mbaud). A practical first target is 115200 to 3 Mbaud. PRISM's FPGA test reached 3 Mbaud with 0 errors. [? for exact limits]
- The alternative pair works through the "UART aux" function: GPIO33 = UART0 RX and GPIO18 = UART0 TX. [? check that MicroPython accepts the pin combo]
- Recommendation: use `ui_in[3]` (RX) / `uo_out[4]` (TX) for the program loader + console. It is the standard TT convention, it has a hardware UART on the RP2350 and a USB-serial adapter on a Pmod, and the judges' demo board can run it unchanged.

### 1.4 How a project is selected (on-chip mux) [V: `project_mux.py`]
1. `reset()`: drive ctrl_sel_inc=0, ctrl_sel_rst_n=0, ctrl_ena=0, wait 10 ms, release ctrl_sel_rst_n.
2. Pulse ctrl_sel_inc N times, where N is the project's mux address, at 1 ms high plus 1 ms low per pulse. For address ~500 that takes about 1 s.
3. ctrl_ena=1.
- `disable()` selects address 0 and leaves ena low. The previously enabled design is powered down. Every `enable()` calls `disable()` first. Your design therefore loses its loaded program every time it is (re)selected or another design is selected, so the loader must be scriptable and run after each `enable()`. This matches the competition FAQ.
- Bidirectional pins are reset to inputs on each enable. A `danger_level` other than SAFE requires `enable(force=True)`.
- Shuttle metadata comes from `index.tinytapeout.com/<chip>.json` and the chip ROM. If detection fails, set `force_shuttle` in config.ini.

### 1.5 SDK API essentials (MicroPython, `tt = DemoBoard.get()`)
```python
tt.shuttle.tt_um_<yourname>.enable()     # select (also tt.shuttle.find('...'), tt.shuttle[addr])
tt.mode = RPMode.ASIC_RP_CONTROL          # RP drives ui_in/clk/rst; SAFE = all inputs; ASIC_MANUAL_INPUTS = DIP/Pmod drive
tt.reset_project(True); tt.reset_project(False)
tt.clock_project_once()                   # single step
tt.clock_project_PWM(60_000_000)          # auto clock; tt.clock_project_stop()
tt.ui_in.value = 0xA5; tt.ui_in[3] = 1; tt.ui_in[5:2] = 0b1010   # Verilog-style slicing
int(tt.uo_out.value); tt.uio_oe_pico.value = 0b1111_0000; tt.uio_in[2] = 1
import ttboard.util.platform as p          # fast single-call byte I/O via machine.mem32 on SIO regs
p.write_ui_in_byte(v); p.read_uo_out_byte(); p.read_uio_byte(); p.write_uio_byte(v); p.write_uio_outputenable(m)
```
- `clock_project_PWM(f)` [V `demoboard.py`]:
  - Above 3 Hz it uses hardware PWM on GPIO16. It searches for an RP system clock in the 48 MHz-`max` range that divides evenly with an even divisor (so 50% duty), then calls `machine.freq()`.
  - When 2f > 133 MHz it raises the sysclk to 2f, up to 250 MHz, so up to 125 MHz is accepted by the software. 60 MHz gives sysclk 120 MHz / 2, which matches the competition FAQ: 50% duty, crystal-derived, about +92 ppm measured on one board.
  - Below 3 Hz it uses a PIO toggler at a fixed 100 MHz sysclk.
  - Changing the project clock may change the RP system clock, which also retunes any UART/SPI/PIO baud rates you set up earlier. Set up peripherals *after* choosing the clock, or re-init them.
- config.ini (`/config.ini`) has per-project sections: `clock_frequency`, `rp_clock_frequency`, `mode`, `ui_in`, `uio_oe_pico`, `uio_in`, `start_in_reset`. `[DEFAULT] project=` loads that design at boot. [V `config.md`]
- File transfer: `pip install mpremote`, then `mpremote fs cp loader.py :` and `mpremote run host_script.py`. Other options: `mpremote mount .` runs local files without copying, and `mpremote reset`. On macOS the port is `/dev/cu.usbmodem*`. [V]
- Firmware update: hold BOOT, plug in USB, and copy `tt-demo-rp2350-v3.x.uf2` from the releases page. This erases the filesystem (config.ini, your scripts). [V]
- Custom boot: `src/examples/custom_script_main.py` shows the boilerplate (`DemoboardDetect.probe()`, then `DemoBoard.get()`). [V]

### 1.6 How fast can the RP2350 drive the ASIC?
| Method | Rough rate | Notes |
|---|---|---|
| `tt.ui_in.value = x` (SDK objects) | ~10s of kHz [?] | Convenient. Builds LogicArray objects. |
| `platform.write_ui_in_byte()` (mem32 XOR on SIO) | ~100-300 k writes/s [?] | One Python call per byte. The file has `@micropython.native` disabled because it misbehaves when frozen. |
| `@micropython.viper` loop on SIO regs | low MHz [?] | Write your own. |
| microcotb on board | ~1.6 ms per half-clock "step" on RP2040 (README); RP2350 somewhat faster [?] | Fine for functional checks, not for timing. |
| HW UART1 on ui_in[3]/uo_out[4] | up to ~7.5 Mbaud [?] | Simplest loader. |
| HW SPI0 (SCK GPIO18 = ui_in[1], TX GPIO19 = ui_in[2], CS GPIO17 or 21, RX GPIO20/36/40) | tested 4 MHz error-free by PRISM; ~25+ MHz possible on the RP side [?] | Note that GPIO20 doubles as the UART1 TX/ui_in[3] pin. |
| PIO, sysclk up to 150 MHz (or higher if overclocked) | one instruction per sysclk; a byte-parallel synchronous bus at e.g. 10-30 MHz [?] | Best for a fast parallel loader: `out pins,8 side 1` with side-set on clk=GPIO16 and OUT base GPIO17 (ui_in), DMA from a bytearray. Can also sample `uo_out` (`in pins,8`, base GPIO33) in lockstep for trace capture. Caveat: MicroPython had issues with PIO on GPIO ≥32 on RP2350B (micropython issue #16199, pico-sdk #2712). Check that `rp2.PIO(n).gpio_base(16)` exists and works on the shipped firmware before relying on it. [?] |

ASIC-side limits (competition FAQ): about 10 ns IO round trip through pads and mux, and about 66 MHz maximum output toggle. No CMOS5L silicon exists yet, so all of these are estimates.

### 1.7 Pmod header layout [V: pinout image + schematic]
Three female (host) 2x6 Pmods sit along the bottom edge, Digilent numbering, VCC = 3V3:

| Pmod pin | INPUT Pmod | BIDIR Pmod | OUTPUT Pmod |
|---|---|---|---|
| 1,2,3,4 (top row) | ui_in[0..3] | uio[0..3] | uo_out[0..3] |
| 7,8,9,10 (bottom row) | ui_in[4..7] | uio[4..7] | uo_out[4..7] |
| 5/11 GND, 6/12 3V3 | | | |

- clk and rst_n are NOT on the Pmods. They are only on the SIL (single in-line) "Project I/O" header, which puts all I/O plus CLK and RST on one 100-mil row for breadboards.
- When an external Pmod drives `ui_in`, set `mode = ASIC_MANUAL_INPUTS` (RP inputs only) so the RP does not fight it.
- External parts (transceivers, pull-ups, RJ45 magnetics, USB connector, CAN PHY) must go on a Pmod or adapter board, and you document them.
- Store Pmods: TT QSPI Flash/PSRAM (mole99 qspi-pmod), Tiny VGA, Audio, Gamepad, dual 7-seg, Simon. The recommended pinouts are in research/00.

### 1.8 Commander web app [V]
- https://commander.tinytapeout.com (source: github.com/TinyTapeout/tt-commander-app, React/TS).
- It uses the Web Serial API, so it needs Chrome, Edge, Opera or Brave (not Safari or Firefox). It opens the CDC port and drives the MicroPython REPL by injecting `ttcontrol.py`.
- Features: select shuttle and project, set the clock frequency, single-step, reset, set inputs (INTERACT tab), a REPL tab, pinout, config.ini default-project dialog, and a firmware-upgrade prompt.
- It is useful for the demo/judging experience. For a loader, a host-side Python script over mpremote/pyserial is more practical. (estimate)

### 1.9 microcotb (hardware-in-the-loop with cocotb tests) [V]
- https://github.com/psychogenic/microcotb (also bundled in the SDK). It is a cocotb-v2-compatible front end: `@cocotb.test()`, `Clock`, `ClockCycles`, `Timer`, `RisingEdge`/`FallingEdge`, skip/expect_error/timeouts. Tests run on the RP2350 against the real chip with `import microcotb as cocotb`.
- Examples: `tt-micropython-firmware/src/examples/basic/tb.py` and `tt_um_factory_test`. Subclass `ttboard.cocotb.dut.DUT` to add named signals or slices (e.g. `dut.uart_rx = ui_in[3]`).
- Limitations: it is slow (about 1.6 ms per half-clock step on RP2040), so long Timer waits at MHz clocks take seconds. It treats the chip as a black box with no access to internals. For speed, loop `ClockCycles(dut.clk,1)` rather than `RisingEdge`.
- It can also run on a desktop driving an FPGA through Pat Deegan's "Simple USB Bridge" (SUB), which is about 10x faster than on the RP2040. Video walkthrough: https://www.youtube.com/watch?v=g8cmUiP3KGQ
- Recommendation: keep a subset of the cocotb tests (loader handshake, UART echo, SPI loopback) importable by both full cocotb (sim, GL sim) and microcotb (board). That gives "the same tests on sim, FPGA and silicon", which is a strong verification-writeup point.

### 1.10 Known RP2350 gotchas [?]
- RP2350-E9 erratum: a GPIO input with its internal pull-down enabled can latch at about 2.2 V when driven by a weak or high-impedance source. The SDK defaults ASIC-facing pins to PULL_DOWN. This is harmless when the ASIC actively drives the pin, but it matters for uio pins the design leaves as inputs (hi-Z) while the RP reads them. Use external pulls, or disable the internal pull. The A4 stepping reportedly fixes it. Check which stepping is on your board.
- The RP2350 GPIO is 5 V-tolerant only on non-ADC pins when IOVDD is powered, so GPIO40-47 are not. This is irrelevant at 3.3 V but matters if a 5 V peer (PS/2, some USB-serial adapters) is wired in.

---

## 2. FPGA pre-silicon path

### 2.1 TT's own: FPGA breakout ("TT ASIC Sim", FabricFox), iCE40UP5K [V]
- Sources: https://tinytapeout.com/guides/fpga-breakout/, `breakout-pcb/ASIC-simulator/ttdbv3-fpga-ICE40UP5k`, store page https://store.tinytapeout.com/products/FPGA-Development-Kit-p813805747
- Kit: €90 for two PCBs (FPGA breakout + demoboard), "not backward-compatible with TT08 and earlier kits".
- Hardware: Lattice iCE40UP5K-SG48 on a breakout with the same DF12 footprint, so it plugs into the ETR demoboard in place of the ASIC. clk and rst_n go to global-buffer pins. There is a status LED and an RGB LED.
- Configuration: the RP2350 configures the FPGA over SPI on mng00/02/03 plus ctrl_sel_rst as CRESET (`ttboard/fpga/fabricfoxv2.py`, PIO SPI). The board is detected by mng07 being pulled high. Bitstreams live in `/bitstreams/*.bin` on the RP filesystem, and every .bin appears as a "project": `tt.shuttle.<name>.enable()`.
- Build: `tt-support-tools/tt_fpga.py harden` runs:
  ```
  yosys ... synth_ice40 -top tt_fpga_top -json x.json
  nextpnr-ice40 --up5k --package sg48 --freq 12 --pcf tt_fpga_fabricfoxv2.pcf --pcf-allow-unconstrained --asc x.asc
  icepack x.asc x.bin
  ```
  Then `tt_fpga.py configure --upload [--port /dev/cu.usbmodemXXX] [--set-default] [--clockrate 1000]` copies the file to the board.
- Wrapper: `tt-support-tools/fpga/tt_fpga_top.v` instantiates your `tt_um_*` with `ena=1` and maps `uio` through `SB_IO` (PIN_TYPE 6'b1010_01, OE per bit).
- CI: the template's `.github/workflows/fpga.yaml` (disabled by default with `branches: none`; run it via workflow_dispatch) uses `TinyTapeout/tt-gds-action/fpga/ice40up5k@ttihp27a`. It installs a pinned OSS CAD Suite (2026-11-29) on Linux and uploads `build/*.bin` as an artifact. There is also `TinyTapeout/tt-fpga-compiler`, a Go HTTP service that compiles Verilog to a FabricFox bitstream (backend for web tools).
- Will a 32K-cell design fit? No.
  - UP5K resources: 5,280 LUT4 + 5,280 DFF, 30 EBR (120 Kbit total), 4 SPRAM (4 x 256 Kbit = 128 KB), 8 DSP.
  - A design that fills ~32K IHP standard cells typically needs somewhere around 8K-20K LUT4 + several K FFs [? ratio depends heavily on flop vs. logic mix].
  - PRISM's 8x4 build used 4,352 latches for config memory alone.
  - Use the UP5K only for small sub-blocks (one engine, reduced instruction memory, the UART loader), or as a pin-compatible "hi-Z" adapter (see 2.4).

### 2.2 Larger FPGA boards (open toolchain, native on Apple Silicon)
| Board | FPGA | LUTs | Notes | Approx price [?] |
|---|---|---|---|---|
| ULX3S (Radiona) | ECP5 LFE5U-12F/25F/45F/85F | 12K-84K LUT4 | ESP32, SDRAM, USB, 28 GPIO pairs at 3.3 V, HDMI, buttons. Fully open (yosys + nextpnr-ecp5 + Trellis, `openFPGALoader`/`fujprog`). Best pick: 85F or 45F. | $130-$200 |
| OrangeCrab | ECP5 25F/85F | 24K/84K | Feather form factor, DDR3, few I/O | ~$100-150 |
| Colorlight i5 / i9 (+ ext board) | ECP5 25F / 45F | 24K / 44K | Very cheap. Needs a carrier for Pmods (e.g. "i5 ext board" has Pmods). | $30-60 |
| iCESugar-Pro | ECP5 25F | 24K | SODIMM + carrier with Pmods | ~$50 |
| Tang Nano 20K | Gowin GW2AR-18 | 20,736 LUT4 | Open flow via Project Apicula / nextpnr-himbaechel (gowin). Cheap, 3.3 V I/O, limited pins. | ~$30 |
| Tang Primer 20K / 25K | GW2A-18 / GW5A-25 | 20K / 23K | GW5A open support is newer and less proven [?] | $30-50 |
| Tang Nano 9K | GW1NR-9 | 8,640 | Too small for the full design | ~$15 |
| iCEBreaker | iCE40UP5K | 5,280 | Same limit as the TT breakout; 3 Pmods | ~$70-85 |
| Arty A7-35T / 100T | Xilinx XC7A35T/100T | 20.8K / 63.4K LUT6 | PRISM's choice (60 MHz, Pmods JA/JB/JC/JD wired as uo/uio/ui). Vivado does not run natively on macOS. Options are a Linux x86 box or VM, or the experimental open openXC7 (yosys + nextpnr-xilinx). | $170-300 |

Recommendation for this Apple-Silicon (arm64) machine: a ULX3S-85F (or 45F) with the open ECP5 flow, all running natively from OSS CAD Suite. A Tang Nano 20K is the cheap second option. Choose an Arty only if a Linux box with Vivado is available.

### 2.3 Open toolchain install on macOS (arm64) [V: oss-cad-suite README]
```
# download oss-cad-suite-darwin-arm64-YYYYMMDD.tgz from github.com/YosysHQ/oss-cad-suite-build/releases
xattr -d com.apple.quarantine oss-cad-suite-darwin-arm64-YYYYMMDD.tgz
tar xzf oss-cad-suite-darwin-arm64-YYYYMMDD.tgz -C ~/tools
source ~/tools/oss-cad-suite/environment       # or add bin/ to PATH
```
- It includes yosys, nextpnr-{ice40,ecp5,himbaechel(gowin),nexus,...}, icestorm, trellis, apicula, openFPGALoader, ecpprog, fujprog, iverilog, verilator, gtkwave, surfer, cocotb, sby (formal), eqy, and Amaranth.
- darwin-x64 builds are no longer produced; macOS 13+ is required.
- Pin a release date to match CI: TT's action uses 2026-11-29.
- Alternatives: Homebrew `yosys`/`icarus-verilog`/`verilator` are fine for sim. P&R is easiest via OSS CAD Suite.

### 2.4 Wrapping the `tt_um_` module for a generic FPGA
Checklist (what PRISM had to do, from `fpga/README.md`, plus general practice):
1. Top wrapper: `module fpga_top(input clk_osc, ... inout [7:0] uio_pad ...)`.
   - Instantiate `tt_um_x` with `ena=1'b1`.
   - Tristate: `assign uio_pad[i] = uio_oe[i] ? uio_out[i] : 1'bz; assign uio_in = uio_pad;`. On iCE40 use `SB_IO`, on ECP5 `BB`/`TRELLIS_IO` (yosys infers from `1'bz`).
2. Clock: use a PLL (ECP5 `EHXPLLL` via `ecppll`, iCE40 `SB_PLL40_*` via `icepll`, Xilinx MMCM) to generate the target 60 MHz, or take an external clk pin to emulate the RP-driven clock. Add a reset synchronizer on `rst_n`.
3. SRAM macros: replace `RM_IHPSG13_1P_*` instances with a behavioural model that infers block RAM. Match the registered read (data valid one cycle after the address), byte/bit mask and `A_DLY` semantics. Keep it behind `ifdef FPGA` / a separate file list.
4. Latches (if you use latch-based config memory to save area): FPGAs map them poorly. Provide a flop-based `ifdef FPGA` variant. PRISM used `SYNTH_FPGA` for this.
5. `default_nettype none`: Vivado rejected `input clk` without a net type. yosys is fine. [V PRISM README]
6. Pin map: put ui_in, uio and uo_out on three Pmods in TT order (Input/Bidir/Output, same pin numbering as the demo board), so the same Pmod peripherals and cables work on the FPGA and on the final board.
7. Keep the same RTL file list as info.yaml. Only the wrapper, SRAM model and latch variant differ, so it stays "the chip's RTL, unchanged".

Tip from PRISM's `fpga/tt_breakout_hiz`: build a trivial UP5K bitstream for the TT FPGA breakout that sets *all* project pins hi-Z. The demo board's RP2350 then becomes a 24-pin host/peer you can cable (via the three Pmods) to a *bigger* FPGA board running your full design. That tests your actual RP2350 loader and host scripts against the real RTL before silicon.

---

## 3. Logic analysers and bring-up tools

### 3.1 sigrok / PulseView
- PulseView (GUI) and sigrok-cli. macOS builds are on https://sigrok.org/wiki/Downloads as nightly DMG (Homebrew availability [?]).
- Decoders (https://sigrok.org/wiki/Protocol_decoders) [V]:
  - Directly relevant: `uart`, `spi`, `i2c`, `usb_signalling` → `usb_packet` → `usb_request` (LS 1.5 Mbit/s and FS), `can`, `jtag`, `swd`, `ps2`, `onewire_link`/`onewire_network`, `i2s`, `rgb_led_ws281x` [? exact ID].
  - Not available: no 10BASE-T/Manchester decoder, and no quad-SPI decoder.
  - Decoders are Python 3 (`libsigrokdecode`), so a ~100-line Manchester/10BASE-T decoder is a cheap, impressive add-on. Alternatively verify Ethernet end-to-end with Wireshark on a PC behind a switch.
- Sample-rate rule of thumb: at least 4-10x the bit rate. LS USB (1.5 Mb/s) needs ≥12 MS/s. FS USB (12 Mb/s) and 10BASE-T (10 MHz Manchester, 20 Mbaud transitions) need ≥100 MS/s.

### 3.2 Hardware options
| Tool | Channels / rate | Notes | Price [?] |
|---|---|---|---|
| FX2 "Saleae clone" (CY7C68013A) + `fx2lafw` | 8 ch @ 24 MS/s | Enough for UART/SPI/I2C/LS-USB/CAN; not FS-USB/10BASE-T | $10-15 |
| Raspberry Pi Pico / Pico 2 as LA (gusmanb/logicanalyzer) | 24 ch, 100 MS/s (RP2040), up to 200-400 MS/s on Pico 2 | Own app (macOS supported) with all sigrok decoders since v6.0; level-shifter board available | $5-40 |
| sigrok-pico (pico-coder) | ~16 ch, lower rate | Native sigrok driver | $5 |
| DSLogic Plus/U3Pro16 | 16 ch, 400 MS/s-1 GS/s | DSView (sigrok fork) | $100-300 |
| Saleae Logic 8 / Pro 8 | 8 ch, 100-500 MS/s | Polished software with HLA Python extensions; PRISM used one for PDM spectra | $500-1000 |
| Glasgow Interface Explorer | 16 I/O at 1.8-5 V, iCE40HX8K | Amaranth "applets": `uart`, `spi-controller`, `i2c-initiator`/`i2c-target`, `jtag-probe`, `swd-probe`, `analyzer`, `memory-25x`. Excellent as a programmable protocol peer with variable I/O voltage. | ~$200-250 |
| Bus Pirate 5/6 (RP2040 / RP2350B) | 8 I/O, 1-5 V | Interactive UART/SPI/I2C/1-Wire peer with LA mode | ~$40-80 |
| candleLight / CANable (gs_usb) | CAN | PRISM used it for CAN 500 kbit/s tests (`tools/can_echo_candlelight.py`). Needs a CAN transceiver Pmod (e.g. MCP2551/SN65HVD230) on the chip side. | ~$20 |
| FTDI TTL-232R-3V3 / CP2102 | UART | 3.3 V USB-serial for UART tests up to 3 Mbaud | ~$10-20 |

### 3.3 A second RP2040/RP2350 (Pico / Pico 2) as the protocol peer
- MicroPython `machine.UART`/`SPI`/`I2C` give the controller side. `machine.I2CTarget` (MicroPython ≥1.25 [?]) or PIO gives the I2C target. SPI target needs PIO or the C SDK.
- USB: Pico-PIO-USB (sekigon-gonnoc) gives a LS/FS USB host or device in PIO, and TinyUSB covers the native port. A PC is the simplest LS-USB host peer: PRISM got enumeration on a Mac.
- CAN: can2040 (Kevin O'Connor) is a software CAN on PIO, with no controller chip needed (a transceiver is still needed for a real bus; for chip-to-Pico at logic level you can wire TX→RX through an open-drain/AND "bus" model).
- 10BASE-T: Pico-10BASE-T (kingyoPiyo) is a PIO 10BASE-T transmitter. It needs a pulse transformer/RJ45 or simple resistor network. A real switch plus Wireshark is the better peer.
- PS/2, JTAG/SWD: a Pico running `picoprobe`/`debugprobe` gives SWD/JTAG targets to exercise a JTAG/SWD master. Real devices (an STM32 or RP2040 target) are better demos.
- The demo board's own RP2350 can act as the peer too, for example SPI master on ui_in[1,2,4] → chip, MISO from uo_out (see PRISM `tools/spi_master_rp2350.py`, `i2c_master_rp2350.py`, `vga_snoop_rp2350.py`). The board is then both loader and test partner, which makes a self-contained judge demo.

---

## 4. Assembler / toolchain building blocks

### 4.1 pioasm (the reference "protocol ISA assembler") [V: `pico-sdk/tools/pioasm`]
- Implementation: C++. `lexer.ll` (flex) and `parser.yy` (bison) feed `pio_assembler.cpp`, with a `pio_disassembler`. Pluggable output back ends: `c_sdk_output.cpp`, `python_output.cpp`, `hex_output.cpp`, `json_output.cpp` (schema in `json_output_schema.json`), `ada_output.cpp`, `go_output.cpp`. Tests are in `test/`.
- Directives (from lexer): `.program`, `.define [PUBLIC]`, `.origin`, `.side_set n [opt] [pindirs]`, `.wrap_target`, `.wrap`, `.word`, `.lang_opt <lang> key=val`, `.pio_version 0|1` (RP2350 = 1), `.clock_div`, `.fifo txrx|tx|rx|txput|txget|putget`, `.mov_status`, `.in n [left|right] [auto] [thresh]`, `.out ...`, `.set n`. Also `% c-sdk { ... %}` pass-through blocks for helper code.
- Instruction syntax: `label: opcode args [side x] [delay]`, e.g. `jmp x-- bitloop side 0 [3]`. Each instruction carries delay cycles and side-set in spare bits. That cycle-exact timing per instruction is the idea worth copying.
- Programs are 32 words max. `.wrap` gives a zero-cost loop. Numbers can be expressions (`(1+2)*3`).
- The MicroPython `@rp2.asm_pio` decorator is a second reference design: an *embedded DSL* in Python (`set(pins,1) .side(0) [3]`). The firmware's `rp2.py` and `fabricfoxv2.py` use it.

### 4.2 customasm (table-driven assembler for custom ISAs) [V partially]
- https://github.com/hlorenzi/customasm, written in Rust. Install with `cargo install customasm` or a prebuilt binary. Web playground: https://hlorenzi.github.io/customasm/web/
- You define the ISA in `#ruledef { mnemonic {a: u4}, {imm: i8} => 0b0001 @ a @ imm }`. Further directives (`#subruledef`, `#bankdef`, `#bits`, `#const`, `#fn`, `#include`, `#d8/#d16`) are documented in the wiki [? exact current set not verified from the README].
- Outputs include binary, hexstr, Intel HEX, annotated listing, and Logisim [?].
- Pros: an assembler in an afternoon, with labels, expressions and range checks for free.
- Cons: protocol-specific sugar (cycle-delay fields, side-set, pin-group names, compile-time timing checks such as "baud divisor from clk") is awkward. It is also a Rust dependency for judges.

### 4.3 Python-based options (most practical for this project)
- Hand-written Python assembler (~300-600 lines): `lark` or plain regex tokenizer → two-pass label resolution → encoder table shared with the RTL (generate both from one YAML/py ISA spec). Outputs a `.hex` for `$readmemh` in cocotb sims, a `.bin` for the RP2350 loader, and a `.py` blob. It runs on the desktop and on the RP2350 MicroPython if kept dependency-free, so the board can assemble on-device. That makes a nice demo.
- An embedded Python DSL in the style of `@rp2.asm_pio` is easy to write and to unit test with pytest, and integrates directly with cocotb tests.
- Existing Python frameworks: `pyasm`-style toys and `amaranth`'s own helpers (not real assemblers). Nothing standard exists, so rolling your own is normal.
- OCaml / Hardcaml angle: Jane Street uses Hardcaml, and an OCaml assembler (menhir/ocamllex, or a ppx DSL) would resonate with the judges but costs time. A middle ground is to write the ISA spec once (e.g. JSON), generate the RTL decode constants, the Python assembler tables and docs from it, and mention that an OCaml back end is possible.

### 4.4 Suggested toolchain shape (opinion)
`isa.yaml` (single source) feeds `gen_isa.py`, which emits:
- `isa_pkg.vh` (RTL constants)
- `asm/isa_tables.py` (assembler)
- `docs/isa.md` (encoding tables for the write-up)

`asm.py prog.s` then emits `.hex` (sim) + `.bin` (RP loader) + `.lst` (listing with cycle counts).

`load.py` (MicroPython on the demo board) does `enable()`, reset, stream over UART1 (ui_in[3]/uo_out[4]) or PIO-parallel, verify a checksum, and run. A host wrapper calls it via `mpremote run`.

---

## 5. Key recommendations (summary)
1. Loader: a UART on ui_in[3]=RX / uo_out[4]=TX (RP2350 UART1, GPIO20/37), with a CRC/checksum and readback. Optionally add a fast PIO byte-parallel mode on clk(GPIO16) + ui_in(GPIO17-24). The program is lost whenever the design is deselected, so the loader must be a one-call script.
2. Clock: `tt.clock_project_PWM(60e6)` (sysclk 120 MHz / 2). Re-init UART/SPI/PIO after changing it. Use an external oscillator on a Pmod/SIL for ±100 ppm Ethernet.
3. Pre-silicon: run the full design on a ULX3S-85F (open flow, native arm64). Use the TT UP5K breakout only for small blocks, or as a hi-Z adapter so the real demo board RP2350 drives the FPGA build.
4. Tests: one set of cocotb tests shared by RTL sim, GL sim and microcotb on the board.
5. Bring-up kit: a Pico 2 running gusmanb LogicAnalyzer or an FX2 clone + PulseView. A second Pico 2 as protocol peer (Pico-PIO-USB, can2040). USB-serial cable, candleLight + CAN transceiver Pmod. Open the 7-seg jumpers when probing `uo_out`.
6. Assembler: Python, generated from a single ISA spec, pioasm-like syntax with per-instruction delay/side-set fields. Cite pioasm/customasm as prior art in the write-up.

## Source URLs
- https://github.com/TinyTapeout/tt-demo-pcb (README, doc/tt-etr-dbv3.pdf)
- https://github.com/TinyTapeout/breakout-pcb (ASIC-simulator/ttdbv3-fpga-ICE40UP5k, breakout-ihp-qfn)
- https://github.com/TinyTapeout/tt-micropython-firmware (README.md, config.md, src/ttboard/…)
- https://github.com/TinyTapeout/tt-commander-app, https://commander.tinytapeout.com
- https://github.com/psychogenic/microcotb, https://www.youtube.com/watch?v=g8cmUiP3KGQ
- https://tinytapeout.com/specs/pcb-etr/, https://tinytapeout.com/guides/get-started-demoboard-etr/, https://tinytapeout.com/specs/pinouts/
- https://tinytapeout.com/guides/fpga-breakout/, https://store.tinytapeout.com/products/FPGA-Development-Kit-p813805747
- https://github.com/TinyTapeout/tt-support-tools (tt_fpga.py, fpga/), https://github.com/TinyTapeout/tt-gds-action (fpga/ice40up5k), https://github.com/TinyTapeout/tt-fpga-compiler
- https://github.com/YosysHQ/oss-cad-suite-build
- https://github.com/kdp1965/ihp-um-janestreet-prism (fpga/README.md, fpga/tt_breakout_hiz, tools/*_rp2350.py)
- https://sigrok.org/wiki/Protocol_decoders, https://github.com/gusmanb/logicanalyzer
- https://github.com/raspberrypi/pico-sdk/tree/master/tools/pioasm, https://github.com/hlorenzi/customasm
- MicroPython RP2350B PIO GPIO≥32 issue: https://github.com/micropython/micropython/issues/16199, https://github.com/raspberrypi/pico-sdk/issues/2712
- Not fetched, cited from general knowledge [?]: RP2350 datasheet (PIO GPIOBASE, UART limits, erratum E9), ULX3S/Tang/Arty specs and prices, Glasgow, Pico-PIO-USB, can2040, Pico-10BASE-T.
