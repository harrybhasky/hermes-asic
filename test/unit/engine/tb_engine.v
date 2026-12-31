`default_nettype none
`include "kairos_isa_defs.vh"
`timescale 1ns / 1ps
// Lockstep harness: one kairos_engine (IDX 0) plus the glue a core provides for a single engine
// (2-flop input synchronizer, sticky pin/direction registers, pin_in/pin_prev buses, IRQ flags, timestamp).
// `dbg` packs the state the Python test compares against kairos.model every clock.
module tb_engine #(
    parameter integer LATCH = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        run,            // 0 = engine held in soft_reset (program loading)
    input  wire [7:0]  ui_in,
    input  wire [7:0]  uio_in,
    input  wire        wr_en,
    input  wire [`KISA_WADDR_W-1:0] wr_addr,
    input  wire [31:0] wr_data,
    input  wire        host_push,
    input  wire [31:0] host_wdata,
    input  wire        host_pop,
    input  wire [7:0]  ext_irq_set,    // test pokes, applied after the engine's own IRQ requests
    input  wire [7:0]  ext_irq_clr,
    output wire        txf_full,
    output wire        txf_afull,
    output wire [31:0] host_rdata,
    output wire        rxf_empty,
    output wire        halted,
    output wire [`KISA_PC_W-1:0] pc,
    output wire [7:0]  od_mask,
    output wire [627 + 2*`KISA_PC_W:0] dbg   // 628 bits + pc + ret (test_engine.py DBG_FIELDS)
);
    localparam [31:0] LOADER_TX_BIT = 32'h0000_1000;   // pin 12
    localparam [31:0] UI_BITS       = 32'h00FF_0000;   // pins 16-23

    reg [7:0]  ui_s1, ui_s2, uio_s1, uio_s2;
    reg [31:0] out_val, out_dir, pin_prev, now, retired;
    reg [7:0]  irq;

    wire [31:0] pin_in = {out_val[31:24], ui_s2, out_val[15:8], uio_s2};

    wire [31:0] pin_we, pin_wv, dir_we, dir_wv;
    wire [7:0]  irq_set, irq_clr;
    wire        peer_push;
    wire [31:0] peer_wdata;
    wire        retire;

    kairos_engine #(.IDX(0), .IMEM_LATCH(LATCH)) eng (
        .clk(clk), .rst_n(rst_n),
        .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data),
        .soft_reset(!run),
        .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full), .txf_afull(txf_afull),
        .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
        // single engine: the peer is the engine itself (not exercised by these tests)
        .peer_push(peer_push), .peer_wdata(peer_wdata),
        .peer_room(!txf_full && !(host_push && txf_afull)),
        .peer_in_push(peer_push), .peer_in_data(peer_wdata),
        .pin_in(pin_in), .pin_prev(pin_prev),
        .pin_we(pin_we), .pin_wv(pin_wv), .dir_we(dir_we), .dir_wv(dir_wv), .od_mask(od_mask),
        .now(now), .irq_in(irq), .irq_set(irq_set), .irq_clr(irq_clr),
        .halted(halted), .pc(pc), .retire(retire)
    );

    wire [31:0] keep = ~(UI_BITS | LOADER_TX_BIT);   // the core drops writes to ui pins and the loader TX pin

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            ui_s1 <= 8'd0; ui_s2 <= 8'd0; uio_s1 <= 8'd0; uio_s2 <= 8'd0;
            out_val  <= LOADER_TX_BIT;
            out_dir  <= 32'd0;
            pin_prev <= LOADER_TX_BIT;
            irq      <= 8'd0;
            now      <= 32'd0;
            retired  <= 32'd0;
        end else begin
            ui_s1 <= ui_in;  ui_s2 <= ui_s1;
            uio_s1 <= uio_in; uio_s2 <= uio_s1;
            out_val  <= (out_val & ~(pin_we & keep)) | (pin_wv & pin_we & keep);
            out_dir  <= (out_dir & ~(dir_we & keep)) | (dir_wv & dir_we & keep);
            pin_prev <= pin_in;
            irq      <= ((((irq | irq_set) & ~irq_clr)) | ext_irq_set) & ~ext_irq_clr;
            now      <= now + 32'd1;
            retired  <= !run ? 32'd0 : retired + {31'd0, retire};
        end
    end

    // LSB first: pc x y isr osr isr_cnt osr_cnt t p lt eq to ret delay div_cnt issued halted
    //            txf_cnt rxf_cnt txf rxf out_val out_dir irq now retired
    assign dbg = {retired, now, irq, out_dir, out_val, eng.rxf_q, eng.txf_q, eng.rxf_cnt, eng.txf_cnt,
                  eng.halted_q, eng.issued_q, eng.div_cnt_q, eng.delay_q, eng.ret_q, eng.to_q, eng.eq_q,
                  eng.lt_q, eng.p_q, eng.t_q, eng.osr_cnt_q, eng.isr_cnt_q, eng.osr_q, eng.isr_q, eng.y_q,
                  eng.x_q, eng.pc_q};
endmodule
