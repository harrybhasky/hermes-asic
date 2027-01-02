// Formal harness for one Kairos engine (src/kairos_engine.v + kairos_line.v + kairos_imem.v, LATCH = 0),
// read unmodified. Internal nets reach the harness through bind_engine.ys (see formal/gen_bind.py).
//
// The reference next-state function below is written from the golden model (tools/kairos/model.py,
// Engine._exec / op_* / Chip FIFO rules) and isa/isa.yaml, not from the RTL. It covers one clock of one engine:
//   - which clocks execute an instruction (enable, halt, soft reset, clkdiv tick, delay countdown),
//   - stall / retire, next PC, X, Y, ISR, OSR and their shift counters, T, P, LT, EQ, TO, the return
//     register, delay, issued, halted,
//   - both FIFOs (engine push/pop + host push/pop + peer push, start-of-clock rules),
//   - pin value/direction writes (OUT/SET/MOV, side-set, line TX with priorities), IRQ set/clear, peer push,
//   - the engine -> line-unit requests (OUT LINE push, IN LINE pop, CFG write, MOV CRC write).
// Line-unit outputs (tx_room, rx_bits, crc, busy ...) are inputs to the spec; the line unit itself is
// covered by formal/line.
//
// Selected with a define per sby task:
//   CHECK_OP=<n>   state after one executed instruction with opcode n (any fields, any state)
//   CHECK_UNDEF    opcodes 16-31 (halt)
//   CHECK_IDLE     clocks that execute nothing (delay countdown, clkdiv, halted, disabled, soft reset)
//   CHECK_STATE    (with the three above) the actual state/output assertions
//   CHECK_OUTS     every clock: FIFO status outputs, host read port, halted/pc/od_mask ports
//   CHECK_SRESET   soft reset values; loader config-word writes
//   CHECK_INV      invariants from reset (these are assumed by the other tasks)
//   CHECK_TIMING   timing contract
//   CHECK_FETCH    fetch and write interlock at engine level (from reset)
`default_nettype none
module engine_fv (
    input wire        clk,
    input wire        rst_n,
    input wire        wr_en,
    input wire [6:0]  wr_addr,
    input wire [31:0] wr_data,
    input wire        soft_reset,
    input wire        host_push,
    input wire [31:0] host_wdata,
    input wire        host_pop,
    input wire        peer_room,
    input wire        peer_in_push,
    input wire [31:0] peer_in_data,
    input wire [31:0] pin_in,
    input wire [31:0] pin_prev,
    input wire [31:0] now,
    input wire [7:0]  irq_in
);
`include "kairos_isa.vh"

    // ------------------------------------------------------------------ DUT
    wire        txf_full, txf_afull, rxf_empty, peer_push, halted, retire;
    wire [31:0] host_rdata, peer_wdata, pin_we, pin_wv, dir_we, dir_wv;
    wire [7:0]  od_mask, irq_set, irq_clr;
    wire [5:0]  pc;
    kairos_engine #(.IDX(0), .IMEM_LATCH(0)) u_eng (
        .clk(clk), .rst_n(rst_n), .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data), .soft_reset(soft_reset),
        .host_push(host_push), .host_wdata(host_wdata), .txf_full(txf_full), .txf_afull(txf_afull),
        .host_pop(host_pop), .host_rdata(host_rdata), .rxf_empty(rxf_empty),
        .peer_push(peer_push), .peer_wdata(peer_wdata), .peer_room(peer_room),
        .peer_in_push(peer_in_push), .peer_in_data(peer_in_data),
        .pin_in(pin_in), .pin_prev(pin_prev), .pin_we(pin_we), .pin_wv(pin_wv), .dir_we(dir_we), .dir_wv(dir_wv),
        .od_mask(od_mask), .now(now), .irq_in(irq_in), .irq_set(irq_set), .irq_clr(irq_clr),
        .halted(halted), .pc(pc), .retire(retire)
    );

