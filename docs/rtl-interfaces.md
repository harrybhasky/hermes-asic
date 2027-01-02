# Kairos RTL interfaces (contract for parallel work)

**Behaviour is defined by `tools/kairos/model.py`.** The RTL must match it cycle for cycle. Where this file and the
model disagree, the model wins and this file gets fixed. Constants come from the generated `src/kairos_isa.vh`
(`` `include "kairos_isa.vh" ``); never hard-code opcodes or field positions.

Common rules for every module:
- Verilog-2005 plus `$clog2`; `` `default_nettype none `` at the top of each file; one module per file in `src/`.
- Single clock `clk`, asynchronous active-low reset `rst_n` on every flop (the IHP library has no flop without reset).
- No latches except the program memory array, no clock gating, no `initial` blocks in synthesizable code.
- Every module name starts with `kairos_` (all TT projects share one netlist, so names must be unique).
- Must pass `verilator --lint-only -Wall` (waivers in the file with a comment saying why) and `iverilog -g2012`.

## Hierarchy

```
tt_um_harrybhasky_kairos          src/project.v       top: wires pins, instantiates core + loader
├── kairos_loader                 src/kairos_loader.v UART on ui_in[3]/uo_out[4], packet protocol, write bus, host FIFO access
└── kairos_core                   src/kairos_core.v   everything the model's Chip class covers
    ├── kairos_sync               (inside core)       2-flop sync of ui_in/uio_in, pin_in/pin_prev buses
    ├── kairos_engine  x NENG     src/kairos_engine.v model Engine: imem, decode/execute, FIFOs, registers
    │   └── kairos_line           src/kairos_line.v   model LineUnit: CRC, stuffing, NRZ/NRZI/Manchester, DPLL
    ├── pin arbitration + sticky output registers + open-drain mapping
    ├── IRQ flags (8), timestamp counter (32-bit)
```

## kairos_line (one per engine) — model `LineUnit`

```verilog
module kairos_line (
    input  wire        clk, rst_n,
    input  wire        soft_reset,      // engine soft reset: back to power-on values (see "Reset values")
    // configuration: one CFG instruction; takes effect from the next clock
    input  wire        cfg_we,
    input  wire [4:0]  cfg_field,       // KE_LINE_FIELD_*
    input  wire [11:0] cfg_value,
    // TX: OUT LINE pushes n bits; bit 0 of tx_bits is sent first. Pushed bits are sendable from the next clock.
    input  wire        tx_push,
    input  wire [5:0]  tx_n,            // 1..32
    input  wire [31:0] tx_bits,
    output wire [5:0]  tx_room,         // 32 - queued bits, as of the start of the clock
    output wire        busy,            // queued bits, a bit in flight or an owed stuff bit, start of clock
    output wire        tx_empty,        // no data bits queued, start of clock (STATUS tx_empty)
    // RX: IN LINE pops n bits; rx_bits[0] is the oldest buffered bit. Decoded bits readable from the next clock.
    input  wire        rx_pop,
    input  wire [5:0]  rx_n,
    output wire [31:0] rx_bits,
    output wire [5:0]  rx_count,        // buffered decoded bits, start of clock
    input  wire        line_in,         // synchronized pin value (pin_in[line_in]), start of clock
    output wire        line_drive,      // 1 = drive line_level onto line_out this clock
    output wire        line_level,
    // CRC access (MOV X, CRC / MOV CRC, X). A same-clock write beats a same-clock CRC update;
    // crc_wdata is masked to the configured width. CFG writes (incl. crc_init / line_reset) are applied
    // after that clock's line step, so they also beat a same-clock line update.
    output wire [31:0] crc,
    input  wire        crc_we,
    input  wire [31:0] crc_wdata,
    output wire        stuff_err
);
```
The line unit has no enable: it runs every clock, independent of the engine's clkdiv, enable and halt.
The RX buffer cap (32) is checked after the same clock's IN LINE pop.

Note on timing: `line_drive/line_level` are the level for **this** clock as computed by `tx_step`, registered by the
pin logic, so the pin shows it after the clock edge, like every other pin write.

## kairos_engine — model `Engine`

```verilog
module kairos_engine #(parameter integer IDX = 0) (
    input  wire        clk, rst_n,
    // write bus from the loader: addr 0..63 = imem word, 64..67 = cfg0..cfg3
    input  wire        wr_en,
    input  wire [6:0]  wr_addr,
    input  wire [31:0] wr_data,
    input  wire        soft_reset,      // model Engine.reset(): clears architectural state, keeps imem/cfg
    // FIFOs (depth 4 each). host_push: visible to the engine from the next clock.
    input  wire        host_push,  input wire [31:0] host_wdata,  output wire txf_full,
    output wire        txf_afull,       // start-of-clock TX FIFO count >= 3 (core needs it for peer_room)
    input  wire        host_pop,   output wire [31:0] host_rdata, output wire rxf_empty,
    // peer link: MOV PEER pushes into engine (IDX+1) % NENG
    output wire        peer_push,  output wire [31:0] peer_wdata,
    input  wire        peer_room,       // target txf has room this clock (core accounts for the host push)
    input  wire        peer_in_push, input wire [31:0] peer_in_data,
    // pins (indices as in isa.yaml `pins`)
    input  wire [31:0] pin_in,          // current synchronized/driven values (model pin_in)
    input  wire [31:0] pin_prev,        // values one clock earlier (model pin_prev)
    output wire [31:0] pin_we,  output wire [31:0] pin_wv,   // this engine's resolved value writes
    output wire [31:0] dir_we,  output wire [31:0] dir_wv,   // this engine's resolved direction writes
    output wire [7:0]  od_mask,
    // shared state
    input  wire [31:0] now,
    input  wire [7:0]  irq_in,
    output wire [7:0]  irq_set, output wire [7:0] irq_clr,
    // debug / status
    output wire        halted,          // BRK or an opcode not assigned in isa.yaml halts the engine
    output wire [5:0]  pc,
    output wire        retire           // 1 in a clock where an instruction completes (model Engine.retired += 1)
);
```
`pin_we/pin_wv` already include the in-engine priority (line > side-set > OUT/SET/MOV). With cfg3
`line_comp_en` the line write covers `line_comp` too, with `~line_level` (`line_out` wins if they are the same pin). The core picks the
highest IDX that writes each pin. The engine reports raw writes; **the core** drops writes to ui pins (16-23)
and to the loader TX pin (12).

Engine details the model fixes and that are easy to miss:
- Operand enum values not assigned in isa.yaml are no-ops: JMP not taken, WAIT never met (timeout still
  counts Y), IN/MOV source reads 0, MOV op plain, MOV destination no write, IRQ mode nothing, CFG field ignored.
- OUT with autopull refills the OSR before checking OUT LINE room; if OUT LINE then stalls, the refill stays.
- `irq_set`/`irq_clr`: one request per engine per clock; the core commits them at the end of the clock in
  engine-index order (highest IDX wins a set/clear conflict). WAIT/IRQ read `irq_in` as of the start of the clock.
- FIFO pushes are judged against the count at the start of the clock (host push first, then peer push) and
  land at the end of the clock; engine PULL/autopull pops inside the clock. So
  `peer_room = (txf_count_at_start + host_push_this_clock) < 4`, i.e. in signals:
  `peer_room = !txf_full && !(host_push && txf_afull)` — no path from this clock's pops.

## kairos_core — model `Chip` (without the loader)

```verilog
module kairos_core #(parameter integer NENG = 2) (
    input  wire        clk, rst_n,
    input  wire [7:0]  ui_in, uio_in,          // raw pad inputs (core synchronizes them)
    output wire [7:0]  uo_out, uio_out, uio_oe,// uo_out[4] is overridden by the top with the loader TX
    // loader-side bus (one engine selected by `eng`)
    input  wire [1:0]  eng,
    input  wire        wr_en, input wire [6:0] wr_addr, input wire [31:0] wr_data,
    input  wire        soft_reset,
    input  wire        host_push, input wire [31:0] host_wdata, output wire txf_full,
    input  wire        host_pop,  output wire [31:0] host_rdata, output wire rxf_empty,
    output wire [NENG-1:0] halted
);
```
The top zero-extends `halted` to the loader's 4-bit input.

## kairos_loader — designs its own packet protocol (documented in `docs/loader-protocol.md`)

```verilog
module kairos_loader #(parameter integer CLKS_PER_BIT = 50) (  // module default; project.v uses 90 (45 MHz / 90 = 500 kbaud)
    input  wire        clk, rst_n,
    input  wire        rx,                     // ui_in[3], raw (loader synchronizes it)
    output wire        tx,                     // uo_out[4], idle high
    // drives the kairos_core loader-side bus
    output wire [1:0]  eng,
    output wire        wr_en, output wire [6:0] wr_addr, output wire [31:0] wr_data,
    output wire        soft_reset,
    output wire        host_push, output wire [31:0] host_wdata, input wire txf_full,
    output wire        host_pop,  input  wire [31:0] host_rdata, input wire rxf_empty,
    input  wire [3:0]  halted
);
```

## Reset values (power-on reset and `soft_reset`)

`soft_reset` = model `Engine.reset()`: pc 0, X/Y/ISR/OSR 0, isr_cnt 0, **osr_cnt 32**, T/P 0, LT/EQ/TO 0,
return register 0, delay counter 0, clkdiv counter 0, not halted, **both FIFOs emptied**, line unit to power-on
values (poly 0, width 32, init 0, crc 0, crc_enable 0, stuff_len 0, stuff_mode 0, enc NRZ, period 0, all
queues/DPLL state empty, NRZI level 1). imem and cfg words are kept. IRQ flags, pins and the timestamp are not
touched by `soft_reset`. Power-on (`rst_n`) additionally clears imem/cfg/IRQ/pins/timestamp to 0, except
`uo_out[4]` (loader TX) which idles at 1. The engine does not execute in the clock where `soft_reset` is high.
A loader write of cfg2 (`wr_addr` = imem depth + 2) sets the pin value of every uio pin whose `od_mask` bit
is 1 in the written word, at the edge ending that clock and over any engine write of that clock (model
`Chip.write_cfg`), so an open-drain pin is released, not pulled low, until its program drives it low.

## Model ↔ RTL timing equivalences used by lockstep tests

- `Chip.host_push(e, v)` called before model clock *k* ≡ RTL `host_push` high during clock *k*, accepted iff
  `txf_full` is low (start-of-clock value). The word is visible to the engine from clock *k+1*.
- `Chip.host_pop(e)` called before model clock *k* (returns the head) ≡ RTL `host_pop` high during clock *k*,
  reading `host_rdata` combinationally; the word is removed at the edge ending clock *k*.
- `Chip.load()` before model clock *k* ≡ loader writes of imem/cfg and a `soft_reset` clock, all ending by clock *k−1*.
  The harness must then set the model's `now` to the RTL timestamp value of clock *k* (they count independently).
- Pin outputs: model `out_val` after clock *k* ≡ RTL `uo_out/uio_out/uio_oe` after the clock edge that ends clock *k*.
- Inputs: model `ui_in`/`uio_in` set before clock *k* ≡ RTL inputs stable during clock *k*.
