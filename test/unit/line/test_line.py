"""kairos_line vs model LineUnit, cycle for cycle.

Every clock the driver does what Engine.clock does:
  start-of-clock snapshot (compared with the DUT outputs), instruction-phase actions
  (rx_pop / tx_push / crc_we, crc_written cleared first), tx_step(avail), rx_step(line_in), cfg.
"""
import os
import random
import zlib

import cocotb
from cocotb.triggers import Timer

from kairos.model import E, LineUnit, _mask

F = E["line_field"]
ENC = E["enc_mode"]
M32 = 0xFFFFFFFF
TRACE = int(os.environ.get("LINE_TRACE", "0"))   # log the first N clocks of every run


def rev(v, w):
    return int(format(v & _mask(w), f"0{w}b")[::-1], 2)


def bytes_lsb_first(data):
    return [(byte >> i) & 1 for byte in data for i in range(8)]


def pack(bits):
    return sum(b << i for i, b in enumerate(bits))


class Lockstep:
    def __init__(self, dut, name):
        self.dut = dut
        self.name = name
        self.m = LineUnit()
        self.pin = 1             # sticky line_out pin (idle high); loopback source
        self.clocks = 0
        self.mismatches = 0
        self.first = []
        self.soft_resets = 0
        self.levels = []         # per clock: driven level or None
        self._last_in = {}

    def _set(self, sig, v):
        if self._last_in.get(sig) != v:
            getattr(self.dut, sig).value = v
            self._last_in[sig] = v

    async def reset(self):
        d = self.dut
        d.clk.value = 0
        d.rst_n.value = 0
        for s in ("soft_reset", "cfg_we", "cfg_field", "cfg_value", "tx_push", "tx_n", "tx_bits", "rx_pop", "rx_n",
                  "crc_we", "crc_wdata"):
            self._set(s, 0)
        self._set("line_in", 1)
        await Timer(2, unit="ns")
        d.rst_n.value = 1
        await Timer(1, unit="ns")

    def _cmp(self, what, got, exp):
        if got != exp:
            self.mismatches += 1
            if len(self.first) < 10:
                self.first.append(f"clk {self.clocks} {what}: rtl={got:#x} model={exp:#x}")

    async def step(self, push=None, pop=None, crcw=None, cfg=None, line_in=None, soft=False):
        d, m = self.dut, self.m
        lin = self.pin if line_in is None else line_in
        self._set("soft_reset", int(soft))
        self._set("line_in", lin)
        self._set("tx_push", int(push is not None))
        if push is not None:
            self._set("tx_n", push[0])
            self._set("tx_bits", push[1])
        self._set("rx_pop", int(pop is not None))
        if pop is not None:
            self._set("rx_n", pop)
        self._set("crc_we", int(crcw is not None))
        if crcw is not None:
            self._set("crc_wdata", crcw)
        self._set("cfg_we", int(cfg is not None))
        if cfg is not None:
            self._set("cfg_field", cfg[0])
            self._set("cfg_value", cfg[1])
        await Timer(1, unit="ns")
        if TRACE and self.clocks < TRACE:
            cocotb.log.info("clk %d push=%s pop=%s crcw=%s cfg=%s in=%d | crc=%#x w=%d poly=%#x en=%d rtlcrc=%#x",
                            self.clocks, push, pop, crcw, cfg, lin, m.crc, m.width, m.poly, m.crc_enable,
                            int(d.crc.value))

        # ---- start-of-clock view
        cnt = len(m.rx_bits)
        self._cmp("tx_room", int(d.tx_room.value), m.tx_room())
        self._cmp("busy", int(d.busy.value), int(m.busy()))
        self._cmp("tx_empty", int(d.tx_empty.value), int(m.tx_empty()))
        self._cmp("rx_count", int(d.rx_count.value), cnt)
        self._cmp("rx_bits", int(d.rx_bits.value) & _mask(cnt) if cnt else 0, pack(m.rx_bits))
        self._cmp("crc", int(d.crc.value), m.crc)
        self._cmp("stuff_err", int(d.stuff_err.value), m.stuff_err)

        if soft:
            # model Engine.reset(): a fresh LineUnit; no line step and no line drive in this clock
            self._cmp("line_drive", int(d.line_drive.value), 0)
            self.levels.append(None)
            self.m = LineUnit()
            self.soft_resets += 1
            await self._edge()
            return

        # ---- instruction phase
        m.crc_written = False
        avail = len(m.txq)
        if pop is not None:
            del m.rx_bits[:pop]
        if push is not None:
            n, bits = push
            m.txq.extend((bits >> i) & 1 for i in range(n))
        if crcw is not None:
            m.crc = crcw & _mask(m.width)
            m.crc_written = True

        # ---- line steps
        lvl = m.tx_step(avail)
        drive = int(d.line_drive.value)
        self._cmp("line_drive", drive, int(lvl is not None))
        if lvl is not None and drive:
            self._cmp("line_level", int(d.line_level.value), lvl)
        self.levels.append(lvl)
        m.rx_step(lin)
        if cfg is not None:
            m.cfg(*cfg)
        if lvl is not None:
            self.pin = lvl
        await self._edge()

    async def _edge(self):
        d = self.dut
        d.clk.value = 1
        await Timer(1, unit="ns")
        d.clk.value = 0
        self.clocks += 1

    def report(self, log):
        log.info("%s: %d clocks, %d mismatches", self.name, self.clocks, self.mismatches)
        for s in self.first:
            log.error("  %s", s)

    def check(self, log):
        self.report(log)
        assert self.mismatches == 0, f"{self.name}: {self.mismatches} lockstep mismatches"

    async def configure(self, **kw):
        for name, v in kw.items():
            await self.step(cfg=(F[name], v))


