`default_nettype none
// Kairos program memory: 64 x 32, one synchronous write port (loader bus), one asynchronous read port.
//
// LATCH = 0 (default): flop array with asynchronous reset. A write in clock k is readable from clock k+1.
//
// LATCH = 1: latch array (about half the area of the flop array). No clock-gating cells are used.
//   The write address, write enable and write data are first captured in flops on the rising edge.
//   Row r's latch enable is   row_sel_q[r] & ~clk   (a plain AND gate, not an ICG cell):
//     - the latches are transparent only while clk is low, i.e. in the second half of the clock after
//       the write;
//     - the registered address/enable/data only change just after a rising edge, while ~clk has already
//       fallen, so decoder glitches are masked by the AND gate. The ~clk path (one inverter) is faster than
//       clk-to-q of the address flops plus the row decoder, which is the one timing assumption (checked by
//       STA as a clock-gating hold check on the AND gate);
//     - when clk rises the enable closes while the data flops are still holding the written word
//       (their outputs change only after clk-to-q), so the captured value is the registered one.
//   Consequence: a write in clock k is readable only from the middle of clock k+1 (guaranteed from k+2).
//   The loader writes imem while the engine is held in soft_reset, so this extra latency is invisible.
module kairos_imem #(
    parameter integer LATCH = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        we,
    input  wire [5:0]  waddr,
    input  wire [31:0] wdata,
    input  wire [5:0]  raddr,
    output wire [31:0] rdata
);
// Shared ISA constants (only the memory depth is used here).
/* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
/* verilator lint_on UNUSEDPARAM */
    reg [31:0] mem [0:KISA_IMEM_DEPTH-1];
    assign rdata = mem[raddr];

    generate
        if (LATCH == 0) begin : g_flops
            integer i;
            always @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    for (i = 0; i < KISA_IMEM_DEPTH; i = i + 1) mem[i] <= 32'd0;
                end else if (we) begin
                    mem[waddr] <= wdata;
                end
            end
        end else begin : g_latches
            reg        we_q;
            reg [5:0]  waddr_q;
            reg [31:0] wdata_q;
            always @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    we_q    <= 1'b0;
                    waddr_q <= 6'd0;
                    wdata_q <= 32'd0;
                end else begin
                    we_q <= we;
                    if (we) begin
                        waddr_q <= waddr;
                        wdata_q <= wdata;
                    end
                end
            end
            wire [KISA_IMEM_DEPTH-1:0] row_en;
            genvar r;
            for (r = 0; r < KISA_IMEM_DEPTH; r = r + 1) begin : g_row
                assign row_en[r] = we_q & (waddr_q == r[5:0]) & ~clk;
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
