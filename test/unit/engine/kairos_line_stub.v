`default_nettype none
// Behavioural stand-in for kairos_line used by the engine unit tests: implements the contract ports with the
// behaviour of an unconfigured line unit (period 0): never busy, TX queue empty, full TX room, no RX bits, CRC 0, never drives.
// Engine tests that use this stub must not use OUT LINE, CFG or MOV CRC.
// The stub must carry the real module name so kairos_engine can instantiate it.
/* verilator lint_off DECLFILENAME */
module kairos_line (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        soft_reset,
    input  wire        cfg_we,
    input  wire [4:0]  cfg_field,
    input  wire [11:0] cfg_value,
    input  wire        tx_push,
    input  wire [5:0]  tx_n,
    input  wire [31:0] tx_bits,
    output wire [5:0]  tx_room,
    output wire        busy,
    output wire        tx_empty,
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
    assign tx_room    = 6'd32;
    assign busy       = 1'b0;
    assign tx_empty   = 1'b1;
    assign rx_bits    = 32'd0;
    assign rx_count   = 6'd0;
    assign line_drive = 1'b0;
    assign line_level = 1'b0;
    assign crc        = 32'd0;
    assign stuff_err  = 1'b0;

    // Inputs are intentionally ignored by this idle stub.
    /* verilator lint_off UNUSEDSIGNAL */
    wire unused = &{1'b0, clk, rst_n, soft_reset, cfg_we, cfg_field, cfg_value, tx_push, tx_n, tx_bits,
                    rx_pop, rx_n, line_in, crc_we, crc_wdata};
    /* verilator lint_on UNUSEDSIGNAL */
endmodule
/* verilator lint_on DECLFILENAME */