async def run_frame(ls, bits, tail, line_in=None, chunk=8, max_clocks=200000):
    """Feed `bits` into the TX queue as room allows, pop decoded bits as they arrive."""
    m = ls.m
    got = []
    i = 0
    t = 0
    while t < max_clocks:
        push = pop = None
        if i < len(bits) and m.tx_room() >= min(chunk, len(bits) - i):
            n = min(chunk, len(bits) - i)
            push = (n, pack(bits[i:i + n]))
            i += n
        elif m.rx_bits:
            pop = len(m.rx_bits)
            got.extend(m.rx_bits)
        li = None if line_in is None else line_in(t)
        await ls.step(push=push, pop=pop, line_in=li)
        t += 1
        if i >= len(bits) and not m.busy() and not m.tx_stuff_next:
            tail -= 1
            if tail <= 0:
                break
    got.extend(m.rx_bits)
    return got


def wire_bits(levels, period):
    """Logical wire bits from the driven-level trace (one bit = period consecutive driven clocks)."""
    out, run = [], []
    for lv in levels + [None]:
        if lv is None:
            out.extend(run[k] for k in range(period // 2, len(run), period))
            run = []
        else:
            run.append(lv)
    return out


# --------------------------------------------------------------------------- directed tests
@cocotb.test()
async def test_loopback_encodings(dut):
    """All four encodings, TX -> pin -> RX of the same unit."""
    rng = random.Random(1)
    for enc in ("nrz", "nrzi", "manchester", "manchester_inv"):
        for period in (3, 4, 5, 6, 8):
            ls = Lockstep(dut, f"loopback {enc} p{period}")
            await ls.reset()
            await ls.configure(bit_period_lo=period, enc_mode=ENC[enc])
            first = 1 if enc == "manchester_inv" else 0
            data = [first] + [rng.getrandbits(1) for _ in range(95)]
            got = await run_frame(ls, data, tail=3 * period)
            ls.check(dut._log)
            assert got[:len(data)] == data, f"{enc} p{period}: decoded {got[:len(data)]} != {data}"


async def crc_run(dut, name, width, poly, init, bits):
    ls = Lockstep(dut, name)
    await ls.reset()
    await ls.configure(crc_poly_lo=poly & 0xFFF, crc_poly_mid=(poly >> 12) & 0xFFF,
                       crc_poly_hi=(poly >> 24) & 0xFF, crc_width=width & 0xFFF, crc_init=init,
                       crc_enable=1, bit_period_lo=1)
    await run_frame(ls, bits, tail=2, line_in=lambda t: 1, chunk=32)
    ls.check(dut._log)
    return int(dut.crc.value), ls


@cocotb.test()
async def test_crc(dut):
    data = b"123456789"
    crc, _ = await crc_run(dut, "crc32", 32, 0x04C11DB7, 1, bytes_lsb_first(data))
    assert rev(crc, 32) ^ M32 == 0xCBF43926 == zlib.crc32(data)
    rng = random.Random(7)
    for k in range(5):
        blob = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 40)))
        crc, _ = await crc_run(dut, f"crc32 rand{k}", 0, 0x04C11DB7, 1, bytes_lsb_first(blob))
        assert rev(crc, 32) ^ M32 == zlib.crc32(blob), f"crc32 of {blob.hex()}"
    crc, _ = await crc_run(dut, "crc16-usb", 16, 0x8005, 1, bytes_lsb_first(data))
    assert rev(crc, 16) ^ 0xFFFF == 0xB4C8, hex(crc)
    crc, _ = await crc_run(dut, "crc5-usb", 5, 0x05, 1, bytes_lsb_first(data))
    assert rev(crc, 5) ^ 0x1F == 0x19, hex(crc)
    # USB token CRC5 over 11 bits vs an independent reflected (LSB-first) implementation
    def crc5_usb_ref(bits):
        c = 0x1F
        for b in bits:
            x = (c ^ b) & 1
            c >>= 1
            if x:
                c ^= 0x14
        return c ^ 0x1F
    rng5 = random.Random(5)
    for k in range(4):
        tok = [rng5.getrandbits(1) for _ in range(11)]
        crc, _ = await crc_run(dut, f"crc5-token{k}", 5, 0x05, 1, tok)
        assert rev(crc, 5) ^ 0x1F == crc5_usb_ref(tok), hex(crc)

    # crc_enable = 2: the CRC follows decoded RX bits only (NRZ loopback, TX bits are not counted)
    ls = Lockstep(dut, "crc16 on rx")
    await ls.reset()
    await ls.configure(crc_poly_lo=0x005, crc_poly_mid=0x008, crc_width=16, crc_init=1, crc_enable=2,
                       bit_period_lo=4, enc_mode=ENC["nrz"])
    frame = [0] + bytes_lsb_first(data)
    got = await run_frame(ls, frame, tail=1)
    ls.check(dut._log)
    assert got[:len(frame)] == frame
    ref = LineUnit()
    ref.width, ref.poly, ref.crc, ref.crc_enable = 16, 0x8005, 0xFFFF, 2
    for b in frame:
        ref.crc_bit(b, 2)
    # trailing bits decoded after the frame (line idles at the last level) also count; compare up to them
    extra = len(got) - len(frame)
    for b in got[len(frame):]:
        ref.crc_bit(b, 2)
    assert int(dut.crc.value) == ref.crc, f"rx crc {int(dut.crc.value):#x} != {ref.crc:#x} ({extra} extra bits)"

    # MOV CRC in the same clock as a CRC update: the write wins
    ls = Lockstep(dut, "crc write wins")
    await ls.reset()
    await ls.configure(crc_poly_lo=0xDB7, crc_poly_mid=0x04C, crc_poly_hi=0x04, crc_init=1, crc_enable=1,
                       bit_period_lo=1)
    await ls.step(push=(8, 0xA5), line_in=1)
    await ls.step(crcw=0x12345678, line_in=1)        # TX pops a bit this clock
    assert int(dut.crc.value) == 0x12345678
    await ls.step(line_in=1)
    assert int(dut.crc.value) != 0x12345678          # and it updates again from the next clock
    ls.check(dut._log)


