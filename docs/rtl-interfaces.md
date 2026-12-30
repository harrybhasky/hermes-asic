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
    // configuration: one CFG instruction; takes effect from the next clock
    input  wire        cfg_we,
    input  wire [4:0]  cfg_field,       // KE_LINE_FIELD_*
    input  wire [11:0] cfg_value,
    // TX: OUT LINE pushes n bits; bit 0 of tx_bits is sent first. Pushed bits are sendable from the next clock.
    input  wire        tx_push,
    input  wire [5:0]  tx_n,            // 1..32
    input  wire [31:0] tx_bits,
    output wire [5:0]  tx_room,         // 32 - queued bits, as of the start of the clock
    output wire        busy,            // queued bits or a bit in flight, start of clock
    // RX: IN LINE pops n bits; rx_bits[0] is the oldest buffered bit. Decoded bits readable from the next clock.
    input  wire        rx_pop,
    input  wire [5:0]  rx_n,
    output wire [31:0] rx_bits,
    output wire [5:0]  rx_count,        // buffered decoded bits, start of clock
    input  wire        line_in,         // synchronized pin value (pin_in[line_in]), start of clock
    output wire        line_drive,      // 1 = drive line_level onto line_out this clock
    output wire        line_level,
    // CRC access (MOV X, CRC / MOV CRC, X). A same-clock write beats a same-clock CRC update.
    output wire [31:0] crc,
    input  wire        crc_we,
    input  wire [31:0] crc_wdata,
    output wire        stuff_err
);
```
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
    output wire        halted,
    output wire [5:0]  pc
);
```
`pin_we/pin_wv` already include the in-engine priority (line > side-set > OUT/SET/MOV). The core picks the
highest IDX that writes each pin.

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

## kairos_loader — designs its own packet protocol (documented in `docs/loader-protocol.md`)

```verilog
module kairos_loader #(parameter integer CLKS_PER_BIT = 50) (  // 50 MHz / 50 = 1 Mbaud default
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

## Model ↔ RTL timing equivalences used by lockstep tests

- `Chip.host_push(e, v)` called before model clock *k* ≡ RTL `host_push` high during clock *k−1*.
- `Chip.host_pop(e)` after model clock *k* ≡ RTL `host_pop` high during clock *k+1* reading `host_rdata` combinationally.
- `Chip.load()` ≡ loader writes of imem/cfg followed by one `soft_reset` clock.
- Pin outputs: model `out_val` after clock *k* ≡ RTL `uo_out/uio_out/uio_oe` after the clock edge that ends clock *k*.
- Inputs: model `ui_in`/`uio_in` set before clock *k* ≡ RTL inputs stable during clock *k*.
