"""Reference peers and decoders, written from the protocol specifications (not from the Kairos programs).

Every peer is a small state machine stepped once per clock with the chip's pin levels; it returns the levels
it drives. Decoders work on recorded per-clock traces. Times are in clocks of the 45 MHz project clock.
"""


def bit(v, i):
    return (v >> i) & 1


def edges(trace):
    return [i for i in range(1, len(trace)) if trace[i] != trace[i - 1]]


# ============================================================================ SPI
class SpiTarget:
    """SPI peripheral per the Motorola SPI convention. CPOL = SCK idle level. CPHA 0: data valid while CS is
    asserted and before the first edge, sampled on leading edges, changed on trailing edges. CPHA 1: changed
    on leading edges, sampled on trailing edges. MSB first, 8-bit frames. `latency` = clocks from an SCK/CS
    change to the new MISO level (a real part's clock-to-output delay)."""

    def __init__(self, cpol, cpha, replies, latency=1):
        self.cpol, self.cpha = cpol, cpha
        self.replies = list(replies)
        self.latency = latency
        self.got = []                  # bytes received on MOSI
        self.prev_sck = None
        self.prev_cs = 1
        self.sr_in = self.nin = 0
        self.out_byte = 0xFF
        self.nout = 0
        self.miso = 1
        self.pipe = []
        self.armed = False
        self.sampled = False           # a bit of the loaded reply byte has been sampled

    def _load(self):
        self.out_byte = self.replies.pop(0) if self.replies else 0xFF
        self.nout = 0
        self.sampled = False

    def _shift_out(self):
        self.miso = bit(self.out_byte, 7 - self.nout) if self.nout < 8 else 1
        self.nout += 1

    def step(self, sck, mosi, cs):
        if not self.armed:                          # power-up: ignore the bus until CS_n has been high
            self.armed = cs == 1
            self.prev_sck, self.prev_cs = sck, cs
            return 1
        if cs == 0 and self.prev_cs == 1:          # selected
            assert sck == self.cpol, "SCK must be at its idle level when CS is asserted"
            self.sr_in = self.nin = 0
            self._load()
            if self.cpha == 0:
                self._shift_out()
        elif cs == 0 and self.prev_sck is not None and sck != self.prev_sck:
            leading = sck != self.cpol
            sample = leading if self.cpha == 0 else not leading
            if sample:
                self.sampled = True
                self.sr_in = (self.sr_in << 1) | mosi
                self.nin += 1
                if self.nin == 8:
                    self.got.append(self.sr_in & 0xFF)
                    self.sr_in = self.nin = 0
            else:
                if self.nout == 8:                    # first shift edge of the next byte: reload
                    self._load()
                self._shift_out()
        elif cs == 1 and self.prev_cs == 0:
            assert self.nin == 0, "CS deasserted in the middle of a byte"
            if not self.sampled:                    # reply loaded but never clocked out: keep it
                self.replies.insert(0, self.out_byte)
            self.miso = 1
        self.prev_sck, self.prev_cs = sck, cs
        self.pipe.append(self.miso)
        return self.pipe.pop(0) if len(self.pipe) > self.latency else self.pipe[0]


def spi_decode(sck, mosi, miso, cs, cpol, cpha):
    """Logic-analyser style SPI decode of per-clock traces. Returns (mosi_bytes, miso_bytes, frames) where
    frames are (cs_fall, cs_rise) clock pairs. Checks SCK idles at CPOL whenever CS changes and that whole
    bytes are transferred."""
    out_m, out_s, frames = [], [], []
    sel, sr_m, sr_s, n, start = False, 0, 0, 0, None
    for k in range(1, len(sck)):
        if cs[k] == 0 and cs[k - 1] == 1:
            assert sck[k] == cpol, f"SCK not idle ({cpol}) at CS assert, clock {k}"
            sel, n, start = True, 0, k
            continue
        if cs[k] == 1 and cs[k - 1] == 0 and sel:
            assert sck[k] == cpol, f"SCK not idle at CS deassert, clock {k}"
            assert n == 0, f"partial byte ({n} bits) at CS deassert, clock {k}"
            sel = False
            frames.append((start, k))
            continue
        if sel and sck[k] != sck[k - 1]:
            leading = sck[k] != cpol
            if leading == (cpha == 0):            # sampling edge: both sides latch what was on the wire
                sr_m = (sr_m << 1) | mosi[k - 1]
                sr_s = (sr_s << 1) | miso[k - 1]
                n += 1
                if n == 8:
                    out_m.append(sr_m & 0xFF)
                    out_s.append(sr_s & 0xFF)
                    n = 0
    return out_m, out_s, frames


class SpiController:
    """Drives SCK/MOSI/CS_n to a target with a fixed half period and samples MISO on the sampling edge,
    reading the target's pin one clock before the edge. transfers: list of byte lists, one per CS frame."""

    def __init__(self, cpol, cpha, transfers, half, gap=20, start=10):
        self.cpol, self.cpha, self.half = cpol, cpha, half
        self.wave = []                 # (sck, mosi, cs, sample_here)
        t = [(cpol, 0, 1, False)] * start
        for frame in transfers:
            t += [(cpol, 0, 0, False)] * half
            for byte in frame:
                for i in range(8):
                    b = bit(byte, 7 - i)
                    lead, trail = 1 - cpol, cpol
                    if cpha == 0:
                        t += [(cpol, b, 0, False)] * half
                        t += [(lead, b, 0, True)] + [(lead, b, 0, False)] * (half - 1)
                    else:
                        t += [(lead, b, 0, False)] * half
                        t += [(trail, b, 0, True)] + [(trail, b, 0, False)] * (half - 1)
                t += [(cpol, 0, 0, False)] * half    # gap between bytes (SCK idle, CS held)
            t += [(cpol, 0, 0, False)] * half + [(cpol, 0, 1, False)] * gap
        self.wave = t
        self.got = []
        self.sr = self.n = 0

    def step(self, k, miso):
        k = self.k = getattr(self, "k", -1) + 1       # own time base: clocks since the first call
        if k >= len(self.wave):
            return self.cpol, 0, 1
        sck, mosi, cs, sample = self.wave[k]
        if sample:
            self.sr = (self.sr << 1) | miso
            self.n += 1
            if self.n == 8:
                self.got.append(self.sr & 0xFF)
                self.sr = self.n = 0
        return sck, mosi, cs

    def done(self, k):
        return k >= len(self.wave)