`include "bind_wires.vh"

    reg init = 1'b1;
    always @(posedge clk) init <= 1'b0;

    // ------------------------------------------------------------------ helpers (independent of the RTL's)
    function [31:0] mask32(input [5:0] n);          // low n bits, n = 0..32
        integer i;
        begin
            for (i = 0; i < 32; i = i + 1) mask32[i] = (i < n);
        end
    endfunction
    function [31:0] rdpins(input [31:0] pins, input [4:0] base);   // model read_pins(base, 32)
        integer i;
        reg [4:0] k;
        begin
            for (i = 0; i < 32; i = i + 1) begin
                k = base + i[4:0];
                rdpins[i] = pins[k];
            end
        end
    endfunction
    function [31:0] wmask(input [4:0] base, input [5:0] count);    // pins touched by write_pins(base, count)
        integer i;
        reg [4:0] k;
        begin
            wmask = 32'd0;
            for (i = 0; i < 32; i = i + 1) begin
                k = base + i[4:0];
                if (i < count) wmask[k] = 1'b1;
            end
        end
    endfunction
    function [31:0] wval(input [4:0] base, input [5:0] count, input [31:0] v);   // their values
        integer i;
        reg [4:0] k;
        begin
            wval = 32'd0;
            for (i = 0; i < 32; i = i + 1) begin
                k = base + i[4:0];
                if (i < count) wval[k] = v[i];
            end
        end
    endfunction
    function [31:0] rev32(input [31:0] v);
        integer i;
        begin
            for (i = 0; i < 32; i = i + 1) rev32[i] = v[31 - i];
        end
    endfunction
    function [31:0] revn(input [31:0] v, input [5:0] n);          // r[j] = v[n-1-j] for j < n, else 0
        integer j;
        begin
            revn = 32'd0;
            for (j = 0; j < 32; j = j + 1) if (j < n) revn[j] = v[n - 1 - j];
        end
    endfunction

    // ------------------------------------------------------------------ config fields (isa.yaml engine_config)
    wire [4:0]  in_base     = e_cfg0[KC_CFG0_IN_BASE_MSB:KC_CFG0_IN_BASE_LSB];
    wire [4:0]  out_base    = e_cfg0[KC_CFG0_OUT_BASE_MSB:KC_CFG0_OUT_BASE_LSB];
    wire [4:0]  out_count   = e_cfg0[KC_CFG0_OUT_COUNT_MSB:KC_CFG0_OUT_COUNT_LSB];
    wire [4:0]  set_base    = e_cfg0[KC_CFG0_SET_BASE_MSB:KC_CFG0_SET_BASE_LSB];
    wire [2:0]  set_count   = e_cfg0[KC_CFG0_SET_COUNT_MSB:KC_CFG0_SET_COUNT_LSB];
    wire [4:0]  side_base   = e_cfg0[KC_CFG0_SIDE_BASE_MSB:KC_CFG0_SIDE_BASE_LSB];
    wire [2:0]  side_count  = e_cfg0[KC_CFG0_SIDE_COUNT_MSB:KC_CFG0_SIDE_COUNT_LSB];
    wire        side_pindir = e_cfg0[KC_CFG0_SIDE_PINDIR_MSB];
    wire        in_right    = e_cfg1[KC_CFG1_IN_SHIFT_RIGHT_MSB];
    wire        out_right   = e_cfg1[KC_CFG1_OUT_SHIFT_RIGHT_MSB];
    wire        autopush    = e_cfg1[KC_CFG1_AUTOPUSH_MSB];
    wire        autopull    = e_cfg1[KC_CFG1_AUTOPULL_MSB];
    wire [4:0]  push_tf     = e_cfg1[KC_CFG1_PUSH_THRESH_MSB:KC_CFG1_PUSH_THRESH_LSB];
    wire [4:0]  pull_tf     = e_cfg1[KC_CFG1_PULL_THRESH_MSB:KC_CFG1_PULL_THRESH_LSB];
    wire [5:0]  wrap_bottom = e_cfg1[KC_CFG1_WRAP_BOTTOM_MSB:KC_CFG1_WRAP_BOTTOM_LSB];
    wire [5:0]  wrap_top    = e_cfg1[KC_CFG1_WRAP_TOP_MSB:KC_CFG1_WRAP_TOP_LSB];
    wire        enable      = e_cfg1[KC_CFG1_ENABLE_MSB];
    wire [15:0] clkdiv      = e_cfg2[KC_CFG2_CLKDIV_MSB:KC_CFG2_CLKDIV_LSB];
    wire [4:0]  line_out    = e_cfg3[KC_CFG3_LINE_OUT_MSB:KC_CFG3_LINE_OUT_LSB];
    wire [4:0]  line_comp   = e_cfg3[KC_CFG3_LINE_COMP_MSB:KC_CFG3_LINE_COMP_LSB];
    wire        comp_en     = e_cfg3[KC_CFG3_LINE_COMP_EN_MSB];
    wire [5:0]  push_th     = (push_tf == 5'd0) ? 6'd32 : {1'b0, push_tf};   // "0 encodes 32"
    wire [5:0]  pull_th     = (pull_tf == 5'd0) ? 6'd32 : {1'b0, pull_tf};

    // ------------------------------------------------------------------ which clocks execute (model _exec)
    // model: div_cnt += 1; tick if div_cnt >= max(clkdiv, 1); the RTL counter holds model div_cnt - 1.
    wire [16:0] div_lim = (clkdiv == 16'd0) ? 17'd1 : {1'b0, clkdiv};
    wire s_active = !soft_reset && !e_halted && enable;
    wire s_tick   = s_active && ({1'b0, e_div} + 17'd1 >= div_lim);
    wire s_exec   = s_tick && (e_delay == 5'd0);

    // ------------------------------------------------------------------ decode (isa.yaml)
    wire [31:0] ins     = e_ins;
    wire [4:0]  op      = ins[KF_OPCODE_MSB:KF_OPCODE_LSB];
    wire        side_en = ins[KF_SIDE_EN_MSB];
    wire [3:0]  side    = ins[KF_SIDE_MSB:KF_SIDE_LSB];
    wire [4:0]  f_delay = ins[KF_DELAY_MSB:KF_DELAY_LSB];
    wire        defined = (op <= 5'd15);

    wire [5:0] npc = (e_pc == wrap_top) ? wrap_bottom : e_pc + 6'd1;   // model next_pc (mod 64)
    wire [31:0] head = e_txf[31:0];
    wire [31:0] status_w = ({31'd0, e_tc == 3'd0}        << KS_TXF_EMPTY) |
                           ({31'd0, e_rc >= 3'd4}        << KS_RXF_FULL)  |
                           ({31'd0, e_l_busy}            << KS_LINE_BUSY) |
                           ({31'd0, e_l_rx_count != 6'd0} << KS_RX_AVAIL) |
                           ({31'd0, e_to}                << KS_TIMEOUT)   |
                           ({31'd0, e_lt}                << KS_LT)        |
                           ({31'd0, e_eq}                << KS_EQ)        |
                           ({31'd0, e_l_stuff_err}       << KS_STUFF_ERR) |
                           ({31'd0, e_l_tx_empty}        << KS_TX_EMPTY);

    // ------------------------------------------------------------------ reference next state
    reg        s_stall;
    reg [5:0]  s_tgt;                  // PC after a retire
    reg [31:0] n_x, n_y, n_isr, n_osr, n_t, n_p;
    reg [5:0]  n_ic, n_oc, n_ret;
    reg        n_lt, n_eq, n_to, n_halted, n_issued;
    reg        s_txpop, s_rxpush;
    reg [31:0] s_rxdata;
    reg        s_opw, s_opdir;          // OUT/SET/MOV pin write
    reg [4:0]  s_opbase;
    reg [5:0]  s_opcnt;
    reg [31:0] s_opval;
    reg [7:0]  s_iset, s_iclr;
    reg        s_peer;
    reg [31:0] s_peerd;
    reg        s_txpush, s_rxpop, s_cfgwe, s_crcwe;
    reg [5:0]  s_txn, s_rxn;
    reg [31:0] s_txbits, s_crcd;
    reg [4:0]  s_cfgf;
    reg [11:0] s_cfgv;

    // scratch
    reg        take, met;
    reg [5:0]  n;
    reg [31:0] data, srcv, isr_sh, osr0, v;
    reg [6:0]  csum;
    reg [5:0]  cnt_sh, oc0;
    reg [2:0]  src3;
    reg [4:0]  cond, idx;
    reg [3:0]  mdst, msrc;
    reg [1:0]  mop;
    reg [31:0] a_op, b_op;
    reg [2:0]  aop;

    always @* begin
        s_stall = 1'b0; s_tgt = npc;
        n_x = e_x; n_y = e_y; n_isr = e_isr; n_osr = e_osr; n_t = e_t; n_p = e_p;
        n_ic = e_ic; n_oc = e_oc; n_ret = e_ret; n_lt = e_lt; n_eq = e_eq; n_to = e_to;
        n_halted = e_halted; n_issued = e_issued;
        s_txpop = 1'b0; s_rxpush = 1'b0; s_rxdata = 32'd0;
        s_opw = 1'b0; s_opdir = 1'b0; s_opbase = out_base; s_opcnt = {1'b0, out_count}; s_opval = 32'd0;
        s_iset = 8'd0; s_iclr = 8'd0; s_peer = 1'b0; s_peerd = 32'd0;
        s_txpush = 1'b0; s_rxpop = 1'b0; s_cfgwe = 1'b0; s_crcwe = 1'b0;
        s_txn = 6'd0; s_rxn = 6'd0; s_txbits = 32'd0; s_crcd = 32'd0; s_cfgf = 5'd0; s_cfgv = 12'd0;
        take = 1'b0; met = 1'b0; data = 32'd0; srcv = 32'd0; isr_sh = 32'd0; osr0 = 32'd0; v = 32'd0;
        csum = 7'd0; cnt_sh = 6'd0; oc0 = 6'd0;
        n = (ins[4:0] == 5'd0) ? 6'd32 : {1'b0, ins[4:0]};          // IN/OUT count: 0 encodes 32
        src3 = ins[16:14];
        cond = ins[KF_JMP_COND_MSB:KF_JMP_COND_LSB];
        idx  = ins[KF_JMP_IDX_MSB:KF_JMP_IDX_LSB];
        mdst = ins[KF_MOV_DST_MSB:KF_MOV_DST_LSB];
        mop  = ins[KF_MOV_OP_MSB:KF_MOV_OP_LSB];
        msrc = ins[KF_MOV_SRC_MSB:KF_MOV_SRC_LSB];
        aop  = ins[KF_ALU_AOP_MSB:KF_ALU_AOP_LSB];                   // same position for ALU and ALUI
        a_op = ins[KF_ALU_DST_MSB] ? e_y : e_x;
        b_op = 32'd0;

        if (s_exec) begin
            case (op)
            KOP_JMP: begin
                case (cond)
                    5'd0:  take = 1'b1;
                    5'd1:  take = (e_x == 32'd0);
                    5'd2:  begin take = (e_x != 32'd0); n_x = e_x - 32'd1; end
                    5'd3:  take = (e_y == 32'd0);
                    5'd4:  begin take = (e_y != 32'd0); n_y = e_y - 32'd1; end
                    5'd5:  take = (e_x != e_y);
                    5'd6:  take = pin_in[idx];
                    5'd7:  take = !pin_in[idx];
                    5'd8:  take = (e_oc < pull_th);
                    5'd9:  take = e_lt;
                    5'd10: take = e_eq;
                    5'd11: take = !e_eq;
                    5'd12: take = e_to;
                    5'd13: take = e_l_busy;
                    5'd14: take = (e_l_rx_count != 6'd0);
                    5'd15: take = (e_tc != 3'd0);
                    default: take = 1'b0;                          // unassigned: not taken
                endcase
                if (take) s_tgt = ins[KF_JMP_ADDR_MSB:KF_JMP_ADDR_LSB];
            end
            KOP_CALL: begin
                n_ret = npc;
                s_tgt = ins[KF_CALL_ADDR_MSB:KF_CALL_ADDR_LSB];
            end
            KOP_RET: s_tgt = e_ret;
            KOP_WAIT: begin
                case (ins[KF_WAIT_SRC_MSB:KF_WAIT_SRC_LSB])
                    3'd0: met = (pin_in[ins[12:8]] == ins[KF_WAIT_POL_MSB]);
                    3'd1: met = pin_in[ins[12:8]] && !pin_prev[ins[12:8]];
                    3'd2: met = !pin_in[ins[12:8]] && pin_prev[ins[12:8]];
                    3'd3: met = (pin_in[ins[12:8]] != pin_prev[ins[12:8]]);
                    3'd4: met = (irq_in[ins[10:8]] == ins[KF_WAIT_POL_MSB]);
                    default: met = 1'b0;                           // unassigned: never met
                endcase
                if (met) begin
                    n_to = 1'b0;
                    if (ins[KF_WAIT_SRC_MSB:KF_WAIT_SRC_LSB] == 3'd4 && ins[KF_WAIT_POL_MSB])
                        s_iclr = 8'd1 << ins[10:8];                // wait irq, 1: clear the flag
                end else if (ins[KF_WAIT_TO_MSB]) begin
                    if (e_y == 32'd0) n_to = 1'b1;                 // timeout ends the wait
                    else begin n_y = e_y - 32'd1; s_stall = 1'b1; end
                end else s_stall = 1'b1;
            end
            KOP_WAITT: begin
                v = now - e_t;
                if (v[31]) s_stall = 1'b1;
                else n_t = e_t + e_p;
            end
            KOP_IN: begin
                if (src3 == 3'd6) begin                             // line
                    if (e_l_rx_count < n) s_stall = 1'b1;
                    data = in_right ? (e_l_rx_bits & mask32(n)) : revn(e_l_rx_bits, n);
                end else begin
                    case (src3)
                        3'd0: srcv = rdpins(pin_in, in_base);
                        3'd1: srcv = e_x;
                        3'd2: srcv = e_y;
                        3'd4: srcv = e_isr;
                        3'd5: srcv = e_osr;
                        default: srcv = 32'd0;                     // null and unassigned
                    endcase
                    data = srcv & mask32(n);
                end
                if (n == 6'd32) isr_sh = data;
                else if (in_right) isr_sh = (e_isr >> n) | (data << (6'd32 - n));
                else isr_sh = (e_isr << n) | data;
                csum = {1'b0, e_ic} + {1'b0, n};
                cnt_sh = (csum > 7'd32) ? 6'd32 : csum[5:0];
                if (!s_stall) begin
                    if (autopush && cnt_sh >= push_th) begin
                        if (e_rc >= 3'd4) s_stall = 1'b1;
                        else begin
                            s_rxpush = 1'b1; s_rxdata = isr_sh; n_isr = 32'd0; n_ic = 6'd0;
                        end
                    end else begin
                        n_isr = isr_sh; n_ic = cnt_sh;
                    end
                end
                if (!s_stall && src3 == 3'd6) begin s_rxpop = 1'b1; s_rxn = n; end
            end
            KOP_OUT: begin
                osr0 = e_osr; oc0 = e_oc;
                if (autopull && e_oc >= pull_th) begin
                    if (e_tc == 3'd0) s_stall = 1'b1;
                    else begin
                        osr0 = head; oc0 = 6'd0; s_txpop = 1'b1;   // refill stays even if OUT LINE stalls
                        n_osr = head; n_oc = 6'd0;
                    end
                end
                if (!s_stall && src3 == 3'd7 && e_l_tx_room < n) s_stall = 1'b1;
                if (!s_stall) begin
                    if (out_right) begin
                        data  = osr0 & mask32(n);
                        n_osr = (n == 6'd32) ? 32'd0 : (osr0 >> n);
                    end else begin
                        data  = (n == 6'd32) ? osr0 : ((osr0 >> (6'd32 - n)) & mask32(n));
                        n_osr = (n == 6'd32) ? 32'd0 : (osr0 << n);
                    end
                    csum = {1'b0, oc0} + {1'b0, n};
                    n_oc = (csum > 7'd32) ? 6'd32 : csum[5:0];
                    case (src3)
                        3'd0: begin s_opw = 1'b1; s_opval = data; end
                        3'd1: n_x = data;
                        3'd2: n_y = data;
                        3'd4: begin s_opw = 1'b1; s_opdir = 1'b1; s_opval = data; end
                        3'd5: s_tgt = data[5:0];
                        3'd6: begin n_isr = data; n_ic = n; end
                        3'd7: begin
                            s_txpush = 1'b1; s_txn = n;
                            s_txbits = out_right ? data : revn(data, n);   // wire order, first bit at [0]
                        end
                        default: ;                                 // null
                    endcase
                end
            end
            KOP_PUSH: begin
                if (ins[KF_PUSH_IFFULL_MSB] && e_ic < push_th) ;   // iffull, not full: nothing
                else if (e_rc >= 3'd4) begin
                    if (ins[KF_PUSH_BLOCK_MSB]) s_stall = 1'b1;
                    else begin n_isr = 32'd0; n_ic = 6'd0; end     // dropped
                end else begin
                    s_rxpush = 1'b1; s_rxdata = e_isr; n_isr = 32'd0; n_ic = 6'd0;
                end
            end
            KOP_PULL: begin
                if (ins[KF_PULL_IFEMPTY_MSB] && e_oc < pull_th) ;
                else if (e_tc == 3'd0) begin
                    if (ins[KF_PULL_BLOCK_MSB]) s_stall = 1'b1;
                    else begin n_osr = e_x; n_oc = 6'd0; end
                end else begin
                    s_txpop = 1'b1; n_osr = head; n_oc = 6'd0;
                end
            end
            KOP_MOV: begin
                case (msrc)
                    4'd0: v = rdpins(pin_in, in_base);
                    4'd1: v = e_x;
                    4'd2: v = e_y;
                    4'd4: v = e_isr;
                    4'd5: v = e_osr;
                    4'd6: v = now;
                    4'd7: v = e_t;
                    4'd8: v = e_l_crc;
                    4'd9: v = status_w;
                    default: v = 32'd0;
                endcase
                if (mop == 2'd1) v = ~v;
                else if (mop == 2'd2) v = rev32(v);
                case (mdst)
                    4'd0: begin s_opw = 1'b1; s_opval = v; end
                    4'd1: n_x = v;
                    4'd2: n_y = v;
                    4'd3: begin s_opw = 1'b1; s_opdir = 1'b1; s_opval = v; end
                    4'd4: s_tgt = v[5:0];
                    4'd5: begin n_isr = v; n_ic = 6'd0; end
                    4'd6: begin n_osr = v; n_oc = 6'd0; end
                    4'd7: n_t = v;
                    4'd8: n_p = v;
                    4'd9: begin s_crcwe = 1'b1; s_crcd = v; end
                    4'd10: begin
                        if (!peer_room) s_stall = 1'b1;
                        else begin s_peer = 1'b1; s_peerd = v; end
                    end
                    default: ;                                     // unassigned: no write
                endcase
            end
            KOP_SET: begin
                case (ins[KF_SET_DST_MSB:KF_SET_DST_LSB])
                    2'd0: begin s_opw = 1'b1; s_opval = {17'd0, ins[14:0]}; end
                    2'd1: n_x = {17'd0, ins[14:0]};
                    2'd2: n_y = {17'd0, ins[14:0]};
                    default: begin s_opw = 1'b1; s_opdir = 1'b1; s_opval = {17'd0, ins[14:0]}; end
                endcase
                s_opbase = set_base; s_opcnt = {3'd0, set_count};
            end
            KOP_ALU, KOP_ALUI: begin
                if (op == KOP_ALU)
                    case (ins[KF_ALU_SRC_MSB:KF_ALU_SRC_LSB])
                        2'd0: b_op = e_x;
                        2'd1: b_op = e_y;
                        2'd2: b_op = e_isr;
                        default: b_op = e_osr;
                    endcase
                else b_op = {19'd0, ins[KF_ALUI_IMM_MSB:KF_ALUI_IMM_LSB]};
                if (aop == 3'd7) begin
                    n_lt = (a_op < b_op); n_eq = (a_op == b_op);
                end else begin
                    case (aop)
                        3'd0: v = a_op + b_op;
                        3'd1: v = a_op - b_op;
                        3'd2: v = a_op & b_op;
                        3'd3: v = a_op | b_op;
                        3'd4: v = a_op ^ b_op;
                        3'd5: v = a_op << b_op[4:0];
                        default: v = a_op >> b_op[4:0];
                    endcase
                    if (ins[KF_ALU_DST_MSB]) n_y = v; else n_x = v;
                end
            end
            KOP_IRQ: begin
                case (ins[KF_IRQ_MODE_MSB:KF_IRQ_MODE_LSB])
                    2'd0: s_iset = 8'd1 << ins[2:0];
                    2'd1: s_iclr = 8'd1 << ins[2:0];
                    2'd2: begin
                        if (!e_issued) begin s_iset = 8'd1 << ins[2:0]; s_stall = 1'b1; end
                        else if (irq_in[ins[2:0]]) s_stall = 1'b1;
                    end
                    default: ;
                endcase
            end
            KOP_CFG: begin
                s_cfgwe = 1'b1; s_cfgf = ins[KF_CFG_FIELD_MSB:KF_CFG_FIELD_LSB]; s_cfgv = ins[11:0];
            end
            KOP_BRK: begin n_halted = 1'b1; s_stall = 1'b1; end
            default: begin n_halted = 1'b1; s_stall = 1'b1; end   // unassigned opcode: halt
            endcase
            if (defined) n_issued = s_stall;
        end
    end

    wire s_retire = s_exec && !s_stall;
    wire [5:0] n_pc    = s_retire ? s_tgt : e_pc;
    wire [4:0] n_delay = s_retire ? f_delay : (s_tick && e_delay != 5'd0) ? e_delay - 5'd1 : e_delay;

    // ------------------------------------------------------------------ FIFOs (model Chip.clock / rtl-interfaces)
    wire       host_acc = host_push && (e_tc < 3'd4);
    wire       peer_acc = peer_in_push && ({1'b0, e_tc} + {3'd0, host_acc} < 4'd4);
    wire [2:0] tx_base  = e_tc - {2'd0, s_txpop};
    wire [2:0] n_tc     = tx_base + {2'd0, host_acc} + {2'd0, peer_acc};
    wire       hpop_acc = host_pop && (e_rc != 3'd0);
    wire [2:0] rx_base  = e_rc - {2'd0, hpop_acc};
    wire [2:0] n_rc     = rx_base + {2'd0, s_rxpush};
    reg [31:0] n_txe [0:3];
    reg [31:0] n_rxe [0:3];
    integer q;
    always @* begin
        for (q = 0; q < 4; q = q + 1) begin
            if (q < tx_base) n_txe[q] = (s_txpop && q < 3) ? e_txf[32*(q+1) +: 32] : e_txf[32*q +: 32];
            else if (q == tx_base && host_acc) n_txe[q] = host_wdata;
            else n_txe[q] = peer_in_data;
            if (q < rx_base) n_rxe[q] = (hpop_acc && q < 3) ? e_rxf[32*(q+1) +: 32] : e_rxf[32*q +: 32];
            else n_rxe[q] = s_rxdata;
        end
    end

    // ------------------------------------------------------------------ expected outputs this clock
    wire        side_w  = s_exec && defined && side_en;
    wire [31:0] sd_m    = side_w ? wmask(side_base, {3'd0, side_count}) : 32'd0;
    wire [31:0] sd_v    = wval(side_base, {3'd0, side_count}, {28'd0, side});
    wire        opw     = s_retire && s_opw;
    wire [31:0] op_m    = opw ? wmask(s_opbase, s_opcnt) : 32'd0;
    wire [31:0] op_v    = wval(s_opbase, s_opcnt, s_opval);
    // line TX: line_comp staged first, line_out second (so line_out wins if they coincide)
    wire [31:0] ln_om   = e_l_drive ? (32'd1 << line_out) : 32'd0;
    wire [31:0] ln_cm   = (e_l_drive && comp_en) ? (32'd1 << line_comp) : 32'd0;
    wire [31:0] ln_m    = ln_om | ln_cm;
    wire [31:0] ln_v    = (ln_om & {32{e_l_level}}) | (ln_cm & ~ln_om & {32{~e_l_level}});
    wire [31:0] sv_m    = side_pindir ? 32'd0 : sd_m;
    wire [31:0] sdd_m   = side_pindir ? sd_m : 32'd0;
    wire [31:0] ov_m    = s_opdir ? 32'd0 : op_m;
    wire [31:0] odd_m   = s_opdir ? op_m : 32'd0;
    wire [31:0] x_pin_we = ln_m | sv_m | ov_m;
    wire [31:0] x_pin_wv = (ln_m & ln_v) | (~ln_m & sv_m & sd_v) | (~ln_m & ~sv_m & ov_m & op_v);
    wire [31:0] x_dir_we = sdd_m | odd_m;
    wire [31:0] x_dir_wv = (sdd_m & sd_v) | (~sdd_m & odd_m & op_v);
    wire [7:0]  x_iset   = s_iset;   // only set in executed clocks (IRQ setwait sets while it stalls)
    wire [7:0]  x_iclr   = s_iclr;   // only set on retiring paths

    // ------------------------------------------------------------------ environment assumptions
    // 1-step checks: no power-on reset, and the invariants proved from reset by the CHECK_INV task
    // (assume-guarantee). Everything else (state, memory contents, inputs) is unconstrained.
`ifdef CHECK_INV
 `define FROM_RESET
`endif
`ifdef CHECK_FETCH
 `define FROM_RESET
