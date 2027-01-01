`default_nettype none
// Kairos engine: one programmable protocol engine (model `Engine` in tools/kairos/model.py).
//
// One instruction is fetched from the program memory at `pc` and executed in the same clock (no pipeline).
// All state updates use start-of-clock values; pin, IRQ and peer writes are requests that the core commits
// at the end of the clock.
//
// Timing structure (same cycle behaviour; the fetched word `ins` arrives late, so logic is arranged so that
// it enters last):
//   - the program memory is read through a one-hot copy of pc (pc_oh), so no 6->64 decode precedes it;
//   - everything that depends only on registers is computed in parallel with the fetch: X-1, Y-1, T+P,
//     zero/equal flags of X, Y, T, the IN autopush room, the WAITT deadline borrow chain;
//   - stall is a flat AND-OR of one-hot opcode terms, and each register's write enable uses only its own
//     instruction class's stall term (exec && is_<op> && !<op>_stall), not the shared retire.
//
// Datapath sharing (one instruction per clock, so these never collide):
//   - one 32-bit ALU adder: ADD/SUB/CMP (X-1, Y-1 and T+P have small register-only adders of their own)
//   - one carry chain:   WAITT deadline test, sign(NOW - T) (only the borrow chain is used)
//   - one 32-bit rotator with pre/post masking: IN shift (both directions), OUT shift (both directions),
//     ALU SHL/SHR.  IN LINE in shift-left mode runs the shift-right path on bit-reversed ISR.
//   - rotators for the pin space: pin read (by in_base), op pin write (by out/set base), side-set write.
module kairos_engine #(
    // IDX is only meaningful to the core (peer target / pin priority); the engine itself is index-free.
    /* verilator lint_off UNUSEDPARAM */
    parameter integer IDX = 0,
    /* verilator lint_on UNUSEDPARAM */
    parameter integer IMEM_LATCH = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    // write bus from the loader: addr 0..63 = imem word, 64..67 = cfg0..cfg3
    input  wire        wr_en,
    input  wire [6:0]  wr_addr,
    input  wire [31:0] wr_data,
    input  wire        soft_reset,
    // FIFOs (depth 4 each)
    input  wire        host_push,
    input  wire [31:0] host_wdata,
    output wire        txf_full,
    output wire        txf_afull,
    input  wire        host_pop,
    output wire [31:0] host_rdata,
    output wire        rxf_empty,
    // peer link
    output wire        peer_push,
    output wire [31:0] peer_wdata,
    input  wire        peer_room,
    input  wire        peer_in_push,
    input  wire [31:0] peer_in_data,
    // pins
    input  wire [31:0] pin_in,
    input  wire [31:0] pin_prev,
    output wire [31:0] pin_we,
    output wire [31:0] pin_wv,
    output wire [31:0] dir_we,
    output wire [31:0] dir_wv,
    output wire [7:0]  od_mask,
    // shared state
    input  wire [31:0] now,
    input  wire [7:0]  irq_in,
    output wire [7:0]  irq_set,
    output wire [7:0]  irq_clr,
    // debug / status
    output wire        halted,
    output wire [5:0]  pc,
    output wire        retire
);
// The ISA header is a shared table of constants; most of them are not needed by any single module.
/* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
/* verilator lint_on UNUSEDPARAM */

    // ------------------------------------------------------------------ helpers
    function [31:0] rotl32;
        input [31:0] v;
        input [4:0]  s;
        reg   [31:0] r;
        begin
            r = v;
            if (s[0]) r = {r[30:0], r[31]};
            if (s[1]) r = {r[29:0], r[31:30]};
            if (s[2]) r = {r[27:0], r[31:28]};
            if (s[3]) r = {r[23:0], r[31:24]};
            if (s[4]) r = {r[15:0], r[31:16]};
            rotl32 = r;
        end
    endfunction

    // low n bits set, n = 0..32
    function [31:0] lomask;
        input [5:0] n;
        integer i;
        begin
            for (i = 0; i < 32; i = i + 1) lomask[i] = (i < n);
        end
    endfunction

    function [31:0] rev32;
        input [31:0] v;
        integer i;
        begin
            for (i = 0; i < 32; i = i + 1) rev32[i] = v[31 - i];
        end
    endfunction

    // ------------------------------------------------------------------ config words
    // only the bits isa.yaml uses are stored (KC_<WORD>_BITS = highest field bit + 1)
    localparam integer C0W = KC_CFG0_BITS, C1W = KC_CFG1_BITS, C2W = KC_CFG2_BITS, C3W = KC_CFG3_BITS;
    reg [C0W-1:0] cfg0_q;
    reg [C1W-1:0] cfg1_q;
    reg [C2W-1:0] cfg2_q;
    reg [C3W-1:0] cfg3_q;

    wire [4:0]  c_in_base     = cfg0_q[KC_CFG0_IN_BASE_MSB:KC_CFG0_IN_BASE_LSB];
    wire [4:0]  c_out_base    = cfg0_q[KC_CFG0_OUT_BASE_MSB:KC_CFG0_OUT_BASE_LSB];
    wire [4:0]  c_out_count   = cfg0_q[KC_CFG0_OUT_COUNT_MSB:KC_CFG0_OUT_COUNT_LSB];
    wire [4:0]  c_set_base    = cfg0_q[KC_CFG0_SET_BASE_MSB:KC_CFG0_SET_BASE_LSB];
    wire [2:0]  c_set_count   = cfg0_q[KC_CFG0_SET_COUNT_MSB:KC_CFG0_SET_COUNT_LSB];
    wire [4:0]  c_side_base   = cfg0_q[KC_CFG0_SIDE_BASE_MSB:KC_CFG0_SIDE_BASE_LSB];
    wire [2:0]  c_side_count  = cfg0_q[KC_CFG0_SIDE_COUNT_MSB:KC_CFG0_SIDE_COUNT_LSB];
    wire        c_side_pindir = cfg0_q[KC_CFG0_SIDE_PINDIR_MSB];
    wire        c_in_right    = cfg1_q[KC_CFG1_IN_SHIFT_RIGHT_MSB];
    wire        c_out_right   = cfg1_q[KC_CFG1_OUT_SHIFT_RIGHT_MSB];
    wire        c_autopush    = cfg1_q[KC_CFG1_AUTOPUSH_MSB];
    wire        c_autopull    = cfg1_q[KC_CFG1_AUTOPULL_MSB];
    wire [4:0]  c_push_thresh = cfg1_q[KC_CFG1_PUSH_THRESH_MSB:KC_CFG1_PUSH_THRESH_LSB];
    wire [4:0]  c_pull_thresh = cfg1_q[KC_CFG1_PULL_THRESH_MSB:KC_CFG1_PULL_THRESH_LSB];
    wire [5:0]  c_wrap_bottom = cfg1_q[KC_CFG1_WRAP_BOTTOM_MSB:KC_CFG1_WRAP_BOTTOM_LSB];
    wire [5:0]  c_wrap_top    = cfg1_q[KC_CFG1_WRAP_TOP_MSB:KC_CFG1_WRAP_TOP_LSB];
    wire        c_enable      = cfg1_q[KC_CFG1_ENABLE_MSB];
    wire [15:0] c_clkdiv      = cfg2_q[KC_CFG2_CLKDIV_MSB:KC_CFG2_CLKDIV_LSB];
    wire [4:0]  c_line_in     = cfg3_q[KC_CFG3_LINE_IN_MSB:KC_CFG3_LINE_IN_LSB];
    wire [4:0]  c_line_out    = cfg3_q[KC_CFG3_LINE_OUT_MSB:KC_CFG3_LINE_OUT_LSB];
    wire [4:0]  c_line_comp   = cfg3_q[KC_CFG3_LINE_COMP_MSB:KC_CFG3_LINE_COMP_LSB];
    wire        c_line_comp_en = cfg3_q[KC_CFG3_LINE_COMP_EN_MSB];
    assign od_mask = cfg2_q[KC_CFG2_OD_MASK_MSB:KC_CFG2_OD_MASK_LSB];

    wire [5:0] push_th = {c_push_thresh == 5'd0, c_push_thresh};   // 0 encodes 32
    wire [5:0] pull_th = {c_pull_thresh == 5'd0, c_pull_thresh};

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cfg0_q <= {C0W{1'b0}};
            cfg1_q <= {C1W{1'b0}};
            cfg2_q <= {C2W{1'b0}};
            cfg3_q <= {C3W{1'b0}};
        end else if (wr_en && wr_addr[6]) begin
            case (wr_addr[5:0])
                6'd0: cfg0_q <= wr_data[C0W-1:0];
                6'd1: cfg1_q <= wr_data[C1W-1:0];
                6'd2: cfg2_q <= wr_data[C2W-1:0];
                6'd3: cfg3_q <= wr_data[C3W-1:0];
                default: ;
            endcase
        end
    end

    // ------------------------------------------------------------------ architectural state
    reg [5:0]  pc_q;
    reg [31:0] x_q, y_q, isr_q, osr_q, t_q, p_q;
    reg [5:0]  isr_cnt_q, osr_cnt_q;
    reg        lt_q, eq_q, to_q;
    reg [5:0]  ret_q;
    reg [4:0]  delay_q;
    reg [15:0] div_cnt_q;
    reg        issued_q, halted_q;

    reg [127:0] txf_q;   // entry 0 (bits 31:0) is the head
    reg [2:0]   txf_cnt;
    reg [127:0] rxf_q;
    reg [2:0]   rxf_cnt;

    assign halted = halted_q;
    assign pc     = pc_q;

    wire        txf_empty = (txf_cnt == 3'd0);
    wire [31:0] txf_head  = txf_q[31:0];
    wire        rxf_full  = (rxf_cnt == 3'd4);     // start-of-clock count (host pop frees space next clock)
    assign txf_full   = (txf_cnt == 3'd4);
    assign txf_afull  = (txf_cnt >= 3'd3);
    assign rxf_empty  = (rxf_cnt == 3'd0);
    assign host_rdata = rxf_q[31:0];

    // ------------------------------------------------------------------ program memory
    // The read port is addressed by pc_oh, a one-hot copy of pc_q kept in its own flops (pc_oh == 1 << pc_q
    // at all times: both load the same next value, see "state update"). The 6->64 row decode then sits at the
    // end of the clock, after the next-PC mux, instead of at the start of every path through the fetched word.
    (* fsm_encoding = "none" *) reg [KISA_IMEM_DEPTH-1:0] pc_oh;
    wire [31:0] ins;
    // Write interlock: program memory accepts loader writes only while the engine is disabled (cfg1.enable
    // = 0). The host always stops an engine before writing its program (docs/loader-protocol.md section 6),
    // so this never drops a write the protocol makes. It guarantees that a latch row is never written while
    // the engine can fetch it, so the latch D->Q (write-through) arcs are not functional paths and sign-off
    // may disable them (src/kairos_signoff.sdc). c_enable is a cfg1 flop bit, so the gate is off the
    // critical path. Writes to the engine's cfg words (wr_addr[6] = 1) are not affected.
    wire imem_we = wr_en && !wr_addr[6] && !c_enable;
    kairos_imem #(.LATCH(IMEM_LATCH), .DEPTH(KISA_IMEM_DEPTH)) u_imem (
        .clk(clk), .rst_n(rst_n),
        .we(imem_we), .waddr(wr_addr[5:0]), .wdata(wr_data),
        .rsel(pc_oh), .rdata(ins)
    );

    // ------------------------------------------------------------------ decode
    wire [4:0] op      = ins[KF_OPCODE_MSB:KF_OPCODE_LSB];
    wire       f_side_en = ins[KF_SIDE_EN_MSB];
    wire [3:0] f_side  = ins[KF_SIDE_MSB:KF_SIDE_LSB];
    wire [4:0] f_delay = ins[KF_DELAY_MSB:KF_DELAY_LSB];

    wire is_jmp   = (op == KOP_JMP);
    wire is_call  = (op == KOP_CALL);
    wire is_ret   = (op == KOP_RET);
    wire is_wait  = (op == KOP_WAIT);
    wire is_waitt = (op == KOP_WAITT);
    wire is_in    = (op == KOP_IN);
    wire is_out   = (op == KOP_OUT);
    wire is_push  = (op == KOP_PUSH);
    wire is_pull  = (op == KOP_PULL);
    wire is_mov   = (op == KOP_MOV);
    wire is_set   = (op == KOP_SET);
    wire is_alu   = (op == KOP_ALU);
    wire is_alui  = (op == KOP_ALUI);
    wire is_irq   = (op == KOP_IRQ);
    wire is_cfg   = (op == KOP_CFG);
    wire is_brk   = (op == KOP_BRK);
    wire is_aluany = is_alu | is_alui;
    // any opcode without an instruction halts the engine (model rule)
    wire is_undef  = !(is_jmp | is_call | is_ret | is_wait | is_waitt | is_in | is_out | is_push | is_pull |
                       is_mov | is_set | is_aluany | is_irq | is_cfg | is_brk);

    wire [4:0]  jcond   = ins[KF_JMP_COND_MSB:KF_JMP_COND_LSB];
    wire [4:0]  jidx    = ins[KF_JMP_IDX_MSB:KF_JMP_IDX_LSB];
    wire [5:0]  jaddr   = ins[KF_JMP_ADDR_MSB:KF_JMP_ADDR_LSB];
    wire [5:0]  caddr   = ins[KF_CALL_ADDR_MSB:KF_CALL_ADDR_LSB];
    wire [2:0]  wsrc    = ins[KF_WAIT_SRC_MSB:KF_WAIT_SRC_LSB];
    wire        wpol    = ins[KF_WAIT_POL_MSB];
    wire [4:0]  widx    = ins[KF_WAIT_IDX_MSB:KF_WAIT_IDX_LSB];
    wire        wto     = ins[KF_WAIT_TO_MSB];
    wire [2:0]  in_src  = ins[KF_IN_SRC_MSB:KF_IN_SRC_LSB];
    wire [2:0]  out_dst = ins[KF_OUT_DST_MSB:KF_OUT_DST_LSB];
    wire [4:0]  cnt_fld = is_in ? ins[KF_IN_COUNT_MSB:KF_IN_COUNT_LSB] : ins[KF_OUT_COUNT_MSB:KF_OUT_COUNT_LSB];
    wire        push_iffull  = ins[KF_PUSH_IFFULL_MSB];
    wire        push_block   = ins[KF_PUSH_BLOCK_MSB];
    wire        pull_ifempty = ins[KF_PULL_IFEMPTY_MSB];
    wire        pull_block   = ins[KF_PULL_BLOCK_MSB];
    wire [3:0]  mdst    = ins[KF_MOV_DST_MSB:KF_MOV_DST_LSB];
    wire [1:0]  mop     = ins[KF_MOV_OP_MSB:KF_MOV_OP_LSB];
    wire [3:0]  msrc    = ins[KF_MOV_SRC_MSB:KF_MOV_SRC_LSB];
    wire [1:0]  sdst    = ins[KF_SET_DST_MSB:KF_SET_DST_LSB];
    wire [14:0] simm    = ins[KF_SET_IMM_MSB:KF_SET_IMM_LSB];
    wire [2:0]  aop     = is_alu ? ins[KF_ALU_AOP_MSB:KF_ALU_AOP_LSB] : ins[KF_ALUI_AOP_MSB:KF_ALUI_AOP_LSB];
    wire        adst    = is_alu ? ins[KF_ALU_DST_MSB] : ins[KF_ALUI_DST_MSB];
    wire [1:0]  asrc    = ins[KF_ALU_SRC_MSB:KF_ALU_SRC_LSB];
    wire [12:0] aimm    = ins[KF_ALUI_IMM_MSB:KF_ALUI_IMM_LSB];
    wire [1:0]  irq_mode = ins[KF_IRQ_MODE_MSB:KF_IRQ_MODE_LSB];
    wire [2:0]  irq_idx  = ins[KF_IRQ_IDX_MSB:KF_IRQ_IDX_LSB];
    wire [4:0]  cfg_fld  = ins[KF_CFG_FIELD_MSB:KF_CFG_FIELD_LSB];
    wire [11:0] cfg_val  = ins[KF_CFG_VALUE_MSB:KF_CFG_VALUE_LSB];

    wire [5:0] n6 = {cnt_fld == 5'd0, cnt_fld};                     // IN/OUT bit count, 1..32

    // ------------------------------------------------------------------ sequencing
    wire [15:0] div_m1  = (c_clkdiv == 16'd0) ? 16'd0 : c_clkdiv - 16'd1;
    wire        active  = !soft_reset && !halted_q && c_enable;
    wire        div_hit = (div_cnt_q >= div_m1);
    wire        tick    = active && div_hit;
    wire        exec    = tick && (delay_q == 5'd0);
    wire        stall;
    // retire = exec && !stall drives only pc/delay (and the debug port). Register write enables use the
    // class-local form exec && is_<op> && !<op>_stall, which is equal because the is_<op> are one-hot.
    assign      retire  = exec && !stall;

    wire [5:0]  npc = (pc_q == c_wrap_top) ? c_wrap_bottom : pc_q + 6'd1;

    // ------------------------------------------------------------------ line unit
    wire [5:0]  line_tx_room, line_rx_count;
    wire        line_busy, line_tx_empty, line_drive, line_level, line_stuff_err;
    wire [31:0] line_rx_bits, line_crc;
    wire        line_rx_avail = (line_rx_count != 6'd0);

    // ------------------------------------------------------------------ operand muxes
    wire [31:0] pins_rot = rotl32(pin_in, 5'd0 - c_in_base);       // read_pins(in_base, 32)

    // bit positions from isa.yaml status_bits
    wire [31:0] status = ({31'd0, txf_empty}      << KS_TXF_EMPTY) | ({31'd0, rxf_full}      << KS_RXF_FULL) |
                         ({31'd0, line_busy}      << KS_LINE_BUSY) | ({31'd0, line_rx_avail} << KS_RX_AVAIL) |
                         ({31'd0, to_q}           << KS_TIMEOUT)   | ({31'd0, lt_q}          << KS_LT) |
                         ({31'd0, eq_q}           << KS_EQ)        | ({31'd0, line_stuff_err} << KS_STUFF_ERR) |
                         ({31'd0, line_tx_empty}  << KS_TX_EMPTY);

    reg [31:0] msrc_val;
    always @* begin
        case (msrc)
            KE_MOV_SRC_PINS[3:0]:   msrc_val = pins_rot;
            KE_MOV_SRC_X[3:0]:      msrc_val = x_q;
            KE_MOV_SRC_Y[3:0]:      msrc_val = y_q;
            KE_MOV_SRC_ISR[3:0]:    msrc_val = isr_q;
            KE_MOV_SRC_OSR[3:0]:    msrc_val = osr_q;
            KE_MOV_SRC_NOW[3:0]:    msrc_val = now;
            KE_MOV_SRC_T[3:0]:      msrc_val = t_q;
            KE_MOV_SRC_CRC[3:0]:    msrc_val = line_crc;
            KE_MOV_SRC_STATUS[3:0]: msrc_val = status;
            default:                msrc_val = 32'd0;   // null (and undefined encodings)
        endcase
    end
    wire [31:0] mv = (mop == KE_MOV_OP_INVERT[1:0])  ? ~msrc_val :
                     (mop == KE_MOV_OP_REVERSE[1:0]) ? rev32(msrc_val) : msrc_val;

    reg [31:0] in_src_val;
    always @* begin
        case (in_src)
            KE_IN_SRC_PINS[2:0]: in_src_val = pins_rot;
            KE_IN_SRC_X[2:0]:    in_src_val = x_q;
            KE_IN_SRC_Y[2:0]:    in_src_val = y_q;
            KE_IN_SRC_ISR[2:0]:  in_src_val = isr_q;
            KE_IN_SRC_OSR[2:0]:  in_src_val = osr_q;
            KE_IN_SRC_LINE[2:0]: in_src_val = line_rx_bits;
            default:             in_src_val = 32'd0;
        endcase
    end

    reg [31:0] alu_reg_val;
    always @* begin
        case (asrc)
            KE_ALU_REG_X[1:0]:   alu_reg_val = x_q;
            KE_ALU_REG_Y[1:0]:   alu_reg_val = y_q;
            KE_ALU_REG_ISR[1:0]: alu_reg_val = isr_q;
            default:             alu_reg_val = osr_q;
        endcase
    end
    wire [31:0] alu_b = is_alu ? alu_reg_val : {19'd0, aimm};

    // A operand: X or Y (ALU dst, JMP Y tests, WAIT timeout counter) or T (WAITT)
    wire jmp_uses_y = (jcond == KE_JMP_COND_Y_ZERO[4:0]) || (jcond == KE_JMP_COND_Y_DEC[4:0]);
    wire sel_y = is_aluany ? adst : is_jmp ? jmp_uses_y : is_wait;
    wire [31:0] opa = is_waitt ? t_q : sel_y ? y_q : x_q;
    // Zero/equal tests on the registers themselves (they do not wait for decode); decode only picks one.
    wire        x_zero = (x_q == 32'd0);
    wire        y_zero = (y_q == 32'd0);
    wire        t_zero = (t_q == 32'd0);
    wire        x_eq_y = (x_q == y_q);                              // JMP X!=Y: opa is X there
    wire        opa_zero = is_waitt ? t_zero : sel_y ? y_zero : x_zero;
    wire        eq_ab = (opa == alu_b);                              // CMP EQ (JMP X!=Y uses x_eq_y)

    // Adders. The ALU adder (ADD/SUB/CMP) needs the fetched word. X-1 / Y-1 (JMP X--/Y--, WAIT timeout)
    // and T+P (WAITT) depend on registers only, so they have their own adders that start at the clock edge.
    wire        add_mode = (aop == KE_ALU_OP_ADD[2:0]);
    wire [32:0] sum      = {1'b0, opa} + {1'b0, add_mode ? alu_b : ~alu_b} + {32'd0, !add_mode};   // ALU only
    wire        alu_lt   = !sum[32];                                 // borrow of opa - alu_b
    wire [31:0] x_m1     = x_q - 32'd1;
    wire [31:0] y_m1     = y_q - 32'd1;
    wire [31:0] t_plus_p = t_q + p_q;

    // deadline test: (NOW - T) as signed >= 0 (only the borrow chain survives synthesis)
    // Only bit 31 is used; the sum bits below it are pruned by synthesis, leaving the borrow chain.
    /* verilator lint_off UNUSEDSIGNAL */
    wire [31:0] dl_diff  = now - t_q;
    /* verilator lint_on UNUSEDSIGNAL */
    wire        waitt_go = !dl_diff[31];

    // the shared rotator
    wire        ap_due   = c_autopull && (osr_cnt_q >= pull_th);    // OUT autopull refill due
    wire [31:0] osr_src  = ap_due ? txf_head : osr_q;
    wire [5:0]  osr_cnt_src = ap_due ? 6'd0 : osr_cnt_q;
    wire        in_line  = (in_src == KE_IN_SRC_LINE[2:0]);
    wire        in_rev   = in_line && !c_in_right;                   // IN LINE, shift left: run right on rev(ISR)
    wire [5:0]  sh_amt   = (is_in || is_out) ? n6 : {1'b0, alu_b[4:0]};
    wire        sh_right = is_in ? (c_in_right || in_line) : is_out ? c_out_right
                                 : (aop == KE_ALU_OP_SHR[2:0]);
    wire [31:0] sh_m     = lomask(sh_amt);
    wire [31:0] sh_d     = is_in ? (in_src_val & sh_m) : 32'd0;
    wire [31:0] sh_a     = is_in ? (in_rev ? rev32(isr_q) : isr_q) : is_out ? osr_src : opa;
    wire [31:0] rot_in   = sh_right ? ((sh_a & ~sh_m) | sh_d) : sh_a;
    wire [31:0] rot_out  = rotl32(rot_in, sh_right ? (5'd0 - sh_amt[4:0]) : sh_amt[4:0]);
    wire [31:0] sh_res   = sh_right ? rot_out : ((rot_out & ~sh_m) | sh_d);
    wire [31:0] out_data = c_out_right ? (osr_src & sh_m) : (rot_out & sh_m);
    wire [31:0] in_isr   = in_rev ? rev32(sh_res) : sh_res;

    reg [31:0] alu_res;
    always @* begin
        case (aop)
            KE_ALU_OP_ADD[2:0], KE_ALU_OP_SUB[2:0]: alu_res = sum[31:0];
            KE_ALU_OP_AND[2:0]: alu_res = opa & alu_b;
            KE_ALU_OP_OR[2:0]:  alu_res = opa | alu_b;
            KE_ALU_OP_XOR[2:0]: alu_res = opa ^ alu_b;
            KE_ALU_OP_SHL[2:0], KE_ALU_OP_SHR[2:0]: alu_res = sh_res;
            default: alu_res = opa;   // CMP: flags only
        endcase
    end
    wire alu_cmp = (aop == KE_ALU_OP_CMP[2:0]);

    // ------------------------------------------------------------------ per-instruction conditions
    // JMP
    reg jtake;
    always @* begin
        case (jcond)
            KE_JMP_COND_ALWAYS[4:0]:        jtake = 1'b1;
            KE_JMP_COND_X_ZERO[4:0]:        jtake = opa_zero;
            KE_JMP_COND_X_DEC[4:0]:         jtake = !opa_zero;
            KE_JMP_COND_Y_ZERO[4:0]:        jtake = opa_zero;
            KE_JMP_COND_Y_DEC[4:0]:         jtake = !opa_zero;
            KE_JMP_COND_X_NE_Y[4:0]:        jtake = !x_eq_y;
            KE_JMP_COND_PIN[4:0]:           jtake = pin_in[jidx];
            KE_JMP_COND_NPIN[4:0]:          jtake = !pin_in[jidx];
            KE_JMP_COND_OSR_NOT_EMPTY[4:0]: jtake = (osr_cnt_q < pull_th);
            KE_JMP_COND_LT[4:0]:            jtake = lt_q;
            KE_JMP_COND_EQ[4:0]:            jtake = eq_q;
            KE_JMP_COND_NE[4:0]:            jtake = !eq_q;
            KE_JMP_COND_TIMEOUT[4:0]:       jtake = to_q;
            KE_JMP_COND_LINE_BUSY[4:0]:     jtake = line_busy;
            KE_JMP_COND_RX_AVAIL[4:0]:      jtake = line_rx_avail;
            KE_JMP_COND_FIFO_AVAIL[4:0]:    jtake = !txf_empty;
            default:                        jtake = 1'b0;
        endcase
    end
    wire jmp_xdec = (jcond == KE_JMP_COND_X_DEC[4:0]);
    wire jmp_ydec = (jcond == KE_JMP_COND_Y_DEC[4:0]);

    // WAIT
    wire w_irq  = (wsrc == KE_WAIT_SRC_IRQ[2:0]);
    wire w_cur  = pin_in[widx];
    wire w_prev = pin_prev[widx];
    reg  w_met;
    always @* begin
        case (wsrc)
            KE_WAIT_SRC_LEVEL[2:0]: w_met = (w_cur == wpol);
            KE_WAIT_SRC_RISE[2:0]:  w_met = w_cur && !w_prev;
            KE_WAIT_SRC_FALL[2:0]:  w_met = !w_cur && w_prev;
            KE_WAIT_SRC_EDGE[2:0]:  w_met = (w_cur != w_prev);
            KE_WAIT_SRC_IRQ[2:0]:   w_met = (irq_in[widx[2:0]] == wpol);
            default:                w_met = 1'b0;
        endcase
    end
    wire w_timeout  = !w_met && wto && opa_zero;                     // opa = Y
    wire wait_stall = !w_met && !(wto && opa_zero);

    // IN
    wire [6:0] in_cnt_sum = {1'b0, isr_cnt_q} + {1'b0, n6};
    wire [5:0] in_cnt_new = (in_cnt_sum > 7'd32) ? 6'd32 : in_cnt_sum[5:0];
    // in_cnt_new >= push_th  <=>  isr_cnt_q + n6 >= push_th (push_th <= 32, so saturation cannot matter)
    //                        <=>  n6 >= push_th - isr_cnt_q; the difference comes from registers only.
    wire [6:0] in_room    = {1'b0, push_th} - {1'b0, isr_cnt_q};
    wire       in_ap      = c_autopush && (in_room[6] || ({1'b0, n6} >= in_room));
    wire       in_stall   = (in_line && (line_rx_count < n6)) || (in_ap && rxf_full);

    // OUT
    wire [6:0] out_cnt_sum = {1'b0, osr_cnt_src} + {1'b0, n6};
    wire [5:0] out_cnt_new = (out_cnt_sum > 7'd32) ? 6'd32 : out_cnt_sum[5:0];
    wire       out_line    = (out_dst == KE_OUT_DST_LINE[2:0]);
    wire       out_stall   = (ap_due && txf_empty) || (out_line && (line_tx_room < n6));
    wire       out_refill  = ap_due && !txf_empty;                   // stays committed even if OUT LINE stalls

    // PUSH / PULL
    wire push_skip  = push_iffull && (isr_cnt_q < push_th);
    wire push_stall = !push_skip && rxf_full && push_block;
    wire pull_skip  = pull_ifempty && (osr_cnt_q < pull_th);
    wire pull_stall = !pull_skip && txf_empty && pull_block;

    // MOV
    wire mov_stall = (mdst == KE_MOV_DST_PEER[3:0]) && !peer_room;

    // IRQ
    wire irq_setwait = (irq_mode == KE_IRQ_MODE_SETWAIT[1:0]);
    wire irq_stall   = irq_setwait && (!issued_q || irq_in[irq_idx]);

    // flat AND-OR (the is_<op> are one-hot, so this equals the old priority chain)
    assign stall = (is_wait && wait_stall) || (is_waitt && !waitt_go) || (is_in && in_stall) ||
                   (is_out && out_stall) || (is_push && push_stall) || (is_pull && pull_stall) ||
                   (is_mov && mov_stall) || (is_irq && irq_stall) || is_brk || is_undef;

    // class-local retire: exec && is_<op> && !<op>_stall == retire && is_<op>
    wire r_jmp   = exec && is_jmp;                     // JMP, CALL, RET, SET, ALU, CFG never stall
    wire r_call  = exec && is_call;
    wire r_set   = exec && is_set;
    wire r_cfg   = exec && is_cfg;
    wire r_aluop = exec && is_aluany;
    wire r_wait  = exec && is_wait && !wait_stall;
    wire r_waitt = exec && is_waitt && waitt_go;
    wire r_in    = exec && is_in && !in_stall;
    wire r_out   = exec && is_out && !out_stall;
    wire r_push  = exec && is_push && !push_stall;
    wire r_pull  = exec && is_pull && !pull_stall;
    wire r_mov   = exec && is_mov && !mov_stall;
    wire r_irq   = exec && is_irq && !irq_stall;

    // ------------------------------------------------------------------ next PC
    reg [5:0] pc_tgt;
    always @* begin
        pc_tgt = npc;
        if (is_jmp && jtake) pc_tgt = jaddr;
        if (is_call) pc_tgt = caddr;
        if (is_ret)  pc_tgt = ret_q;
        if (is_out && out_dst == KE_OUT_DST_PC[2:0]) pc_tgt = out_data[5:0];
        if (is_mov && mdst == KE_MOV_DST_PC[3:0])    pc_tgt = mv[5:0];
    end

    // ------------------------------------------------------------------ register write enables
    wire r_alu  = r_aluop && !alu_cmp;

    wire x_we = (r_jmp && jmp_xdec) || (r_out && out_dst == KE_OUT_DST_X[2:0]) ||
                (r_set && sdst == KE_SET_DST_X[1:0]) || (r_mov && mdst == KE_MOV_DST_X[3:0]) ||
                (r_alu && !adst);
    wire [31:0] x_d = is_jmp ? x_m1 : is_out ? out_data : is_set ? {17'd0, simm} :
                      is_mov ? mv : alu_res;

    wire y_dec_wait = exec && is_wait && wait_stall && wto;           // Y counts down while stalled
    wire y_we = (r_jmp && jmp_ydec) || (r_out && out_dst == KE_OUT_DST_Y[2:0]) ||
                (r_set && sdst == KE_SET_DST_Y[1:0]) || (r_mov && mdst == KE_MOV_DST_Y[3:0]) ||
                (r_alu && adst) || y_dec_wait;
    wire [31:0] y_d = (is_jmp || is_wait) ? y_m1 : is_out ? out_data : is_set ? {17'd0, simm} :
                      is_mov ? mv : alu_res;

    wire rxf_push = (r_in && in_ap) || (r_push && !push_skip && !rxf_full);
    wire [31:0] rxf_wdata = is_in ? in_isr : isr_q;
    wire txf_pop  = (exec && is_out && out_refill) || (r_pull && !pull_skip && !txf_empty);

    // ISR / OSR / T: one enable each, data selected by decode only (the opcodes are exclusive)
    wire        isr_we = r_in || (r_out && out_dst == KE_OUT_DST_ISR[2:0]) || (r_push && !push_skip) ||
                         (r_mov && mdst == KE_MOV_DST_ISR[3:0]);
    wire [31:0] isr_d  = is_in ? (in_ap ? 32'd0 : in_isr) : is_out ? out_data : is_push ? 32'd0 : mv;
    wire [5:0]  isr_cnt_d = is_in ? (in_ap ? 6'd0 : in_cnt_new) : is_out ? n6 : 6'd0;

    // OUT writes OSR when it retires, or (autopull refill) when it stalls with a refill
    wire        osr_we = (exec && is_out && (out_stall ? out_refill : 1'b1)) || (r_pull && !pull_skip) ||
                         (r_mov && mdst == KE_MOV_DST_OSR[3:0]);
    wire [31:0] osr_d  = is_out ? (out_stall ? txf_head : sh_res) : is_pull ? (txf_empty ? x_q : txf_head) : mv;
    wire [5:0]  osr_cnt_d = (is_out && !out_stall) ? out_cnt_new : 6'd0;

    wire        t_we = (r_mov && mdst == KE_MOV_DST_T[3:0]) || r_waitt;
    wire [31:0] t_d  = is_waitt ? t_plus_p : mv;

    // next PC (pc_oh = one-hot of the same value)
    wire [5:0]  pc_next = retire ? pc_tgt : pc_q;
    reg  [KISA_IMEM_DEPTH-1:0] pc_oh_next;
    integer     pr;
    always @* begin
        for (pr = 0; pr < KISA_IMEM_DEPTH; pr = pr + 1) pc_oh_next[pr] = (pc_next == pr[5:0]);
    end
    localparam [KISA_IMEM_DEPTH-1:0] PC_OH_RESET = {{(KISA_IMEM_DEPTH-1){1'b0}}, 1'b1};   // pc 0

    // ------------------------------------------------------------------ state update
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            pc_q <= 6'd0;  x_q <= 32'd0;  y_q <= 32'd0;  isr_q <= 32'd0;  osr_q <= 32'd0;
            isr_cnt_q <= 6'd0;  osr_cnt_q <= 6'd32;  t_q <= 32'd0;  p_q <= 32'd0;
            lt_q <= 1'b0;  eq_q <= 1'b0;  to_q <= 1'b0;  ret_q <= 6'd0;  delay_q <= 5'd0;
            div_cnt_q <= 16'd0;  issued_q <= 1'b0;  halted_q <= 1'b0;  pc_oh <= PC_OH_RESET;
        end else if (soft_reset) begin   // synchronous: same values as power-on
            pc_q <= 6'd0;  x_q <= 32'd0;  y_q <= 32'd0;  isr_q <= 32'd0;  osr_q <= 32'd0;
            isr_cnt_q <= 6'd0;  osr_cnt_q <= 6'd32;  t_q <= 32'd0;  p_q <= 32'd0;
            lt_q <= 1'b0;  eq_q <= 1'b0;  to_q <= 1'b0;  ret_q <= 6'd0;  delay_q <= 5'd0;
            div_cnt_q <= 16'd0;  issued_q <= 1'b0;  halted_q <= 1'b0;  pc_oh <= PC_OH_RESET;
        end else begin
            if (active) div_cnt_q <= div_hit ? 16'd0 : div_cnt_q + 16'd1;
            if (tick && delay_q != 5'd0) delay_q <= delay_q - 5'd1;
            if (exec) begin
                if (!is_undef) issued_q <= stall;      // model: an unused opcode halts before `issued` is set
                if (is_brk || is_undef) halted_q <= 1'b1;
            end
            pc_q  <= pc_next;
            pc_oh <= pc_oh_next;
            if (retire) delay_q <= f_delay;
            if (x_we) x_q <= x_d;
            if (y_we) y_q <= y_d;

            if (isr_we) begin
                isr_q <= isr_d;  isr_cnt_q <= isr_cnt_d;
            end
            if (osr_we) begin
                osr_q <= osr_d;  osr_cnt_q <= osr_cnt_d;
            end

            // T, P, flags, return register
            if (t_we) t_q <= t_d;
            if (r_mov && mdst == KE_MOV_DST_P[3:0]) p_q <= mv;
            if (r_aluop && alu_cmp) begin
                lt_q <= alu_lt;  eq_q <= eq_ab;
            end
            if (r_wait) to_q <= w_timeout;
            if (r_call) ret_q <= npc;
        end
    end

    // ------------------------------------------------------------------ FIFOs (shift-register, head at entry 0)
    // TX FIFO: pushes are judged against the start-of-clock count (host first, then peer) and land at the
    // end of the clock; the engine pops inside the clock.
    wire       host_acc = host_push && (txf_cnt < 3'd4);
    wire       peer_acc = peer_in_push && (({1'b0, txf_cnt} + {3'd0, host_acc}) < 4'd4);
    wire [2:0] txf_base = txf_cnt - {2'd0, txf_pop};
    wire [2:0] txf_pidx = txf_base + {2'd0, host_acc};
    reg [127:0] txf_n;
    integer k;
    always @* begin
        txf_n = txf_pop ? {32'd0, txf_q[127:32]} : txf_q;
        for (k = 0; k < 4; k = k + 1) begin
            if (host_acc && txf_base == k[2:0]) txf_n[32*k +: 32] = host_wdata;
            if (peer_acc && txf_pidx == k[2:0]) txf_n[32*k +: 32] = peer_in_data;
        end
    end

    // RX FIFO: the engine pushes (room judged at the start of the clock), the host pops (head removed at the end).
    wire       hpop_acc = host_pop && !rxf_empty;
    wire [2:0] rxf_base = rxf_cnt - {2'd0, hpop_acc};
    reg [127:0] rxf_n;
    integer j;
    always @* begin
        rxf_n = hpop_acc ? {32'd0, rxf_q[127:32]} : rxf_q;
        for (j = 0; j < 4; j = j + 1)
            if (rxf_push && rxf_base == j[2:0]) rxf_n[32*j +: 32] = rxf_wdata;
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            txf_q <= 128'd0;  txf_cnt <= 3'd0;
            rxf_q <= 128'd0;  rxf_cnt <= 3'd0;
        end else if (soft_reset) begin
            txf_cnt <= 3'd0;
            rxf_cnt <= 3'd0;
        end else begin
            txf_q   <= txf_n;
            txf_cnt <= txf_base + {2'd0, host_acc} + {2'd0, peer_acc};
            rxf_q   <= rxf_n;
            rxf_cnt <= rxf_base + {2'd0, rxf_push};
        end
    end

    // ------------------------------------------------------------------ peer, IRQ, line hookup
    assign peer_push  = r_mov && (mdst == KE_MOV_DST_PEER[3:0]);
    assign peer_wdata = mv;

    wire irq_do_set = exec && is_irq && ((irq_mode == KE_IRQ_MODE_SET[1:0]) || (irq_setwait && !issued_q));
    wire irq_do_clr = r_irq && (irq_mode == KE_IRQ_MODE_CLEAR[1:0]);
    wire wait_clr   = r_wait && w_irq && wpol && w_met;
    assign irq_set = irq_do_set ? (8'd1 << irq_idx) : 8'd0;
    assign irq_clr = irq_do_clr ? (8'd1 << irq_idx) : wait_clr ? (8'd1 << widx[2:0]) : 8'd0;

    kairos_line u_line (
        .clk(clk), .rst_n(rst_n), .soft_reset(soft_reset),
        .cfg_we(r_cfg), .cfg_field(cfg_fld), .cfg_value(cfg_val),
        .tx_push(r_out && out_line), .tx_n(n6), .tx_bits(c_out_right ? osr_src : rev32(osr_src)),
        .tx_room(line_tx_room), .busy(line_busy), .tx_empty(line_tx_empty),
        .rx_pop(r_in && in_line), .rx_n(n6), .rx_bits(line_rx_bits), .rx_count(line_rx_count),
        .line_in(pin_in[c_line_in]), .line_drive(line_drive), .line_level(line_level),
        .crc(line_crc), .crc_we(r_mov && (mdst == KE_MOV_DST_CRC[3:0])), .crc_wdata(mv),
        .stuff_err(line_stuff_err)
    );

    // ------------------------------------------------------------------ pin writes
    // OUT/MOV/SET (priority 1)
    wire op_out_p = is_out && (out_dst == KE_OUT_DST_PINS[2:0] || out_dst == KE_OUT_DST_PINDIRS[2:0]);
    wire op_mov_p = is_mov && (mdst == KE_MOV_DST_PINS[3:0] || mdst == KE_MOV_DST_PINDIRS[3:0]);
    wire op_set_p = is_set && (sdst == KE_SET_DST_PINS[1:0] || sdst == KE_SET_DST_PINDIRS[1:0]);
    wire op_isdir = (is_out && out_dst == KE_OUT_DST_PINDIRS[2:0]) || (is_mov && mdst == KE_MOV_DST_PINDIRS[3:0]) ||
                    (is_set && sdst == KE_SET_DST_PINDIRS[1:0]);
    wire        op_w   = (r_out && op_out_p) || (r_mov && op_mov_p) || (r_set && op_set_p);
    wire [4:0]  op_base = is_set ? c_set_base : c_out_base;
    wire [31:0] op_m   = lomask(is_set ? {3'd0, c_set_count} : {1'b0, c_out_count});
    wire [31:0] op_val = is_out ? out_data : is_mov ? mv : {17'd0, simm};
    wire [31:0] op_we  = op_w ? rotl32(op_m, op_base) : 32'd0;
    wire [31:0] op_wv  = rotl32(op_val & op_m, op_base);

    // side-set (priority 2): applied on every tick the instruction is issued, even if it stalls
    wire [31:0] sd_m   = lomask({3'd0, c_side_count});
    wire [31:0] sd_we  = (exec && f_side_en && !is_undef) ? rotl32(sd_m, c_side_base) : 32'd0;
    wire [31:0] sd_wv  = rotl32({28'd0, f_side} & sd_m, c_side_base);

    // line TX (priority 3); with line_comp_en the complement also goes to line_comp (line_out wins a clash)
    wire [31:0] ln_om  = 32'd1 << c_line_out;
    wire [31:0] ln_cm  = c_line_comp_en ? (32'd1 << c_line_comp) & ~ln_om : 32'd0;
    wire [31:0] ln_we  = line_drive ? (ln_om | ln_cm) : 32'd0;
    wire [31:0] ln_wv  = (ln_om & {32{line_level}}) | (ln_cm & {32{~line_level}});

    wire [31:0] sv_we = c_side_pindir ? 32'd0 : sd_we;
    wire [31:0] sd_dwe = c_side_pindir ? sd_we : 32'd0;
    wire [31:0] ov_we = op_isdir ? 32'd0 : op_we;
    wire [31:0] od_we = op_isdir ? op_we : 32'd0;

    assign pin_we = ln_we | sv_we | ov_we;
    assign pin_wv = (ln_we & ln_wv) | (~ln_we & sv_we & sd_wv) | (~ln_we & ~sv_we & op_wv);
    assign dir_we = sd_dwe | od_we;
    assign dir_wv = (sd_dwe & sd_wv) | (~sd_dwe & op_wv);
endmodule
