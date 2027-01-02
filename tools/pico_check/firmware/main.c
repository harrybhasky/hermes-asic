// Kairos pico-check firmware: runs one PIO test case per request on a real RP2040 so that a logic analyser
// can record the pins, and returns the RX FIFO words. Protocol and timing model: docs/pico-check.md.
//
// NOTE: this firmware has been compiled but has never run on hardware (no Pico was available).
//
// Per case:
//   * PIO0 is reset; the program under test (pioasm machine code, unmodified) is loaded at its .origin or
//     at offset 0 and configured on SM0 exactly as the case header says.
//   * The stimulus player (stim_player.pio) is loaded into a free slot and runs on SM1 with the same
//     integer clock divider. It drives the stimulus pins (which SM0 reads: a PIO input always reads the
//     pad, whoever drives it) and toggles the trigger pin every cycle (high after its first cycle).
//   * DMA keeps SM0's TX FIFO full from the case's word list, drains SM0's RX FIFO into rx_buf, and feeds
//     SM1's (joined, 8-deep) TX FIFO from the stimulus list. All FIFOs are prefilled before the enable.
//   * Both SMs are enabled with pio_enable_sm_mask_in_sync; the firmware stops them once the stimulus list
//     has been consumed (plus a margin) and reports the RX words and some PIO status.
#include <string.h>

#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "hardware/pio.h"
#include "hardware/resets.h"
#include "hardware/structs/bus_ctrl.h"
#include "pico/stdio_usb.h"
#include "pico/stdlib.h"

#include "case_format.h"
#include "stim_player.pio.h"

#define FW_ID "kairos-pico-check-fw 1"
#define MAX_PAYLOAD (112u * 1024u)
#define LED_PIN 25u
#define STOP_MARGIN_CYCLES 64u

static uint32_t buf32[MAX_PAYLOAD / 4];     // case payload; reused for the response
static uint8_t *const buf = (uint8_t *)buf32;
static uint32_t rx_buf[PCK_MAX_RX];
static int ch_tx0, ch_rx0, ch_tx1;

// ------------------------------------------------------------------------------------------- transport
static int read_exact(uint8_t *dst, size_t n, uint32_t timeout_ms) {
    absolute_time_t until = make_timeout_time_ms(timeout_ms);
    size_t got = 0;
    while (got < n) {
        int r = stdio_get_until((char *)dst + got, (int)(n - got), until);
        if (r <= 0)
            return -1;
        got += (size_t)r;
    }
    return 0;
}

static void write_all(const uint8_t *p, size_t n) {
    while (n) {
        int chunk = n > 256 ? 256 : (int)n;
        int w = stdio_put_string((const char *)p, chunk, false, false);
        if (w <= 0)
            w = chunk;          // no host listening: drop (stdio_usb also drops after its timeout)
        p += w;
        n -= (size_t)w;
    }
}

static void send_frame(const uint8_t *p, size_t n) {
    uint8_t h[8] = {'P', 'C', 'R', '1'};
    uint8_t c[4];
    pck_wr32(h + 4, (uint32_t)n);
    pck_wr32(c, pck_crc32(p, n));
    write_all(h, 8);
    write_all(p, n);
    write_all(c, 4);
    stdio_flush();
}

static void send_error(int16_t code, const char *msg) {
    uint8_t out[128];
    size_t m = strlen(msg);
    if (m > sizeof out - 4)
        m = sizeof out - 4;
    out[0] = PCK_R_ERROR;
    out[1] = 0;
    out[2] = (uint8_t)code;
    out[3] = (uint8_t)((uint16_t)code >> 8);
    memcpy(out + 4, msg, m);
    send_frame(out, 4 + m);
}

static void send_info(uint8_t type) {
    uint8_t out[64];
    size_t m = strlen(FW_ID);
    out[0] = type;
    out[1] = 0;
    out[2] = (uint8_t)PCK_FORMAT_VERSION;
    out[3] = (uint8_t)(PCK_FORMAT_VERSION >> 8);
    pck_wr32(out + 4, clock_get_hz(clk_sys));
    memcpy(out + 8, FW_ID, m);
    send_frame(out, 8 + m);
}

