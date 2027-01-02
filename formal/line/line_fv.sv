// Formal harness for src/kairos_line.v (read unmodified). Internal nets are bound in line.sby.
//
// Environment (what kairos_engine guarantees, proved by the engine tasks): a TX push never exceeds tx_room,
// an RX pop never exceeds rx_count. The encoder/stuffing tasks also assume the program configures the
// line while TX is idle (docs/isa.md: "write it while TX is idle") and sets the stuffing rule before the
// first bit after a reset / line_reset.
`default_nettype none
module line_fv (
    input wire        clk,
    input wire        rst_n,
    input wire        soft_reset,
    input wire        cfg_we,
    input wire [4:0]  cfg_field,
    input wire [11:0] cfg_value,
    input wire        tx_push,
    input wire [5:0]  tx_n,
    input wire [31:0] tx_bits,
    input wire        rx_pop,
    input wire [5:0]  rx_n,
    input wire        line_in,
    input wire        crc_we,
    input wire [31:0] crc_wdata
);
    wire [5:0]  tx_room, rx_count;
    wire        busy, tx_empty, line_drive, line_level, stuff_err;
    wire [31:0] rx_bits, crc;
    kairos_line u_line (
        .clk(clk), .rst_n(rst_n), .soft_reset(soft_reset), .cfg_we(cfg_we), .cfg_field(cfg_field),
        .cfg_value(cfg_value), .tx_push(tx_push), .tx_n(tx_n), .tx_bits(tx_bits), .tx_room(tx_room), .busy(busy),
        .tx_empty(tx_empty), .rx_pop(rx_pop), .rx_n(rx_n), .rx_bits(rx_bits), .rx_count(rx_count),
        .line_in(line_in), .line_drive(line_drive), .line_level(line_level), .crc(crc), .crc_we(crc_we),
        .crc_wdata(crc_wdata), .stuff_err(stuff_err)
    );

    // bound internal nets (line.sby)
    wire        e_tx_start, e_tx_nb, e_tx_v, e_tx_sn, e_tx_lvl, e_smode;
    wire [15:0] e_period, e_tx_cnt;
    wire [1:0]  e_enc;
    wire [3:0]  e_stuff_len;
    wire [5:0]  e_txc, e_rxc;
    wire [3:0]  e_tx_run;
    wire        e_tx_last;

    reg init = 1'b1;
    always @(posedge clk) init <= 1'b0;
    always @* if (init) assume(!rst_n);
    always @* if (!init) assume(rst_n);

    // engine-side contract
    always @* begin
        if (tx_push) assume(tx_n >= 6'd1 && tx_n <= 6'd32 && tx_n <= tx_room);
        if (rx_pop) assume(rx_n >= 6'd1 && rx_n <= 6'd32 && rx_n <= rx_count);
    end

    wire line_rst = soft_reset || (cfg_we && cfg_field == 5'd11);

`ifdef CHECK_QUEUES
    // TX queue and RX buffer never exceed 32 bits; busy/tx_empty/tx_room are consistent with the queue
    always @* if (!init) begin
        assert(e_txc <= 6'd32 && e_rxc <= 6'd32);
        assert(tx_room == 6'd32 - e_txc && rx_count == e_rxc);
        assert(tx_empty == (e_txc == 6'd0));
        if (e_txc != 6'd0) assert(busy);
    end
    // a push of n bits with room grows the queue by n minus at most the one bit that starts this clock
    reg [5:0] txc_q; reg push_q = 1'b0; reg [5:0] n_q; reg rst_q = 1'b0;
    always @(posedge clk) begin txc_q <= e_txc; push_q <= tx_push; n_q <= tx_n; rst_q <= line_rst || !rst_n; end
    always @* if (!init && !rst_q)
        assert(e_txc == txc_q + (push_q ? n_q : 6'd0) || e_txc + 6'd1 == txc_q + (push_q ? n_q : 6'd0));
`endif

`ifdef CHECK_ENCODE
    // Line coding of every bit on the wire (model LineUnit.tx_step), for period >= 2:
    //   - the line is driven for exactly `period` clocks per bit, back to back while bits are available;
    //   - NRZ: level = bit;  NRZI: level toggles at the start of a 0 bit, holds for a 1 bit, constant in the bit;
    //   - Manchester: level = ~bit in the first period/2 clocks, bit after; Manchester-inv: the opposite.
    always @* if (cfg_we && !line_rst) assume(!busy);           // configure while idle
    reg        inbit = 1'b0;
    reg        b;
    reg [15:0] cnt;
    reg        lvl0;            // NRZI level of the current bit
    reg        last_lvl = 1'b1; // NRZI level of the previous bit (starts at the idle level)
    wire [15:0] half = {1'b0, e_period[15:1]};
    always @(posedge clk) begin
        if (!rst_n || line_rst) begin
            inbit <= 1'b0;
        end else if (line_drive) begin
            if (e_tx_start) begin
                b <= e_tx_nb; cnt <= 16'd1; inbit <= (e_period > 16'd1);
                lvl0 <= line_level;
            end else begin
                cnt <= cnt + 16'd1;
                if (cnt + 16'd1 >= e_period) inbit <= 1'b0;
            end
        end
        if (rst_n && line_drive && e_tx_start) last_lvl <= line_level;
    end
    always @* if (!init && e_period >= 16'd2 && !line_rst) begin
        if (inbit) begin
            assert(line_drive && !e_tx_start);                    // a started bit runs its full period
            case (e_enc)
                2'd0: assert(line_level == b);
                2'd1: assert(line_level == lvl0);
                2'd2: assert(line_level == ((cnt >= half) ? b : ~b));
                default: assert(line_level == ((cnt >= half) ? ~b : b));
            endcase
        end
        if (line_drive && e_tx_start) begin
            case (e_enc)
                2'd0: assert(line_level == e_tx_nb);
                2'd1: assert(line_level == (e_tx_nb ? e_tx_lvl : ~e_tx_lvl));   // toggle on 0, hold on 1
                2'd2: assert(line_level == ~e_tx_nb);              // first half of a Manchester bit
                default: assert(line_level == e_tx_nb);
            endcase
        end
        if (line_drive) assert(e_tx_v || e_tx_start);
    end
    always @* if (!init && !line_rst) begin
        assert(inbit == e_tx_v);                                  // (inductive strengthening)
        if (inbit) assert(e_tx_cnt == cnt);
    end
`endif

`ifdef CHECK_STUFF
    // Bit stuffing on TX (stuff_mode 0, USB/HDLC): with stuff_len = n > 0 the wire never carries more than n
    // consecutive 1 bits. Mode 1 (CAN): never more than n consecutive identical bits.
    always @* if (cfg_we && !line_rst) assume(!busy);
    reg started = 1'b0;
    always @(posedge clk)
        if (!rst_n || line_rst) started <= 1'b0;
        else if (line_drive && e_tx_start) started <= 1'b1;
    // the stuffing rule is fixed before the first bit after a reset / line_reset
    always @* if (started && cfg_we) assume(cfg_field != 5'd5 && cfg_field != 5'd6);
    reg [4:0] run = 5'd0;  reg lastb = 1'b0;  reg last_stuff = 1'b0;
    wire      nb = e_tx_nb;
    wire [4:0] run_n = (e_smode ? (started && nb == lastb) : nb) ? ((run == 5'd31) ? run : run + 5'd1)
                                                                 : (e_smode ? 5'd1 : 5'd0);
    always @(posedge clk) begin
        if (!rst_n || line_rst) begin run <= 5'd0; lastb <= 1'b0; last_stuff <= 1'b0; end
        else if (line_drive && e_tx_start) begin run <= run_n; lastb <= nb; last_stuff <= e_tx_sn; end
    end
    always @* if (!init && !line_rst && !started)
        assert(e_tx_run == 4'd0 && !e_tx_last && !e_tx_sn && run == 5'd0 && !lastb && !last_stuff);
    always @* if (!init && !line_rst && e_stuff_len != 4'd0) begin
        // the stuff bit restarts the run and is not itself checked (model), so CAN mode with n = 1 allows 2
        if (!e_smode || e_stuff_len >= 4'd2) assert(run <= {1'b0, e_stuff_len});
        else assert(run <= 5'd2);
        // (inductive strengthening)
        assert(run[3:0] == e_tx_run && (!started || lastb == e_tx_last));
        assert(e_tx_sn == (started && !last_stuff && run >= {1'b0, e_stuff_len}));
        if (last_stuff) assert(run == {4'd0, e_smode});
    end
`endif
`ifdef CHECK_COVER
    // reachability (vacuity guard, not counted): bits go out in every coding, a stuff bit is inserted
    always @* if (!init) begin
        cover(line_drive && e_enc == 2'd0 && e_period == 16'd3);
        cover(line_drive && e_enc == 2'd1 && e_tx_start && !e_tx_nb);
        cover(line_drive && e_enc == 2'd2 && e_period == 16'd4);
        cover(line_drive && e_tx_start && e_tx_sn && e_stuff_len == 4'd2);
        cover(e_txc == 6'd32);
    end
`endif
endmodule
