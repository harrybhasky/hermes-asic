/*
 * Copyright (c) 2026 Hari Bhaskaran
 * SPDX-License-Identifier: Apache-2.0
 *
 * kairos_loader: UART packet loader for the Kairos protocol engines.
 *
 * 8N1 UART at clk / CLKS_PER_BIT on `rx` (ui_in[3]) and `tx` (uo_out[4]).
 * The packet protocol is specified in docs/loader-protocol.md. In short:
 *
 *   host -> chip : A5  CMD  LEN  payload[LEN]  CRC16(hi) CRC16(lo)
 *   chip -> host : 5A  STAT RLEN payload[RLEN] CRC16(hi) CRC16(lo)
 *   CMD = {op[3:0], seq[1:0], eng[1:0]},  STAT = {code[3:0], op[3:0]}
 *   CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) over CMD..payload (STAT..payload).
 *
 * A packet is executed only after its CRC has been checked, so payload words are
 * buffered (up to BURST = 4 words). Stop-and-wait: bytes received while a response is
 * being prepared or sent are ignored.
 */

`default_nettype none
`include "kairos_isa_defs.vh"

module kairos_loader #(
    parameter integer CLKS_PER_BIT = 50,  // 25 MHz / 50 = 500 kbaud default
    parameter integer TO_BITS      = 17   // inter-byte timeout = 2^TO_BITS clocks (5.2 ms at 25 MHz)
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        rx,          // ui_in[3], raw (synchronized here)
    output wire        tx,          // uo_out[4], idle high
    // kairos_core loader-side bus
    output wire [1:0]  eng,
    output wire        wr_en,
    output wire [`KISA_WADDR_W-1:0] wr_addr,   // 0..depth-1 = imem, depth.. = cfg0..cfg3
    output wire [31:0] wr_data,
    output wire        soft_reset,
    output wire        host_push,
    output wire [31:0] host_wdata,
    input  wire        txf_full,
    output wire        host_pop,
    input  wire [31:0] host_rdata,
    input  wire        rxf_empty,
    input  wire [3:0]  halted
);

  // Only KISA_VERSION and the write-bus map are used; the rest of the shared header is intentionally unused here.
  /* verilator lint_off UNUSEDPARAM */
`include "kairos_isa.vh"
  /* verilator lint_on UNUSEDPARAM */

  // ------------------------------------------------------------------ constants
  localparam [7:0] SYNC_REQ   = 8'hA5;
  localparam [7:0] SYNC_RSP   = 8'h5A;
  localparam [7:0] PROTO_VER  = 8'h01;
  localparam [3:0] BURST      = 4'd4;

  localparam [3:0] OP_STATUS  = 4'd0;
  localparam [3:0] OP_WRITE   = 4'd1;
  localparam [3:0] OP_READ    = 4'd2;
  localparam [3:0] OP_CTRL    = 4'd3;
  localparam [3:0] OP_PUSH    = 4'd4;
  localparam [3:0] OP_POP     = 4'd5;

  localparam [3:0] RC_OK      = 4'd0;
  localparam [3:0] RC_BADCRC  = 4'd1;
  localparam [3:0] RC_BADARG  = 4'd2;
  localparam [3:0] RC_FULL    = 4'd3;
  localparam [3:0] RC_EMPTY   = 4'd4;
  localparam [3:0] RC_UNSUP   = 4'd5;

  localparam integer CW   = (CLKS_PER_BIT < 4) ? 2 : $clog2(CLKS_PER_BIT);
  localparam integer  BIT_END_I  = CLKS_PER_BIT - 1;
  localparam integer  HALF_END_I = CLKS_PER_BIT / 2 - 1;
  localparam [CW-1:0] BIT_END  = BIT_END_I[CW-1:0];
  localparam [CW-1:0] HALF_END = HALF_END_I[CW-1:0];

  // CRC-16/CCITT-FALSE, one byte, MSB first
  function [15:0] crc16_byte;
    input [15:0] c;
    input [7:0]  d;
    integer i;
    reg [15:0] r;
    begin
      r = c ^ {d, 8'h00};
      for (i = 0; i < 8; i = i + 1)
        r = r[15] ? ({r[14:0], 1'b0} ^ 16'h1021) : {r[14:0], 1'b0};
      crc16_byte = r;
    end
  endfunction

  // ------------------------------------------------------------------ RX synchronizer
  reg [1:0] rx_sync;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) rx_sync <= 2'b11;
    else        rx_sync <= {rx_sync[0], rx};
  wire rxs = rx_sync[1];

  // ------------------------------------------------------------------ UART receiver
  localparam [1:0] R_IDLE = 2'd0, R_START = 2'd1, R_DATA = 2'd2, R_STOP = 2'd3;
  reg [1:0]    r_st;
  reg [CW-1:0] r_cnt;
  reg [2:0]    r_bit;
  reg [7:0]    r_sh;
  reg          rx_stb;    // one clock: r_sh holds a good byte
  reg          rx_ferr;   // one clock: framing error (stop bit low)

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      r_st <= R_IDLE; r_cnt <= {CW{1'b0}}; r_bit <= 3'd0; r_sh <= 8'h00;
      rx_stb <= 1'b0; rx_ferr <= 1'b0;
    end else begin
      rx_stb  <= 1'b0;
      rx_ferr <= 1'b0;
      r_cnt   <= r_cnt + 1'b1;
      case (r_st)
        R_IDLE: begin
          r_cnt <= {CW{1'b0}};
          if (!rxs) r_st <= R_START;
        end
        R_START: if (r_cnt == HALF_END) begin       // middle of the start bit
          r_cnt <= {CW{1'b0}};
          r_bit <= 3'd0;
          r_st  <= rxs ? R_IDLE : R_DATA;             // glitch: back to idle
        end
        R_DATA: if (r_cnt == BIT_END) begin
          r_cnt <= {CW{1'b0}};
          r_sh  <= {rxs, r_sh[7:1]};
          r_bit <= r_bit + 1'b1;
          if (r_bit == 3'd7) r_st <= R_STOP;
        end
        default: if (r_cnt == BIT_END) begin         // R_STOP: middle of the stop bit
          rx_stb  <= rxs;
          rx_ferr <= !rxs;
          r_st    <= R_IDLE;                          // resync on the next falling edge
        end
      endcase
    end
  end

  // ------------------------------------------------------------------ UART transmitter
  reg          t_busy;
  reg [CW-1:0] t_cnt;
  reg [3:0]    t_bit;
  reg [8:0]    t_sh;
  reg          t_out;
  wire         t_go;
  wire [7:0]   t_byte;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      t_busy <= 1'b0; t_cnt <= {CW{1'b0}}; t_bit <= 4'd0; t_sh <= 9'h1FF; t_out <= 1'b1;
    end else if (!t_busy) begin
      if (t_go) begin
        t_busy <= 1'b1;
        t_out  <= 1'b0;                               // start bit
        t_sh   <= {1'b1, t_byte};
        t_cnt  <= {CW{1'b0}};
        t_bit  <= 4'd0;
      end
    end else if (t_cnt == BIT_END) begin
      t_cnt <= {CW{1'b0}};
      t_bit <= t_bit + 1'b1;
      if (t_bit == 4'd9) begin
        t_busy <= 1'b0;                               // stop bit done
      end else begin
        t_out <= t_sh[0];
        t_sh  <= {1'b1, t_sh[8:1]};
      end
    end else begin
      t_cnt <= t_cnt + 1'b1;
    end
  end
  assign tx = t_out;

  // ------------------------------------------------------------------ packet engine
  localparam [2:0] P_HUNT = 3'd0, P_CMD = 3'd1, P_LEN = 3'd2, P_BODY = 3'd3,
                   P_EXEC = 3'd4, P_RESP = 3'd5;

  reg [2:0]   p_st;
  reg [7:0]   cmd;        // {op, seq, eng}
  reg [7:0]   last_cmd;   // last CRC-good command, for duplicate suppression (seq != 0)
  reg [4:0]   len;        // payload length, <= 17
  reg [4:0]   pidx;       // body byte index (payload then 2 CRC bytes)
  reg [7:0]   arg;        // payload byte 0 of WRITE/READ/CTRL/POP; WRITE: running address
  reg [127:0] buf_q;      // payload words / response words, little-endian bytes
  reg [15:0]  crc;
  reg [2:0]   k;          // words done in EXEC
  reg [3:0]   rcode;      // response code       } saved response of the last executed packet,
  reg [4:0]   rlen;       // response payload len } resent unchanged for a duplicate
  reg         nak_crc;    // this response is a BAD_CRC NAK (does not overwrite the saved response)
  reg [2:0]   rcnt;       // words pushed/popped (response payload byte 0)
  reg [4:0]   tidx;       // response byte index
  reg [TO_BITS-1:0] tmo;

  wire [3:0] op  = cmd[7:4];
  wire [7:0] rxb = r_sh;

  // header check (op from cmd, length = byte being received)
  reg len_ok;
  always @(*) begin
    case (op)
      OP_STATUS: len_ok = (rxb == 8'd0);
      OP_WRITE:  len_ok = (rxb == 8'd5) || (rxb == 8'd9) || (rxb == 8'd13) || (rxb == 8'd17);
      OP_READ,
      OP_CTRL,
      OP_POP:    len_ok = (rxb == 8'd1);
      OP_PUSH:   len_ok = (rxb == 8'd4) || (rxb == 8'd8) || (rxb == 8'd12) || (rxb == 8'd16);
      default:   len_ok = 1'b0;
    endcase
  end

  wire        body_last   = (pidx == len + 5'd1);
  wire        in_payload  = (pidx < len);
  wire        has_arg     = (op != OP_PUSH);
  wire [2:0]  nwords      = (op == OP_POP) ? arg[2:0] : len[4:2];
  wire        is_dup      = (cmd[3:2] != 2'b00) && (cmd == last_cmd);

  // argument check, evaluated when the last CRC byte arrives (arg is complete by then)
  wire [8:0]  wr_last     = {1'b0, arg} + {6'd0, nwords} - 9'd1;   // 9 bits: no wrap for addr >= 253
  localparam integer WR_LAST_MAX = KISA_IMEM_DEPTH + KISA_CFG_WORDS - 1;   // last cfg word (131)
  reg  [3:0]  pre_code;
  always @(*) begin
    case (op)
      OP_WRITE: pre_code = (wr_last > WR_LAST_MAX[8:0]) ? RC_BADARG : RC_OK;
      OP_POP:   pre_code = (arg == 8'd0 || arg > {4'd0, BURST}) ? RC_BADARG : RC_OK;
      OP_CTRL:  pre_code = (arg[7:1] != 7'd0) ? RC_BADARG : RC_OK;
      OP_READ:  pre_code = RC_UNSUP;   // no read port on the core bus (see protocol doc §9)
      default:  pre_code = RC_OK;
    endcase
  end

  // buffer views: 16 bytes / 4 words
  wire [7:0]  buf_b [0:15];
  wire [31:0] buf_w [0:3];
  genvar gi;
  generate
    for (gi = 0; gi < 16; gi = gi + 1) begin : g_bytes
      assign buf_b[gi] = buf_q[8*gi +: 8];
    end
    for (gi = 0; gi < 4; gi = gi + 1) begin : g_words
      assign buf_w[gi] = buf_q[32*gi +: 32];
    end
  endgenerate
  // payload bytes shift in from the top, so word k of an N-word burst sits at index (4 - N + k) mod 4
  wire [1:0]  cur_idx  = k[1:0] - nwords[1:0];
  // explicit binary mux trees (a plain array index synthesizes to a much larger shifter)
  wire [31:0] cur_word = cur_idx[1] ? (cur_idx[0] ? buf_w[3] : buf_w[2])
                                    : (cur_idx[0] ? buf_w[1] : buf_w[0]);
  wire        exec_wr   = (p_st == P_EXEC) && (op == OP_WRITE);
  wire        exec_push = (p_st == P_EXEC) && (op == OP_PUSH) && !txf_full;
  wire        exec_pop  = (p_st == P_EXEC) && (op == OP_POP) && !rxf_empty;
  wire        exec_last = (k == nwords - 3'd1);

  // response byte stream
  wire        cnt_first = (op == OP_PUSH) || (op == OP_POP);
  wire [3:0]  t_code    = nak_crc ? RC_BADCRC : rcode;
  wire [4:0]  t_len     = nak_crc ? 5'd0 : rlen;
  wire [4:0]  pay_idx   = tidx - 5'd3;
  // response words also shift in from the top: W words occupy bytes 16-4W .. 15 (W = 1 for STATUS)
  wire [1:0]  rsp_words = (op == OP_STATUS) ? 2'd1 : rcnt[1:0];
  wire [3:0]  buf_idx   = pay_idx[3:0] - {3'd0, cnt_first} - {rsp_words, 2'b00};
  wire [7:0]  m8a [0:7];
  wire [7:0]  m4a [0:3];
  wire [7:0]  m2a [0:1];
  generate
    for (gi = 0; gi < 8; gi = gi + 1) begin : g_m8
      assign m8a[gi] = buf_idx[0] ? buf_b[2*gi+1] : buf_b[2*gi];
    end
    for (gi = 0; gi < 4; gi = gi + 1) begin : g_m4
      assign m4a[gi] = buf_idx[1] ? m8a[2*gi+1] : m8a[2*gi];
    end
    for (gi = 0; gi < 2; gi = gi + 1) begin : g_m2
      assign m2a[gi] = buf_idx[2] ? m4a[2*gi+1] : m4a[2*gi];
    end
  endgenerate
  wire [7:0]  buf_rd = buf_idx[3] ? m2a[1] : m2a[0];
  reg  [7:0]  rsp_byte;
  always @(*) begin
    if (tidx == 5'd0)                   rsp_byte = SYNC_RSP;
    else if (tidx == 5'd1)              rsp_byte = {t_code, op};
    else if (tidx == 5'd2)              rsp_byte = {3'd0, t_len};
    else if (tidx == t_len + 5'd3)      rsp_byte = crc[15:8];
    else if (tidx == t_len + 5'd4)      rsp_byte = crc[7:0];
    else if (cnt_first && pay_idx == 5'd0) rsp_byte = {5'd0, rcnt};
    else                                rsp_byte = buf_rd;
  end
  // one CRC network, shared by the receive path (rxb) and the response path (rsp_byte)
  wire [7:0]  crc_in      = (p_st == P_RESP) ? rsp_byte : rxb;
  wire [15:0] crc_next    = crc16_byte(crc, crc_in);
  wire [15:0] crc_rx_next = crc_next;
  wire rsp_go   = (p_st == P_RESP) && !t_busy;
  wire rsp_last = (tidx == t_len + 5'd4);
  assign t_go   = rsp_go;
  assign t_byte = rsp_byte;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      p_st <= P_HUNT; cmd <= 8'h00; last_cmd <= 8'h00; len <= 5'd0; pidx <= 5'd0; arg <= 8'h00;
      crc <= 16'hFFFF; k <= 3'd0; rcode <= RC_OK; rlen <= 5'd0; rcnt <= 3'd0;
      tidx <= 5'd0; tmo <= {TO_BITS{1'b0}}; nak_crc <= 1'b0;
    end else begin
      // inter-byte timeout while inside a packet
      if (p_st == P_HUNT || rx_stb) tmo <= {TO_BITS{1'b0}};
      else                          tmo <= tmo + 1'b1;

      case (p_st)
        P_HUNT: if (rx_stb && rxb == SYNC_REQ) begin
          crc  <= 16'hFFFF;
          p_st <= P_CMD;
        end

        P_CMD: if (rx_stb) begin
          cmd  <= rxb;
          crc  <= crc_rx_next;
          p_st <= P_LEN;
        end

        P_LEN: if (rx_stb) begin
          crc  <= crc_rx_next;
          len  <= rxb[4:0];
          pidx <= 5'd0;
          p_st <= len_ok ? P_BODY : P_HUNT;
          if (len_ok && cmd != last_cmd) last_cmd <= 8'h00;  // not a retry: forget the last command
        end

        P_BODY: if (rx_stb) begin
          crc  <= crc_rx_next;
          pidx <= pidx + 1'b1;
          if (in_payload && has_arg && pidx == 5'd0) arg <= rxb;
          if (body_last) begin
            k       <= 3'd0;
            tidx    <= 5'd0;
            nak_crc <= (crc_rx_next != 16'h0000);
            if (crc_rx_next != 16'h0000) begin
              p_st  <= P_RESP;
            end else begin
              last_cmd <= cmd;
              if (is_dup) begin
                p_st <= P_RESP;                       // resend the saved response
              end else if (pre_code != RC_OK) begin
                rcode <= pre_code; rlen <= 5'd0;
                p_st  <= P_RESP;
              end else begin
                rcode <= RC_OK;
                rcnt  <= 3'd0;
                rlen  <= (op == OP_STATUS) ? 5'd4 : 5'd0;
                p_st  <= P_EXEC;
              end
            end
          end
        end

        P_EXEC: begin
          case (op)
            OP_WRITE: begin
              k   <= k + 1'b1;
              arg <= arg + 1'b1;
              if (exec_last) p_st <= P_RESP;
            end
            OP_PUSH: begin
              rlen <= 5'd1;
              if (txf_full) begin
                rcode <= RC_FULL; p_st <= P_RESP;
              end else begin
                k <= k + 1'b1; rcnt <= rcnt + 1'b1;
                if (exec_last) p_st <= P_RESP;
              end
            end
            OP_POP: begin
              rlen <= {rcnt, 2'b00} + 5'd1;
              if (rxf_empty) begin
                rcode <= RC_EMPTY; p_st <= P_RESP;
              end else begin
                k <= k + 1'b1; rcnt <= rcnt + 1'b1;
                rlen <= {rcnt + 3'd1, 2'b00} + 5'd1;
                if (exec_last) p_st <= P_RESP;
              end
            end
            OP_STATUS: begin
              p_st <= P_RESP;
            end
            default: p_st <= P_RESP;                  // OP_CTRL: soft_reset pulses this clock
          endcase
        end

        default: begin                                // P_RESP
          if (rsp_go) begin
            tidx <= tidx + 1'b1;
            if (tidx == 5'd0)      crc <= 16'hFFFF;
            else if (tidx < t_len + 5'd3) crc <= crc_next;
            if (rsp_last) p_st <= P_HUNT;             // last byte handed to the transmitter
          end
        end
      endcase

      // abort a partial packet on a framing error or a timeout
      if ((p_st == P_CMD || p_st == P_LEN || p_st == P_BODY) && (rx_ferr || (&tmo)))
        p_st <= P_HUNT;
    end
  end

  // ------------------------------------------------------------------ payload / response buffer
  // A shift register: received payload bytes shift in 8 bits at a time, popped/status words 32 at a time.
  wire        buf_rx_we  = (p_st == P_BODY) && rx_stb && in_payload && !(has_arg && pidx == 5'd0);
  wire        buf_pop_we = exec_pop;
  wire        buf_st_we  = (p_st == P_EXEC) && (op == OP_STATUS);
  wire [31:0] status_w   = {KISA_VERSION[7:0],
                            BURST, 1'b0 /* no readback */, 1'b0, txf_full, rxf_empty,
                            4'd0, halted,
                            PROTO_VER};
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n)          buf_q <= 128'd0;
    else if (buf_rx_we)  buf_q <= {rxb, buf_q[127:8]};
    else if (buf_pop_we) buf_q <= {host_rdata, buf_q[127:32]};
    else if (buf_st_we)  buf_q <= {status_w, buf_q[127:32]};
  end

  // ------------------------------------------------------------------ core bus
  assign eng        = cmd[1:0];
  assign wr_en      = exec_wr;
  assign wr_addr    = arg[KISA_WADDR_BITS-1:0];   // the write map must fit the 8-bit address byte
  assign wr_data    = cur_word;
  assign host_wdata = cur_word;
  assign host_push  = exec_push;
  assign host_pop   = exec_pop;
  assign soft_reset = (p_st == P_EXEC) && (op == OP_CTRL) && arg[0];

endmodule