def can_stuff(bits, n=5):
    out, run, last = [], 0, None
    for b in bits:
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == n:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out


def usb_stuff(bits, n=6):
    out, run = [], 0
    for b in bits:
        out.append(b)
        run = run + 1 if b else 0
        if run == n:
            out.append(0)
            run = 0
    return out


@cocotb.test()
async def test_can_stuffing(dut):
    rng = random.Random(3)
    data = [0] + [0] * 7 + [1] * 12 + [0, 1] * 4 + [rng.getrandbits(1) for _ in range(40)] + [1] * 9
    ls = Lockstep(dut, "can stuffing")
    await ls.reset()
    await ls.configure(bit_period_lo=6, enc_mode=ENC["nrz"], stuff_len=5, stuff_mode=1)
    got = await run_frame(ls, data, tail=1)
    ls.check(dut._log)
    stuffed = can_stuff(data)
    assert wire_bits(ls.levels, 6)[:len(stuffed)] == stuffed
    assert got[:len(data)] == data
    assert int(dut.stuff_err.value) == 0

    # stuff error: 0 then six 1s on the wire (the 6th must have been a 0)
    ls = Lockstep(dut, "can stuff error")
    await ls.reset()
    await ls.configure(bit_period_lo=6, enc_mode=ENC["nrz"], stuff_len=5, stuff_mode=1)
    wire = [1] * 6 + [0] * 6 + [1] * 6 * 6 + [1] * 12
    for lv in wire:
        await ls.step(line_in=lv)
    ls.check(dut._log)
    assert int(dut.stuff_err.value) == 1