// ------------------------------------------------------------------------------------------- one case
static void start_dma(int ch, const volatile void *rd, volatile void *wr, uint32_t n, uint dreq, bool rd_inc,
                      bool wr_inc) {
    dma_channel_config c = dma_channel_get_default_config((uint)ch);
    channel_config_set_transfer_data_size(&c, DMA_SIZE_32);
    channel_config_set_read_increment(&c, rd_inc);
    channel_config_set_write_increment(&c, wr_inc);
    channel_config_set_dreq(&c, dreq);
    dma_channel_configure((uint)ch, &c, wr, rd, n, true);
}

static bool wait_prefill(PIO pio, bool tx0) {
    absolute_time_t until = make_timeout_time_ms(100);
    for (;;) {
        bool a = !tx0 || pio_sm_is_tx_fifo_full(pio, 0) || !dma_channel_is_busy((uint)ch_tx0);
        bool b = pio_sm_is_tx_fifo_full(pio, 1) || !dma_channel_is_busy((uint)ch_tx1);
        if (a && b)
            return true;
        if (time_reached(until))
            return false;
    }
}

static void run_case(const pck_case_t *c, pck_result_t *r) {
    PIO pio = pio0;
    memset(r, 0, sizeof *r);
    r->sys_clk_hz = clock_get_hz(clk_sys);

    // clean slate: PIO0 block reset (X, Y, ISR, OSR, IRQ flags, FIFOs, pin registers), instruction memory
    pio_set_sm_mask_enabled(pio, 0xfu, false);
    dma_channel_abort((uint)ch_tx0);
    dma_channel_abort((uint)ch_rx0);
    dma_channel_abort((uint)ch_tx1);
    reset_block(RESETS_RESET_PIO0_BITS);
    unreset_block_wait(RESETS_RESET_PIO0_BITS);
    pio_clear_instruction_memory(pio);

    // program under test
    static uint16_t ins[32];
    for (uint i = 0; i < c->prog_len; i++)
        ins[i] = pck_rd16(c->instr + 2u * i);
    uint off = c->origin >= 0 ? (uint)c->origin : 0u;
    pio_program_t prog = {.instructions = ins, .length = c->prog_len, .origin = -1};
    if (pio_add_program_at_offset(pio, &prog, off) < 0) {
        r->status = 10;
        return;
    }
    uint pslot = 32;                             // two free consecutive slots for the player
    for (int s = 30; s >= 0; s--)
        if ((uint)s + 2u <= off || (uint)s >= off + c->prog_len) {
            pslot = (uint)s;
            break;
        }
    if (pslot == 32 || pio_add_program_at_offset(pio, &stim_player_program, pslot) < 0) {
        r->status = 11;
        return;
    }

    pio_sm_config s = pio_get_default_sm_config();
    sm_config_set_wrap(&s, off + c->wrap_target, off + c->wrap);
    sm_config_set_sideset(&s, c->sideset_bits, (c->flags & PCK_F_SIDE_OPT) != 0, (c->flags & PCK_F_SIDE_PINDIRS) != 0);
    sm_config_set_out_pins(&s, c->out_base, c->out_count);
    sm_config_set_set_pins(&s, c->set_base, c->set_count);
    sm_config_set_in_pins(&s, c->in_base);
    sm_config_set_sideset_pins(&s, c->sideset_base);
    sm_config_set_jmp_pin(&s, c->jmp_pin);
    sm_config_set_out_shift(&s, (c->flags & PCK_F_OUT_RIGHT) != 0, (c->flags & PCK_F_AUTOPULL) != 0, c->pull_thresh);
    sm_config_set_in_shift(&s, (c->flags & PCK_F_IN_RIGHT) != 0, (c->flags & PCK_F_AUTOPUSH) != 0, c->push_thresh);
    sm_config_set_fifo_join(&s, c->fifo_join == 1 ? PIO_FIFO_JOIN_TX : c->fifo_join == 2 ? PIO_FIFO_JOIN_RX
                                                                                          : PIO_FIFO_JOIN_NONE);
    sm_config_set_mov_status(&s, c->status_sel ? STATUS_RX_LESSTHAN : STATUS_TX_LESSTHAN, c->status_n);
    sm_config_set_clkdiv_int_frac8(&s, c->clkdiv_int, 0);
    pio_sm_init(pio, 0, off + c->entry, &s);       // also: clear FIFOs, restart (OSR empty), clkdiv restart

    pio_sm_config p = stim_player_program_get_default_config(pslot);
    sm_config_set_out_pins(&p, c->stim_base, c->stim_count);
    sm_config_set_sideset_pins(&p, c->trigger_pin);
    sm_config_set_out_shift(&p, true, true, 32);
    sm_config_set_fifo_join(&p, PIO_FIFO_JOIN_TX);
    sm_config_set_clkdiv_int_frac8(&p, c->clkdiv_int, 0);
    pio_sm_init(pio, 1, pslot, &p);

    // pad state before the enable: SM0 pins as the reference starts them, stimulus = S[0], trigger low
    uint32_t stim_mask = c->stim_count ? (((1u << c->stim_count) - 1u) << c->stim_base) : 0u;
    uint32_t trig = 1u << c->trigger_pin;
    if (c->sm0_pin_mask) {
        pio_sm_set_pins_with_mask(pio, 0, c->init_val_mask, c->sm0_pin_mask);
        pio_sm_set_pindirs_with_mask(pio, 0, c->init_dir_mask, c->sm0_pin_mask);
    }
    pio_sm_set_pins_with_mask(pio, 1, c->stim_init, stim_mask | trig);
    pio_sm_set_pindirs_with_mask(pio, 1, stim_mask | trig, stim_mask | trig);
    uint32_t all = c->sm0_pin_mask | stim_mask | trig;
    for (uint g = 0; g < 30; g++)
        if ((all >> g) & 1u) {
            gpio_set_pulls(g, false, true);      // undriven pins read 0, as in the reference harness
            pio_gpio_init(pio, g);
        }
    pio->irq = 0xffu;

    // DMA: SM0 TX <- tx words, SM0 RX -> rx_buf, SM1 TX <- stimulus words; prefill all FIFOs
    bool tx0 = c->fifo_join != 2 && c->n_tx > 0;
    bool rx0 = c->fifo_join != 1 && c->rx_max > 0;
    bus_ctrl_hw->priority = BUSCTRL_BUS_PRIORITY_DMA_W_BITS | BUSCTRL_BUS_PRIORITY_DMA_R_BITS;
    if (rx0)
        start_dma(ch_rx0, &pio->rxf[0], rx_buf, c->rx_max, pio_get_dreq(pio, 0, false), false, true);
    if (tx0)
        start_dma(ch_tx0, c->tx, &pio->txf[0], c->n_tx, pio_get_dreq(pio, 0, true), true, false);
    start_dma(ch_tx1, c->stim, &pio->txf[1], c->n_stim, pio_get_dreq(pio, 1, true), true, false);
    if (!wait_prefill(pio, tx0)) {
        r->status = 12;
        return;
    }
    pio_sm_exec(pio, 1, pio_encode_pull(false, true) | pio_encode_sideset(1, 0));  // prime the player OSR
    if (!wait_prefill(pio, tx0)) {
        r->status = 13;
        return;
    }
    r->prefill_tx0 = pio_sm_get_tx_fifo_level(pio, 0);
    r->prefill_tx1 = pio_sm_get_tx_fifo_level(pio, 1);
    pio->fdebug = 0xffffffffu;

    uint64_t cyc_ns = (uint64_t)c->clkdiv_int * 1000000000ull / r->sys_clk_hz;
    uint32_t limit_us = (uint32_t)((uint64_t)(c->n_cycles + 4u * c->n_stim) * cyc_ns / 1000u) + 100000u;
    uint32_t t0 = time_us_32();
    pio_enable_sm_mask_in_sync(pio, 0x3u);
    while (dma_channel_is_busy((uint)ch_tx1) && time_us_32() - t0 < limit_us)
        tight_loop_contents();
    busy_wait_us_32((uint32_t)((STOP_MARGIN_CYCLES + 40u) * cyc_ns / 1000u) + 1u);
    pio_set_sm_mask_enabled(pio, 0x3u, false);
    r->run_us = time_us_32() - t0;
    busy_wait_us_32(20);                         // let the RX DMA drain the last FIFO entries

    r->sm0_pc = pio_sm_get_pc(pio, 0);
    r->irq_flags = pio->irq;
    r->fdebug = pio->fdebug;
    r->tx_left = tx0 ? dma_channel_hw_addr((uint)ch_tx0)->transfer_count : 0u;
    r->stim_left = dma_channel_hw_addr((uint)ch_tx1)->transfer_count;
    uint32_t rx_left = rx0 ? dma_channel_hw_addr((uint)ch_rx0)->transfer_count : 0u;
    dma_channel_abort((uint)ch_tx0);
    dma_channel_abort((uint)ch_rx0);
    dma_channel_abort((uint)ch_tx1);
    r->rx_count = rx0 ? c->rx_max - rx_left : 0u;
    if (r->stim_left)
        r->status = 14;                          // timed out before the stimulus was consumed
}

