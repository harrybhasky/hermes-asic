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
