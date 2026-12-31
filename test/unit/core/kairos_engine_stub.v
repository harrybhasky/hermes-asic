/*
 * Behavioural stand-in for kairos_engine (test only, NOT synthesizable design code).
 * Same ports as the contract in docs/rtl-interfaces.md; behaviour is driven by registers that the
 * testbench writes through the loader write bus, so kairos_core's plumbing can be tested alone.
 *
 * Write-bus map (wr_addr):
 *   0  pin_we      1  pin_wv      2  dir_we      3  dir_wv        (held until rewritten)
 *   4  {irq_clr[15:8], irq_set[7:0]}                               (held until rewritten)
 *   5  peer data   6  bit0 = peer push request (held; pushes every clock peer_room is 1, like MOV PEER)
 *   7  move one word txf -> rxf (one-shot; engine-side pop of its TX FIFO, models PULL + PUSH)
 *   8  bit0 = halted               9  pc[KISA_PC_BITS-1:0]
 *   KISA_IMEM_DEPTH+0..3 (128..131) cfg0..cfg3 (od_mask = cfg2[23:16], as in the real engine)
 * soft_reset clears every stub register except cfg and empties both FIFOs (model Engine.reset()); the stub
 * does not act (no pin/IRQ/peer requests) in the soft_reset clock.
 *
 * FIFO rules follow the model: a host push is accepted iff the TX FIFO was not full at the start of the
 * clock; host and peer words are appended at the end of the clock (host first); the engine-side move pops
 * inside the clock; host_pop returns the start-of-clock head (combinational) and removes it at the end.
 */

`default_nettype none
`include "kairos_isa_defs.vh"

// Test-only model: blocking temporaries in the clocked FIFO block and the file name are deliberate.
/* verilator lint_off DECLFILENAME */
/* verilator lint_off BLKSEQ */

