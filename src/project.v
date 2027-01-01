/*
 * Copyright (c) 2026 Hari Bhaskaran
 * SPDX-License-Identifier: Apache-2.0
 *
 * Kairos: a reprogrammable protocol engine for the Jane Street protocol-emulator competition.
 *
 *   kairos_loader  UART on ui_in[3] (RX) / uo_out[4] (TX): loads programs, accesses the engines' FIFOs
 *   kairos_core    2 deadline-timed PIO-style engines with line units, pin arbitration, IRQs, timestamp
 *
 * Behaviour is specified by tools/kairos/model.py; see docs/rtl-interfaces.md and docs/isa.md.
 */

`default_nettype none

/* verilator lint_off DECLFILENAME */  // Tiny Tapeout requires the top in src/project.v
module tt_um_harrybhasky_kairos (
/* verilator lint_on DECLFILENAME */
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  localparam integer NENG = 2;
  // Latch-array program memory: about half the area of flops (architecture-proposal.md, program memory)
  localparam integer IMEM_LATCH = 1;

  wire [1:0]  eng;
  wire        wr_en;
  wire [6:0]  wr_addr;
  wire [31:0] wr_data;
  wire        soft_reset;
  wire        host_push, host_pop;
  wire [31:0] host_wdata, host_rdata;
  wire        txf_full, rxf_empty;
  wire [NENG-1:0] halted;
  wire [7:0]  core_uo;
  wire        loader_tx;

  // Loader UART: 33.33 MHz / 67 = 497.5 kbaud (0.5 % under 500 kbaud; host opens clock_hz // 67).
  kairos_loader #(.CLKS_PER_BIT(67)) loader (
      .clk(clk), .rst_n(rst_n),
      .rx(ui_in[3]), .tx(loader_tx),
      .eng(eng),
      .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data),
      .soft_reset(soft_reset),
      .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full),
      .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
      .halted({{(4 - NENG){1'b0}}, halted})
  );

  kairos_core #(.NENG(NENG), .IMEM_LATCH(IMEM_LATCH)) core (
      .clk(clk), .rst_n(rst_n),
      .ui_in(ui_in), .uio_in(uio_in),
      .uo_out(core_uo), .uio_out(uio_out), .uio_oe(uio_oe),
      .eng(eng),
      .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data),
      .soft_reset(soft_reset),
      .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full),
      .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
      .halted(halted)
  );

  // uo_out[4] belongs to the loader (the core never drives it: writes to pin 12 are dropped).
  assign uo_out = {core_uo[7:5], loader_tx, core_uo[3:0]};

  wire _unused = &{ena, core_uo[4], 1'b0};

endmodule
