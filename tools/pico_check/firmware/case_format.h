// Host <-> firmware wire format of the Kairos pico-check kit (see docs/pico-check.md, "Wire format").
// Plain C, no pico-sdk dependency: the same file is compiled into the firmware and into the host-side
// round-trip test (hosttest/). tools/pico_check/case_format.py is the Python side; keep the two in step.
#ifndef PICO_CHECK_CASE_FORMAT_H
#define PICO_CHECK_CASE_FORMAT_H

#include <stddef.h>
#include <stdint.h>

#define PCK_FORMAT_VERSION 1u
#define PCK_HEADER_BYTES 60u
#define PCK_MAX_PROG 30u          // two instruction slots are kept for the stimulus player
#define PCK_MAX_CYCLES 20000u
#define PCK_MAX_WORDS 24000u      // per word list (TX words, stimulus words)
#define PCK_MAX_RX 16384u

// flags byte
#define PCK_F_SIDE_OPT 0x01u
#define PCK_F_SIDE_PINDIRS 0x02u
#define PCK_F_OUT_RIGHT 0x04u
#define PCK_F_AUTOPULL 0x08u
#define PCK_F_IN_RIGHT 0x10u
#define PCK_F_AUTOPUSH 0x20u

// response types
#define PCK_R_INFO 1u
#define PCK_R_READY 2u
#define PCK_R_RESULT 3u
#define PCK_R_ERROR 0xEEu

typedef struct {
    uint16_t version;
    uint8_t prog_len;
    int8_t origin;              // -1: no .origin (loaded at offset 0)
    uint8_t wrap_target, wrap, entry;   // program-relative
    uint8_t sideset_bits;       // pioasm JSON sideset.size (includes the opt bit)
    uint8_t flags;
    uint8_t pull_thresh, push_thresh;
    uint8_t fifo_join;          // 0 none, 1 TX, 2 RX
    uint8_t status_sel, status_n;
    uint8_t out_base, out_count, set_base, set_count, in_base, sideset_base, jmp_pin;
    uint8_t stim_base, stim_count, trigger_pin;
    uint16_t clkdiv_int;
    uint8_t clkdiv_frac;
    uint32_t sm0_pin_mask, init_dir_mask, init_val_mask, stim_init;
    uint32_t n_cycles, n_tx, n_stim, rx_max;
    const uint8_t *instr;       // prog_len little-endian u16 words, as pioasm emits them (not relocated)
    const uint8_t *tx;          // n_tx little-endian u32
    const uint8_t *stim;        // n_stim little-endian u32
} pck_case_t;

// Returns 0 on success, else a negative error code (see case_format.c). `payload` is the frame payload
// (without magic, length and CRC).
int pck_parse_case(const uint8_t *payload, size_t len, pck_case_t *c);
const char *pck_error_str(int err);

uint32_t pck_crc32(const uint8_t *p, size_t n);
static inline uint32_t pck_rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static inline uint16_t pck_rd16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static inline void pck_wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

// Result payload (type PCK_R_RESULT): u8 type, u8 0, u16 status, then the u32 fields below, then rx words.
typedef struct {
    uint16_t status;            // 0 ok; else a firmware error code
    uint32_t sys_clk_hz;
    uint32_t rx_count;
    uint32_t tx_left;           // TX words the DMA had not yet written when the SMs were stopped
    uint32_t stim_left;         // stimulus words not yet written
    uint32_t fdebug;            // PIO FDEBUG at stop (sticky stall/over/underflow flags)
    uint32_t sm0_pc;            // SM0 PC at stop (absolute)
    uint32_t irq_flags;         // PIO IRQ register at stop
    uint32_t run_us;            // time from SM enable to SM disable
    uint32_t prefill_tx0, prefill_tx1;  // TX FIFO levels of SM0 / SM1 just before enable
} pck_result_t;

#define PCK_RESULT_FIXED 44u    // bytes before the rx words
// Writes the result payload into out (capacity cap); returns the payload length or -1.
int pck_encode_result(const pck_result_t *r, const uint32_t *rx, uint8_t *out, size_t cap);

#endif
