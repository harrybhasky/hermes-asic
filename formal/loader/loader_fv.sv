// Formal harness for src/kairos_loader.v (read unmodified; CLKS_PER_BIT and TO_BITS are set small here).
// Internal nets are bound with `connect` in loader.sby.
//
// Packet-level tasks (CHECK_CRC, CHECK_COMMIT, CHECK_FSM) cut the UART receiver's outputs (rx_stb, rx_ferr,
// r_sh) with `cutpoint`, so the packet engine sees an arbitrary byte stream, a byte or a framing error in
// any clock. That is an over-approximation of anything the real receiver can deliver, so safety properties
// proved this way hold for the real loader. CHECK_UART_RX / CHECK_UART_TX check the UART itself.
`default_nettype none
module loader_fv #(
    parameter integer CPB = 4,
    parameter integer TOB = 4
) (
    input wire        clk,
    input wire        rst_n,
    input wire        rx,
    input wire        txf_full,
    input wire [31:0] host_rdata,
    input wire        rxf_empty,
    input wire [3:0]  halted
);
    wire        tx, wr_en, soft_reset, host_push, host_pop;
    wire [1:0]  eng;
    wire [6:0]  wr_addr;
    wire [31:0] wr_data, host_wdata;
    kairos_loader #(.CLKS_PER_BIT(CPB), .TO_BITS(TOB)) u_ld (
        .clk(clk), .rst_n(rst_n), .rx(rx), .tx(tx), .eng(eng), .wr_en(wr_en), .wr_addr(wr_addr),
        .wr_data(wr_data), .soft_reset(soft_reset), .host_push(host_push), .host_wdata(host_wdata),
        .txf_full(txf_full), .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
        .halted(halted)
    );

    // bound internal nets (loader.sby)
    wire [2:0]  e_p_st;
    wire [15:0] e_crc;
    wire        e_rx_stb, e_rx_ferr;
    wire [7:0]  e_rxb, e_cmd, e_arg;
    wire [4:0]  e_len, e_pidx, e_tidx, e_rlen;
    wire [2:0]  e_k;
    wire        e_nak, e_t_busy;
    wire [3:0]  e_t_bit;
    wire [1:0]  e_r_st;
    wire [2:0]  e_r_bit;
    wire [TOB-1:0] e_tmo;

    localparam [2:0] P_HUNT = 3'd0, P_CMD = 3'd1, P_LEN = 3'd2, P_BODY = 3'd3, P_EXEC = 3'd4, P_RESP = 3'd5;
    wire [3:0] op = e_cmd[7:4];

    reg init = 1'b1;
    always @(posedge clk) init <= 1'b0;
    always @* if (init) assume(!rst_n);
    always @* if (!init) assume(rst_n);

    // Reference CRC-16/CCITT-FALSE, bit-serial (one data bit per step, MSB first), written independently of
    // the loader's byte-wide form.
    function [15:0] ref_crc_byte(input [15:0] c, input [7:0] d);
        integer i;
        reg [15:0] r;
        reg fb;
        begin
            r = c;
            for (i = 7; i >= 0; i = i - 1) begin
                fb = r[15] ^ d[i];
                r  = {r[14:0], 1'b0};
                if (fb) r = r ^ 16'h1021;
            end
            ref_crc_byte = r;
        end
    endfunction
    // the standard check value of CRC-16/CCITT-FALSE over ASCII "123456789" is 0x29B1
    function [15:0] ref_check;
        input dummy;
        reg [15:0] c;
        begin
            c = 16'hFFFF;
            c = ref_crc_byte(c, "1"); c = ref_crc_byte(c, "2"); c = ref_crc_byte(c, "3");
            c = ref_crc_byte(c, "4"); c = ref_crc_byte(c, "5"); c = ref_crc_byte(c, "6");
            c = ref_crc_byte(c, "7"); c = ref_crc_byte(c, "8"); c = ref_crc_byte(c, "9");
            ref_check = c;
        end
    endfunction

    // Reference CRC over the bytes of the current packet (CMD .. last CRC byte), restarted at the sync byte.
    // valid payload lengths per op (docs/loader-protocol.md)
    function len_valid(input [3:0] o, input [4:0] l);
        case (o)
            4'd0: len_valid = (l == 5'd0);
            4'd1: len_valid = (l == 5'd5) || (l == 5'd9) || (l == 5'd13) || (l == 5'd17);
            4'd2, 4'd3, 4'd5: len_valid = (l == 5'd1);
            4'd4: len_valid = (l == 5'd4) || (l == 5'd8) || (l == 5'd12) || (l == 5'd16);
            default: len_valid = 1'b0;
        endcase
    endfunction
    wire body_or_exec = (e_p_st == P_BODY) || (e_p_st == P_EXEC);

    reg [15:0] rcrc;
    reg        last_ok;      // residue of the last completed packet body was 0 (its CRC was right)
    wire in_pkt = (e_p_st == P_CMD) || (e_p_st == P_LEN) || (e_p_st == P_BODY);
    wire [15:0] rcrc_n = ref_crc_byte(rcrc, e_rxb);
    always @(posedge clk) begin
        if (!rst_n) begin rcrc <= 16'hFFFF; last_ok <= 1'b0; end
        else begin
            if (e_p_st == P_HUNT) rcrc <= 16'hFFFF;
            else if (in_pkt && e_rx_stb) rcrc <= rcrc_n;
            if (e_p_st == P_BODY && e_rx_stb && e_pidx == e_len + 5'd1) last_ok <= (rcrc_n == 16'h0000);
        end
    end

`ifdef CHECK_CRC
    always @* begin
        assert(ref_check(1'b0) == 16'h29B1);                  // the reference itself is right
        if (!init && in_pkt) assert(e_crc == rcrc);           // loader CRC == reference over the same bytes
    end
`endif

`ifdef CHECK_COMMIT
    // A packet whose CRC is wrong never touches the core: every bus side effect happens in P_EXEC, and P_EXEC
    // is only entered after a body whose CRC residue (reference) was 0. Writes stay inside 0..67.
    always @* if (!init) begin
        if (in_pkt) assert(e_crc == rcrc);                    // (inductive strengthening)
        if (body_or_exec) assert(len_valid(op, e_len));
        if (e_p_st == P_BODY) assert(e_pidx <= e_len + 5'd1);
        if (wr_en || host_push || host_pop || soft_reset) assert(e_p_st == P_EXEC);
        if (e_p_st == P_EXEC) assert(last_ok);
        if (wr_en) assert(e_arg <= 8'd67);
        if (e_p_st == P_EXEC && op == 4'd1)                   // WRITE: the last word's address fits
            assert({1'b0, e_arg} + {6'd0, e_len[4:2]} - {6'd0, e_k} <= 9'd68 && e_k < e_len[4:2]);
    end
`endif

`ifdef CHECK_FSM
    // No stuck states (liveness split into bounded steps):
    //  - the packet FSM only takes its 6 encodings; inside a packet, at most 2^TO_BITS clocks pass between
    //    bytes before it returns to P_HUNT;
    //  - P_EXEC handles at most 4 words, one per clock, then leaves;
    //  - P_RESP hands out at most 22 bytes (index bounded by the response length) and then returns to P_HUNT;
    //  - the UART transmitter finishes a byte in 10 bit times.
    reg [TOB:0] quiet;
    always @(posedge clk) begin
        if (!rst_n || !in_pkt || e_rx_stb) quiet <= 0;
        else quiet <= quiet + 1'b1;
    end
    always @* if (!init) begin
        assert(e_p_st <= P_RESP);
        assert(e_rlen <= 5'd17);
        if (body_or_exec) assert(len_valid(op, e_len));
        if (in_pkt) assert(quiet == e_tmo && quiet < (1 << TOB));
        if (e_p_st == P_BODY) assert(e_pidx <= e_len + 5'd1);
        if (e_p_st == P_EXEC && (op == 4'd1 || op == 4'd4))
            assert(e_len[4:2] >= 3'd1 && e_k < e_len[4:2]);
        if (e_p_st == P_EXEC && op == 4'd5) assert(e_arg >= 8'd1 && e_arg <= 8'd4 && e_k < e_arg[2:0]);
        if (e_p_st == P_EXEC) assert(op <= 4'd5 && op != 4'd2);   // READ is answered UNSUPPORTED, never run
        if (e_p_st == P_RESP) assert((e_nak ? 5'd0 : e_rlen) <= 5'd17 && e_tidx <= (e_nak ? 5'd0 : e_rlen) + 5'd4);
        if (e_t_busy) assert(e_t_bit <= 4'd9);
    end
    // a packet state with an expired timeout always returns to P_HUNT next clock
    reg expire_q = 1'b0;
    always @(posedge clk) expire_q <= rst_n && in_pkt && (&e_tmo);
    always @* if (expire_q) assert(e_p_st == P_HUNT);
`endif

`ifdef CHECK_UART_RX
    // A well-formed 8N1 frame of an arbitrary byte on an idle line is received exactly once, as that byte,
    // with no framing error, by the end of the frame (bounded check).
    (* anyconst *) reg [7:0] byte_v;
    (* anyconst *) reg [3:0] start;               // the start bit begins at clock start + 2
    reg [15:0] t = 0;
    always @(posedge clk) if (t != 16'hFFFF) t <= t + 1'b1;
    wire [15:0] t0   = {12'd0, start} + 16'd2;
    wire [15:0] rel  = t - t0;
    wire [15:0] bitn = rel / CPB;
    always @* begin
        if (t < t0) assume(rx == 1'b1);
        else if (bitn == 16'd0) assume(rx == 1'b0);
        else if (bitn <= 16'd8) assume(rx == byte_v[bitn[2:0] - 3'd1]);
        else assume(rx == 1'b1);
    end
    reg [1:0] nstb = 2'd0;
    always @(posedge clk) if (e_rx_stb && nstb != 2'd3) nstb <= nstb + 2'd1;
    // end of the stop bit, plus 2 synchronizer clocks and 2 clocks of margin
    wire [15:0] fin = t0 + 16'd10 * CPB + 16'd4;
    always @* if (!init) begin
        assert(!e_rx_ferr);
        if (e_rx_stb) assert(e_rxb == byte_v && nstb == 2'd0);
        if (t == fin) assert(nstb == 2'd1);
        cover(t == fin && nstb == 2'd1);
    end
`endif

`ifdef CHECK_UART_TX
    // The transmitter idles high; a byte handed over with t_go goes out as start bit 0, 8 data bits LSB first,
    // stop bit 1, each exactly CLKS_PER_BIT clocks (prove).
    wire       e_t_go;
    wire [7:0] e_t_byte;
    wire [1:0] e_t_cnt;                          // CW = 2 for CPB = 4
    wire [8:0] e_t_sh;
    reg  [7:0] tb;
    always @(posedge clk) if (!e_t_busy && e_t_go) tb <= e_t_byte;
    always @* if (!init) begin
        if (!e_t_busy) assert(tx == 1'b1);
        if (e_t_busy) begin
            assert(e_t_sh == (({9'h1FF, 1'b1, tb} >> e_t_bit) & 18'h1FF));   // (inductive strengthening)
            assert(e_t_bit <= 4'd9);
            if (e_t_bit == 4'd0) assert(tx == 1'b0);
            else if (e_t_bit <= 4'd8) assert(tx == tb[e_t_bit[2:0] - 3'd1]);
            else assert(tx == 1'b1);
        end
    end
    // each bit lasts exactly CPB clocks: t_bit changes only when t_cnt wraps
    reg [3:0] bit_q; reg busy_q = 1'b0; reg [1:0] cnt_q;
    always @(posedge clk) begin bit_q <= e_t_bit; busy_q <= rst_n && e_t_busy; cnt_q <= e_t_cnt; end
    always @* if (!init && busy_q && e_t_busy) begin
        if (cnt_q == CPB - 1) assert(e_t_bit == bit_q + 4'd1 && e_t_cnt == 2'd0);
        else assert(e_t_bit == bit_q && e_t_cnt == cnt_q + 2'd1);
    end
`endif
`ifdef CHECK_COVER
    // reachability (vacuity guard, not counted as proofs)
    always @* if (!init) begin
        cover(wr_en);
        cover(host_push);
        cover(host_pop);
        cover(soft_reset);
        cover(e_p_st == P_RESP && e_nak);
        cover(e_p_st == P_EXEC && last_ok);
    end
`endif
endmodule