`endif
`ifdef FROM_RESET
    always @* if (init) assume(!rst_n);
`else
    always @* begin
        assume(rst_n);
        assume(e_ic <= 6'd32 && e_oc <= 6'd32 && e_tc <= 3'd4 && e_rc <= 3'd4);
        assume(e_l_rx_count <= 6'd32 && e_l_tx_room <= 6'd32);
        assume(e_pc_oh == (64'd1 << e_pc));
    end
`endif

    // ------------------------------------------------------------------ one-step state check
    reg chk;
    always @* begin
        chk = 1'b0;
`ifdef CHECK_OP
        chk = s_exec && (op == `CHECK_OP);
`endif
`ifdef CHECK_UNDEF
        chk = s_exec && !defined;
`endif
`ifdef CHECK_IDLE
        chk = !s_exec;
`endif
    end

    reg        chk_q = 1'b0, sreset_q;
    reg [5:0]  x_pc, x_ic, x_oc, x_ret;
    reg [31:0] x_x, x_y, x_isr, x_osr, x_t, x_p;
    reg        x_lt, x_eq, x_to, x_halted, x_issued;
    reg [4:0]  x_delay;
    reg [2:0]  x_tc, x_rc;
    reg [127:0] x_txf, x_rxf;
    always @(posedge clk) begin
        chk_q <= chk; sreset_q <= soft_reset;
        x_pc <= n_pc; x_x <= n_x; x_y <= n_y; x_isr <= n_isr; x_osr <= n_osr; x_t <= n_t; x_p <= n_p;
        x_ic <= n_ic; x_oc <= n_oc; x_ret <= n_ret; x_lt <= n_lt; x_eq <= n_eq; x_to <= n_to;
        x_halted <= n_halted; x_issued <= n_issued; x_delay <= n_delay;
        x_tc <= n_tc; x_rc <= n_rc;
        x_txf <= {n_txe[3], n_txe[2], n_txe[1], n_txe[0]};
        x_rxf <= {n_rxe[3], n_rxe[2], n_rxe[1], n_rxe[0]};
    end

`ifdef CHECK_STATE
    // architectural state one clock after a checked clock (soft reset clocks have their own rule)
    always @* if (chk_q && !sreset_q) begin
        assert(e_pc == x_pc);
        assert(e_x == x_x);
        assert(e_y == x_y);
        assert(e_isr == x_isr);
        assert(e_ic == x_ic);
        assert(e_osr == x_osr);
        assert(e_oc == x_oc);
        assert(e_t == x_t);
        assert(e_p == x_p);
        assert(e_lt == x_lt);
        assert(e_eq == x_eq);
        assert(e_to == x_to);
        assert(e_ret == x_ret);
        assert(e_halted == x_halted);
        assert(e_issued == x_issued);
        assert(e_delay == x_delay);
        assert(e_tc == x_tc);
        assert(e_rc == x_rc);
        if (x_tc > 3'd0) assert(e_txf[31:0]   == x_txf[31:0]);
        if (x_tc > 3'd1) assert(e_txf[63:32]  == x_txf[63:32]);
        if (x_tc > 3'd2) assert(e_txf[95:64]  == x_txf[95:64]);
        if (x_tc > 3'd3) assert(e_txf[127:96] == x_txf[127:96]);
        if (x_rc > 3'd0) assert(e_rxf[31:0]   == x_rxf[31:0]);
        if (x_rc > 3'd1) assert(e_rxf[63:32]  == x_rxf[63:32]);
        if (x_rc > 3'd2) assert(e_rxf[95:64]  == x_rxf[95:64]);
        if (x_rc > 3'd3) assert(e_rxf[127:96] == x_rxf[127:96]);
    end
    // same-clock outputs of a checked clock
    always @* if (chk && rst_n) begin
        assert(retire == s_retire);
        assert(pin_we == x_pin_we);
        assert((pin_wv & pin_we) == x_pin_wv);
        assert(dir_we == x_dir_we);
        assert((dir_wv & dir_we) == x_dir_wv);
        assert(irq_set == x_iset);
        assert(irq_clr == x_iclr);
        assert(peer_push == (s_retire && s_peer));
        if (peer_push) assert(peer_wdata == s_peerd);
        assert(e_l_tx_push == (s_retire && s_txpush));
        if (e_l_tx_push) assert(e_l_tx_n == s_txn && (e_l_tx_bits & mask32(s_txn)) == s_txbits);
        assert(e_l_rx_pop == (s_retire && s_rxpop));
        if (e_l_rx_pop) assert(e_l_rx_n == s_rxn);
        assert(e_l_cfg_we == (s_retire && s_cfgwe));
        if (e_l_cfg_we) assert(e_l_cfg_field == s_cfgf && e_l_cfg_value == s_cfgv);
        assert(e_l_crc_we == (s_retire && s_crcwe));
        if (e_l_crc_we) assert(e_l_crc_wdata == s_crcd);
    end
`endif

`ifdef CHECK_OUTS
    // FIFO status outputs and the host read port, every clock
    always @* if (rst_n) begin
        assert(txf_full == (e_tc == 3'd4));
        assert(txf_afull == (e_tc >= 3'd3));
        assert(rxf_empty == (e_rc == 3'd0));
        if (e_rc != 3'd0) assert(host_rdata == e_rxf[31:0]);
        assert(halted == e_halted);
        assert(pc == e_pc);
        assert(od_mask == e_cfg2[KC_CFG2_OD_MASK_MSB:KC_CFG2_OD_MASK_LSB]);
    end
`endif

    // ------------------------------------------------------------------ soft reset and loader config writes
`ifdef CHECK_SRESET
    reg [6:0]  wa_q;  reg [31:0] wd_q;  reg we_q;
    reg [31:0] c0_q;  reg [26:0] c1_q;  reg [23:0] c2_q;  reg [15:0] c3_q;
    always @(posedge clk) begin
        wa_q <= wr_addr; wd_q <= wr_data; we_q <= wr_en;
        c0_q <= e_cfg0; c1_q <= e_cfg1; c2_q <= e_cfg2; c3_q <= e_cfg3;
    end
    reg sr_q = 1'b0;
    always @(posedge clk) sr_q <= soft_reset;
    // soft reset: every engine register and both FIFO counts back to power-on values; cfg words kept
    always @* if (sr_q) begin
        assert(e_pc == 6'd0 && e_x == 32'd0 && e_y == 32'd0 && e_isr == 32'd0 && e_osr == 32'd0);
        assert(e_ic == 6'd0 && e_oc == 6'd32 && e_t == 32'd0 && e_p == 32'd0);
        assert(!e_lt && !e_eq && !e_to && e_ret == 6'd0 && e_delay == 5'd0 && e_div == 16'd0);
        assert(!e_issued && !e_halted && e_tc == 3'd0 && e_rc == 3'd0);
    end
    // loader config writes: addr 64+n writes cfgn (used bits only); nothing else changes the cfg words
    always @* if (!init) begin
        assert(e_cfg0 == ((we_q && wa_q == 7'd64) ? wd_q[31:0] : c0_q));
        assert(e_cfg1 == ((we_q && wa_q == 7'd65) ? wd_q[26:0] : c1_q));
        assert(e_cfg2 == ((we_q && wa_q == 7'd66) ? wd_q[23:0] : c2_q));
        assert(e_cfg3 == ((we_q && wa_q == 7'd67) ? wd_q[15:0] : c3_q));
    end
`endif

    // ------------------------------------------------------------------ invariants (proved from reset)
`ifdef CHECK_INV
    always @* if (!init) begin
        assert(e_pc_oh == (64'd1 << e_pc));
        assert(e_ic <= 6'd32);
        assert(e_oc <= 6'd32);
        assert(e_tc <= 3'd4);
        assert(e_rc <= 3'd4);
        assert(e_l_rx_count <= 6'd32);
        assert(e_l_tx_room <= 6'd32);
    end
`endif

    // ------------------------------------------------------------------ fetch + write interlock (engine level)
`ifdef CHECK_FETCH
    // Reference imem: anyconst row a, reset to 0, written by the loader (wr_addr = a, bit 6 clear) only while
    // cfg1.enable = 0 at the start of the clock.
    (* anyconst *) reg [5:0] a;
    reg [31:0] shadow;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) shadow <= 32'd0;
        else if (wr_en && wr_addr == {1'b0, a} && !enable) shadow <= wr_data;
    wire [31:0] row_a = e_mem[32*a +: 32];
    reg [31:0] row_a_q;  reg en_q = 1'b0;
    always @(posedge clk) begin row_a_q <= row_a; en_q <= rst_n && enable; end
    always @* if (!init) begin
        assert(e_pc_oh == (64'd1 << e_pc));
        assert(row_a == shadow);                          // writes land in row a only, and only when disabled
        if (e_pc == a) assert(ins == shadow);             // the executed word is imem[pc]
        if (en_q && rst_n) assert(row_a == row_a_q);      // enabled at the start of a clock: no row changes
    end
`endif

    // ------------------------------------------------------------------ timing contract
`ifdef CHECK_TIMING
    // (1) nothing retires unless it is executed: not during delay, not on a non-tick clock, not when stalled
    always @* if (rst_n) begin
        if (retire) assert(s_exec && !s_stall);
        if (e_delay != 5'd0) assert(!retire);
        if (!s_tick) assert(!retire);
    end
    // (2) delay d: after a retire with delay d, the next instruction issues on exactly the (d+1)-th following
    //     tick, as long as the engine stays active (no soft reset, enabled, not halted).
    reg        armed = 1'b0;
    reg [4:0]  left;
    always @(posedge clk) begin
        if (!rst_n || !s_active) armed <= 1'b0;
        else if (retire) begin armed <= 1'b1; left <= f_delay; end
        else if (armed && s_tick) begin
            if (left == 5'd0) armed <= 1'b0;
            else left <= left - 5'd1;
        end
    end
    always @* if (rst_n && armed && s_active) begin
        assert(e_delay == left);
        if (s_tick) assert(s_exec == (left == 5'd0));
        else assert(!s_exec);
    end
    // (3) clkdiv: with clkdiv = c (c >= 1, 0 means 1), an active engine ticks exactly every c clocks
    reg [16:0] since = 17'd0;  reg run = 1'b0;
    reg [15:0] cd_q;
    always @(posedge clk) begin
        cd_q <= clkdiv;
        if (!rst_n || !s_active || (run && clkdiv != cd_q)) begin run <= 1'b0; since <= 17'd0; end
        else if (s_tick) begin run <= 1'b1; since <= 17'd0; end
        else if (run) since <= since + 17'd1;
    end
    always @* if (rst_n && run && s_active && clkdiv == cd_q) begin
        assert(since == {1'b0, e_div});                    // (inductive strengthening)
        assert(since + 17'd1 <= div_lim);                  // never more than c clocks between ticks
        if (since + 17'd1 < div_lim) assert(!s_tick);     // never fewer
        else assert(s_tick);
    end
    // (4) WAITT releases exactly on its deadline clock: a WAITT that stalled in clock t and is executed again
    //     in clock t+1 (now advanced by one) retires iff now == T, and T is unchanged while it waits.
    reg wt_q = 1'b0;  reg [31:0] now_q, t_q1;  reg [5:0] wpc_q;
    always @(posedge clk) begin
        wt_q  <= rst_n && s_exec && op == KOP_WAITT && s_stall;
        now_q <= now; t_q1 <= e_t; wpc_q <= e_pc;
    end
    always @* if (rst_n && wt_q) begin
        assert(e_t == t_q1 && e_pc == wpc_q);              // a stalled WAITT changes neither T nor PC
        if (s_exec && now == now_q + 32'd1) assert(retire == (now == e_t));
    end
    // (5) a stalled instruction never retires
    always @* if (rst_n && s_exec && s_stall) assert(!retire);
`endif

    // ------------------------------------------------------------------ differential line output (line_comp)
`ifdef CHECK_COMP
    // In every clock the line TX drives, line_out gets the line level and line_comp (when enabled and a
    // different pin) gets exactly its complement, at line priority, whatever side-set/OUT/SET/MOV do.
    always @* if (rst_n && e_l_drive) begin
        assert(pin_we[line_out] && pin_wv[line_out] == e_l_level);
        if (comp_en && line_comp != line_out)
            assert(pin_we[line_comp] && pin_wv[line_comp] == ~e_l_level);
    end
`endif

    // ------------------------------------------------------------------ reachability (vacuity guard, not counted)
`ifdef CHECK_COVER
    genvar go;
    for (go = 0; go < 16; go = go + 1) begin : g_cov
        always @* begin
            if (go != 15) cover(s_exec && op == go && retire);          // BRK never retires
            if (go >= 3 && go <= 9 || go == 13 || go == 15)             // the opcodes that can stall
                cover(s_exec && op == go && s_stall && !retire);
        end
    end
    always @* begin
        cover(s_exec && !defined);
        cover(!s_exec && e_delay != 5'd0);
        cover(e_l_tx_push && s_txn == 6'd32);
        cover(peer_push);
        cover(e_tc == 3'd4 && e_rc == 3'd4);
    end
`endif
endmodule
