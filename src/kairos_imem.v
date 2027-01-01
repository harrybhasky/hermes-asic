`default_nettype none
// Kairos program memory: 64 x 32, one synchronous write port (loader bus), one asynchronous read port.
// The read port takes a one-hot row select (rsel[r] = 1 reads word r; the engine keeps pc_oh = 1 << pc in
// flops), so no address decoder sits in front of the read mux: rdata = OR over r of (rsel[r] & mem[r]).
//
// LATCH = 0 (default): flop array with asynchronous reset. A write in clock k is readable from clock k+1.
//
// LATCH = 1: latch array (about half the area of the flop array). No clock-gating cells are used.
//   A write in clock k (we=1 during clock k):
//     - the falling edge in the middle of clock k captures we/waddr into negedge flops (we_n, waddr_n);
//     - the rising edge that ends clock k captures wdata into wdata_q (posedge flops, as before);
//     - row r's latch enable is   (we_n & (waddr_n == r)) & clk   : a plain decoder, then one AND cell per
//       row with clk as the last input (not an ICG cell), so the row is transparent during the high phase
//       of clock k+1 and closes at its falling edge.
//   Why this phasing (the earlier ~clk phasing had ~0.5 ns hold violations on every latch D pin):
//     - write-data hold: wdata_q changes only just after a rising edge, half a cycle after the latch closed;
//     - write-data setup: wdata_q has the whole high phase (half a cycle) to reach the latch D pins;
//     - enable glitches: we_n/waddr_n change only just after a falling edge, while clk is low, so clk masks
//       the decoder (STA infers clock-gating checks where clk meets the select);
//     - back-to-back writes work: write k+1 moves we_n/waddr_n at the falling edge that closes row k.
//   Read side: the latches open at the rising edge, so STA times the fetch from the rising edge with a full
//   cycle, exactly like the flop array. No timing exception is needed.
//   A write in clock k is readable from clock k+1, the same as the flop array.
//   Differences from the flop array: the latches are not cleared by rst_n (contents are undefined after
//   power-up), and an rst_n assertion in the half cycle right after a write can corrupt one row. The host
//   always reloads programs after a reset (docs/loader-protocol.md).
//   STA note: flop -> latch D paths borrow time (latch opens on the launching edge), so every latch D pin
//   reports 0.00 setup slack. That is time borrowing, not a violation; the borrowed path continues as the
//   ordinary full-cycle fetch path.
module kairos_imem #(
    parameter integer LATCH = 0,
    parameter integer DEPTH = 64     // = KISA_IMEM_DEPTH (the engine passes it; the port list precedes the include)
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        we,
    input  wire        wlock,   // 1 = ignore writes (engine enabled); see kairos_engine.v write interlock
    input  wire [5:0]  waddr,
    input  wire [31:0] wdata,
    input  wire [DEPTH-1:0] rsel,
    output reg  [31:0] rdata
);
// Shared ISA constants (only the memory depth is used here).
/* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
/* verilator lint_on UNUSEDPARAM */
    reg [31:0] mem [0:KISA_IMEM_DEPTH-1];
    integer rr;
    always @* begin
        rdata = 32'd0;
        for (rr = 0; rr < KISA_IMEM_DEPTH; rr = rr + 1) rdata = rdata | ({32{rsel[rr]}} & mem[rr]);
    end

    generate
        if (LATCH == 0) begin : g_flops
            integer i;
            always @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    for (i = 0; i < KISA_IMEM_DEPTH; i = i + 1) mem[i] <= 32'd0;
                end else if (we && !wlock) begin
                    mem[waddr] <= wdata;
                end
            end
        end else begin : g_latches
            reg        we_n;
            reg [5:0]  waddr_n;
            reg [31:0] wdata_q;
            // Row select: captured at the falling edge in the middle of the write clock.
            always @(negedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    we_n    <= 1'b0;
                    waddr_n <= 6'd0;
                end else begin
                    we_n    <= we & ~wlock;
                    waddr_n <= waddr;
                end
            end
            // Write data: captured at the rising edge that ends the write clock.
            always @(posedge clk or negedge rst_n) begin
                if (!rst_n) wdata_q <= 32'd0;
                else if (we) wdata_q <= wdata;
            end
            wire [KISA_IMEM_DEPTH-1:0] row_sel;
            wire [KISA_IMEM_DEPTH-1:0] row_en;
            genvar r;
            for (r = 0; r < KISA_IMEM_DEPTH; r = r + 1) begin : g_row
                assign row_sel[r] = we_n & (waddr_n == r[5:0]);
`ifdef SYNTHESIS
                // clk meets the select in one explicit AND cell per row, after the decoder. Left to itself,
                // synthesis folds clk into the middle of the decoder; the clock then reaches the gating
                // point late through a buffered gated net and the clock-gating hold check failed by 33 ps
                // at the fast corner (run 53043192777). Here clk comes straight from the clock tree.
                sg13cmos5l_and2_1 u_row_gate (.A(row_sel[r]), .B(clk), .X(row_en[r]));
`else
                assign row_en[r] = row_sel[r] & clk;
`endif
                /* verilator lint_off LATCH */
                // Intentional: this is the latch array (the only latches in the design, see header).
                always @* begin
                    if (row_en[r]) mem[r] = wdata_q;
                end
                /* verilator lint_on LATCH */
            end
        end
    endgenerate
endmodule
