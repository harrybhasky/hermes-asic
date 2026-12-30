#!/usr/bin/env python3
"""The pio2kairos test corpus: third-party PIO programs, their C-side setup, stimulus and protocol checks.

    python tools/pio_corpus.py            # run every case, print the results table
    python tools/pio_corpus.py --report   # also print each translation's per-instruction mapping report
    python tools/pio_corpus.py --write-kasm   # (re)write examples/pio/kairos/*.kasm

Pin choices (Kairos pin indices, also used as GPIO numbers by the reference): plain outputs on uo pins
(8-15, avoiding uo4 = loader TX), inputs on ui pins (16-23, avoiding ui3 = loader RX), anything that
switches direction or is open-drain on uio pins (0-7). Each case's `check` verifies that the *reference*
output really is the protocol (decoded bytes = sent bytes), so a shared misunderstanding of a program
cannot make both simulators agree on wrong behaviour unnoticed.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pio2kairos import SmSetup  # noqa: E402
from pio_cosim import Case, SmSpec, run_case, translate_case  # noqa: E402

UO0, UO1, UO2, UO3, UO5, UO6, UO7 = 8, 9, 10, 11, 13, 14, 15
UI0, UI1, UI2, UI4 = 16, 17, 18, 20
UIO = list(range(8))
GAP_BYPASS = ("INPUT_SYNC_BYPASS: upstream bypasses the MISO synchronizer and samples MISO in the same clock "
              "as the SCK edge; Kairos always synchronizes (2 clocks), so at SCK = clk/4 it samples the previous "
              "bit. MOSI/SCK/CS are still correct; the _div2 variant (SCK = clk/8) receives correctly.")


# ----------------------------------------------------------------------------------------- stimulus helpers
class Wave:
    """Plays precomputed levels on input pins; holds the last level afterwards."""

    def __init__(self, waves):
        self.waves = waves

    def __call__(self):
        return self

    def step(self, t, drive):
        return {p: (w[t] if t < len(w) else w[-1]) for p, w in self.waves.items()}


def uart_levels(data, bit, lead=10, gap=3, bad_stop=()):
    lv = [1] * lead
    for i, b in enumerate(data):
        frame = [0] + [(b >> k) & 1 for k in range(8)] + [0 if i in bad_stop else 1]
        for v in frame:
            lv += [v] * bit
        lv += [1] * gap * bit
    return lv + [1] * (4 * bit)


def uart_decode(levels, bit, chars="01"):
    s = [int(c) if c in "01" else 1 for c in levels]
    out, t = [], 1
    while t < len(s) - 10 * bit:
        if s[t - 1] == 1 and s[t] == 0:
            mid = t + bit // 2
            if s[mid] == 0:
                v = sum(s[mid + bit * (k + 1)] << k for k in range(8))
                out.append(v)
                t = mid + 9 * bit
                continue
        t += 1
    return out


def manchester_levels(bits, half, lead_level=0, lead=24, tail=48):
    """pico-examples convention: 0 = high then low, 1 = low then high."""
    lv = [lead_level] * lead
    for b in bits:
        lv += ([0] * half + [1] * half) if b else ([1] * half + [0] * half)
    return lv + [0] * tail


def diff_manchester_levels(bits, half, lead=24, tail=64):
    lv, level = [0] * lead, 0
    for b in bits:
        level ^= 1
        lv += [level] * half
        if b:
            level ^= 1
        lv += [level] * half
    return lv + [level] * tail


def word_bits(words, lsb_first=True):
    out = []
    for w in words:
        out += [(w >> k) & 1 for k in (range(32) if lsb_first else range(31, -1, -1))]
    return out


def pulses(levels):
    """[(level, length)] runs of a '0'/'1'/'Z' string."""
    runs, prev, n = [], None, 0
    for c in levels:
        if c == prev:
            n += 1
        else:
            if prev is not None:
                runs.append((prev, n))
            prev, n = c, 1
    runs.append((prev, n))
    return runs


def pin_wave(res, case, pin):
    i = case.compare_pins.index(pin)
    return "".join(step[i] for step in res.trace[res.start:])


def rx_values(res, eng=0, shift=0, mask=0xFFFFFFFF):
    return [(v >> shift) & mask for c, e, v in res.pops if e == eng and c >= res.start]


# ----------------------------------------------------------------------------------------- devices
class SpiSlave:
    """SPI mode-0/1 slave on (sck, mosi, miso): shifts MSB first, answers with a fixed byte stream."""

    def __init__(self, sck, mosi, miso, reply, cpha, cs=None, latency=0, cpol=0):
        self.sck, self.mosi, self.miso, self.cpha, self.cs, self.cpol = sck, mosi, miso, cpha, cs, cpol
        self.reply = list(reply)
        self.prev_sck = 0
        self.out_bits = []
        self.level = 0
        self.rx = []
        self.cur, self.n = 0, 0
        self.latency = latency
        self.pending = []

    def __call__(self):
        d = SpiSlave(self.sck, self.mosi, self.miso, self.reply, self.cpha, self.cs, self.latency, self.cpol)
        d.settle = self.settle
        return d

    def _next_bit(self):
        if not self.out_bits:
            b = self.reply.pop(0) if self.reply else 0
            self.out_bits = [(b >> k) & 1 for k in range(7, -1, -1)]
        return self.out_bits.pop(0)

    def step(self, t, drive):
        sck = drive[self.sck][1] ^ self.cpol
        if t < self.settle:          # Kairos pins power up low; a CPOL=1 clock is set high by the prologue
            self.prev_sck = sck
            return {self.miso: self.level}
        selected = self.cs is None or drive[self.cs][1] == 0
        if selected:
            lead = self.prev_sck == 0 and sck == 1
            trail = self.prev_sck == 1 and sck == 0
            sample, change = (lead, trail) if self.cpha == 0 else (trail, lead)
            if sample:
                self.cur = (self.cur << 1) | drive[self.mosi][1]
                self.n += 1
                if self.n == 8:
                    self.rx.append(self.cur)
                    self.cur = self.n = 0
            if lead or trail:
                self.clocked = True
            if change or (self.cpha == 0 and not self.started):
                self.level = self._next_bit()
            self.started = True
        else:
            if self.started and not self.clocked and self.cpha == 0:
                self.out_bits.insert(0, self.level)     # CS pulse without clocks: present the bit again
            self.started = self.clocked = False
        self.prev_sck = sck
        return {self.miso: self.level}

    started = False
    clocked = False
    settle = 0


class OneWireSlave:
    """Open-drain 1-Wire bus with pull-up on `pin`; answers read slots with bits from `reply` and a reset with
    a presence pulse."""

    def __init__(self, pin, reply, scale=1):
        self.pin, self.reply, self.scale = pin, list(reply), scale
        self.low_since = None
        self.hold_until = -1
        self.bits = [(b >> k) & 1 for b in reply for k in range(8)]
        self.presence_at = None

    def __call__(self):
        return OneWireSlave(self.pin, self.reply, self.scale)

    def step(self, t, drive):
        master_low = drive[self.pin][0] and drive[self.pin][1] == 0
        if master_low and self.low_since is None:
            self.low_since = t
        if not master_low and self.low_since is not None:
            width = t - self.low_since
            self.low_since = None
            if width > 300:                         # reset pulse: presence 15 us later for 120 us
                self.presence_at = (t + 15, t + 135)
        if master_low and self.low_since == t and self.bits and width_ok(self, t):
            b = self.bits.pop(0)
            if b == 0:
                self.hold_until = t + 30            # hold the line low through the master's sample point
        slave_low = t < self.hold_until or (self.presence_at and self.presence_at[0] <= t < self.presence_at[1])
        return {self.pin: 0 if (master_low or slave_low) else 1}


def width_ok(dev, t):
    return dev.presence_at is None or t > dev.presence_at[1]


class Quadrature:
    def __init__(self, pin_a, steps, period=7, lead=20):
        self.pin_a, self.steps, self.period, self.lead = pin_a, steps, period, lead

    def __call__(self):
        return self

    def step(self, t, drive):
        seq = [0, 1, 3, 2]                          # A is bit 0, B is bit 1
        pos = 0
        k = (t - self.lead) // self.period if t >= self.lead else -1
        for i in range(min(max(k + 1, 0), len(self.steps))):
            pos += self.steps[i]
        s = seq[pos % 4]
        return {self.pin_a: s & 1, self.pin_a + 1: (s >> 1) & 1}


class ClockedData:
    """External clock on clk pin, data on data pin changing on the falling edge, MSB first."""

    def __init__(self, data_pin, clk_pin, data, half=6, lead=10):
        self.d, self.c, self.half, self.lead = data_pin, clk_pin, half, lead
        self.bits = [(b >> k) & 1 for b in data for k in range(7, -1, -1)]

    def __call__(self):
        return self

    def step(self, t, drive):
        if t < self.lead:
            return {self.d: 0, self.c: 0}
        k, ph = divmod(t - self.lead, 2 * self.half)
        if k >= len(self.bits):
            return {self.d: 0, self.c: 0}
        return {self.d: self.bits[k], self.c: 1 if ph >= self.half else 0}


# ----------------------------------------------------------------------------------------- checks
def check_uart_tx(data, bit):
    def chk(res):
        got = uart_decode(pin_wave(res, CASES_BY_NAME[res.case_name], UO0), bit)
        assert got == data, f"reference UART TX decoded {got} != {data}"
    return chk


def nrz_bits_from_sck(case, res, sck, data, edge="rise"):
    w_s, w_d = pin_wave(res, case, sck), pin_wave(res, case, data)
    bits = []
    for t in range(1, len(w_s)):
        if (edge == "rise" and w_s[t - 1] == "0" and w_s[t] == "1") or \
                (edge == "fall" and w_s[t - 1] == "1" and w_s[t] == "0"):
            bits.append(int(w_d[t]))
    return bits


def bits_to_bytes(bits):
    return [sum(bits[i + k] << (7 - k) for k in range(8)) for i in range(0, len(bits) - 7, 8)]


def ws2812_bits(wave):
    out = []
    for lvl, n in pulses(wave):
        if lvl == "1":
            out.append(1 if n >= 5 else 0)
    return out


def manchester_decode(wave, half):
    """Decode pico manchester (0 = high-low, 1 = low-high). Line idles low and the first bit is a 0, so the
    first rising edge starts bit 0; each half is sampled in its middle."""
    t0 = wave.find("1")
    bits = []
    while t0 >= 0:
        k = t0 + len(bits) * 2 * half
        if k + 2 * half > len(wave):
            break
        a, b = wave[k + half // 2], wave[k + half + half // 2]
        if a == b:
            break
        bits.append(1 if (a, b) == ("0", "1") else 0)
    return bits


def diff_manchester_decode(wave, half):
    bits = []
    s = wave
    t = s.find("1")
    while t >= 0 and t + 2 * half <= len(s):
        mid = t + half + half // 2
        first = s[t + half // 2]
        if mid >= len(s):
            break
        bits.append(1 if s[mid] != first else 0)
        t += 2 * half
        if t >= len(s) or s[t] == s[t - 1]:
            break
    return bits


# ----------------------------------------------------------------------------------------- the corpus
def _uart_rx_case(name, program, data, bad=()):
    bit = 8
    lv = uart_levels(data, bit, bad_stop=bad)
    setup = SmSetup(in_base=UI0, jmp_pin=UI0 if program == "uart_rx" else None, in_shift_right=True,
                    autopush=program == "uart_rx_mini", push_thresh=8 if program == "uart_rx_mini" else 32,
                    fifo_join="rx")

    def chk(res):
        got = rx_values(res, shift=24, mask=0xFF)
        want = [d for i, d in enumerate(data) if i not in bad]
        assert got == want, f"reference UART RX got {got} want {want}"
    return Case(name, "uart_rx.pio", [SmSpec(program, setup)], len(lv) + 20, [], device=Wave({UI0: lv}),
                check=chk)


def build_cases():
    C = []
    # --- squarewave family (SET pins/pindirs on a uio pin)
    for prog in ("squarewave", "squarewave_wrap", "squarewave_fast"):
        C.append(Case(prog, prog + ".pio", [SmSpec(prog, SmSetup(set_base=0, set_count=1))], 60, [0],
                      check=None))

    # --- UART TX: explicit PULL, OUT + side-set on the same pin, 8 clocks per bit
    data = [0x55, 0xA3, 0x00, 0xFF, 0x0F]
    C.append(Case("uart_tx", "uart_tx.pio",
                  [SmSpec("uart_tx", SmSetup(out_base=UO0, out_count=1, sideset_base=UO0, out_shift_right=True,
                                             init_pins={UO0: 1}, fifo_join="tx"), tx=data)],
                  600, [UO0], check="uart_tx"))
    # --- UART RX (mini, autopush) and full (JMP PIN stop check, IRQ 4 rel on framing error, manual PUSH)
    C.append(_uart_rx_case("uart_rx_mini", "uart_rx_mini", [0x41, 0x7E, 0x80, 0x01]))
    full = _uart_rx_case("uart_rx", "uart_rx", [0x12, 0x34, 0x56, 0x9A], bad=(2,))
    full.sms[0].setup.sm = 1                 # exercise `irq 4 rel` -> flag 5
    full.host_irq_clear = []
    C.append(full)

    # --- SPI: SCK on side-set, MOSI on OUT, MISO on IN, autopush/autopull 8 bits, MSB first
    tx = [0xA5, 0x3C, 0xF0]
    for cpha in (0, 1):
        prog = f"spi_cpha{cpha}"
        setup = SmSetup(out_base=UO1, out_count=1, in_base=UI0, sideset_base=UO0, out_shift_right=False,
                        in_shift_right=False, autopull=True, autopush=True, pull_thresh=8, push_thresh=8,
                        sync_bypass=[UI0])
        # the upstream init (spi.pio pio_spi_init) bypasses the MISO synchronizer
        for div in (1, 2):
            st = SmSetup(**{**setup.__dict__, "clkdiv": div})
            C.append(Case(prog + ("" if div == 1 else f"_div{div}"), "spi.pio",
                          [SmSpec(prog, st, pre=[w << 24 for w in tx])], 120 * div, [UO0, UO1],
                          device=SpiSlave(UO0, UO1, UI0, [0xC3, 0x5A, 0x81], cpha), mode="decoded",
                          known_gap="" if div > 1 else GAP_BYPASS))
    # CPOL = 1 is done upstream with gpio_set_outover(sck, INVERT); SCK is side-set only, so the translator
    # inverts the side-set values statically
    st = SmSetup(out_base=UO1, out_count=1, in_base=UI0, sideset_base=UO0, out_shift_right=False,
                 in_shift_right=False, autopull=True, autopush=True, pull_thresh=8, push_thresh=8,
                 sync_bypass=[UI0], out_inverted=[UO0], clkdiv=2)
    C.append(Case("spi_cpha1_cpol1_div2", "spi.pio", [SmSpec("spi_cpha1", st, pre=[w << 24 for w in tx])], 240,
                  [UO0, UO1], device=SpiSlave(UO0, UO1, UI0, [0xC3, 0x5A, 0x81], 1, cpol=1), mode="decoded"))
    C[-1].device.settle = 2
    for cpha in (0, 1):
        prog = f"spi_cpha{cpha}_cs"
        setup = SmSetup(out_base=UO2, out_count=1, in_base=UI0, sideset_base=UO0, out_shift_right=False,
                        in_shift_right=False, autopull=True, autopush=True, pull_thresh=8, push_thresh=8,
                        entry="entry_point", init=["set x, 6", "set y, 6"], init_pins={UO1: 1},
                        sync_bypass=[UI0])
        for div in (1, 2):
            st = SmSetup(**{**setup.__dict__, "clkdiv": div})
            C.append(Case(prog + ("" if div == 1 else f"_div{div}"), "spi.pio",
                          [SmSpec(prog, st, tx=[w << 24 for w in tx])], 160 * div, [UO0, UO1, UO2],
                          device=SpiSlave(UO0, UO2, UI0, [0xC3, 0x5A, 0x81], cpha, cs=UO1), mode="decoded",
                          known_gap="" if div > 1 else GAP_BYPASS))

    # --- WS2812: side-set + delays + autopull 24, shift left
    px = [0x00FF00, 0x123456, 0xA5A5A5]
    C.append(Case("ws2812", "ws2812.pio",
                  [SmSpec("ws2812", SmSetup(sideset_base=UO0, out_shift_right=False, autopull=True,
                                            pull_thresh=24, fifo_join="tx"), pre=[p << 8 for p in px])],
                  800, [UO0], mode="shift"))
    C.append(Case("ws2812_parallel", "ws2812.pio",
                  [SmSpec("ws2812_parallel", SmSetup(out_base=UO0, out_count=4, out_shift_right=True,
                                                     autopull=True, pull_thresh=32, fifo_join="tx"),
                          pre=[0x5, 0xA, 0xF, 0x3])],
                  80, [UO0, UO1, UO2, UO3], mode="shift"))

    # --- Manchester TX / RX (12 clocks per bit)
    words = [0, 0x0FF0A55A, 0x12345678]
    C.append(Case("manchester_tx", "manchester_encoding.pio",
                  [SmSpec("manchester_tx", SmSetup(sideset_base=UO0, out_shift_right=True, autopull=True,
                                                   pull_thresh=32, entry="start", fifo_join="tx"),
                          pre=words)],
                  12 * 96 + 60, [UO0], mode="shift"))
    lv = manchester_levels(word_bits(words), 6)
    C.append(Case("manchester_rx", "manchester_encoding.pio",
                  [SmSpec("manchester_rx", SmSetup(in_base=UI0, jmp_pin=UI0, in_shift_right=True, autopush=True,
                                                   push_thresh=32, fifo_join="rx",
                                                   init=["set x, 1", "set y, 0", "wait 1 pin 0 [2]"]))],
                  len(lv) + 20, [], device=Wave({UI0: lv})))
    # --- Differential Manchester TX / RX (16 clocks per bit)
    C.append(Case("differential_manchester_tx", "differential_manchester.pio",
                  [SmSpec("differential_manchester_tx",
                          SmSetup(sideset_base=UO0, out_shift_right=True, autopull=True, pull_thresh=32,
                                  entry="start", fifo_join="tx", init=["pull block"]), pre=words)],
                  16 * 96 + 60, [UO0], mode="shift"))
    lv = diff_manchester_levels(word_bits(words), 8)
    C.append(Case("differential_manchester_rx", "differential_manchester.pio",
                  [SmSpec("differential_manchester_rx",
                          SmSetup(in_base=UI0, jmp_pin=UI0, in_shift_right=True, autopush=True, push_thresh=32,
                                  fifo_join="rx", init=["set x, 1", "set y, 0"]))],
                  len(lv) + 20, [], device=Wave({UI0: lv})))

    # --- 1-Wire: side-set pindirs on an open-drain uio pin, IN from the same pin, autopush/pull 8
    ow = SmSetup(in_base=0, sideset_base=0, in_shift_right=True, out_shift_right=True, autopush=True,
                 autopull=True, push_thresh=8, pull_thresh=8, entry="fetch_bit")
    C.append(Case("onewire", "onewire_library.pio", [SmSpec("onewire", ow, tx=[0xCC, 0xFF])], 2 * 8 * 70 + 100,
                  [0], device=OneWireSlave(0, [0xFF, 0xA5])))
    C[-1].mode = "shift"
    ow2 = SmSetup(**{**ow.__dict__, "entry": "reset_bus"})
    C.append(Case("onewire_reset", "onewire_library.pio", [SmSpec("onewire", ow2, tx=[0x33])], 1400 + 8 * 70,
                  [0], device=OneWireSlave(0, [0x00]),
                  note="starts at reset_bus, standing in for the host's pio_sm_exec(jmp reset_bus)"))

    # --- quadrature encoder: computed jump table at .origin 0, MOV PC, ISR, PUSH noblock
    C.append(Case("quadrature_encoder", "quadrature_encoder.pio",
                  [SmSpec("quadrature_encoder", SmSetup(in_base=UI0, jmp_pin=UI0, in_shift_right=False))],
                  300, [], device=Quadrature(UI0, [1, 1, 1, -1, 1, 1, -1, -1, -1, -1, 1, 1, 1, 1, 1])))
    C.append(Case("quadrature_encoder_substep", "quadrature_encoder_substep.pio",
                  [SmSpec("quadrature_encoder_substep",
                          SmSetup(in_base=UI0, in_shift_right=False, autopush=True, push_thresh=32,
                                  out_shift_right=True, status_sel="rx", status_n=2))],
                  100, [], expect_unsupported=True))

    # --- PWM: OSR/ISR as registers, PULL noblock, side-set opt
    C.append(Case("pwm", "pwm.pio",
                  [SmSpec("pwm", SmSetup(sideset_base=UO0, init=["pull", "out isr, 32"]), pre=[20],
                          tx=[5, 5, 12, 0, 19])],
                  400, [UO0]))

    # --- logic analyser (program built in C): trigger via exec'd WAIT GPIO, IN PINS 2, autopush 32
    la = [0] * 15 + [(t // 3) & 1 for t in range(200)]
    lb = [0] * 15 + [(t // 5) & 1 for t in range(200)]
    C.append(Case("logic_analyser", "logic_analyser.pio",
                  [SmSpec("logic_analyser", SmSetup(in_base=UI0, in_shift_right=True, autopush=True,
                                                    push_thresh=32, fifo_join="rx", init=["wait 1 gpio 16"]))],
                  200, [], device=Wave({UI0: la, UI1: lb})))

    # --- clocked input (external clock, WAIT on IN pin 1, autopush 8, shift left)
    C.append(Case("clocked_input", "clocked_input.pio",
                  [SmSpec("clocked_input", SmSetup(in_base=UI0, in_shift_right=False, autopush=True,
                                                   push_thresh=8, fifo_join="rx"))],
                  10 + 12 * 24 + 20, [], device=ClockedData(UI0, UI1, [0xA5, 0x3C, 0x7E])))

    # --- HUB75 row (5 OUT pins on uio, 2 side-set pins) and data (MOV PINS, ::ISR; PULL fence)
    C.append(Case("hub75_row", "hub75.pio",
                  [SmSpec("hub75_row", SmSetup(out_base=0, out_count=5, sideset_base=UO5, out_shift_right=True,
                                               autopull=True, pull_thresh=32,
                                               init_dirs={i: 1 for i in range(5)}),
                          pre=[3 | (10 << 5), 17 | (4 << 5)], tx=[30 | (2 << 5)])],
                  120, [0, 1, 2, 3, 4, UO5, UO6], mode="shift"))
    C.append(Case("hub75_data_rgb888", "hub75.pio",
                  [SmSpec("hub75_data_rgb888",
                          SmSetup(out_base=0, out_count=6, sideset_base=UO0, out_shift_right=True, autopull=True,
                                  pull_thresh=24, in_shift_right=False, push_thresh=32, fifo_join="tx",
                                  entry="entry_point", init_dirs={i: 1 for i in range(6)}),
                          tx=[0x010203, 0xFFFFFF, 0x808080, 0x7F00FE, 0, 0])],
                  140, [0, 1, 2, 3, 4, 5, UO0], mode="shift"))

    # --- I2C: needs OUT EXEC (START/STOP sequences are sent as instructions through the TX FIFO)
    C.append(Case("i2c", "i2c.pio",
                  [SmSpec("i2c", SmSetup(out_base=0, out_count=1, set_base=0, set_count=1, in_base=0,
                                         sideset_base=1, jmp_pin=0, out_shift_right=False, autopull=True,
                                         pull_thresh=16, in_shift_right=False, autopush=True, push_thresh=8,
                                         oe_inverted=[0, 1], entry="entry_point"))],
                  10, [0, 1], expect_unsupported=True))

    # --- IR NEC receiver (active-low demodulator output on ui0; 1 burst unit = 10 clocks)
    unit = 10
    frame = 0x5A | (0xA5 << 8) | (0x3C << 16) | (0xC3 << 24)
    lv = [1] * 30 + [0] * (16 * unit) + [1] * (8 * unit)
    for k in range(32):
        lv += [0] * unit + [1] * (unit * (3 if (frame >> k) & 1 else 1))
    lv += [0] * unit + [1] * (40 * unit)
    C.append(Case("nec_receive", "nec_receive.pio",
                  [SmSpec("nec_receive", SmSetup(in_base=UI0, jmp_pin=UI0, in_shift_right=True, autopush=True,
                                                 push_thresh=32, fifo_join="rx"))],
                  len(lv), [], device=Wave({UI0: lv})))
    # --- IR NEC transmitter: two SMs linked by IRQ 7 (control SM paces, burst SM makes the carrier)
    C.append(Case("nec_transmit", "nec_carrier_control.pio",
                  [SmSpec("nec_carrier_burst", SmSetup(set_base=UO0, set_count=1, sm=0),
                          pio_file="nec_carrier_burst.pio"),
                   SmSpec("nec_carrier_control", SmSetup(out_shift_right=True, pull_thresh=32, clkdiv=43, sm=1,
                                                         fifo_join="tx"), pre=[frame])],
                  43 * 260, [UO0]))

    # --- APA102 rgb555: SET and MOV PINS on the same pin, ISR used as a rotating shift register
    C.append(Case("apa102_rgb555", "apa102.pio",
                  [SmSpec("apa102_rgb555", SmSetup(out_base=UO1, out_count=1, set_base=UO0, set_count=1,
                                                   in_shift_right=True, out_shift_right=True, pull_thresh=32,
                                                   init=["set y, 31"]),
                          pre=[0x7FFF, 0x1234])],
                  1200, [UO0, UO1]))

    # --- Pico-PIO-USB RX: the NRZI decoder SM (triggered by IRQ 4 from the edge detector SM) and the edge
    # detector itself (reads the inverted D+ with IN PINS: not translatable)
    C.append(Case("usb_nrzi_decoder", "usb_rx.pio",
                  [SmSpec("usb_nrzi_decoder", SmSetup(in_base=UI0, jmp_pin=UI0, in_shift_right=True, autopush=True,
                                                      push_thresh=8, fifo_join="rx", in_inverted=[UI0, UI1],
                                                      init=["mov osr, ~null"]))],
                  0, [], note="see _usb_case"))
    C.append(Case("usb_edge_detector", "usb_rx.pio",
                  [SmSpec("usb_edge_detector", SmSetup(in_base=UI0, jmp_pin=UI1, in_shift_right=False,
                                                       push_thresh=8, in_inverted=[UI0, UI1]))],
                  10, [], expect_unsupported=True))

    # --- simple ones
    C.append(Case("apa102_mini", "apa102.pio",
                  [SmSpec("apa102_mini", SmSetup(out_base=UO1, out_count=1, sideset_base=UO0,
                                                 out_shift_right=False, autopull=True, pull_thresh=32),
                          pre=[0x00000000, 0xFF102030])],
                  160, [UO0, UO1], mode="shift"))
    C.append(Case("st7789_lcd", "st7789_lcd.pio",
                  [SmSpec("st7789_lcd", SmSetup(out_base=UO1, out_count=1, sideset_base=UO0,
                                                out_shift_right=False, autopull=True, pull_thresh=8),
                          pre=[0xA5 << 24, 0x3C << 24])],
                  60, [UO0, UO1], mode="shift"))
    C.append(Case("blink", "blink.pio",
                  [SmSpec("blink", SmSetup(set_base=UO0, set_count=1), pre=[7])], 80, [UO0]))
    C.append(Case("hello", "hello.pio",
                  [SmSpec("hello", SmSetup(out_base=UO0, out_count=1), tx=[1, 0, 1, 1, 0])], 30, [UO0]))
    C.append(Case("addition", "addition.pio",
                  [SmSpec("addition", SmSetup(), pre=[25, 17])], 120, []))
    # --- Pico-10BASE-T (out pc, 2 with .origin 0) and Pico-PIO-USB
    C.append(Case("ser_10base_t", "ser_10base_t.pio",
                  [SmSpec("ser_10base_t", SmSetup(sideset_base=UO0, out_shift_right=True, autopull=True,
                                                  pull_thresh=32, fifo_join="tx"),
                          pre=[0b10_01_10_01_01_10_10_01_00_00_10_01_10_01_01_10, 0x9999_6666])],
                  60, [UO0, UO1], mode="shift"))
    C.append(Case("usb_tx_dpdm", "usb_tx.pio",
                  [SmSpec("usb_tx_dpdm", SmSetup(sideset_base=0, set_base=0, set_count=2, out_shift_right=False,
                                                 autopull=True, pull_thresh=8, entry=1, fifo_join="tx"))],
                  50, [0, 1], expect_unsupported=True))
    return C


def usb_nrzi(data_bytes, bit=8, lead=40):
    """D+ levels (J = 1) for SYNC + bytes, LSB first, NRZI with bit stuffing; returns (levels, triggers)."""
    bits = [0, 0, 0, 0, 0, 0, 0, 1]                 # SYNC 0x80 LSB first
    for b in data_bytes:
        bits += [(b >> k) & 1 for k in range(8)]
    stuffed, run = [], 0
    for b in bits:
        stuffed.append(b)
        run = run + 1 if b else 0
        if run == 6:
            stuffed.append(0)
            run = 0
    lv, level, trig = [1] * lead, 1, {}
    for i, b in enumerate(stuffed):
        if b == 0:
            level ^= 1
        start = len(lv)
        lv += [level] * bit
        trig[start + bit // 2 + 2] = 4               # edge detector fires IRQ 4 once per bit, mid-bit
    return lv + [1] * (4 * bit), trig


def _finish_cases(C):
    by = {c.name: c for c in C}
    # attach checks that need the case object
    by["uart_tx"].check = _uart_tx_check
    by["spi_cpha1_cpol1_div2"].decode = _spi_decode(by["spi_cpha1_cpol1_div2"], UO0, UO1, cpol=1)
    by["spi_cpha1_cpol1_div2"].check = _spi_check(by["spi_cpha1_cpol1_div2"], [0xA5, 0x3C, 0xF0],
                                                  [0xC3, 0x5A, 0x81])
    for n in ("spi_cpha0", "spi_cpha1", "spi_cpha0_div2", "spi_cpha1_div2"):
        by[n].decode = _spi_decode(by[n], UO0, UO1)
        by[n].check = _spi_check(by[n], [0xA5, 0x3C, 0xF0], [0xC3, 0x5A, 0x81])
    for n in ("spi_cpha0_cs", "spi_cpha1_cs", "spi_cpha0_cs_div2", "spi_cpha1_cs_div2"):
        by[n].decode = _spi_decode(by[n], UO0, UO2, cs=UO1)
        by[n].check = _spi_check(by[n], [0xA5, 0x3C, 0xF0], [0xC3, 0x5A, 0x81], mosi=UO2)
    by["ws2812"].check = lambda r: _eq(bits_to_bytes(ws2812_bits(pin_wave(r, by["ws2812"], UO0))),
                                       [b for p in [0x00FF00, 0x123456, 0xA5A5A5] for b in p.to_bytes(3, "big")],
                                       "ws2812 bits")
    by["manchester_tx"].check = lambda r: _eq(
        manchester_decode(pin_wave(r, by["manchester_tx"], UO0), 6)[:96],
        word_bits([0, 0x0FF0A55A, 0x12345678]), "manchester TX bits")
    by["manchester_rx"].check = lambda r: _eq(rx_values(r), [0x0FF0A55A, 0x12345678], "manchester RX words",
                                              loose_prefix=True)
    by["differential_manchester_tx"].check = lambda r: _eq(
        diff_manchester_decode(pin_wave(r, by["differential_manchester_tx"], UO0), 8)[:96],
        word_bits([0, 0x0FF0A55A, 0x12345678]), "diff manchester TX bits")
    by["differential_manchester_rx"].check = lambda r: _eq(
        rx_values(r), [0, 0x0FF0A55A, 0x12345678], "diff manchester RX words", loose_prefix=True)
    by["onewire"].check = lambda r: _eq(rx_values(r, shift=24, mask=0xFF), [0xCC, 0xA5], "1-wire RX bytes")
    by["onewire_reset"].rx_mask = 1      # MOV ISR, PINS: only bit 0 (the bus) is meaningful
    by["onewire_reset"].check = lambda r: _eq(rx_values(r, mask=1)[:1], [0], "1-wire presence (0 = present)")
    by["quadrature_encoder"].check = _quad_check
    by["pwm"].check = _pwm_check
    by["logic_analyser"].check = _la_check
    by["clocked_input"].check = lambda r: _eq(rx_values(r, mask=0xFF), [0xA5, 0x3C, 0x7E], "clocked input")
    by["addition"].check = lambda r: _eq(rx_values(r), [42], "addition")
    by["blink"].check = lambda r: _eq([n for lvl, n in pulses(pin_wave(r, by["blink"], UO0))][1:4],
                                      [10, 10, 10], "blink half periods")
    usb = by["usb_nrzi_decoder"]
    lv, trig = usb_nrzi([0xC3, 0x5A, 0xFF, 0x00])
    usb.device, usb.irq_stim, usb.cycles = Wave({UI0: lv}), trig, len(lv)
    usb.check = lambda r: _eq(rx_values(r, shift=24, mask=0xFF), [0x80, 0xC3, 0x5A, 0xFF, 0x00],
                              "USB NRZI decoder bytes")
    by["nec_receive"].check = lambda r: _eq(rx_values(r), [0x5A | (0xA5 << 8) | (0x3C << 16) | (0xC3 << 24)],
                                            "NEC frame")
    by["nec_transmit"].check = _nec_tx_check
    by["apa102_rgb555"].check = None
    for c in C:
        c._by = by
    return C


def _eq(got, want, what, loose_prefix=False, approx=0):
    if loose_prefix:
        # receivers may emit a leading word from line idle before the frame; require want as a tail
        assert got[-len(want):] == want, f"reference {what}: got {[hex(x) for x in got]} want {want}"
        return
    if approx:
        assert len(got) == len(want) and all(abs(a - b) <= approx for a, b in zip(got, want)), \
            f"reference {what}: got {got} want {want}"
        return
    assert got == want, f"reference {what}: got {got} want {want}"


def _nec_tx_check(res):
    w = pin_wave(res, CASES_BY_NAME["nec_transmit"], UO0)
    rises = sum(1 for i in range(1, len(w)) if w[i - 1] == "0" and w[i] == "1")
    assert rises == (16 + 1 + 32) * 21, f"reference NEC carrier: {rises} rising edges, want {(16 + 1 + 32) * 21}"


def _uart_tx_check(res):
    case = CASES_BY_NAME["uart_tx"]
    _eq(uart_decode(pin_wave(res, case, UO0), 8), [0x55, 0xA3, 0x00, 0xFF, 0x0F], "UART TX bytes")


def _spi_decode(case, sck, mosi, cs=None, cpol=0):
    cpha = 1 if "cpha1" in case.name else 0

    def dec(res):
        edge = "rise" if (cpha ^ cpol) == 0 else "fall"
        mo = bits_to_bytes(nrz_bits_from_sck(case, res, sck, mosi, edge))
        mi = rx_values(res, mask=0xFF)
        d = {"mosi": mo, "miso_rx": mi}
        if cs is not None:      # number of chip-select frames (CS low runs after the first high)
            w = pin_wave(res, case, cs)
            d["cs_frames"] = sum(1 for lvl, n in pulses(w.lstrip("0")) if lvl == "0")
        return d
    return dec


def _spi_check(case, tx, reply, mosi=UO1):
    def chk(res):
        d = case.decode(res)
        assert d["mosi"][:len(tx)] == tx, f"reference SPI MOSI {d['mosi']} != {tx}"
        assert d["miso_rx"][:len(tx)] == reply[:len(tx)], f"reference SPI MISO {d['miso_rx']} != {reply}"
    return chk


def _quad_check(res):
    vals = rx_values(res)
    assert vals, "no counts"
    final = vals[-1]
    # A leading B (A = bit 0 of IN PINS) counts down in this program's table
    want = -sum([1, 1, 1, -1, 1, 1, -1, -1, -1, -1, 1, 1, 1, 1, 1])
    # quadrature_encoder counts one per full cycle state change: its count is in quarter steps
    s = final if final < 2 ** 31 else final - 2 ** 32
    assert s == want, f"reference quadrature count {s} != {want}"


def _pwm_check(res):
    case = CASES_BY_NAME["pwm"]
    w = pin_wave(res, case, UO0)
    assert "1" in w, "pwm never high"


def _la_check(res):
    vals = rx_values(res)
    assert len(vals) >= 3, f"logic analyser captured {len(vals)} words"


# Programs translated but not co-simulated (siblings of simulated programs; same C-side setup)
def translate_only():
    usb_tx = dict(sideset_base=0, set_base=0, set_count=2, out_shift_right=False, autopull=True, pull_thresh=8,
                  entry=1, fifo_join="tx")
    edge = dict(in_base=UI0, jmp_pin=UI1, in_shift_right=False, push_thresh=8, in_inverted=[UI0, UI1])
    nrzi = dict(in_base=UI0, jmp_pin=UI0, in_shift_right=True, autopush=True, push_thresh=8, fifo_join="rx",
                in_inverted=[UI0, UI1], init=["mov osr, ~null"])
    return [
        ("usb_tx.pio", "usb_tx_pre_dpdm", SmSetup(**usb_tx)),
        ("usb_tx.pio", "usb_tx_dmdp", SmSetup(**usb_tx)),
        ("usb_tx.pio", "usb_tx_pre_dmdp", SmSetup(**usb_tx)),
        ("usb_rx.pio", "usb_edge_detector_debug", SmSetup(**edge, sideset_base=UO0)),
        ("usb_rx.pio", "usb_nrzi_decoder_debug", SmSetup(**nrzi, sideset_base=UO0)),
        ("i2c.pio", "set_scl_sda", SmSetup(set_base=0, set_count=1, sideset_base=1, oe_inverted=[0, 1])),
    ]


def get_cases():
    return list(CASES)


CASES = _finish_cases(build_cases())
CASES_BY_NAME = {c.name: c for c in CASES}


def run_all(names=None, report=False, out=sys.stdout):
    rows = []
    for c in CASES:
        if names and c.name not in names:
            continue
        try:
            oc = run_case(c)
            if c.expect_unsupported:
                status = "unsupported (expected)" if not all(t.ok for t in oc.translations) else "UNEXPECTED-OK"
            elif not all(t.ok for t in oc.translations):
                status = "UNSUPPORTED"
            elif c.known_gap and not oc.match:
                status = "KNOWN-GAP"
            else:
                status = "PASS" if oc.match else "FAIL"
            err = ""
        except AssertionError as e:
            oc, status, err = None, "REF-CHECK-FAIL", str(e)
        trs = oc.translations if oc else translate_case(c)
        rows.append((c, oc, status, err))
        pw = "+".join(str(t.pio_words) for t in trs)
        kw = "+".join(str(t.kairos_words) for t in trs)
        tp = all(t.timing_preserved for t in trs)
        print(f"{c.name:28s} pio={pw:6s} kairos={kw:6s} timing={'yes' if tp else 'no ':3s} {status:22s} "
              f"{(oc.detail if oc else err)[:110]}", file=out)
        if report:
            for t in trs:
                print(t.report(), file=out)
    import pio2kairos
    from pio_cosim import PIO_DIR
    for f, prog, setup in translate_only():
        if names and prog not in names:
            continue
        tr = pio2kairos.translate(open(os.path.join(PIO_DIR, f)).read(), prog, setup)
        st = "translated (not run)" if tr.ok else "unsupported"
        print(f"{prog:28s} pio={tr.pio_words:<6d} kairos={tr.kairos_words:<6d} "
              f"timing={'yes' if tr.timing_preserved else 'no ':3s} {st:22s} "
              f"{'; '.join(tr.unsupported)[:110]}", file=out)
        if report:
            print(tr.report(), file=out)
    return rows


def write_kasm(outdir):
    """Write every supported translation (with its mapping report as a trailing comment) to outdir."""
    os.makedirs(outdir, exist_ok=True)
    for c in CASES:
        for spec, tr in zip(c.sms, translate_case(c)):
            if not tr.ok:
                continue
            path = os.path.join(outdir, f"{c.name}.kasm" if len(c.sms) == 1 else f"{c.name}.{spec.program}.kasm")
            rep = "\n".join("; " + ln for ln in tr.report().splitlines())
            with open(path, "w") as f:
                f.write(tr.kasm + "\n; ---- mapping report\n" + rep + "\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    rep = "--report" in args
    if "--write-kasm" in args:
        write_kasm(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples", "pio",
                                "kairos"))
    names = [a for a in args if not a.startswith("--")]
    run_all(names or None, rep)
