`default_nettype none
`include "kairos_isa_defs.vh"
`timescale 1ns / 1ps

// Loader unit-test harness: kairos_loader driving a behavioural stand-in for the kairos_core loader-side bus.
module tb_loader;
  reg        clk = 1'b0;
  reg        rst_n = 1'b0;
  reg        rx = 1'b1;
  wire       tx;
  reg  [3:0] halted = 4'd0;

  // test-side (engine-side) FIFO access and debug read port
  reg        drain = 1'b0;       // pop engine `dbg_eng` TX FIFO, as the engine would
  reg        fill = 1'b0;        // push fill_data into engine `dbg_eng` RX FIFO, as the engine would
  reg [31:0] fill_data = 32'd0;
  reg [1:0]  dbg_eng = 2'd0;
  reg [`KISA_WADDR_W-1:0] dbg_addr = 0;
  wire [31:0] dbg_mem;
  wire [31:0] dbg_txf_head;
  wire [2:0]  dbg_txf_count, dbg_rxf_count;
  wire [15:0] dbg_writes;
  wire [7:0]  dbg_resets;
  wire [7:0]  dbg_errors;

  wire [1:0]  eng;
  wire        wr_en, soft_reset, host_push, host_pop, txf_full, rxf_empty;
  wire [`KISA_WADDR_W-1:0] wr_addr;
  wire [31:0] wr_data, host_wdata, host_rdata;

  kairos_loader #(.CLKS_PER_BIT(50), .TO_BITS(12)) dut (
      .clk(clk), .rst_n(rst_n), .rx(rx), .tx(tx),
      .eng(eng), .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data), .soft_reset(soft_reset),
      .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full),
      .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty), .halted(halted));

  kairos_tb_core_standin core (
      .clk(clk), .rst_n(rst_n), .eng(eng), .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data),
      .soft_reset(soft_reset), .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full),
      .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
      .drain(drain), .fill(fill), .fill_data(fill_data), .dbg_eng(dbg_eng), .dbg_addr(dbg_addr),
      .dbg_mem(dbg_mem), .dbg_txf_head(dbg_txf_head), .dbg_txf_count(dbg_txf_count),
      .dbg_rxf_count(dbg_rxf_count), .dbg_writes(dbg_writes), .dbg_resets(dbg_resets),
      .dbg_errors(dbg_errors));

  initial begin
    $dumpfile("tb_loader.fst");
    $dumpvars(0, tb_loader);
  end
endmodule

// Stand-in core: 4 engines x NW words (imem 0..KISA_IMEM_DEPTH-1, then cfg0..cfg3; 128 + 4), 4-deep host TX/RX FIFOs per engine.
// FIFO rules as in docs/rtl-interfaces.md: a push in clock k is accepted iff txf_full (start of clock) is low;
// a pop in clock k reads the head combinationally and removes it at the edge ending clock k.
// soft_reset empties the selected engine's FIFOs. Protocol violations are counted in dbg_errors.
module kairos_tb_core_standin (
    input  wire        clk, rst_n,
    input  wire [1:0]  eng,
    input  wire        wr_en, input wire [`KISA_WADDR_W-1:0] wr_addr, input wire [31:0] wr_data,
    input  wire        soft_reset,
    input  wire        host_push, input wire [31:0] host_wdata, output wire txf_full,
    input  wire        host_pop, output wire [31:0] host_rdata, output wire rxf_empty,
    input  wire        drain, input wire fill, input wire [31:0] fill_data,
    input  wire [1:0]  dbg_eng, input wire [`KISA_WADDR_W-1:0] dbg_addr,
    output wire [31:0] dbg_mem, output wire [31:0] dbg_txf_head,
    output wire [2:0]  dbg_txf_count, output wire [2:0] dbg_rxf_count,
    output reg  [15:0] dbg_writes, output reg [7:0] dbg_resets, output reg [7:0] dbg_errors
);
  /* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
  /* verilator lint_on UNUSEDPARAM */
  localparam integer NW = KISA_IMEM_DEPTH + KISA_CFG_WORDS;   // words per engine on the write bus
  reg [31:0] mem [0:4*NW-1];
  reg [31:0] txf [0:15];
  reg [31:0] rxf [0:15];
  reg [2:0]  txc [0:3];
  reg [2:0]  rxc [0:3];
  integer i;

  wire push_ok = host_push && txc[eng] != 3'd4;
  wire pop_ok  = host_pop && rxc[eng] != 3'd0;
  wire drn_ok  = drain && txc[dbg_eng] != 3'd0;
  wire fil_ok  = fill && rxc[dbg_eng] != 3'd4;

  assign txf_full      = (txc[eng] == 3'd4);
  assign rxf_empty     = (rxc[eng] == 3'd0);
  assign host_rdata    = rxf[{eng, 2'b00}];
  assign dbg_mem       = mem[dbg_eng * NW + dbg_addr];
  assign dbg_txf_head  = txf[{dbg_eng, 2'b00}];
  assign dbg_txf_count = txc[dbg_eng];
  assign dbg_rxf_count = rxc[dbg_eng];

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (i = 0; i < 4*NW; i = i + 1) mem[i] <= 32'd0;
      for (i = 0; i < 4; i = i + 1) begin txc[i] <= 3'd0; rxc[i] <= 3'd0; end
      dbg_writes <= 16'd0; dbg_resets <= 8'd0; dbg_errors <= 8'd0;
    end else begin
      if (wr_en) begin
        if (wr_addr >= NW) dbg_errors <= dbg_errors + 1'b1;
        else mem[eng * NW + wr_addr] <= wr_data;
        dbg_writes <= dbg_writes + 1'b1;
      end
      if ((host_push && !push_ok) || (host_pop && !pop_ok) || (wr_en && (host_push || host_pop)))
        dbg_errors <= dbg_errors + 1'b1;
      // engine TX FIFO: host pushes (selected engine), test drains (dbg_eng). Shift first, then append.
      if (drn_ok)
        for (i = 0; i < 3; i = i + 1) txf[{dbg_eng, 2'b00} + i] <= txf[{dbg_eng, 2'b00} + i + 1];
      if (push_ok)
        txf[{eng, 2'b00} + txc[eng] - ((drn_ok && dbg_eng == eng) ? 3'd1 : 3'd0)] <= host_wdata;
      // engine RX FIFO: test fills (dbg_eng), host pops (selected engine)
      if (pop_ok)
        for (i = 0; i < 3; i = i + 1) rxf[{eng, 2'b00} + i] <= rxf[{eng, 2'b00} + i + 1];
      if (fil_ok)
        rxf[{dbg_eng, 2'b00} + rxc[dbg_eng] - ((pop_ok && dbg_eng == eng) ? 3'd1 : 3'd0)] <= fill_data;
      for (i = 0; i < 4; i = i + 1) begin
        txc[i] <= txc[i] + ((push_ok && eng == i) ? 3'd1 : 3'd0) - ((drn_ok && dbg_eng == i) ? 3'd1 : 3'd0);
        rxc[i] <= rxc[i] + ((fil_ok && dbg_eng == i) ? 3'd1 : 3'd0) - ((pop_ok && eng == i) ? 3'd1 : 3'd0);
      end
      if (soft_reset) begin
        txc[eng] <= 3'd0;
        rxc[eng] <= 3'd0;
        dbg_resets <= dbg_resets + 1'b1;
      end
    end
  end
endmodule
