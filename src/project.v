/*
 * Copyright (c) 2026 Hari Bhaskaran
 * SPDX-License-Identifier: Apache-2.0
 *
 * PLACEHOLDER DESIGN — proves the Tiny Tapeout flow end to end.
 * It will be replaced by the protocol engine once the architecture is approved.
 *
 * Behaviour: after reset, repeatedly transmits the fixed byte BYTE as 8N1 UART
 * on uo_out[4] (the TT "UART to RP2350" TX pin), with IDLE_BITS idle bit-times
 * between frames. Baud = clk / CLKS_PER_BIT (50 MHz / 434 = 115207 baud).
 */

`default_nettype none

module tt_um_harrybhasky_protoemu #(
    parameter integer CLKS_PER_BIT = 434,
    parameter [7:0]   BYTE         = 8'h48,  // 'H'
    parameter integer IDLE_BITS    = 2
) (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  // Frame = start(0) + 8 data bits LSB first + stop(1) + IDLE_BITS idle(1)
  localparam integer FRAME_BITS = 10 + IDLE_BITS;
  localparam [FRAME_BITS-1:0] FRAME = {{(IDLE_BITS + 1){1'b1}}, BYTE, 1'b0};

  reg [$clog2(CLKS_PER_BIT)-1:0] baud_cnt;
  reg [$clog2(FRAME_BITS)-1:0]   bit_idx;
  reg                            tx;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      baud_cnt <= 0;
      bit_idx  <= 0;
      tx       <= 1'b1;
    end else begin
      tx <= FRAME[bit_idx];
      if (baud_cnt == CLKS_PER_BIT - 1) begin
        baud_cnt <= 0;
        bit_idx  <= (bit_idx == FRAME_BITS - 1) ? 0 : bit_idx + 1'b1;
      end else begin
        baud_cnt <= baud_cnt + 1'b1;
      end
    end
  end

  assign uo_out  = {3'b000, tx, 4'b0000};
  assign uio_out = 8'h00;
  assign uio_oe  = 8'h00;

  // List all unused inputs to prevent warnings
  wire _unused = &{ena, ui_in, uio_in, 1'b0};

endmodule
