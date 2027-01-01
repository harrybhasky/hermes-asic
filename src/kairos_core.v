/*
 * Copyright (c) 2026 Hari Bhaskaran
 * SPDX-License-Identifier: Apache-2.0
 *
 * kairos_core: everything the golden model's Chip class covers (tools/kairos/model.py), without the loader.
 *
 *  - 2-flop synchronizer on ui_in/uio_in, plus one more stage for the "previous clock" view used by
 *    WAIT rise/fall/edge (model Chip._sync / Chip._prev_in).
 *  - pin_in / pin_prev buses in the isa.yaml pin index space:
 *        [7:0]   uio  synchronized pad value          (prev: synchronized value one clock earlier)
 *        [15:8]  uo   value currently driven (sticky)  (prev: driven value one clock earlier)
 *        [23:16] ui   synchronized pad value          (prev: one clock earlier)
 *        [31:24] v    virtual pins (sticky registers)  (prev: one clock earlier)
 *  - NENG engines; per-pin arbitration: the highest-numbered engine that writes a pin in a clock wins,
 *    separately for value and direction (model Chip.stage_pin with key (idx, is_dir); the in-engine
 *    priority line > side-set > OUT/SET/MOV is already resolved inside each engine).
 *  - sticky value/direction registers; writes to ui pins (16-23) and to the loader TX pin (12) are
 *    ignored, so uo_out[4] is always 1 here (the top overrides it with the loader TX anyway).
 *  - open-drain mapping: od = OR of all engines' od_mask; an od uio pin has uio_out = 0 and
 *    uio_oe = ~value, other uio pins have uio_out = value and uio_oe = direction (model Chip.outputs()).
 *    A cfg2 write sets the value of every pin whose od_mask bit it writes as 1 (model Chip.write_cfg).
 *  - IRQ flags: committed at the end of the clock. The model applies its staged list in engine order,
 *    so when several engines touch the same flag in one clock the HIGHEST-numbered engine wins
 *    (engine 0 sets + engine 1 clears -> cleared; engine 0 clears + engine 1 sets -> set). Inside one
 *    engine set and clear of the same flag in one clock cannot happen in the model (one instruction per
 *    clock, at most one IRQ action); if an engine ever asserted both, clear wins.
 *  - peer links: engine i's MOV PEER pushes into engine (i+1) % NENG. The model accepts a peer push iff
 *    txf_count_at_start + host_push_this_clock < 4 (host before peer, docs/rtl-interfaces.md), i.e.
 *    peer_room = !txf_full && !(host push to that engine this clock && txf_afull), with txf_full =
 *    count == 4 and txf_afull = count >= 3 at the start of the clock. Same-clock pops never add room.
 *  - 32-bit timestamp `now`: 0 in the first clock after reset, +1 every clock.
 *  - loader-side bus demultiplexed by `eng`; an `eng` without an engine ignores writes and reads back
 *    rxf_empty = 1, txf_full = 1, host_rdata = 0.
 */