@cocotb.test()
async def test_tx_empty_and_nrzi_idle(dut):
    """tx_empty drops to 0 while data bits are queued and returns to 1 from the clock after the last bit
    starts (busy stays 1 for that bit); nrzi_idle = 0 makes the first 1 keep the line low, and line_reset
    restores level 0 rather than 1."""
    ls = Lockstep(dut, "tx_empty / nrzi_idle")
    await ls.reset()
    assert int(dut.tx_empty.value) == 1
    await ls.configure(bit_period_lo=5, enc_mode=ENC["nrzi"], nrzi_idle=0)
    data = [1, 1, 0, 1, 0, 0, 1]
    for rnd in range(2):
        empty, busy = [], []
        await ls.step(push=(len(data), pack(data)))
        for _ in range(5 * len(data) + 4):
            empty.append(int(dut.tx_empty.value))
            busy.append(int(dut.busy.value))
            await ls.step()
        # queued from the push clock on: bit k starts at clock k*5 after the push clock
        assert empty == [0] * (5 * (len(data) - 1) + 1) + [1] * 8, empty
        assert busy == [1] * (5 * len(data)) + [0] * 4, busy
        drv = [lv for lv in ls.levels if lv is not None][-5 * len(data):]
        lvl, exp = 0, []
        for b in data:
            lvl ^= (b == 0)
            exp += [lvl] * 5
        assert drv == exp, (rnd, drv)
        await ls.step(cfg=(F["line_reset"], 0))
    # nrzi_idle = 1 again (value bit 0 only): the first 1 now drives high
    await ls.step(cfg=(F["nrzi_idle"], 0xFFF))
    await ls.step(push=(1, 1))
    await ls.step()
    assert int(dut.line_drive.value) == 1 and int(dut.line_level.value) == 1
    for _ in range(8):
        await ls.step()
    ls.check(dut._log)


@cocotb.test()
async def test_usb_nrzi_stuffing(dut):
    data = [0] * 7 + [1] + bytes_lsb_first(b"\xff\xff\x00\xfe\x7f\x3f") + [1] * 13
    ls = Lockstep(dut, "usb nrzi stuffing")
    await ls.reset()
    await ls.configure(bit_period_lo=4, enc_mode=ENC["nrzi"], stuff_len=6, stuff_mode=0)
    got = await run_frame(ls, data, tail=1)
    ls.check(dut._log)
    stuffed = usb_stuff(data)
    lvl, nrzi = 1, []
    for b in stuffed:
        lvl ^= (b == 0)
        nrzi.append(lvl)
    assert wire_bits(ls.levels, 4)[:len(nrzi)] == nrzi
    assert got[:len(data)] == data
    assert int(dut.stuff_err.value) == 0


