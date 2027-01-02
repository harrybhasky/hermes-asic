// Parser / encoder for the pico-check wire format. See case_format.h.
#include "case_format.h"

enum {
    E_SHORT = -1, E_VERSION = -2, E_PROG = -3, E_WRAP = -4, E_SIDESET = -5, E_THRESH = -6, E_JOIN = -7,
    E_PIN = -8, E_STIM = -9, E_CLKDIV = -10, E_COUNTS = -11, E_LENGTH = -12, E_MASK = -13, E_ORIGIN = -14,
};

const char *pck_error_str(int err) {
    switch (err) {
    case 0: return "ok";
    case E_SHORT: return "payload shorter than the header";
    case E_VERSION: return "unknown format version";
    case E_PROG: return "program length not 1..30";
    case E_WRAP: return "wrap / wrap_target / entry outside the program";
    case E_SIDESET: return "side-set bit count out of range";
    case E_THRESH: return "shift threshold not 1..32";
    case E_JOIN: return "fifo_join not 0..2";
    case E_PIN: return "pin number or count out of range";
    case E_STIM: return "stimulus pins out of range or overlapping SM0 / trigger pins";
    case E_CLKDIV: return "clock divider must be an integer >= 1";
    case E_COUNTS: return "cycle or word counts out of range";
    case E_LENGTH: return "payload length does not match the counts";
    case E_MASK: return "pin masks inconsistent";
    case E_ORIGIN: return "origin leaves no room for the program";
    default: return "unknown error";
    }
}

uint32_t pck_crc32(const uint8_t *p, size_t n) {   // zlib / IEEE 802.3 CRC-32 (same as Python zlib.crc32)
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) {
        c ^= p[i];
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

static int pin_ok(uint8_t p) { return p < 30; }     // RP2040 has GPIO 0-29

int pck_parse_case(const uint8_t *b, size_t len, pck_case_t *c) {
    if (len < PCK_HEADER_BYTES)
        return E_SHORT;
    c->version = pck_rd16(b + 0);
    if (c->version != PCK_FORMAT_VERSION)
        return E_VERSION;
    c->prog_len = b[2];
    c->origin = (int8_t)b[3];
    c->wrap_target = b[4];
    c->wrap = b[5];
    c->entry = b[6];
    c->sideset_bits = b[7];
    c->flags = b[8];
    c->pull_thresh = b[9];
    c->push_thresh = b[10];
    c->fifo_join = b[11];
    c->status_sel = b[12];
    c->status_n = b[13];
    c->out_base = b[14];
    c->out_count = b[15];
    c->set_base = b[16];
    c->set_count = b[17];
    c->in_base = b[18];
    c->sideset_base = b[19];
    c->jmp_pin = b[20];
    c->stim_base = b[21];
    c->stim_count = b[22];
    c->trigger_pin = b[23];
    c->clkdiv_int = pck_rd16(b + 24);
    c->clkdiv_frac = b[26];
    c->sm0_pin_mask = pck_rd32(b + 28);
    c->init_dir_mask = pck_rd32(b + 32);
    c->init_val_mask = pck_rd32(b + 36);
    c->stim_init = pck_rd32(b + 40);
    c->n_cycles = pck_rd32(b + 44);
    c->n_tx = pck_rd32(b + 48);
    c->n_stim = pck_rd32(b + 52);
    c->rx_max = pck_rd32(b + 56);

    if (c->prog_len < 1 || c->prog_len > PCK_MAX_PROG)
        return E_PROG;
    if (c->origin < -1 || (c->origin >= 0 && c->origin + c->prog_len > 32))
        return E_ORIGIN;
    if (c->wrap_target >= c->prog_len || c->wrap >= c->prog_len || c->entry >= c->prog_len)
        return E_WRAP;
    if (c->sideset_bits > 5 || ((c->flags & PCK_F_SIDE_OPT) && c->sideset_bits < 1))
        return E_SIDESET;
    if (c->pull_thresh < 1 || c->pull_thresh > 32 || c->push_thresh < 1 || c->push_thresh > 32)
        return E_THRESH;
    if (c->fifo_join > 2 || c->status_sel > 1)
        return E_JOIN;
    if (!pin_ok(c->out_base) || c->out_count > 32 || !pin_ok(c->set_base) || c->set_count > 5 ||
        !pin_ok(c->in_base) || !pin_ok(c->sideset_base) || !pin_ok(c->jmp_pin) || !pin_ok(c->trigger_pin))
        return E_PIN;
    if (c->stim_count > 8 || (c->stim_count && (!pin_ok(c->stim_base) || c->stim_base + c->stim_count > 30)))
        return E_STIM;
    uint32_t stim_mask = c->stim_count ? (((1u << c->stim_count) - 1u) << c->stim_base) : 0u;
    if ((stim_mask & c->sm0_pin_mask) || (stim_mask >> c->trigger_pin) & 1u ||
        (c->sm0_pin_mask >> c->trigger_pin) & 1u || (c->stim_init & ~stim_mask))
        return E_STIM;
    if (c->clkdiv_int < 1 || c->clkdiv_frac != 0)
        return E_CLKDIV;
    if ((c->sm0_pin_mask >> 30) || (c->init_dir_mask & ~c->sm0_pin_mask) || (c->init_val_mask & ~c->sm0_pin_mask))
        return E_MASK;
    if (c->n_cycles < 1 || c->n_cycles > PCK_MAX_CYCLES || c->n_tx > PCK_MAX_WORDS || c->n_stim < 1 ||
        c->n_stim > PCK_MAX_WORDS || c->rx_max > PCK_MAX_RX || (uint64_t)c->n_stim * 4u < c->n_cycles)
        return E_COUNTS;
    size_t ins_bytes = ((size_t)c->prog_len * 2u + 3u) & ~(size_t)3u;
    size_t need = PCK_HEADER_BYTES + ins_bytes + 4u * ((size_t)c->n_tx + c->n_stim);
    if (len != need)
        return E_LENGTH;
    c->instr = b + PCK_HEADER_BYTES;
    c->tx = c->instr + ins_bytes;
    c->stim = c->tx + 4u * c->n_tx;
    return 0;
}

int pck_encode_result(const pck_result_t *r, const uint32_t *rx, uint8_t *out, size_t cap) {
    size_t n = PCK_RESULT_FIXED + 4u * (size_t)r->rx_count;
    if (n > cap)
        return -1;
    out[0] = PCK_R_RESULT;
    out[1] = 0;
    out[2] = (uint8_t)r->status;
    out[3] = (uint8_t)(r->status >> 8);
    const uint32_t f[10] = {r->sys_clk_hz, r->rx_count, r->tx_left, r->stim_left, r->fdebug, r->sm0_pc,
                            r->irq_flags, r->run_us, r->prefill_tx0, r->prefill_tx1};
    for (int i = 0; i < 10; i++)
        pck_wr32(out + 4 + 4 * i, f[i]);
    for (uint32_t i = 0; i < r->rx_count; i++)
        pck_wr32(out + PCK_RESULT_FIXED + 4u * i, rx[i]);
    return (int)n;
}