# ============================================================================ I2C (NXP UM10204)
I2C_STD = dict(tLOW=4.7e-6, tHIGH=4.0e-6, tHD_STA=4.0e-6, tSU_STA=4.7e-6, tSU_STO=4.0e-6, tBUF=4.7e-6,
               tSU_DAT=250e-9)
I2C_FAST = dict(tLOW=1.3e-6, tHIGH=0.6e-6, tHD_STA=0.6e-6, tSU_STA=0.6e-6, tSU_STO=0.6e-6, tBUF=1.3e-6,
                tSU_DAT=100e-9)
CLK = 45e6


def i2c_decode(scl, sda, timing=None, start=1):
    """Bus analyser. Returns events: ("S",), ("Sr",), ("P",), ("B", byte, ack_bit). SDA may change only while
    SCL is low, except for START/STOP. With `timing` (I2C_STD / I2C_FAST) checks the UM10204 minimums.
    Returns (events, measured) where measured holds the minimum of each timing parameter seen (seconds)."""
    ev, bits, busy = [], [], False
    meas = {}
    last = {"scl_rise": None, "scl_fall": None, "start": None, "stop": None, "sda_change": None}

    def note(name, clocks):
        t = clocks / CLK
        meas[name] = min(meas.get(name, t), t)

    for k in range(start, len(scl)):
        s0, s1, d0, d1 = scl[k - 1], scl[k], sda[k - 1], sda[k]
        if d0 != d1 and s0 == 1 and s1 == 1:            # START / STOP
            if d1 == 0:
                ev.append(("Sr",) if busy else ("S",))
                if busy and last["scl_rise"] is not None:
                    note("tSU_STA", k - last["scl_rise"])
                if not busy and last["stop"] is not None:
                    note("tBUF", k - last["stop"])
                assert len(bits) <= 1, f"START after {len(bits)} bits of a byte, clock {k}"
                busy, bits = True, []
                last["start"] = k
            else:
                ev.append(("P",))
                if last["scl_rise"] is not None:
                    note("tSU_STO", k - last["scl_rise"])
                # the SCL rise that precedes a STOP looks like the first bit of a byte; more is an error
                assert len(bits) <= 1, f"STOP after {len(bits)} bits of a byte, clock {k}"
                busy, bits = False, []
                last["stop"] = k
            continue
        if d0 != d1:
            last["sda_change"] = k
        if s0 == 0 and s1 == 1:                        # SCL rises: a bit is sampled
            if last["scl_fall"] is not None:
                note("tLOW", k - last["scl_fall"])
            if last["sda_change"] is not None and busy:
                note("tSU_DAT", k - last["sda_change"])
            last["scl_rise"] = k
            if busy:
                bits.append(d1)
                if len(bits) == 9:
                    byte = sum(b << (7 - i) for i, b in enumerate(bits[:8]))
                    ev.append(("B", byte, bits[8]))
                    bits = []
        elif s0 == 1 and s1 == 0:
            if last["scl_rise"] is not None:
                note("tHIGH", k - last["scl_rise"])
            if last["start"] is not None and (last["scl_fall"] or -1) < last["start"]:
                note("tHD_STA", k - last["start"])
            last["scl_fall"] = k
    if timing:
        for name, tmin in timing.items():
            if name in meas:
                assert meas[name] >= tmin * 0.999, f"{name} = {meas[name] * 1e6:.3f} us < {tmin * 1e6:.3f} us"
    return ev, meas


class I2cTarget:
    """I2C target with a 7-bit address and a 256-byte register file with an auto-incrementing pointer
    (24Cxx-style): write [reg, data...], read from the pointer. Optional clock stretching after every ACK.
    step(scl, sda) takes the bus levels and returns (pull_scl_low, pull_sda_low) for the next clock."""

    def __init__(self, addr, stretch=0, mem=None):
        self.addr = addr
        self.stretch = stretch
        self.mem = dict(enumerate(mem or []))
        self.ptr = 0
        self.prev = (1, 1)
        self.state = "idle"
        self.bits = []
        self.sda_low = False
        self.scl_hold = 0
        self.rw = 0
        self.first = True
        self.tx = None
        self.writes = []        # bytes written to us, per transaction
        self.events = []

    def step(self, scl, sda):
        ps, pd = self.prev
        self.prev = (scl, sda)
        if self.scl_hold:
            self.scl_hold -= 1
        if ps == 1 and scl == 1 and pd != sda:
            if sda == 0:
                self.state, self.bits, self.sda_low = "addr", [], False
                self.events.append("S")
            else:
                self.state, self.sda_low = "idle", False
                self.events.append("P")
            return self._out()
        if self.state == "idle":
            return self._out()
        if ps == 0 and scl == 1:                          # rising: sample
            if self.state in ("addr", "write"):
                self.bits.append(sda)
            elif self.state == "read_ack":
                self.state = "read" if sda == 0 else "idle"   # controller ACK -> next byte, NACK -> done
                if sda == 0:
                    self._load()
        elif ps == 1 and scl == 0:                        # falling: drive the next bit
            if self.state in ("addr", "write") and len(self.bits) == 8:
                byte = sum(b << (7 - i) for i, b in enumerate(self.bits))
                self.bits = []
                if self.state == "addr":
                    if byte >> 1 != self.addr:
                        self.state = "idle"
                        return self._out()
                    self.rw, self.first = byte & 1, True
                    if not self.rw:
                        self.writes.append([])
                    self.sda_low = True
                    self.state = "ack_r" if self.rw else "ack_w"
                else:
                    if self.first:
                        self.ptr, self.first = byte, False
                    else:
                        self.mem[self.ptr] = byte
                        self.ptr = (self.ptr + 1) & 0xFF
                    self.writes[-1].append(byte)
                    self.sda_low = True
                    self.state = "ack_w"
            elif self.state == "ack_w":                    # end of our ACK clock
                self.sda_low = False
                self.state = "write"
                self.scl_hold = self.stretch
            elif self.state == "ack_r":
                self.scl_hold = self.stretch
                self.state = "read"
                self._load()
                self._drive()
            elif self.state == "read":
                self._drive()
        return self._out()

    def _load(self):
        self.tx = [(self.mem.get(self.ptr, 0xFF) >> (7 - i)) & 1 for i in range(8)]
        self.ptr = (self.ptr + 1) & 0xFF

    def _drive(self):
        if self.tx:
            self.sda_low = self.tx.pop(0) == 0
        else:                                             # 8 bits done: release for the controller's ACK
            self.sda_low = False
            self.state = "read_ack"

    def _out(self):
        return self.scl_hold > 0, self.sda_low