# --------------------------------------------------------------------------- random lockstep
def rand_cfg(rng):
    f = rng.choices(
        ["crc_poly_lo", "crc_poly_mid", "crc_poly_hi", "crc_width", "crc_init", "stuff_len", "stuff_mode",
         "enc_mode", "bit_period_lo", "bit_period_hi", "crc_enable", "line_reset", "nrzi_idle"],
        weights=[2, 1, 1, 2, 2, 3, 2, 3, 4, 1, 2, 1, 2])[0]
    if f == "crc_width":
        v = rng.choice([0, rng.randint(1, 32), rng.randint(1, 32), rng.randint(33, 4095)])
    elif f == "stuff_len":
        v = rng.choice([0, 1, 2, 3, 4, 5, 6, rng.randint(0, 4095)])
    elif f == "bit_period_lo":
        v = rng.choice([0, rng.randint(1, 12), rng.randint(1, 12), rng.randint(1, 12), rng.getrandbits(12)])
    elif f == "bit_period_hi":
        v = rng.choice([0, 0, 0, 1])
    else:
        v = rng.getrandbits(12)
    return F[f], v


async def random_seq(dut, seed, clocks):
    rng = random.Random(seed)
    ls = Lockstep(dut, f"random seed {seed}")
    await ls.reset()
    await ls.configure(bit_period_lo=rng.randint(1, 10), enc_mode=rng.randint(0, 3),
                       stuff_len=rng.choice([0, 0, 3, 5, 6]), stuff_mode=rng.randint(0, 1),
                       crc_poly_lo=rng.getrandbits(12), crc_width=rng.randint(0, 33), crc_init=1,
                       crc_enable=rng.randint(0, 3), nrzi_idle=rng.getrandbits(12))
    in_mode = rng.choice(["loop", "loop", "noise", "loopflip"])
    toggle = rng.choice([0.02, 0.1, 0.3])
    noise = 1
    m = ls.m
    for _ in range(clocks):
        push = pop = crcw = cfg = None
        soft = False
        r = rng.random()
        if r < 0.0005:
            soft = True
        elif r < 0.02:
            cfg = rand_cfg(rng)
        elif r < 0.03:
            crcw = rng.getrandbits(32)
        elif r < 0.25 and m.tx_room() > 0:
            n = rng.randint(1, min(32, m.tx_room()))
            push = (n, rng.getrandbits(32))       # upper garbage bits must be ignored
        elif r < 0.40 and m.rx_bits:
            pop = rng.randint(1, len(m.rx_bits))
        if in_mode == "noise":
            if rng.random() < toggle:
                noise ^= 1
            li = noise
        elif in_mode == "loopflip":
            li = ls.pin ^ (rng.random() < 0.01)
        else:
            li = None
        await ls.step(push=push, pop=pop, crcw=crcw, cfg=cfg, line_in=li, soft=soft)
        m = ls.m
    return ls


@cocotb.test()
async def test_random_lockstep(dut):
    seqs = int(os.environ.get("LINE_SEQS", "100"))
    clocks = int(os.environ.get("LINE_CLOCKS", "2000"))
    total = mism = driven = soft = 0
    bad = []
    for seed in range(seqs):
        ls = await random_seq(dut, 1000 + seed, clocks)
        total += ls.clocks
        mism += ls.mismatches
        driven += sum(lv is not None for lv in ls.levels)
        soft += ls.soft_resets
        if ls.mismatches:
            ls.report(dut._log)
            bad.append(seed)
    dut._log.info("random lockstep: %d sequences, %d clocks (%d with line driven, %d soft resets), "
                  "%d mismatches", seqs, total, driven, soft, mism)
    assert mism == 0, f"mismatching seeds: {bad}"


