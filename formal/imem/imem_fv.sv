// Formal harness for src/kairos_imem.v (flop array, LATCH = 0), read unmodified.
// e_mem (64 rows x 32) is driven from the internal rows u_imem.mem[r] by bind_imem.ys.
//
// Reference model: one anyconst row `a` and a shadow word. Reset clears it; a write lands in it only when
// we && !wlock && waddr == a. Nothing else may change row a.
`default_nettype none
module imem_fv (
    input wire        clk,
    input wire        rst_n,
    input wire        we,
    input wire        wlock,
    input wire [5:0]  waddr,
    input wire [31:0] wdata,
    input wire [63:0] rsel
);
    wire [31:0] rdata;
    kairos_imem #(.LATCH(0), .DEPTH(64)) u_imem (
        .clk(clk), .rst_n(rst_n), .we(we), .wlock(wlock), .waddr(waddr), .wdata(wdata), .rsel(rsel), .rdata(rdata)
    );
    wire [2047:0] e_mem;   // bind

    (* anyconst *) reg [5:0] a;
    wire [31:0] row_a = e_mem[32*a +: 32];

    reg init = 1'b1;
    always @(posedge clk) init <= 1'b0;
    always @* if (init) assume(!rst_n);        // start from power-on reset

    reg [31:0] shadow;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) shadow <= 32'd0;
        else if (we && !wlock && waddr == a) shadow <= wdata;

    reg        chk_lock = 1'b0;
    reg [31:0] row_a_q;
    always @(posedge clk) begin
        chk_lock <= rst_n && wlock;
        row_a_q  <= row_a;
    end

`ifdef CHECK_ROW
    // every row equals the reference model at all times: writes land in row waddr only, only when unlocked
    always @* assert(row_a == shadow);
`endif
`ifdef CHECK_LOCK
    // write interlock: a clock with wlock = 1 (and no reset) leaves every row unchanged
    always @* assume(rst_n || init);
    always @* if (chk_lock) assert(row_a == row_a_q);
`endif
`ifdef CHECK_READ
    // read port: a one-hot select returns exactly that row; no select returns 0
    always @* if (rsel == (64'd1 << a)) assert(rdata == row_a);
    always @* if (rsel == 64'd0) assert(rdata == 32'd0);
`endif
endmodule