class I2cController:
    """Reference I2C controller. ops: ("start",), ("stop",), ("write", byte), ("read", ack_bit).
    tq = quarter of the bit time in clocks. Honours clock stretching. step(scl, sda) -> (scl_drive, sda_drive)
    with 1 = release, 0 = pull low. Results: self.acks (per write), self.reads (bytes read)."""

    def __init__(self, ops, tq, lead=20):
        self.tq = tq
        self.acks, self.reads = [], []
        self.bus = (1, 1)
        self.drive = (1, 1)
        self.gen = self._run(ops, lead)

    def step(self, scl, sda):
        self.bus = (scl, sda)
        try:
            self.drive = next(self.gen)
        except StopIteration:
            pass
        return self.drive

    def _hold(self, scl, sda, n):
        for _ in range(n):
            yield scl, sda

    def _release_scl(self, sda):
        yield 1, sda
        while self.bus[0] == 0:                      # stretched by the target
            yield 1, sda

    def _bit(self, b):
        yield from self._hold(0, self.drive[1], self.tq)
        yield from self._hold(0, b, self.tq)
        yield from self._release_scl(b)
        yield from self._hold(1, b, self.tq - 1)
        got = self.bus[1]
        yield from self._hold(1, b, self.tq)
        return got

    def _run(self, ops, lead):
        busy = False
        yield from self._hold(1, 1, lead)
        for op in ops:
            if op[0] == "start":
                if busy:                                 # repeated START: SCL low, release SDA, SCL high
                    yield from self._hold(0, self.drive[1], self.tq)
                    yield from self._hold(0, 1, self.tq)
                    yield from self._release_scl(1)
                    yield from self._hold(1, 1, 2 * self.tq)
                yield from self._hold(1, 0, 2 * self.tq)
                yield from self._hold(0, 0, self.tq)
                busy = True
            elif op[0] == "stop":
                busy = False
                yield from self._hold(0, self.drive[1], self.tq)
                yield from self._hold(0, 0, self.tq)
                yield from self._release_scl(0)
                yield from self._hold(1, 0, 2 * self.tq)
                yield from self._hold(1, 1, 2 * self.tq)
            elif op[0] == "write":
                for i in range(8):
                    yield from self._bit((op[1] >> (7 - i)) & 1)
                self.acks.append((yield from self._bit(1)))
            elif op[0] == "read":
                v = 0
                for i in range(8):
                    v = (v << 1) | (yield from self._bit(1))
                self.reads.append(v)
                yield from self._bit(op[1])
        while True:
            yield self.drive


# ============================================================================ 1-Wire (Maxim AN126, DS18B20 datasheet)
US = 45          # clocks per microsecond (45 MHz project clock)


def crc8_maxim(data):
    """Dallas/Maxim CRC-8, polynomial x^8 + x^5 + x^4 + 1, LSB first (reflected 0x8C), init 0."""
    crc = 0
    for byte in data:
        for i in range(8):
            mix = (crc ^ (byte >> i)) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
    return crc


class OneWireDevice:
    """A DS18B20-like slave: READ ROM (0x33), SKIP ROM (0xCC), WRITE SCRATCHPAD (0x4E, 3 bytes) and READ
    SCRATCHPAD (0xBE, 9 bytes with CRC). Timing from the datasheet: reset is recognised after >= 480 us low,
    presence pulse after 30 us (tPDH 15-60) for 120 us (tPDL 60-240), write slots are sampled 30 us after the
    falling edge (window 15-60). A 0 is sent by holding the line low from the falling edge for only
    `hold0_us` = 15 us, the minimum the datasheet guarantees (read data valid for 15 us after the falling
    edge; the master must sample within that window, tMSR). A master that samples later than 15 us reads 1.
    step(bus) returns True while the device pulls the line low (applied from the next clock)."""

    def __init__(self, rom, hold0_us=15):
        self.hold0 = hold0_us * US
        self.rom = list(rom) + [crc8_maxim(rom)]
        self.scratch = [0x50, 0x05, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10]
        self.prev = 1
        self.low_since = None
        self.t = 0
        self.pull_until = -1
        self.presence_at = None
        self.slot_sample = None
        self.rx_bits, self.tx_bits = [], []
        self.mode = "idle"          # idle | rom | func | wscratch | tx
        self.need = 0
        self.received = []          # every byte the master wrote, per reset
        self.resets = []            # reset low durations in clocks

    def step(self, bus):
        t = self.t = self.t + 1
        if self.prev == 1 and bus == 0:
            self.low_since = t
            if self.mode != "idle" and t > self.pull_until:      # a slot begins
                if self.mode == "tx":
                    b = self.tx_bits.pop(0)
                    if not b:
                        self.pull_until = t + self.hold0
                    if not self.tx_bits:
                        self.mode = "idle"
                else:
                    self.slot_sample = t + 30 * US
        if self.prev == 0 and bus == 1 and self.low_since is not None:
            low = t - self.low_since
            if low >= 480 * US and t > self.pull_until:
                self.resets.append(low)
                self.presence_at = t + 30 * US
                self.mode, self.rx_bits, self.slot_sample = "rom", [], None
                self.received.append([])
        if self.presence_at == t:
            self.pull_until = t + 120 * US
            self.presence_at = None
        if self.slot_sample == t:
            self.slot_sample = None
            self._bit(bus)
        self.prev = bus
        return t < self.pull_until

    def _bit(self, b):
        self.rx_bits.append(b)
        if len(self.rx_bits) < 8:
            return
        byte = sum(v << i for i, v in enumerate(self.rx_bits))
        self.rx_bits = []
        self.received[-1].append(byte)
        if self.mode == "rom":
            if byte == 0x33:
                self._send(self.rom)
            elif byte == 0xCC:
                self.mode = "func"
            else:
                self.mode = "idle"
        elif self.mode == "func":
            if byte == 0x4E:
                self.mode, self.need = "wscratch", 3
            elif byte == 0xBE:
                self._send(self.scratch + [crc8_maxim(self.scratch)])
            else:
                self.mode = "idle"
        elif self.mode == "wscratch":
            idx = 2 + (3 - self.need)
            self.scratch[idx] = byte
            self.need -= 1
            if not self.need:
                self.mode = "idle"

    def _send(self, data):
        self.tx_bits = [(v >> i) & 1 for v in data for i in range(8)]
        self.mode = "tx"