// ------------------------------------------------------------------------------------------- main loop
static void handle_case(uint32_t len) {
    if (len > MAX_PAYLOAD) {
        send_error(-100, "payload too large");
        return;
    }
    uint8_t crc[4];
    if (read_exact(buf, len, 5000) || read_exact(crc, 4, 1000)) {
        send_error(-101, "timeout reading payload");
        return;
    }
    if (pck_crc32(buf, len) != pck_rd32(crc)) {
        send_error(-102, "CRC mismatch");
        return;
    }
    pck_case_t c;
    int e = pck_parse_case(buf, len, &c);
    if (e) {
        send_error((int16_t)e, pck_error_str(e));
        return;
    }
    send_info(PCK_R_READY);
    gpio_put(LED_PIN, 1);
    uint8_t go = 0;
    int rc = read_exact(&go, 1, 600000);
    gpio_put(LED_PIN, 0);
    if (rc || go != 'G') {
        send_error(-103, "no GO byte (aborted)");
        return;
    }
    pck_result_t r;
    run_case(&c, &r);
    int n = pck_encode_result(&r, rx_buf, buf, MAX_PAYLOAD);
    if (n < 0) {
        send_error(-104, "result too large");
        return;
    }
    send_frame(buf, (size_t)n);
}

int main(void) {
    stdio_init_all();
    stdio_set_translate_crlf(&stdio_usb, false);
    gpio_init(LED_PIN);
    gpio_set_dir(LED_PIN, GPIO_OUT);
    ch_tx0 = dma_claim_unused_channel(true);
    ch_rx0 = dma_claim_unused_channel(true);
    ch_tx1 = dma_claim_unused_channel(true);
    uint32_t win = 0;
    for (;;) {
        uint8_t ch;
        if (read_exact(&ch, 1, 1000))
            continue;
        win = (win << 8) | ch;
        if (win == 0x50434B48u) {               // "PCKH": hello
            send_info(PCK_R_INFO);
            win = 0;
        } else if (win == 0x50434B31u) {        // "PCK1": case frame
            uint8_t l[4];
            win = 0;
            if (read_exact(l, 4, 1000)) {
                send_error(-101, "timeout reading length");
                continue;
            }
            handle_case(pck_rd32(l));
        }
    }
}