`default_nettype none

module kairos_core #(
    parameter integer NENG = 2,
    parameter integer IMEM_LATCH = 0   // 1 = latch-array program memory (see kairos_imem.v)
) (
    input  wire            clk,
    input  wire            rst_n,
    input  wire [7:0]      ui_in,
    input  wire [7:0]      uio_in,
    output wire [7:0]      uo_out,
    output wire [7:0]      uio_out,
    output wire [7:0]      uio_oe,
    // loader-side bus (one engine selected by `eng`)
    input  wire [1:0]      eng,
    input  wire            wr_en,
    input  wire [6:0]      wr_addr,
    input  wire [31:0]     wr_data,
    input  wire            soft_reset,
    input  wire            host_push,
    input  wire [31:0]     host_wdata,
    output wire            txf_full,
    input  wire            host_pop,
    output wire [31:0]     host_rdata,
    output wire            rxf_empty,
    output wire [NENG-1:0] halted
);

// The shared header defines every ISA constant; the core only uses a few of them.
/* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
/* verilator lint_on UNUSEDPARAM */

  // Pins whose writes are ignored: ui pins and the loader TX pin.
  localparam [31:0] PROTECTED = 32'h00FF_0000 | (32'd1 << KPIN_LOADER_TX);
  // Reset value of the sticky value register: loader TX idles high.
  localparam [31:0] VAL_RESET = 32'd1 << KPIN_LOADER_TX;

  // ------------------------------------------------------------------ input synchronizer
  reg [7:0] ui_s1, ui_s2, ui_s3;
  reg [7:0] uio_s1, uio_s2, uio_s3;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      ui_s1  <= 8'd0;
      ui_s2  <= 8'd0;
      ui_s3  <= 8'd0;
      uio_s1 <= 8'd0;
      uio_s2 <= 8'd0;
      uio_s3 <= 8'd0;
    end else begin
      ui_s1  <= ui_in;
      ui_s2  <= ui_s1;
      ui_s3  <= ui_s2;
      uio_s1 <= uio_in;
      uio_s2 <= uio_s1;
      uio_s3 <= uio_s2;
    end
  end

  // ------------------------------------------------------------------ sticky pin state
  // out_val holds uio[0..7], uo[8..15] and v[24..31]; bits 16-23 are constant 0 (never stored) and
  // bit 12 is constant 1. out_dir is only observable on the uio pins, so only those are stored.
  reg  [31:0] out_val;
  reg  [31:0] prev_val;        // out_val one clock earlier (for pin_prev of uo/v pins)
  reg  [7:0]  out_dir;

  wire [31:0] pin_in   = {out_val[31:24], ui_s2, out_val[15:8], uio_s2};
  wire [31:0] pin_prev = {prev_val[31:24], ui_s3, prev_val[15:8], uio_s3};

  // ------------------------------------------------------------------ shared state
  reg  [31:0] now;
  reg  [7:0]  irq;

  // ------------------------------------------------------------------ engines
  wire [31:0] e_pin_we [0:NENG-1];
  wire [31:0] e_pin_wv [0:NENG-1];
  wire [31:0] e_dir_we [0:NENG-1];
  wire [31:0] e_dir_wv [0:NENG-1];
  wire [7:0]  e_od     [0:NENG-1];
  wire [7:0]  e_irq_set[0:NENG-1];
  wire [7:0]  e_irq_clr[0:NENG-1];
  wire [31:0] e_peer_wdata[0:NENG-1];
  wire [31:0] e_host_rdata[0:NENG-1];
  wire [NENG-1:0] e_peer_push;
  wire [NENG-1:0] e_txf_full;
  wire [NENG-1:0] e_txf_afull;
  wire [NENG-1:0] e_host_push;
  wire [NENG-1:0] e_rxf_empty;
  wire [NENG-1:0] e_halted;

  genvar gi;
  generate
    for (gi = 0; gi < NENG; gi = gi + 1) begin : g_eng
      localparam integer TGT = (gi + 1) % NENG;   // engine this one pushes into
      localparam integer SRC = (gi + NENG - 1) % NENG;  // engine that pushes into this one
      wire sel = (eng == gi);
      assign e_host_push[gi] = host_push & sel;
      /* verilator lint_off UNUSEDSIGNAL */
      wire [5:0] pc;  // debug only (lockstep tests read it hierarchically)
      wire        retire;  // debug only (lockstep and formal read it hierarchically)
      /* verilator lint_on UNUSEDSIGNAL */

      kairos_engine #(
          .IDX(gi),
          .IMEM_LATCH(IMEM_LATCH)
      ) u_eng (
          .clk         (clk),
          .rst_n       (rst_n),
          .wr_en       (wr_en & sel),
          .wr_addr     (wr_addr),
          .wr_data     (wr_data),
          .soft_reset  (soft_reset & sel),
          .host_push   (e_host_push[gi]),
          .host_wdata  (host_wdata),
          .txf_full    (e_txf_full[gi]),
          .host_pop    (host_pop & sel),
          .host_rdata  (e_host_rdata[gi]),
          .rxf_empty   (e_rxf_empty[gi]),
          .peer_push   (e_peer_push[gi]),
          .peer_wdata  (e_peer_wdata[gi]),
          .txf_afull   (e_txf_afull[gi]),
          .peer_room   (~e_txf_full[TGT] & ~(e_host_push[TGT] & e_txf_afull[TGT])),
          .peer_in_push(e_peer_push[SRC]),
          .peer_in_data(e_peer_wdata[SRC]),
          .pin_in      (pin_in),
          .pin_prev    (pin_prev),
          .pin_we      (e_pin_we[gi]),
          .pin_wv      (e_pin_wv[gi]),
          .dir_we      (e_dir_we[gi]),
          .dir_wv      (e_dir_wv[gi]),
          .od_mask     (e_od[gi]),
          .now         (now),
          .irq_in      (irq),
          .irq_set     (e_irq_set[gi]),
          .irq_clr     (e_irq_clr[gi]),
          .halted      (e_halted[gi]),
          .pc          (pc),
          .retire      (retire)        // debug/formal observation point; read hierarchically
      );
    end
  endgenerate

  // ------------------------------------------------------------------ open-drain release on cfg write
  // A loader write of the config word holding od_mask releases (value := 1) every uio pin whose od_mask bit
  // is 1 in the written word, in the same clock and over any engine write to that pin (model
  // Chip.write_cfg). So a pin made open-drain is never pulled low before its program drives it low.
  localparam [6:0] OD_CFG_ADDR = KISA_IMEM_DEPTH[6:0] + 7'd2;   // cfg2 (cfgN is at imem_depth + N)
  wire [31:0] od_cfg_word = wr_data;
  wire        od_cfg_we   = wr_en & (wr_addr == OD_CFG_ADDR) & ({30'd0, eng} < NENG);
  wire [7:0]  od_release  = od_cfg_we ? od_cfg_word[KC_CFG2_OD_MASK_MSB:KC_CFG2_OD_MASK_LSB] : 8'd0;

  // ------------------------------------------------------------------ arbitration (highest IDX wins)
  reg [31:0] val_nx;
  reg [31:0] dir_nx;
  reg [7:0]  irq_nx;
  reg [7:0]  od;
  integer    i;

  always @(*) begin
    val_nx = out_val;
    dir_nx = {24'd0, out_dir};
    irq_nx = irq;
    od     = 8'd0;
    for (i = 0; i < NENG; i = i + 1) begin
      val_nx = (val_nx & ~e_pin_we[i]) | (e_pin_wv[i] & e_pin_we[i]);
      dir_nx = (dir_nx & ~e_dir_we[i]) | (e_dir_wv[i] & e_dir_we[i]);
      irq_nx = (irq_nx | e_irq_set[i]) & ~e_irq_clr[i];
      od     = od | e_od[i];
    end
    val_nx[7:0] = val_nx[7:0] | od_release;
    // protected pins keep their reset value
    val_nx = (val_nx & ~PROTECTED) | (VAL_RESET & PROTECTED);
  end

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      out_val  <= VAL_RESET;
      prev_val <= VAL_RESET;
      out_dir  <= 8'd0;
      irq      <= 8'd0;
      now      <= 32'd0;
    end else begin
      out_val  <= val_nx;
      prev_val <= out_val;
      out_dir  <= dir_nx[7:0];
      irq      <= irq_nx;
      now      <= now + 32'd1;
    end
  end

  // ------------------------------------------------------------------ outputs
  assign uo_out  = out_val[15:8];
  assign uio_out = out_val[7:0] & ~od;
  assign uio_oe  = (~out_val[7:0] & od) | (out_dir & ~od);

  // ------------------------------------------------------------------ loader-side read mux
  reg        txf_full_r, rxf_empty_r;
  reg [31:0] host_rdata_r;
  integer    j;
  always @(*) begin
    txf_full_r   = 1'b1;
    rxf_empty_r  = 1'b1;
    host_rdata_r = 32'd0;
    for (j = 0; j < NENG; j = j + 1) begin
      if ({30'd0, eng} == j) begin
        txf_full_r   = e_txf_full[j];
        rxf_empty_r  = e_rxf_empty[j];
        host_rdata_r = e_host_rdata[j];
      end
    end
  end
  assign txf_full   = txf_full_r;
  assign rxf_empty  = rxf_empty_r;
  assign host_rdata = host_rdata_r;
  assign halted     = e_halted;

  // Direction writes above uio and the prev copies of uio/ui bits are not observable on any port
  // (pin_prev takes uio/ui from the synchronizer); synthesis removes them.
  wire _unused = &{1'b0, dir_nx[31:8], prev_val[23:16], prev_val[7:0]};

endmodule
