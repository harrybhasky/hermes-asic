// Formal harness for src/kairos_imem.v with LATCH = 1 (the latch array that is on the chip), read unmodified,
// in multiclock mode (yosys clk2fflogic): each solver step is half a clock period, and the harness drives clk.
// Loader-side inputs change only right after a rising edge (they come from posedge flops).
//
// Reference: every row equals a shadow word that takes wdata at the rising edge ending a clock in which
// we && !wlock && waddr == a. With the latch timing (row select captured at the falling edge, data at the
// rising edge, row transparent in the high phase of the next clock), this proves:
//   - a write in clock k is readable from clock k+1 on, in row waddr only;
//   - a write attempted while wlock = 1 changes no row (the write interlock);
//   - rows hold their value in every other half cycle (no glitch or stray capture).
// Latch contents are undefined at power-on, so the shadow starts from whatever the row holds after reset.
`default_nettype none
module imem_latch_fv (
    input wire        we_i,
    input wire        wlock_i,
    input wire [5:0]  waddr_i,
    input wire [31:0] wdata_i,
    input wire        rst_i
);
    reg clk = 1'b0;
    always @($global_clock) clk <= !clk;

    // inputs registered on posedge, as the loader/engine flops that drive them
    reg        we, wlock, rst_n;
    reg [5:0]  waddr;
    reg [31:0] wdata;
    always @(posedge clk) begin we <= we_i; wlock <= wlock_i; waddr <= waddr_i; wdata <= wdata_i; rst_n <= rst_i; end

    kairos_imem #(.LATCH(1), .DEPTH(64)) u_imem (
        .clk(clk), .rst_n(rst_n), .we(we), .wlock(wlock), .waddr(waddr), .wdata(wdata), .rsel(64'd0), .rdata()
    );
    wire [2047:0] e_mem;   // bind

    (* anyconst *) reg [5:0] a;
    wire [31:0] row_a = e_mem[32*a +: 32];

    // step counter: reset held for the first two clocks, then released for good
    reg [3:0] step = 4'd0;
    always @($global_clock) if (step != 4'd15) step <= step + 4'd1;
    always @* if (step < 4'd4) assume(!rst_i); else assume(rst_i);
    always @* if (step < 4'd8) assume(!we_i);       // no write before the reference starts tracking
    wire live = (step >= 4'd8);

    reg [31:0] shadow;
    always @(posedge clk)
        if (!live) shadow <= row_a;
        else if (we && !wlock && waddr == a) shadow <= wdata;

    wire        e_we_n;
    wire [5:0]  e_waddr_n;
    wire [31:0] e_wdata_q;
`ifdef CHECK_LATCH
    always @* if (live && step != 4'd8) begin
        assert(row_a == shadow);
        // (inductive strengthening) second half of a clock: the row select holds this clock's write
        if (!clk) assert(e_we_n == (we && !wlock) && e_waddr_n == waddr);
        // first half: a row opened by the previous clock's write holds the data the shadow took
        if (clk && e_we_n && e_waddr_n == a) assert(e_wdata_q == shadow);
    end
`endif
`ifdef CHECK_COVER
    reg wrote = 1'b0;
    always @(posedge clk) if (live && we && !wlock && waddr == a && wdata != row_a) wrote <= 1'b1;
    always @* cover(wrote && row_a == shadow && !clk);
`endif
endmodule