module kairos_engine #(
    parameter integer IDX = 0,
    parameter integer IMEM_LATCH = 0   // accepted for interface compatibility; unused by the stub
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        wr_en,
    input  wire [`KISA_WADDR_W-1:0] wr_addr,
    input  wire [31:0] wr_data,
    input  wire        soft_reset,
    input  wire        host_push,
    input  wire [31:0] host_wdata,
    output wire        txf_full,
    output wire        txf_afull,
    input  wire        host_pop,
    output wire [31:0] host_rdata,
    output wire        rxf_empty,
    output wire        peer_push,
    output wire [31:0] peer_wdata,
    input  wire        peer_room,
    input  wire        peer_in_push,
    input  wire [31:0] peer_in_data,
    input  wire [31:0] pin_in,
    input  wire [31:0] pin_prev,
    output wire [31:0] pin_we,
    output wire [31:0] pin_wv,
    output wire [31:0] dir_we,
    output wire [31:0] dir_wv,
    output wire [7:0]  od_mask,
    input  wire [31:0] now,
    input  wire [7:0]  irq_in,
    output wire [7:0]  irq_set,
    output wire [7:0]  irq_clr,
    output wire        halted,
    output wire [`KISA_PC_W-1:0] pc,
    output wire        retire
);
  /* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
  /* verilator lint_on UNUSEDPARAM */
  localparam integer A_CFG2 = KISA_IMEM_DEPTH + 2;

  reg [31:0] r_pin_we, r_pin_wv, r_dir_we, r_dir_wv, r_irq, r_peer_data, r_cfg2;
  reg        r_peer_req, r_halted;
  reg [`KISA_PC_W-1:0] r_pc;

  reg [31:0] txf[0:3];
  reg [31:0] rxf[0:3];
  reg [2:0]  txf_n, rxf_n;

  wire move = wr_en && !soft_reset && wr_addr == 7 && txf_n != 0 && rxf_n != 4;
  wire act  = !soft_reset;   // the engine does not execute in the soft_reset clock
  reg  overflow;             // sticky: a peer push arrived with no room (testbench checks it stays 0)

  assign pin_we     = act ? r_pin_we : 32'd0;
  assign pin_wv     = r_pin_wv;
  assign dir_we     = act ? r_dir_we : 32'd0;
  assign dir_wv     = r_dir_wv;
  assign irq_set    = act ? r_irq[7:0] : 8'd0;
  assign irq_clr    = act ? r_irq[15:8] : 8'd0;
  assign peer_push  = act & r_peer_req & peer_room;
  assign peer_wdata = r_peer_data;
  assign od_mask    = r_cfg2[23:16];
  assign halted     = r_halted;
  assign pc         = r_pc;
  assign retire     = 1'b0;
  assign txf_full   = (txf_n == 4);
  assign txf_afull  = (txf_n >= 3);
  assign rxf_empty  = (rxf_n == 0);
  assign host_rdata = rxf[0];

  integer k;
  reg [2:0] tn, rn;
  reg [31:0] tq[0:4];
  reg [31:0] rq[0:4];

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      r_pin_we <= 0; r_pin_wv <= 0; r_dir_we <= 0; r_dir_wv <= 0; r_irq <= 0;
      r_peer_data <= 0; r_cfg2 <= 0; r_peer_req <= 0; r_halted <= 0; r_pc <= 0;
      txf_n <= 0; rxf_n <= 0; overflow <= 0;
      for (k = 0; k < 4; k = k + 1) begin txf[k] <= 0; rxf[k] <= 0; end
    end else begin
      // ---- FIFOs (model rules: pushes judged on the start-of-clock count and appended at the end,
      //      host before peer; engine pop (move) inside the clock; host pop removes the head at the end)
      for (k = 0; k < 4; k = k + 1) begin tq[k] = txf[k]; rq[k] = rxf[k]; end
      tq[4] = 0; rq[4] = 0;
      tn = txf_n; rn = rxf_n;
      if (move) begin
        rq[rn] = tq[0];
        rn = rn + 1;
        for (k = 0; k < 4; k = k + 1) tq[k] = tq[k+1];
        tn = tn - 1;
      end
      if (host_pop && rxf_n != 0) begin
        for (k = 0; k < 4; k = k + 1) rq[k] = rq[k+1];
        rn = rn - 1;
      end
      if (host_push && txf_n != 4) begin tq[tn] = host_wdata; tn = tn + 1; end
      if (peer_in_push) begin
        if (tn == 4) overflow <= 1'b1;   // must never happen: the core's peer_room prevents it
        else begin tq[tn] = peer_in_data; tn = tn + 1; end
      end
      if (soft_reset) begin tn = 0; rn = 0; end
      for (k = 0; k < 4; k = k + 1) begin txf[k] <= tq[k]; rxf[k] <= rq[k]; end
      txf_n <= tn; rxf_n <= rn;

      // ---- registers
      if (soft_reset) begin
        r_pin_we <= 0; r_pin_wv <= 0; r_dir_we <= 0; r_dir_wv <= 0; r_irq <= 0;
        r_peer_data <= 0; r_peer_req <= 0; r_halted <= 0; r_pc <= 0;
      end else if (wr_en) begin
        case (wr_addr)
          0: r_pin_we <= wr_data;
          1: r_pin_wv <= wr_data;
          2: r_dir_we <= wr_data;
          3: r_dir_wv <= wr_data;
          4: r_irq <= wr_data;
          5: r_peer_data <= wr_data;
          6: r_peer_req <= wr_data[0];
          8: r_halted <= wr_data[0];
          9: r_pc <= wr_data[`KISA_PC_W-1:0];
          A_CFG2: r_cfg2 <= wr_data;
          default: ;
        endcase
      end
    end
  end

  wire _unused = &{1'b0, pin_in, pin_prev, now, irq_in, IDX[0], r_irq[31:16], overflow, r_cfg2[31:24], r_cfg2[15:0]};

endmodule
