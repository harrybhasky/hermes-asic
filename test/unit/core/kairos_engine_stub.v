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
 *   8  bit0 = halted               9  pc[5:0]
 *   64..67 cfg0..cfg3 (od_mask = cfg2[23:16], as in the real engine)
 * soft_reset clears every stub register except cfg; FIFOs are kept (as model Engine.reset()).
 *
 * TX FIFO acceptance follows the model order inside one clock: engine pop, then peer push, then the
 * host push if there is still room (otherwise the host word is dropped, like Chip.host_push -> False).
 * rxf: host_pop pops the head (host_rdata = head, combinational).
 */

`default_nettype none

// Test-only model: blocking temporaries in the clocked FIFO block and the file name are deliberate.
/* verilator lint_off DECLFILENAME */
/* verilator lint_off BLKSEQ */

module kairos_engine #(
    parameter integer IDX = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        wr_en,
    input  wire [6:0]  wr_addr,
    input  wire [31:0] wr_data,
    input  wire        soft_reset,
    input  wire        host_push,
    input  wire [31:0] host_wdata,
    output wire        txf_full,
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
    output wire [5:0]  pc
);

  reg [31:0] r_pin_we, r_pin_wv, r_dir_we, r_dir_wv, r_irq, r_peer_data, r_cfg2;
  reg        r_peer_req, r_halted;
  reg [5:0]  r_pc;

  reg [31:0] txf[0:3];
  reg [31:0] rxf[0:3];
  reg [2:0]  txf_n, rxf_n;

  wire move = wr_en && wr_addr == 7'd7 && txf_n != 0 && rxf_n != 4;

  assign pin_we     = r_pin_we;
  assign pin_wv     = r_pin_wv;
  assign dir_we     = r_dir_we;
  assign dir_wv     = r_dir_wv;
  assign irq_set    = r_irq[7:0];
  assign irq_clr    = r_irq[15:8];
  assign peer_push  = r_peer_req & peer_room;
  assign peer_wdata = r_peer_data;
  assign od_mask    = r_cfg2[23:16];
  assign halted     = r_halted;
  assign pc         = r_pc;
  assign txf_full   = (txf_n == 4);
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
      txf_n <= 0; rxf_n <= 0;
      for (k = 0; k < 4; k = k + 1) begin txf[k] <= 0; rxf[k] <= 0; end
    end else begin
      // ---- FIFOs (model order: engine pop, peer push, host push)
      for (k = 0; k < 4; k = k + 1) begin tq[k] = txf[k]; rq[k] = rxf[k]; end
      tq[4] = 0; rq[4] = 0;
      tn = txf_n; rn = rxf_n;
      if (host_pop && rn != 0) begin
        for (k = 0; k < 4; k = k + 1) rq[k] = rq[k+1];
        rn = rn - 1;
      end
      if (move) begin
        rq[rn] = tq[0];
        rn = rn + 1;
        for (k = 0; k < 4; k = k + 1) tq[k] = tq[k+1];
        tn = tn - 1;
      end
      if (peer_in_push && tn != 4) begin tq[tn] = peer_in_data; tn = tn + 1; end
      if (host_push && tn != 4) begin tq[tn] = host_wdata; tn = tn + 1; end
      for (k = 0; k < 4; k = k + 1) begin txf[k] <= tq[k]; rxf[k] <= rq[k]; end
      txf_n <= tn; rxf_n <= rn;

      // ---- registers
      if (soft_reset) begin
        r_pin_we <= 0; r_pin_wv <= 0; r_dir_we <= 0; r_dir_wv <= 0; r_irq <= 0;
        r_peer_data <= 0; r_peer_req <= 0; r_halted <= 0; r_pc <= 0;
      end else if (wr_en) begin
        case (wr_addr)
          7'd0: r_pin_we <= wr_data;
          7'd1: r_pin_wv <= wr_data;
          7'd2: r_dir_we <= wr_data;
          7'd3: r_dir_wv <= wr_data;
          7'd4: r_irq <= wr_data;
          7'd5: r_peer_data <= wr_data;
          7'd6: r_peer_req <= wr_data[0];
          7'd8: r_halted <= wr_data[0];
          7'd9: r_pc <= wr_data[5:0];
          7'd66: r_cfg2 <= wr_data;
          default: ;
        endcase
      end
    end
  end

  wire _unused = &{1'b0, pin_in, pin_prev, now, irq_in, IDX[0], r_irq[31:16], r_cfg2[31:24], r_cfg2[15:0]};

endmodule
