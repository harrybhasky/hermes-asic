/*
 * Kairos line unit: serializer/deserializer with CRC, bit stuffing and NRZ/NRZI/Manchester coding.
 * Behavioural spec: tools/kairos/model.py, class LineUnit, as called by Engine.clock:
 *   instruction phase (tx_push / rx_pop / crc_we / cfg_we, all seeing the start-of-clock state),
 *   then tx_step(avail = queued bits at the start of the clock), then rx_step(line_in), then cfg.
 * Everything below is one next-state computation from the start-of-clock registers.
 */
`default_nettype none

module kairos_line (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        soft_reset,     // engine soft reset: back to power-on values next clock
    input  wire        cfg_we,
    input  wire [4:0]  cfg_field,
    input  wire [11:0] cfg_value,
    input  wire        tx_push,
    input  wire [5:0]  tx_n,
    input  wire [31:0] tx_bits,
    output wire [5:0]  tx_room,
    output wire        busy,
    output wire        tx_empty,       // no data bits queued (the bit in flight / an owed stuff bit do not count)
    input  wire        rx_pop,
    input  wire [5:0]  rx_n,
    output wire [31:0] rx_bits,
    output wire [5:0]  rx_count,
    input  wire        line_in,
    output wire        line_drive,
    output wire        line_level,
    output wire [31:0] crc,
    input  wire        crc_we,
    input  wire [31:0] crc_wdata,
    output wire        stuff_err
);
// The shared header defines every ISA constant; this module uses only a few of them.
/* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
/* verilator lint_on UNUSEDPARAM */

    // ------------------------------------------------------------------ configuration registers
    reg [31:0] poly;
    reg [4:0]  wm1;        // CRC width - 1 (width 1..32)
    reg [31:0] crc_r;
    reg [1:0]  crc_en;     // 0/3 off, 1 = follow TX data bits, 2 = follow RX data bits
    reg [3:0]  stuff_len;
    reg        smode;
    reg [1:0]  enc;
    reg [15:0] period;
    reg        nidle;      // NRZI idle level: restored by line_reset

    // ------------------------------------------------------------------ TX state
    reg [31:0] txq;        // txq[0] is sent first
    reg [5:0]  txc;
    reg        tx_v;       // a bit is in flight (model tx_bit is not None)
    reg        tx_b;
    reg [15:0] tx_cnt;
    reg        tx_lvl;     // NRZI level
    reg [3:0]  tx_run;     // saturating at 15: exact for every compare against a 4-bit stuff_len
    reg        tx_last;
    reg        tx_sn;      // stuff bit due next

    // ------------------------------------------------------------------ RX state
    reg [31:0] rxq;        // rxq[0] is the oldest bit; bits at and above rxc are kept 0
    reg [5:0]  rxc;
    reg [16:0] rx_cnt;     // Manchester counts up to 2*period+1
    reg        rx_pv;      // rx_prev is valid (model rx_prev is not None)
    reg        rx_p;
    reg        rx_np;      // NRZI previous sampled level
    reg [3:0]  rx_run;
    reg        rx_last;
    reg        rx_drop;
    reg        rx_sync;
    reg        serr;

    wire is_nrz   = (enc == KE_ENC_MODE_NRZ[1:0]);
    wire is_nrzi  = (enc == KE_ENC_MODE_NRZI[1:0]);
    wire is_man   = (enc == KE_ENC_MODE_MANCHESTER[1:0]);
    wire is_nrzx  = is_nrz | is_nrzi;   // RX: NRZ-style sampling (else Manchester), by name, not by bit pattern
    wire p_nz     = |period;
    wire [15:0] p_half = {1'b0, period[15:1]};

    wire [31:0] cmask  = {32{1'b1}} >> (5'd31 - wm1);
    wire [31:0] poly_m = poly & cmask;

    function [3:0] sat_inc(input [3:0] v);
        sat_inc = (&v) ? v : v + 4'd1;
    endfunction

    wire sl_nz = |stuff_len;

    // ------------------------------------------------------------------ TX step (start-of-clock view)
    wire tx_has   = (txc != 6'd0);                      // avail: bits queued at the start of the clock
    wire tx_start = p_nz & ~tx_v & (tx_sn | tx_has);    // a new bit starts this clock
    wire tx_pop   = p_nz & ~tx_v & ~tx_sn & tx_has;     // ... and it is a data bit from the queue
    wire tx_nb    = tx_sn ? (smode & ~tx_last) : txq[0];
    wire tx_cur   = tx_v ? tx_b : tx_nb;
    wire [15:0] tx_cc = tx_v ? tx_cnt : 16'd0;
    wire tx_lvl_n = tx_lvl ^ (tx_start & is_nrzi & ~tx_nb);
    wire tx_half  = (tx_cc >= p_half);
    wire [16:0] tx_ci = {1'b0, tx_cc} + 17'd1;

    // No line step happens in a soft-reset clock (the model replaces the LineUnit), so do not drive.
    assign line_drive = p_nz & (tx_v | tx_start) & ~soft_reset;
    assign line_level = is_nrz  ? tx_cur :
                        is_nrzi ? tx_lvl_n :
                        is_man  ? (tx_half ? tx_cur : ~tx_cur) :
                                  (tx_half ? ~tx_cur : tx_cur);

    wire [3:0] tx_run_u = smode ? ((tx_nb == tx_last) ? sat_inc(tx_run) : 4'd1)
                                : (tx_nb ? sat_inc(tx_run) : 4'd0);
    // The stuff bit restarts the run and is never itself checked.
    wire tx_due = ~tx_sn & sl_nz & (tx_run_u >= stuff_len);

    // TX queue: push lands behind the start-of-clock bits, then the popped front bit leaves.
    wire [31:0] push_mask = (tx_n >= 6'd32) ? 32'hFFFF_FFFF : ~({32{1'b1}} << tx_n[4:0]);
    wire [31:0] push_bits = tx_push ? (tx_bits & push_mask) : 32'd0;
    wire [31:0] txq_ins   = txq | (push_bits << txc);   // txc = 32 only when nothing can be pushed
    wire [31:0] txq_n     = tx_pop ? {1'b0, txq_ins[31:1]} : txq_ins;
    wire [5:0]  txc_n     = txc + (tx_push ? tx_n : 6'd0) - {5'd0, tx_pop};

    // ------------------------------------------------------------------ RX step
    wire rx_edge = rx_pv & (line_in ^ rx_p);
    // NRZ / NRZI DPLL: resync on any edge, sample at period//2, wrap to 0 when cnt+1 >= period
    wire        n_sync = rx_sync | rx_edge;
    wire [16:0] n_cm   = rx_edge ? 17'd0 : rx_cnt;
    wire        n_samp = n_sync & (n_cm == {1'b0, p_half});
    wire        n_b    = is_nrz ? line_in : ~(line_in ^ rx_np);
    wire [16:0] n_ci   = n_cm + 17'd1;
    wire [16:0] n_cnt  = n_sync ? ((n_ci >= {1'b0, period}) ? 17'd0 : n_ci) : 17'd0;
    // Manchester DPLL: resync on mid-bit edges, i.e. rx_cnt + 1 > 3*period//4
    /* verilator lint_off UNUSEDSIGNAL */ // p3[1:0] dropped by the //4
    wire [17:0] p3     = {2'b0, period} + {1'b0, period, 1'b0};
    /* verilator lint_on UNUSEDSIGNAL */
    wire        m_res  = rx_edge & (~rx_sync | (rx_cnt >= {1'b0, p3[17:2]}));
    wire        m_b    = is_man ? line_in : ~line_in;
    wire [16:0] m_ci   = rx_cnt + 17'd1;
    wire        m_lost = (m_ci > {period, 1'b0});

    wire rx_samp = p_nz & (is_nrzx ? n_samp : m_res);
    wire rx_b    = is_nrzx ? n_b : m_b;
    wire rx_acc  = rx_samp & ~rx_drop;                  // a data bit (not a stuff bit) is accepted

    wire [3:0] rx_run_u = smode ? ((rx_b == rx_last) ? sat_inc(rx_run) : 4'd1)
                                : (rx_b ? sat_inc(rx_run) : 4'd0);
    wire rx_due = sl_nz & (rx_run_u >= stuff_len);
    wire rx_exp = smode & ~rx_last;                     // expected stuff bit

    // RX buffer: IN LINE pops the front, the decoded bit is appended behind what is left.
    wire [5:0]  popn   = rx_pop ? rx_n : 6'd0;
    wire [5:0]  rxc_p  = rxc - popn;
    wire [32:0] rx_ext = {1'b0, rxq} | ({32'd0, rx_acc & rx_b} << rxc);
    /* verilator lint_off UNUSEDSIGNAL */ // rx_sh[32]: a bit appended to a full, unpopped buffer is lost
    wire [32:0] rx_sh  = rx_ext >> popn;
    /* verilator lint_on UNUSEDSIGNAL */
    wire [31:0] rxq_n  = rx_sh[31:0];
    wire [5:0]  rxc_n  = rxc_p + {5'd0, rx_acc & ~rxc_p[5]};

    // ------------------------------------------------------------------ CRC: one LFSR step per clock
    wire        crc_go  = ~crc_we & ((crc_en == 2'd1) ? tx_pop : (crc_en == 2'd2) ? rx_acc : 1'b0);
    wire        crc_in  = crc_en[1] ? rx_b : txq[0];
    wire [31:0] crc_sh  = {crc_r[30:0], 1'b0} & cmask;
    wire [31:0] crc_st  = (crc_r[wm1] ^ crc_in) ? (crc_sh ^ poly_m) : crc_sh;
    wire [31:0] crc_n   = crc_we ? (crc_wdata & cmask) : crc_go ? crc_st : crc_r;

    // CFG writes are applied after the clock's line step: crc_init and line_reset beat same-clock updates.
    wire cfg_rst = cfg_we & (cfg_field == KE_LINE_FIELD_LINE_RESET[4:0]);
    // nrzi_idle also loads both NRZI levels, after the line step like line_reset
    wire cfg_nid = cfg_we & (cfg_field == KE_LINE_FIELD_NRZI_IDLE[4:0]);
    wire rst_lvl = soft_reset | nidle;   // NRZI level after a reset: 1 on soft reset (fresh unit), else nrzi_idle

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            poly <= 32'd0; wm1 <= 5'd31; crc_r <= 32'd0; crc_en <= 2'd0;
            stuff_len <= 4'd0; smode <= 1'b0; enc <= KE_ENC_MODE_NRZ[1:0]; period <= 16'd0; nidle <= 1'b1;
        end else if (soft_reset) begin
            poly <= 32'd0; wm1 <= 5'd31; crc_r <= 32'd0; crc_en <= 2'd0;
            stuff_len <= 4'd0; smode <= 1'b0; enc <= KE_ENC_MODE_NRZ[1:0]; period <= 16'd0; nidle <= 1'b1;
        end else begin
            crc_r <= crc_n;
            if (cfg_we) begin
                case (cfg_field)
                    KE_LINE_FIELD_CRC_POLY_LO[4:0]:  poly[11:0]  <= cfg_value;
                    KE_LINE_FIELD_CRC_POLY_MID[4:0]: poly[23:12] <= cfg_value;
                    KE_LINE_FIELD_CRC_POLY_HI[4:0]:  poly[31:24] <= cfg_value[7:0];
                    KE_LINE_FIELD_CRC_WIDTH[4:0]:    // 1..32, anything else means 32
                        wm1 <= (cfg_value == 12'd0 || cfg_value > 12'd32) ? 5'd31 : cfg_value[4:0] - 5'd1;
                    KE_LINE_FIELD_CRC_INIT[4:0]:     crc_r <= cfg_value[0] ? cmask : 32'd0;
                    KE_LINE_FIELD_STUFF_LEN[4:0]:    stuff_len <= cfg_value[3:0];
                    KE_LINE_FIELD_STUFF_MODE[4:0]:   smode <= cfg_value[0];
                    KE_LINE_FIELD_ENC_MODE[4:0]:     enc <= cfg_value[1:0];
                    KE_LINE_FIELD_BIT_PERIOD_LO[4:0]: period[11:0]  <= cfg_value;
                    KE_LINE_FIELD_BIT_PERIOD_HI[4:0]: period[15:12] <= cfg_value[3:0];
                    KE_LINE_FIELD_CRC_ENABLE[4:0]:   crc_en <= cfg_value[1:0];
                    KE_LINE_FIELD_NRZI_IDLE[4:0]:    nidle <= cfg_value[0];
                    default: ;
                endcase
            end
        end
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            txq <= 32'd0; txc <= 6'd0; tx_v <= 1'b0; tx_b <= 1'b0; tx_cnt <= 16'd0; tx_lvl <= 1'b1;
            tx_run <= 4'd0; tx_last <= 1'b0; tx_sn <= 1'b0;
            rxq <= 32'd0; rxc <= 6'd0; rx_cnt <= 17'd0; rx_pv <= 1'b0; rx_p <= 1'b0; rx_np <= 1'b1;
            rx_run <= 4'd0; rx_last <= 1'b0; rx_drop <= 1'b0; rx_sync <= 1'b0; serr <= 1'b0;
        end else if (soft_reset || cfg_rst) begin
            // model reset_state() runs after this clock's steps, so it wins over all of them;
            // soft_reset (model Engine.reset: a fresh LineUnit) clears the same state
            txq <= 32'd0; txc <= 6'd0; tx_v <= 1'b0; tx_b <= 1'b0; tx_cnt <= 16'd0; tx_lvl <= rst_lvl;
            tx_run <= 4'd0; tx_last <= 1'b0; tx_sn <= 1'b0;
            rxq <= 32'd0; rxc <= 6'd0; rx_cnt <= 17'd0; rx_pv <= 1'b0; rx_p <= 1'b0; rx_np <= rst_lvl;
            rx_run <= 4'd0; rx_last <= 1'b0; rx_drop <= 1'b0; rx_sync <= 1'b0; serr <= 1'b0;
        end else begin
            // ---- TX
            txq <= txq_n;
            txc <= txc_n;
            if (tx_start) begin
                tx_b    <= tx_nb;
                tx_run  <= tx_run_u;
                tx_last <= tx_nb;
                tx_sn   <= tx_due;
                tx_lvl  <= tx_lvl_n;
            end
            if (line_drive) begin
                tx_cnt <= tx_ci[15:0];
                tx_v   <= (tx_ci < {1'b0, period});
            end
            // ---- RX
            rxq <= rxq_n;
            rxc <= rxc_n;
            if (p_nz) begin
                rx_pv <= 1'b1;
                rx_p  <= line_in;
                if (is_nrzx) begin
                    rx_sync <= n_sync;
                    rx_cnt  <= n_cnt;
                    if (n_samp && is_nrzi) rx_np <= line_in;
                end else if (m_res) begin
                    rx_sync <= 1'b1;
                    rx_cnt  <= 17'd0;
                end else if (rx_sync) begin
                    rx_cnt <= m_ci;
                    if (m_lost) rx_sync <= 1'b0;
                end
            end
            if (rx_samp) begin
                rx_last <= rx_b;
                if (rx_drop) begin
                    rx_drop <= 1'b0;
                    if (rx_b != rx_exp) serr <= 1'b1;
                    rx_run <= smode ? 4'd1 : {3'd0, rx_b};
                end else if (rx_due) begin
                    rx_drop <= 1'b1;
                    rx_run  <= 4'd0;
                end else begin
                    rx_run <= rx_run_u;
                end
            end
            if (cfg_nid) begin
                tx_lvl <= cfg_value[0];
                rx_np  <= cfg_value[0];
            end
        end
    end

    assign tx_room   = 6'd32 - txc;
    assign busy      = tx_has | tx_v | tx_sn;
    assign tx_empty  = ~tx_has;
    assign rx_bits   = rxq;
    assign rx_count  = rxc;
    assign crc       = crc_r;
    assign stuff_err = serr;

endmodule
