// Host-side test driver for firmware/case_format.c (compiled with the host cc by tests/test_pico_check.py).
//   pck_hosttest parse FILE            parse a case payload, print its fields as key=value lines
//   pck_hosttest result FILE N STATUS  write a result payload with N rx words (rx[i] = i * 0x9E3779B9)
//   pck_hosttest crc FILE              print the CRC-32 of a file
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../case_format.h"

static unsigned char *slurp(const char *path, size_t *n) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    unsigned char *b = malloc(sz > 0 ? (size_t)sz : 1);
    *n = fread(b, 1, (size_t)sz, f);
    fclose(f);
    return b;
}

int main(int argc, char **argv) {
    if (argc >= 3 && !strcmp(argv[1], "parse")) {
        size_t n;
        unsigned char *b = slurp(argv[2], &n);
        if (!b) return 2;
        pck_case_t c;
        int e = pck_parse_case(b, n, &c);
        printf("err=%d\nerr_str=%s\n", e, pck_error_str(e));
        if (e) return 1;
#define P(f) printf(#f "=%ld\n", (long)c.f)
        P(version); P(prog_len); P(origin); P(wrap_target); P(wrap); P(entry); P(sideset_bits); P(flags);
        P(pull_thresh); P(push_thresh); P(fifo_join); P(status_sel); P(status_n); P(out_base); P(out_count);
        P(set_base); P(set_count); P(in_base); P(sideset_base); P(jmp_pin); P(stim_base); P(stim_count);
        P(trigger_pin); P(clkdiv_int); P(clkdiv_frac); P(sm0_pin_mask); P(init_dir_mask); P(init_val_mask);
        P(stim_init); P(n_cycles); P(n_tx); P(n_stim); P(rx_max);
        printf("instr=");
        for (unsigned i = 0; i < c.prog_len; i++) printf("%s%u", i ? "," : "", pck_rd16(c.instr + 2 * i));
        unsigned long long sx = 0, ss = 0;
        for (unsigned i = 0; i < c.n_tx; i++) sx += (unsigned long long)pck_rd32(c.tx + 4 * i) * (i + 1);
        for (unsigned i = 0; i < c.n_stim; i++) ss += (unsigned long long)pck_rd32(c.stim + 4 * i) * (i + 1);
        printf("\ntx_sum=%llu\nstim_sum=%llu\n", sx, ss);
        return 0;
    }
    if (argc >= 5 && !strcmp(argv[1], "result")) {
        unsigned n = (unsigned)atoi(argv[3]);
        uint32_t *rx = malloc(4 * (n + 1));
        for (unsigned i = 0; i < n; i++) rx[i] = i * 0x9E3779B9u;
        pck_result_t r = {.status = (uint16_t)atoi(argv[4]), .sys_clk_hz = 125000000u, .rx_count = n,
                          .tx_left = 7, .stim_left = 0, .fdebug = 0x01000000u, .sm0_pc = 3, .irq_flags = 0x5,
                          .run_us = 2600, .prefill_tx0 = 4, .prefill_tx1 = 8};
        size_t cap = PCK_RESULT_FIXED + 4 * n;
        unsigned char *out = malloc(cap);
        int len = pck_encode_result(&r, rx, out, cap);
        if (len < 0) return 1;
        FILE *f = fopen(argv[2], "wb");
        fwrite(out, 1, (size_t)len, f);
        fclose(f);
        return 0;
    }
    if (argc >= 3 && !strcmp(argv[1], "crc")) {
        size_t n;
        unsigned char *b = slurp(argv[2], &n);
        if (!b) return 2;
        printf("%lu\n", (unsigned long)pck_crc32(b, n));
        return 0;
    }
    fprintf(stderr, "usage: see source\n");
    return 2;
}