def onewire_slots(bus, start):
    """Decode a 1-Wire bus trace into ("R", low_clocks) resets and ("S", low_clocks, sampled_bit_at_15us)."""
    out, k = [], start
    while k < len(bus):
        if bus[k - 1] == 1 and bus[k] == 0:
            j = k
            while j < len(bus) and bus[j] == 0:
                j += 1
            low = j - k
            if low >= 480 * US:
                out.append(("R", low, k))
            else:
                out.append(("S", low, k))
            k = j
        k += 1
    return out


# ============================================================================ WS2812 (Worldsemi WS2812B datasheet)
def ws2812_decode(trace, start, clk=CLK):
    """Decode pulses: high 0.25-0.55 us = 0, 0.65-0.95 us = 1 (datasheet T0H 0.4 / T1H 0.8 us +-150 ns).
    A low gap of >= 50 us latches. Returns (frames, periods): frames = list of [GRB words] between latches,
    periods = bit periods (rise to rise) inside frames, in clocks."""
    frames, cur, bits, periods = [], [], [], []
    k, last_rise = start, None
    while k < len(trace):
        if trace[k - 1] == 0 and trace[k] == 1:
            if last_rise is not None:
                gap = k - last_rise
                if gap >= 50e-6 * clk:
                    assert not bits, f"latch in the middle of a pixel ({len(bits)} bits)"
                    if cur:
                        frames.append(cur)
                    cur = []
                else:
                    periods.append(gap)
            j = k
            while j < len(trace) and trace[j] == 1:
                j += 1
            high = (j - k) / clk
            if 0.25e-6 <= high <= 0.55e-6:
                bits.append(0)
            elif 0.65e-6 <= high <= 0.95e-6:
                bits.append(1)
            else:
                raise AssertionError(f"pulse of {high * 1e6:.2f} us at clock {k}")
            if len(bits) == 24:
                cur.append(sum(b << (23 - i) for i, b in enumerate(bits)))
                bits = []
            last_rise = k
            k = j
        k += 1
    if cur:
        frames.append(cur)
    return frames, periods


# ============================================================================ UART with a 9th bit
def parity(v):
    return bin(v).count("1") & 1


def uart_decode9(trace, bit, start=1):
    """Asynchronous serial decoder: falling edge on an idle-high line = start bit; sample at mid-bit;
    returns [(value_of_9_bits, stop_bit, start_clock)]. Bits are LSB first."""
    out, i = [], max(start, 1)
    while i < len(trace):
        if trace[i - 1] == 1 and trace[i] == 0:
            mid = i + bit // 2
            if mid + 10 * bit >= len(trace):
                break
            assert trace[mid] == 0, f"start bit glitch at {i}"
            v = sum(trace[mid + (k + 1) * bit] << k for k in range(9))
            out.append((v, trace[mid + 10 * bit], i))
            i = mid + 10 * bit
        i += 1
    return out


def uart_wave9(frames, bit, idle=50):
    """Waveform for frames given as (9-bit value, stop_bit) with `bit` clocks per bit (may be fractional)."""
    w = [1] * idle
    t = 0.0
    for v, stop in frames:
        levels = [0] + [(v >> k) & 1 for k in range(9)] + [stop, 1, 1]
        for lv in levels:
            t += bit
            n = int(round(t)) - 0
            w += [lv] * (n - (len(w) - idle))
    return w + [1] * idle


# ============================================================================ DMX512 (ANSI E1.11)
def dmx_decode(trace, start, bit=4 * US):
    """Returns packets [(break_clocks, mab_clocks, [start code, slots...])]. A BREAK is a low of >= 88 us;
    slots are 8N2 frames (both stop bits must be high)."""
    packets, k = [], start
    while k < len(trace):
        if trace[k - 1] == 1 and trace[k] == 0:
            j = k
            while j < len(trace) and trace[j] == 0:
                j += 1
            low = j - k
            if low >= 88 * US:
                m = j
                while m < len(trace) and trace[m] == 1:
                    m += 1
                packets.append([low, m - j, []])
                k = m
                continue
            assert packets, "frame before the first BREAK"
            mid = k + bit // 2
            if mid + 10 * bit >= len(trace):
                break
            v = sum(trace[mid + (i + 1) * bit] << i for i in range(8))
            assert trace[mid + 9 * bit] == 1 and trace[mid + 10 * bit] == 1, "missing stop bits"
            packets[-1][2].append(v)
            k = mid + 10 * bit
        k += 1
    return packets