# --------------------------------------------------------------------------- jittered Manchester
def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def manchester_wave(bits, period, jitter, rng):
    lv = [b if c >= period // 2 else 1 - b for b in bits for c in range(period)]
    wave = [1] * 8 + lv + [lv[-1]] * (4 * period)
    edges = [i for i in range(1, len(wave)) if wave[i] != wave[i - 1]]
    if jitter:
        edges = [e + rng.choice((-1, 0, 1)) for e in edges]
    out, level, k = [], wave[0], 0
    for t in range(len(wave)):
        while k < len(edges) and edges[k] <= t:
            level ^= 1
            k += 1
        out.append(level)
    return out


@cocotb.test()
async def test_manchester_jitter(dut):
    """Report-only: bit error rate of Manchester RX at period 6 with +-1 clock edge jitter."""
    nbits = 600
    for period, jitter in ((6, False), (6, True), (10, True), (12, True)):
        errs = total = 0
        for seed in range(4):
            rng = random.Random(500 + seed)
            data = [0] + [rng.getrandbits(1) for _ in range(nbits - 1)]
            wave = manchester_wave(data, period, jitter, rng)
            ls = Lockstep(dut, f"manchester jitter={jitter} seed {seed}")
            await ls.reset()
            await ls.configure(bit_period_lo=period, enc_mode=ENC["manchester"])
            got = []
            for lv in wave:
                pop = None
                if len(ls.m.rx_bits) >= 16:
                    pop = len(ls.m.rx_bits)
                    got.extend(ls.m.rx_bits)
                await ls.step(pop=pop, line_in=lv)
            got.extend(ls.m.rx_bits)
            ls.check(dut._log)
            errs += edit_distance(data, got)
            total += len(data)
        dut._log.info("JITTER %s: period %d, %d bits, %d bit errors (edit distance), BER %.4f",
                      "+-1 clk" if jitter else "none", period, total, errs, errs / total)


# --------------------------------------------------------------------------- added by the mutation campaign
@cocotb.test()
async def test_power_on_defaults(dut):
    """Each power-on default on its own: only the one setting a feature needs is written, everything else must
    already have its reset value (model LineUnit()), also when rst_n hits a configured, running unit: stuff_mode with only stuff_len set, the CRC polynomial
    and width with only crc_enable set, crc_enable left off, and nrzi_idle with only enc_mode = nrzi set.
    Every other test configures all fields first, so mutants of the rst_n values survived (docs/mutation.md)."""
    cases = [
        ("stuff_mode default", dict(bit_period_lo=2, stuff_len=3)),
        ("poly/width default", dict(bit_period_lo=2, crc_enable=1)),
        ("crc_enable default", dict(bit_period_lo=2, crc_init=1)),
        ("nrzi_idle default", dict(bit_period_lo=2, enc_mode=ENC["nrzi"])),
        ("nrzi_idle default after line_reset", dict(bit_period_lo=2, enc_mode=ENC["nrzi"], line_reset=1)),
    ]
    dirty = dict(bit_period_lo=3, enc_mode=ENC["nrzi"], stuff_len=5, stuff_mode=1, crc_poly_lo=0x123,
                 crc_poly_mid=0x456, crc_poly_hi=0x78, crc_width=7, crc_enable=2, nrzi_idle=0)
    bad = []
    for name, cfg in cases:
        ls = Lockstep(dut, "dirty")             # rst_n must clear a unit that was configured and running
        await ls.reset()
        await ls.configure(**dirty)
        await ls.step(push=(8, 0x5A))
        for _ in range(10):
            await ls.step()
        ls = Lockstep(dut, name)
        await ls.reset()
        await ls.configure(**cfg)
        for bits in (0xFF, 0x0F, 0xA5, 0x00):
            await ls.step(push=(8, bits))
            for _ in range(2 * 12):
                await ls.step()
        if ls.mismatches:
            ls.report(dut._log)
            bad.append(name)
    assert not bad, f"mismatching cases: {bad}"


@cocotb.test()
async def test_push_upper_bits_ignored(dut):
    """TX pushes of n = 31 and 32 bits with garbage above bit n-1, into an empty and a part-full queue: only
    the low n bits may enter the queue (a stray bit 31 would be OR-ed into the next push)."""
    bad = []
    for n in (30, 31, 32):
        for pre in (0, 1):
            ls = Lockstep(dut, f"push n={n} after {pre} queued")
            await ls.reset()
            await ls.configure(bit_period_lo=1)
            if pre:
                await ls.step(push=(pre, 0))
            await ls.step(push=(n, 0xFFFF_FFFF ^ (1 << (n - 1))))
            while ls.m.tx_room() < 8:
                await ls.step()
            await ls.step(push=(8, 0x00))
            for _ in range(60):
                await ls.step()
            if ls.mismatches:
                ls.report(dut._log)
                bad.append(ls.name)
    assert not bad, f"mismatching cases: {bad}"
