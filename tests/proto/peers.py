"""Reference peers and decoders, written from the protocol specifications (not from the Kairos programs).

Every peer is a small state machine stepped once per clock with the chip's pin levels; it returns the levels
it drives. Decoders work on recorded per-clock traces. Times are in clocks of the 25 MHz project clock.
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
CLK = 25e6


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