# ============================================================================ CAN 2.0 (Bosch CAN spec 2.0, part A)
def can_crc15(bits):
    """CAN CRC as in the spec's pseudo code: CRC_RG = 0; for each bit: CRCNXT = NXTBIT ^ CRC_RG(14);
    shift left; if CRCNXT: CRC_RG ^= 0x4599."""
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def can_frame_bits(ident, data, rtr=0):
    """Unstuffed bits of a standard (11-bit id) data frame from SOF to the end of the data field."""
    bits = [0] + [(ident >> (10 - i)) & 1 for i in range(11)] + [rtr, 0, 0]
    bits += [(len(data) >> (3 - i)) & 1 for i in range(4)]
    for byte in data:
        bits += [(byte >> (7 - i)) & 1 for i in range(8)]
    return bits


def can_decode(trace, bit, start=1):
    """Decode one frame per SOF from an idle-recessive NRZ trace. Returns
    [(ident, rtr, data, crc_ok, edges_on_grid)] and asserts on stuffing and form errors. Stuffing covers
    SOF through the last CRC bit (spec 2.0A, 5): a stuff bit owed after the 5th equal bit at the end of the
    CRC sequence is part of the frame and must be the complement. Between frames, the 3-bit intermission
    after EOF must be recessive before the next SOF."""
    out, k = [], max(start, 1)
    prev_end = None
    while k < len(trace):
        if not (trace[k - 1] == 1 and trace[k] == 0):
            k += 1
            continue
        sof = k
        assert prev_end is None or sof - prev_end >= 3 * bit, \
            f"SOF {sof - prev_end} clocks after the previous EOF: intermission is 3 bits ({3 * bit} clocks)"
        raw = []
        i = 0
        while sof + i * bit + bit // 2 < len(trace) and len(raw) < 200:
            raw.append(trace[sof + i * bit + bit // 2])
            i += 1
        # destuff from SOF until the end of the CRC sequence
        bits, run, last, j = [], 0, None, 0
        need = None
        while need is None or len(bits) < need:
            b = raw[j]
            j += 1
            if run == 5:                      # this is a stuff bit: must be the complement
                assert b != last, f"stuff error at raw bit {j - 1}"
                run, last = 1, b
                continue
            run = run + 1 if b == last else 1
            last = b
            bits.append(b)
            if len(bits) == 19:
                dlc = sum(bits[15 + i] << (3 - i) for i in range(4))
                n = min(dlc, 8) if bits[12] == 0 else 0
                need = 19 + 8 * n + 15
        if run == 5:                          # stuff bit owed after the last CRC bit
            assert raw[j] != last, f"stuff error after the CRC sequence at raw bit {j}"
            j += 1
        tail = raw[j:j + 10]
        assert tail == [1] * 10, f"CRC delimiter/ACK/EOF not recessive: {tail}"
        ident = sum(bits[1 + i] << (10 - i) for i in range(11))
        n = (need - 34) // 8
        data = [sum(bits[19 + 8 * b + i] << (7 - i) for i in range(8)) for b in range(n)]
        crc_rx = sum(bits[need - 15 + i] << (14 - i) for i in range(15))
        crc_ok = crc_rx == can_crc15(bits[:need - 15])
        frame_end = sof + (j + 10) * bit
        e = [x for x in edges(trace[:frame_end]) if x >= sof]
        out.append((ident, bits[12], data, crc_ok, all((x - sof) % bit == 0 for x in e)))
        k = prev_end = frame_end
    return out


# ============================================================================ Manchester
def manchester_bits_of_frame(payload):
    data = [0x55, 0x55, 0xD5, len(payload)] + list(payload)
    return [(b >> i) & 1 for b in data for i in range(8)]


def manchester_wave(bits, period, thomas=False, idle=0, lead=40, tail=40):
    """IEEE 802.3: bit b = (not b) in the first half, b in the second half; G.E. Thomas inverted."""
    w = [idle] * lead
    t = 0.0
    for b in bits:
        first, second = (b, 1 - b) if thomas else (1 - b, b)
        for lv in (first, second):
            t += period / 2
            w += [lv] * (int(round(t)) - (len(w) - lead))
    return w + [idle] * tail


def manchester_decode(trace, period, start, thomas=False):
    """Decode from the first edge after `start`, taken as a mid-bit edge: value = level a quarter bit
    after each mid-bit point (IEEE), inverted for Thomas. Stops when no edge is seen for 2 periods.
    Also returns whether every edge is on the half-bit grid."""
    e = [x for x in edges(trace) if x >= start]
    bits, mid = [], e[0]
    last_edge = e[0]
    es = set(e)
    while mid + period // 4 < len(trace):
        if any(x in es for x in range(mid - period // 4, mid + period // 4 + 1)):
            last_edge = mid
        if mid - last_edge > 2 * period:
            break
        v = trace[mid + period // 4]
        bits.append(1 - v if thomas else v)
        mid += period
    on_grid = all((x - e[0]) % (period // 2) == 0 for x in e if x < e[0] + len(bits) * period - period // 2)
    return bits, on_grid


# ============================================================================ NEC IR (NEC uPD6121 protocol)
def ir_bursts(trace, start, carrier):
    """Group edges into carrier bursts: returns [(start, end)] where a gap > 2 carrier periods ends a burst."""
    e = [x for x in edges(trace) if x >= start]
    rises = [x for x in e if trace[x] == 1]
    bursts = []
    for r in rises:
        if bursts and r - bursts[-1][1] <= 2 * carrier:
            bursts[-1][1] = r + carrier // 2
            bursts[-1][2].append(r)
        else:
            bursts.append([r, r + carrier // 2, [r]])
    return bursts


def nec_decode(trace, start, unit, carrier):
    """NEC frame decoder: leader 16 units burst + 8 units space; bits: 1 unit burst + 1 (0) or 3 (1) units
    space; final burst. Tolerance +-10 % (receivers usually accept more). Returns (frame_word, carrier_ok)."""
    b = ir_bursts(trace, start, carrier)
    assert len(b) == 34, f"{len(b)} bursts"

    def near(x, units):
        return abs(x - units * unit) <= 0.1 * units * unit

    assert near(b[0][1] - b[0][0], 16), "leader burst"
    assert near(b[1][0] - b[0][1], 8), "leader space"
    word = 0
    for i in range(32):
        s, e_ = b[1 + i][0], b[1 + i][1]
        assert near(e_ - s, 1), f"burst {i}"
        space = b[2 + i][0] - e_
        assert near(space, 1) or near(space, 3), f"space {i}: {space}"
        word |= int(near(space, 3)) << i
    assert near(b[33][1] - b[33][0], 1)
    periods = {y - x for bb in b for x, y in zip(bb[2], bb[2][1:])}
    return word, periods


# ============================================================================ PS/2 (IBM PS/2 hardware interface)
class Ps2Host:
    """PS/2 host side. Device-to-host: sample DATA on every CLK falling edge, 11-bit frames, check start 0,
    odd parity, stop 1, clock 10-16.7 kHz, data stable >= 5 us before each falling edge.
    Host-to-device: commands [(not_before_clock, byte)]: inhibit (CLK low 110 us, DATA low after 100 us),
    release CLK, then put a bit on DATA after each falling edge (d0-d7, parity, stop), and read the device's
    ACK (DATA low) at the 11th falling edge. step(clk, data) -> (clk_drive, data_drive), 1 = release."""

    def __init__(self, commands=()):
        self.cmds = list(commands)
        self.t = 0
        self.prev = (1, 1)
        self.mode = "idle"
        self.bits, self.falls = [], []
        self.last_data_change = 0
        self.rx, self.acks, self.periods, self.setups = [], [], [], []
        self.drive = (1, 1)
        self.until = 0
        self.txbits = []
        self.armed, self.idle_for = False, 0

    def step(self, clk, data):
        t = self.t = self.t + 1
        pclk, pdata = self.prev
        self.prev = (clk, data)
        if not self.armed:              # wait for an idle bus (both high for 50 us), e.g. after power-up
            self.idle_for = self.idle_for + 1 if clk and data else 0
            self.armed = self.idle_for >= 50 * US
            return self.drive
        if data != pdata:
            self.last_data_change = t
        fall = pclk == 1 and clk == 0
        if self.mode == "idle" and self.cmds and t >= self.cmds[0][0] and not self.bits and clk and data:
            byte = self.cmds.pop(0)[1]
            par = 1 ^ (bin(byte).count("1") & 1)
            self.txbits = [(byte >> i) & 1 for i in range(8)] + [par, 1]
            self.mode, self.until = "inhibit", t + 110 * US
            self.drive = (0, 1)
            return self.drive
        if self.mode == "inhibit":
            if t >= self.until - 10 * US:
                self.drive = (0, 0)
            if t >= self.until:
                self.drive, self.mode, self.nfall = (1, 0), "tx", 0
            return self.drive
        if self.mode == "tx":
            if fall:
                self.nfall += 1
                if self.nfall <= 10:
                    self.drive = (1, self.txbits[self.nfall - 1])
                else:
                    self.acks.append(data == 0)
                    self.mode, self.drive = "idle", (1, 1)
            return self.drive
        if fall:                                          # device-to-host bit
            self.setups.append(t - self.last_data_change)
            if self.falls:
                self.periods.append(t - self.falls[-1])
            self.falls.append(t)
            self.bits.append(data)
            if len(self.bits) == 11:
                b = self.bits
                assert b[0] == 0, "start bit"
                assert b[10] == 1, "stop bit"
                byte = sum(v << i for i, v in enumerate(b[1:9]))
                assert (sum(b[1:10]) & 1) == 1, "odd parity"
                self.rx.append(byte)
                self.bits, self.falls = [], []
        return self.drive


# ============================================================================ JTAG (IEEE 1149.1)
TAP_NEXT = {   # state: (next if TMS=0, next if TMS=1)
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SELDR"), "SELDR": ("CAPDR", "SELIR"), "CAPDR": ("SHDR", "EX1DR"),
    "SHDR": ("SHDR", "EX1DR"), "EX1DR": ("PAUSEDR", "UPDR"), "PAUSEDR": ("PAUSEDR", "EX2DR"),
    "EX2DR": ("SHDR", "UPDR"), "UPDR": ("RTI", "SELDR"), "SELIR": ("CAPIR", "TLR"), "CAPIR": ("SHIR", "EX1IR"),
    "SHIR": ("SHIR", "EX1IR"), "EX1IR": ("PAUSEIR", "UPIR"), "PAUSEIR": ("PAUSEIR", "EX2IR"),
    "EX2IR": ("SHIR", "UPIR"), "UPIR": ("RTI", "SELDR"),
}


class JtagTap:
    """One TAP with a 4-bit IR: IDCODE (0001, the instruction after reset), BYPASS (1111), USER (1000, an
    8-bit read/write data register). TMS/TDI are sampled on TCK rising edges; TDO changes on falling edges
    (after `latency` clocks)."""
    IR_IDCODE, IR_BYPASS, IR_USER = 0b0001, 0b1111, 0b1000

    def __init__(self, idcode, latency=1):
        self.idcode = idcode
        self.state = "TLR"
        self.ir = self.IR_IDCODE
        self.user = 0x3C
        self.sr = 0
        self.srlen = 0
        self.tdo = 1
        self.prev_tck = 0
        self.pipe = [1] * latency
        self.setup_viol = 0
        self.prev_in = (0, 0)
        self.trace = []

    def _dr(self):
        return {self.IR_IDCODE: (self.idcode, 32), self.IR_USER: (self.user, 8)}.get(self.ir, (0, 1))

    def step(self, tck, tdi, tms):
        if tck == 1 and self.prev_tck == 0:                  # rising: sample, act on the current state
            if (tdi, tms) != self.prev_in:
                self.setup_viol += 1                          # TDI/TMS changed on the rising edge itself
            s = self.state
            if s == "CAPIR":
                self.sr, self.srlen = 0b0001, 4
            elif s == "CAPDR":
                self.sr, self.srlen = self._dr()
            elif s in ("SHIR", "SHDR"):
                self.sr = (self.sr >> 1) | (tdi << (self.srlen - 1))
            elif s == "UPIR":
                pass
            self.state = TAP_NEXT[s][tms]
            if self.state == "TLR":
                self.ir = self.IR_IDCODE
            if self.state == "UPIR":
                self.ir = self.sr & 0xF
            if self.state == "UPDR" and self.ir == self.IR_USER:
                self.user = self.sr & 0xFF
            self.trace.append(self.state)
        elif tck == 0 and self.prev_tck == 1:                # falling: drive TDO in shift states
            self.tdo = self.sr & 1 if self.state in ("SHIR", "SHDR") else 1
        self.prev_tck = tck
        self.prev_in = (tdi, tms)
        self.pipe.append(self.tdo)
        return self.pipe.pop(0)


class JtagHost:
    """Host-side helper (would live in the host library): TAP sequences as (tdi, tms) cycles."""

    def __init__(self):
        self.cycles = []
        self.marks = []           # (start index, n) of data shifts whose TDO we want

    def reset(self):
        self.cycles += [(0, 1)] * 5 + [(0, 0)]               # Test-Logic-Reset, then Run-Test/Idle

    def shift(self, ir, value, n):
        self.cycles += [(0, 1), (0, 1), (0, 0), (0, 0)] if ir else [(0, 1), (0, 0), (0, 0)]
        self.marks.append((len(self.cycles), n))
        self.cycles += [((value >> i) & 1, int(i == n - 1)) for i in range(n)]
        self.cycles += [(0, 1), (0, 0)]                       # Update, Run-Test/Idle

    def words(self):
        out = []
        for i in range(0, len(self.cycles), 14):
            chunk = self.cycles[i:i + 14]
            w = (len(chunk) - 1) << 28
            for j, (tdi, tms) in enumerate(chunk):
                w |= tdi << (2 * j) | tms << (2 * j + 1)
            out.append(w)
        return out

    def results(self, rx_words):
        tdo = []
        for i, w in enumerate(rx_words):
            n = min(14, len(self.cycles) - 14 * i)
            v = w >> (32 - n)
            tdo += [(v >> j) & 1 for j in range(n)]
        return [sum(tdo[s + i] << i for i in range(n)) for s, n in self.marks]


# ============================================================================ SWD (ARM ADIv5.2 SW-DP)
def swd_request(apndp, rnw, addr):
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    par = apndp ^ rnw ^ a2 ^ a3
    bits = [1, apndp, rnw, a2, a3, par, 0, 1]
    return sum(b << i for i, b in enumerate(bits))


class SwdTarget:
    """SW-DP: line reset (>= 50 cycles with SWDIO high), 8-bit requests checked for start/parity/stop/park,
    one turnaround cycle, ACK OK (001), 32 data bits + even parity, turnaround. DP registers: IDCODE (read
    0x0), CTRL/STAT (0x4, power-up requests acknowledged in bits 31/29), SELECT (write 0x8), RDBUFF (0xC).
    Bits are sampled on SWCLK rising edges; the target drives SWDIO after rising edges (`latency` clocks).
    Data setup (ADIv5 Tis): SWDIO from the host must be stable before the rising edge, so a change in the
    same clock as SWCLK rises (while the target is not driving) counts in `setup_viol`.
    step(swclk, swdio) -> level driven, or None when not driving."""

    def __init__(self, idcode, latency=1):
        self.idcode = idcode
        self.ctrl = 0
        self.prev = 0
        self.ones = 0
        self.reset_seen = False
        self.state = "idle"
        self.bits = []
        self.out = []           # levels to drive, one per rising edge
        self.drive = None
        self.pipe = [None] * latency
        self.log = []
        self.errors = 0
        self.setup_viol = 0
        self.prev_io = 1
        self.driving = None     # level this target put on the line for the current clock (last return)

    def _reg_read(self, addr):
        return {0x0: self.idcode, 0x4: self.ctrl, 0xC: self.ctrl}.get(addr, 0)

    def step(self, swclk, swdio):
        if swclk == 1 and self.prev == 0:
            if self.driving is None and swdio != self.prev_io:
                self.setup_viol += 1                     # host changed SWDIO on the rising edge itself
            self._rise(swdio)
        self.prev = swclk
        self.prev_io = swdio
        self.pipe.append(self.drive)
        self.driving = self.pipe.pop(0)
        return self.driving

    def _rise(self, b):
        if self.state == "drive":                       # we own the line: next bit
            if self.out:
                self.drive = self.out.pop(0)
                return
            self.drive, self.state = None, self.after_drive
            if self.state == "idle":
                return
        if self.drive is None and self.state != "drive":
            self.ones = self.ones + 1 if b else 0
            if self.ones >= 50:
                self.reset_seen, self.state, self.bits = True, "idle", []
                return
        if self.state == "idle":
            if b == 1 and self.reset_seen:
                self.state, self.bits = "req", [1]
        elif self.state == "req":
            self.bits.append(b)
            if len(self.bits) == 8:
                s, ap, rnw, a2, a3, par, stop, park = self.bits
                if par != ap ^ rnw ^ a2 ^ a3 or stop != 0 or park != 1:
                    self.errors += 1
                    self.state = "idle"
                    return
                self.req = (ap, rnw, a2 << 2 | a3 << 3)
                self.state, self.trn = "trn1", 1
        elif self.state == "trn1":                       # turnaround: nobody drives; then ACK
            ap, rnw, addr = self.req
            ack = [1, 0, 0]
            if rnw:
                v = self._reg_read(addr)
                data = [(v >> i) & 1 for i in range(32)]
                self.out = ack[1:] + data + [sum(data) & 1]
                self.after_drive = "idle"
                self.log.append(("R", addr, v))
            else:
                self.out = ack[1:]
                self.after_drive = "wtrn"
            self.drive, self.state = ack[0], "drive"
        elif self.state == "wtrn":                       # turnaround back to the host
            self.state, self.bits = "wdata", []
        elif self.state == "wdata":
            self.bits.append(b)
            if len(self.bits) == 33:
                v = sum(x << i for i, x in enumerate(self.bits[:32]))
                assert self.bits[32] == sum(self.bits[:32]) & 1, "write parity"
                addr = self.req[2]
                if addr == 0x4:
                    self.ctrl = v | ((v << 1) & 0xA0000000)   # CSYSPWRUPACK/CDBGPWRUPACK follow the requests
                self.log.append(("W", addr, v))
                self.state = "idle"


class SwdHost:
    """Host library side: turns transactions into swd.kasm commands and decodes the replies."""

    def __init__(self):
        self.words, self.reads = [], []

    def write_bits(self, value, n):
        self.words += [(n - 1), value]

    def read_bits(self, n, tag=None):
        self.words.append((n - 1) | 1 << 5)
        self.reads.append((n, tag))

    def line_reset(self):
        self.write_bits(0xFFFFFFFF, 32)
        self.write_bits(0xFFFFFF, 24)                  # 56 ones
        self.write_bits(0, 8)                          # idle cycles

    def read(self, apndp, addr):
        self.write_bits(swd_request(apndp, 1, addr), 8)
        self.read_bits(3, "ack")                       # the target drives ACK right after the turnaround edge
        self.read_bits(32, "data")
        self.read_bits(2, "par_trn")

    def write(self, apndp, addr, value):
        self.write_bits(swd_request(apndp, 0, addr), 8)
        self.read_bits(4, "ack_trn")                   # ACK, then the turnaround back to the host
        self.write_bits(value, 32)
        self.write_bits(sum((value >> i) & 1 for i in range(32)) & 1, 1)

    def decode(self, rx):
        out = []
        cur = None
        for (n, tag), w in zip(self.reads, rx):
            v = w >> (32 - n)
            if tag in ("ack", "ack_trn"):
                ack = v & 7
                out.append(("ACK", ack))
            elif tag == "data":
                cur = v
            elif tag == "par_trn":
                out.append(("DATA", cur, (v & 1) == bin(cur).count("1") & 1))
        return out


# ============================================================================ USB low speed (USB 2.0 spec ch. 7/8)
def crc16_usb(data):
    """CRC-16/USB as catalogued: reflected poly 0xA001, init 0xFFFF, xorout 0xFFFF ("123456789" -> 0xB4C8).
    The result is transmitted LSB first."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def usb_ls_decode(dp, dm, bit, start):
    """Low-speed receiver on per-clock D+/D- traces. J = (D+ 0, D- 1), K = (1, 0), SE0 = (0, 0); SE1 is an
    error. Packets start with the first K after idle; bits are sampled mid-bit from that edge; NRZI (J/K
    change = 0), bit unstuffing (a 0 must follow six 1s), SYNC = 00000001, PID with its complement, CRC-16
    for DATA PIDs, EOP = SE0 for ~2 bits then J. Returns [(pid, data_bytes, crc_ok, se0_clocks, on_grid)]."""
    n = len(dp)
    out, k = [], start
    for i in range(start, n):
        assert not (dp[i] and dm[i]), f"SE1 at clock {i}"
    while k < n:
        if not (dp[k] == 1 and dm[k] == 0 and dp[k - 1] == 0 and dm[k - 1] == 1):
            k += 1
            continue
        sof = k
        raw, prev, i = [], 0, 0            # previous state J; level 1 = K on D+
        while True:
            t = sof + i * bit + bit // 2
            if dp[t] == 0 and dm[t] == 0:
                break                       # SE0: end of packet
            raw.append(1 if dp[t] == prev else 0)
            prev = dp[t]
            i += 1
        se0_start = sof + i * bit + bit // 2          # the sample that saw SE0; walk back to its start
        while dp[se0_start - 1] == 0 and dm[se0_start - 1] == 0:
            se0_start -= 1
        e = se0_start
        while e < n and dp[e] == 0 and dm[e] == 0:
            e += 1
        assert e < n and dm[e] == 1 and dp[e] == 0, "EOP must end in J"
        bits, run, skip = [], 0, False
        for b in raw:
            if skip:
                assert b == 0, "stuff bit must be 0"
                skip, run = False, 0
                continue
            bits.append(b)
            run = run + 1 if b else 0
            if run == 6:
                skip = True
        assert bits[:8] == [0, 0, 0, 0, 0, 0, 0, 1], f"SYNC {bits[:8]}"
        nbytes = (len(bits) - 8) // 8
        assert (len(bits) - 8) % 8 == 0, f"{len(bits)} bits"
        by = [sum(bits[8 + 8 * j + q] << q for q in range(8)) for j in range(nbytes)]
        pid = by[0]
        assert (pid & 0xF) == (~pid >> 4) & 0xF, f"PID check {pid:#x}"
        data, crc_ok = by[1:], None
        if pid & 0xF in (0x3, 0xB):        # DATA0 / DATA1
            crc_ok = crc16_usb(data[:-2]) == data[-2] | data[-1] << 8
            data = data[:-2]
        edges_ = [x for x in range(sof, se0_start) if dp[x] != dp[x - 1] or dm[x] != dm[x - 1]]
        out.append((pid, data, crc_ok, e - se0_start, all((x - sof) % bit == 0 for x in edges_)))
        k = e
    return out
