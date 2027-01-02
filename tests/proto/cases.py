"""Named protocol cases shared by tests/test_protocols.py (model) and test/lockstep (RTL replay).

Each case builds a model Bench (programs + world of reference peers + host traffic), runs it, and a check
function asserts on the Result. The same check runs on the RTL trace in the lockstep test.
"""
import pathlib
import re

from kairos.asm import assemble

from .bench import Bench, Case, World, od_level
from . import peers as P

ROOT = pathlib.Path(__file__).resolve().parents[2]
EX = ROOT / "examples"
CASES = {}


def example(name, **defines):
    """Assemble examples/<name>.kasm with some `.define` values replaced (pins, rates, modes)."""
    src = (EX / f"{name}.kasm").read_text()
    for k, v in defines.items():
        src, n = re.subn(rf"^\.define {k}\b.*$", f".define {k} {v}", src, count=1, flags=re.M)
        assert n == 1, f"{name}.kasm has no .define {k}"
    return assemble(src, name)


def with_clkdiv(name, clkdiv, **defines):
    """example() with the .clkdiv directive replaced too."""
    src = (EX / f"{name}.kasm").read_text()
    for k, v in defines.items():
        src, n = re.subn(rf"^\.define {k}\b.*$", f".define {k} {v}", src, count=1, flags=re.M)
        assert n == 1, f"{name}.kasm has no .define {k}"
    src, n = re.subn(r"^\.clkdiv .*$", f".clkdiv {clkdiv}", src, count=1, flags=re.M)
    assert n == 1, f"{name}.kasm has no .clkdiv"
    return assemble(src, name)


def case(name, world=None, tags=()):
    def deco(fn):
        build, check = fn()
        CASES[name] = Case(name, build, check, world, list(tags))
        return fn
    return deco


def ui_bit(i, v):
    return (v & 1) << i


# ============================================================================ SPI
class SpiTargetWorld(World):
    """Chip = SPI controller on uo0 (SCK), uo1 (CS_n), uo2 (MOSI); reference target answers on ui0."""

    def __init__(self, cpol, cpha, replies, latency=2):
        self.t = P.SpiTarget(cpol, cpha, replies, latency)
        self.idle = (1, 0)

    def pads(self, k, uo, uio_out, uio_oe):
        miso = self.t.step(P.bit(uo, 0), P.bit(uo, 2), P.bit(uo, 1))
        return ui_bit(0, miso), 0


SPI_TX = [0xA5, 0x3C, 0x00, 0xFF, 0x81, 0x7E]
SPI_RX = [0x5A, 0xC3, 0xFF, 0x00, 0x18, 0xE7]


def _spi_ctrl_case(cpol, cpha):
    def world():
        return SpiTargetWorld(cpol, cpha, SPI_RX)

    def build():
        b = Bench([example("spi_ctrl", CPOL=cpol, CPHA=cpha)], world())
        # two CS frames: 4 bytes (bit 8 = keep CS) then 2 bytes
        words = [0x100 | v for v in SPI_TX[:3]] + [SPI_TX[3]] + [0x100 | SPI_TX[4], SPI_TX[5]]
        b.host.push(0, *words)
        return b.run(3000, until=lambda b: len(b.host.rx[0]) == 6 and b.chip.out_val[9] == 1)

    def check(r):
        sck, cs, mosi, miso = r.trace(8), r.trace(9), r.trace(10), r.trace(16)
        m, s, frames = P.spi_decode(sck, mosi, miso, cs, cpol, cpha)
        assert m == SPI_TX, f"MOSI decoded {m}"
        assert s == SPI_RX, f"MISO decoded {s}"
        assert len(frames) == 2
        assert r.world.t.got == SPI_TX
        assert [w & 0xFF for w in r.words(0)] == SPI_RX
        # every SCK half period inside a byte is exactly 1 + D = 5 clocks (D = 4: 4.5 MHz at 45 MHz, against a
        # target with 2 clocks = 44 ns of clock-to-out)
        e = [x for x in P.edges(sck)]
        gaps = {b - a for a, b in zip(e, e[1:]) if b - a < 9}     # gaps between bytes/frames are >= 9
        assert gaps == {5}, gaps
    return build, check, world


for _cpol in (0, 1):
    for _cpha in (0, 1):
        _b, _c, _w = _spi_ctrl_case(_cpol, _cpha)
        CASES[f"spi_ctrl_mode{_cpol * 2 + _cpha}"] = Case(f"spi_ctrl_mode{_cpol * 2 + _cpha}", _b, _c, _w)


class SpiControllerWorld(World):
    """Chip = SPI target (SCK ui0, MOSI ui1, CS_n ui2, MISO uo0); reference controller drives it."""

    def __init__(self, cpol, cpha, transfers, half):
        self.c = P.SpiController(cpol, cpha, transfers, half)
        self.idle = (ui_bit(0, cpol) | ui_bit(2, 1), 0)

    def pads(self, k, uo, uio_out, uio_oe):
        sck, mosi, cs = self.c.step(k, P.bit(uo, 0))
        return ui_bit(0, sck) | ui_bit(1, mosi) | ui_bit(2, cs), 0


def _spi_target_case(cpol, cpha, half):
    frames = [[0x12, 0xF0], [0x0F], [0xC9, 0x00, 0xFF]]
    replies = [0x9A, 0x55, 0xAA, 0x01, 0x80, 0x7F]
    flat = [b for f in frames for b in f]

    def world():
        return SpiControllerWorld(cpol, cpha, frames, half)

    def build():
        b = Bench([example("spi_target", CPOL=cpol, CPHA=cpha)], world())
        b.host.push(0, *replies[:4])
        b.host.push(0, *replies[4:], at=b.start + 60 * half)   # FIFO holds 4; the rest a little later
        return b.run(len(b.world.c.wave) + 50)

    def check(r):
        assert [w & 0xFF for w in r.words(0)] == flat, r.words(0)
        assert r.world.c.got == replies, [hex(v) for v in r.world.c.got]
        sck, mosi, cs, miso = r.trace(16), r.trace(17), r.trace(18), r.trace(8)
        m, s, _ = P.spi_decode(sck, mosi, miso, cs, cpol, cpha)
        assert m == flat and s == replies
    return build, check, world


for _cpol in (0, 1):
    for _cpha in (0, 1):
        _b, _c, _w = _spi_target_case(_cpol, _cpha, half=5)
        CASES[f"spi_target_mode{_cpol * 2 + _cpha}"] = Case(f"spi_target_mode{_cpol * 2 + _cpha}", _b, _c, _w)


def _spi_e2e_case(cpol, cpha):
    """Engine 0 = spi_ctrl, engine 1 = spi_target, wired through v0-v3 inside the chip."""
    tx = [0xDE, 0xAD, 0xBE, 0xEF]
    replies = [0x13, 0x37, 0xC0, 0xDE]

    def build():
        ctrl = example("spi_ctrl", CPOL=cpol, CPHA=cpha, D=2, SCK="v0", MOSI="v2", MISO="v3")
        tgt = example("spi_target", CPOL=cpol, CPHA=cpha, SCK="v0", MOSI="v2", CS="v1", MISO="v3")
        b = Bench([ctrl, tgt])
        b.host.push(1, *replies)
        b.host.push(0, *[0x100 | v for v in tx[:3]], tx[3], at=b.start + 20)
        return b.run(2000, until=lambda b: len(b.host.rx[0]) == 4 and len(b.host.rx[1]) == 4
                     and b.chip.out_val[25] == 1)

    def check(r):
        assert [w & 0xFF for w in r.words(1)] == tx, r.words(1)
        assert [w & 0xFF for w in r.words(0)] == replies, r.words(0)
        if r.vpins is not None:
            m, s, frames = P.spi_decode(r.vtrace(0), r.vtrace(2), r.vtrace(3), r.vtrace(1), cpol, cpha)
            assert m == tx and s == replies and len(frames) == 1
    return build, check, None


for _cpol in (0, 1):
    for _cpha in (0, 1):
        _b, _c, _w = _spi_e2e_case(_cpol, _cpha)
        CASES[f"spi_e2e_mode{_cpol * 2 + _cpha}"] = Case(f"spi_e2e_mode{_cpol * 2 + _cpha}", _b, _c, _w)


# ============================================================================ I2C
def i2c_w(byte, start=False, stop=False):
    return (start << 10) | (stop << 9) | (byte << 1) | 1


def i2c_r(nack, stop=False):
    return (stop << 9) | 0x1FE | nack


class I2cBusWorld(World):
    """Open-drain SCL/SDA with pull-ups. Chip pins scl/sda (uio), optional reference target and/or
    controller peers, and optionally a second chip pin pair tied to the same bus (engine-to-engine)."""

    def __init__(self, target=None, controller=None, pins=((0, 1),)):
        self.target, self.controller, self.pins = target, controller, pins
        self.t_out = (False, False)
        self.c_out = (1, 1)
        self.idle = (0, sum(1 << p for pair in pins for p in pair))

    def pads(self, k, uo, uio_out, uio_oe):
        scl_lows = [self.t_out[0], self.c_out[0] == 0]
        sda_lows = [self.t_out[1], self.c_out[1] == 0]
        for scl_p, sda_p in self.pins:
            scl_lows.append(od_level(uio_out, uio_oe, scl_p) == 0)
            sda_lows.append(od_level(uio_out, uio_oe, sda_p) == 0)
        scl, sda = int(not any(scl_lows)), int(not any(sda_lows))
        if self.target:
            self.t_out = self.target.step(scl, sda)
        if self.controller:
            self.c_out = self.controller.step(scl, sda)
        uio = 0
        for scl_p, sda_p in self.pins:
            uio |= scl << scl_p | sda << sda_p
        return 0, uio


I2C_MEM = [0x00] * 16 + [0xC0, 0xFF, 0xEE, 0x42]


def _i2c_ctrl_case(clkdiv, timing, stretch):
    words = [i2c_w(0xA0, start=True), i2c_w(0x10), i2c_w(0x11), i2c_w(0x22), i2c_w(0x33, stop=True),
             i2c_w(0xA0, start=True), i2c_w(0x11), i2c_w(0xA1, start=True), i2c_r(0), i2c_r(0),
             i2c_r(1, stop=True), i2c_w(0xA2, start=True, stop=True)]
    expect_rx = [(0xA0 << 1), (0x10 << 1), (0x11 << 1), (0x22 << 1), (0x33 << 1), (0xA0 << 1), (0x11 << 1),
                 (0xA1 << 1), (0x22 << 1), (0x33 << 1), (0x42 << 1) | 1, (0xA2 << 1) | 1]

    def world():
        return I2cBusWorld(target=P.I2cTarget(0x50, stretch=stretch, mem=I2C_MEM))

    def build():
        b = Bench([with_clkdiv("i2c_ctrl", clkdiv)], world())
        b.host.push(0, *words)
        return b.run(400 * clkdiv * 40, until=lambda b: len(b.host.rx[0]) == len(words)
                     and b.pads[-1][1] & 3 == 3 and b.chip.engines[0].pc == 1 and not b.chip.engines[0].txf)

    def check(r):
        assert r.words(0) == expect_rx, [hex(w) for w in r.words(0)]
        t = r.world.target
        assert t.writes == [[0x10, 0x11, 0x22, 0x33], [0x11]], t.writes
        assert [t.mem[i] for i in (0x10, 0x11, 0x12)] == [0x11, 0x22, 0x33]
        ev, meas = P.i2c_decode(r.trace(0), r.trace(1), timing, start=r.start + 2)
        names = [e[0] for e in ev]
        assert names == ["S", "B", "B", "B", "B", "B", "P", "S", "B", "B", "Sr", "B", "B", "B", "B", "P",
                         "S", "B", "P"], names
        assert [e[1] for e in ev if e[0] == "B"] == [w >> 1 for w in expect_rx]
    return build, check, world


# 45 MHz: clkdiv 27 = 98.0 kHz Standard-mode, clkdiv 8 = 331 kHz Fast-mode (both at the UM10204 minimums)
for _n, _cd, _tm, _st in (("i2c_ctrl_100k", 27, P.I2C_STD, 0), ("i2c_ctrl_100k_stretch", 27, P.I2C_STD, 540),
                          ("i2c_ctrl_330k", 8, P.I2C_FAST, 0), ("i2c_ctrl_330k_stretch", 8, P.I2C_FAST, 180)):
    _b, _c, _w = _i2c_ctrl_case(_cd, _tm, _st)
    CASES[_n] = Case(_n, _b, _c, _w)


I2C_TGT_OPS = [("start",), ("write", 0xA0), ("write", 0x01), ("write", 0x02), ("write", 0x03), ("stop",),
               ("start",), ("write", 0xA1), ("read", 0), ("read", 0), ("read", 1), ("stop",),
               ("start",), ("write", 0xB0), ("stop",),
               ("start",), ("write", 0xA0), ("write", 0x55), ("start",), ("write", 0xA1), ("read", 1), ("stop",)]
I2C_TGT_RX = [0x1A0, 0x01, 0x02, 0x03, 0x1A1, 0x1A0, 0x55, 0x1A1]
I2C_TGT_TX = [0x9A, 0xBC, 0xDE, 0x77]


def _i2c_target_case(tq):
    def world():
        return I2cBusWorld(controller=P.I2cController(I2C_TGT_OPS, tq))

    def build():
        b = Bench([example("i2c_target")], world())
        b.host.push(0, *I2C_TGT_TX)
        return b.run(tq * 4 * 9 * 16 + 2000)

    def check(r):
        c = r.world.controller
        assert r.words(0) == I2C_TGT_RX, [hex(w) for w in r.words(0)]
        assert c.acks == [0, 0, 0, 0, 0, 1, 0, 0, 0], c.acks
        assert c.reads == I2C_TGT_TX, [hex(v) for v in c.reads]
        ev, _ = P.i2c_decode(r.trace(0), r.trace(1), start=r.start + 2)
        assert [e[1] for e in ev if e[0] == "B"] == [0xA0, 1, 2, 3, 0xA1, 0x9A, 0xBC, 0xDE, 0xB0, 0xA0, 0x55,
                                                      0xA1, 0x77]
    return build, check, world


# 45 MHz: tq 113 = 99.6 kHz (tLOW 5.02 us), 30 = 375 kHz (tLOW 1.33 us), 12 = 937.5 kHz (tLOW 0.53 us);
# tq 6 (24 clocks per bit, 1.9 MHz) is the target's limit in clocks (5 fails)
for _n, _tq in (("i2c_target_100k", 113), ("i2c_target_400k", 30), ("i2c_target_1m", 12),
                ("i2c_target_tq6", 6)):
    _b, _c, _w = _i2c_target_case(_tq)
    CASES[_n] = Case(_n, _b, _c, _w)


def _i2c_e2e_case():
    """Engine 0 = i2c_ctrl on uio0/uio1, engine 1 = i2c_target on uio2/uio3; the board ties uio0-uio2 (SCL)
    and uio1-uio3 (SDA) with pull-ups. (Two engines cannot share one open-drain pin inside the chip: pin
    values are last-writer-wins registers, not a wired AND.)"""
    words = [i2c_w(0xA0, start=True), i2c_w(0x5A), i2c_w(0xA5, stop=True),
             i2c_w(0xA1, start=True), i2c_r(0), i2c_r(1, stop=True),
             i2c_w(0x22, start=True, stop=True)]
    expect_ctrl = [0xA0 << 1, 0x5A << 1, 0xA5 << 1, 0xA1 << 1, 0x31 << 1, (0x32 << 1) | 1, (0x22 << 1) | 1]

    def world():
        return I2cBusWorld(pins=((0, 1), (2, 3)))

    def build():
        ctrl = with_clkdiv("i2c_ctrl", 8)
        tgt = example("i2c_target", SCL="uio2", SDA="uio3")
        b = Bench([ctrl, tgt], world())
        b.host.push(1, 0x31, 0x32)
        b.host.push(0, *words)
        return b.run(32000, until=lambda b: len(b.host.rx[0]) == len(words) and b.pads[-1][1] & 3 == 3
                     and not b.chip.engines[0].txf and b.chip.engines[0].pc == 1)

    def check(r):
        assert r.words(0) == expect_ctrl, [hex(w) for w in r.words(0)]
        assert r.words(1) == [0x1A0, 0x5A, 0xA5, 0x1A1], [hex(w) for w in r.words(1)]
        ev, _ = P.i2c_decode(r.trace(0), r.trace(1), P.I2C_FAST, start=r.start + 2)
        assert [e[0] for e in ev] == ["S", "B", "B", "B", "P", "S", "B", "B", "B", "P", "S", "B", "P"]
    return build, check, world


CASES["i2c_e2e"] = Case("i2c_e2e", *_i2c_e2e_case())


# ============================================================================ 1-Wire
ROM = [0x28, 0xA2, 0xD9, 0x84, 0x07, 0x00, 0x00]


class OneWireWorld(World):
    def __init__(self, device=True):
        self.dev = P.OneWireDevice(ROM) if device else None
        self.dev_low = False
        self.idle = (0, 1)

    def pads(self, k, uo, uio_out, uio_oe):
        bus = od_level(uio_out, uio_oe, 0, self.dev_low)
        if self.dev:
            self.dev_low = self.dev.step(bus)
        return 0, bus


def _onewire_check_timing(r, n_resets):
    slots = P.onewire_slots(r.trace(0), r.start + 2)
    resets = [s for s in slots if s[0] == "R"]
    assert len(resets) == n_resets
    assert all(480 * P.US <= s[1] <= 960 * P.US for s in resets), resets
    falls = [s for s in slots if s[0] == "S"]
    # master-started slots: low 1-15 us (write 1 / read), or 60-120 us (write 0); a device 0 stretches the
    # low phase of a read slot to the device's 15 us hold (the device releases 15 us after the falling edge,
    # so the master's sample inside 15 us is what the read data checks)
    for kind, low, at in falls:
        assert 1 * P.US <= low <= 15 * P.US + 2 or 60 * P.US <= low <= 120 * P.US, low
    starts = [at for kind, _, at in slots]
    for a, b in zip(starts, starts[1:]):
        assert b - a >= 61 * P.US, (a, b)


def _ow_case(script, expect, check_dev, n_resets, device=True):
    def world():
        return OneWireWorld(device)

    def build():
        b = Bench([example("onewire")], world())
        b.host.push(0, *script)
        return b.run(len(script) * 600 * P.US + 4000 * P.US,
                     until=lambda b: len(b.host.rx[0]) == len(expect))

    def check(r):
        assert r.words(0) == expect, [hex(w) for w in r.words(0)]
        _onewire_check_timing(r, n_resets)
        if device:
            check_dev(r.world.dev)
    return build, check, world


def _expect(got, want):
    assert got == want, got


_rom_crc = P.crc8_maxim(ROM)
CASES["onewire_read_rom"] = Case("onewire_read_rom", *_ow_case(
    [0x100, 0x33] + [0xFF] * 8, [0, 0x33] + ROM + [_rom_crc],
    lambda d: _expect(d.received, [[0x33]]), 1))


def _sp_dev(d):
    _expect(d.received, [[0xCC, 0x4E, 0x11, 0x22, 0x33], [0xCC, 0xBE]])   # reads are not 'received'


_sp = [0x50, 0x05, 0x11, 0x22, 0x33, 0xFF, 0x0C, 0x10]
CASES["onewire_scratchpad"] = Case("onewire_scratchpad", *_ow_case(
    [0x100, 0xCC, 0x4E, 0x11, 0x22, 0x33, 0x100, 0xCC, 0xBE] + [0xFF] * 9,
    [0, 0xCC, 0x4E, 0x11, 0x22, 0x33, 0, 0xCC, 0xBE] + _sp + [P.crc8_maxim(_sp)], _sp_dev, 2))
CASES["onewire_no_device"] = Case("onewire_no_device", *_ow_case([0x100], [1], None, 1, device=False))


# ============================================================================ WS2812
def _ws2812_case():
    frame1 = [0xFF0000, 0x00FF00, 0x0000FF, 0x123456]
    frame2 = [0xA5A5A5, 0x5A5A5A]

    def build():
        b = Bench([example("ws2812")])
        b.host.push(0, *[v << 8 for v in frame1])
        b.host.push(0, *[v << 8 for v in frame2], at=b.start + 56 * 24 * 4 + 80 * P.US)   # after a > 50 us gap
        return b.run(56 * 24 * 6 + 200 * P.US)

    def check(r):
        frames, periods = P.ws2812_decode(r.trace(8), r.start + 1)
        assert frames == [frame1, frame2], frames
        assert set(periods) == {56}, set(periods)        # 1.244 us at 45 MHz, also across pixel boundaries
    return build, check, None


CASES["ws2812"] = Case("ws2812", *_ws2812_case())


# ============================================================================ UART 8E1 / 8O1 / 9N1
UART_DATA = [0x00, 0x01, 0x80, 0xFF, 0x55, 0xA7, 0x3C]


def _ninth(v, mode):
    return {"8e1": P.parity(v & 0xFF), "8o1": 1 ^ P.parity(v & 0xFF), "9n1": (v >> 8) & 1}[mode]


MODES = {"8e1": dict(PAR_EN=1, ODD=0), "8o1": dict(PAR_EN=1, ODD=1), "9n1": dict(PAR_EN=0, ODD=0)}


def _uart9_tx_case(mode, bit):
    data = UART_DATA if mode != "9n1" else [0x100 | UART_DATA[0]] + UART_DATA[1:4] + [0x1AA, 0x055]

    def build():
        b = Bench([example("uart9_tx", BIT=bit, **MODES[mode])])
        b.host.push(0, *data)
        return b.run(bit * 11 * (len(data) + 2) + 200)

    def check(r):
        frames = P.uart_decode9(r.trace(8), bit, r.start + 1)
        assert [f[1] for f in frames] == [1] * len(data)
        assert [f[0] & 0xFF for f in frames] == [v & 0xFF for v in data]
        assert [f[0] >> 8 for f in frames] == [_ninth(v, mode) for v in data]
        starts = [f[2] for f in frames]
        assert {b - a for a, b in zip(starts, starts[1:])} == {11 * bit}, "frames must be back to back"
    return build, check, None


for _m in MODES:
    CASES[f"uart9_tx_{_m}"] = Case(f"uart9_tx_{_m}", *_uart9_tx_case(_m, 391))      # 115200 baud -0.096 %
CASES["uart9_tx_8e1_fast"] = Case("uart9_tx_8e1_fast", *_uart9_tx_case("8e1", 4))


class WaveWorld(World):
    """Plays a precomputed waveform on one ui pin (index 0-7), then holds the last level."""

    def __init__(self, wave, ui_pin=0):
        self.wave, self.pin = wave, ui_pin
        self.k = 0
        self.idle = (wave[0] << ui_pin, 0)

    def pads(self, k, uo, uio_out, uio_oe):
        v = self.wave[min(self.k, len(self.wave) - 1)]
        self.k += 1
        return v << self.pin, 0


def _uart9_rx_case(mode, bit, skew=1.0):
    vals = [0x00, 0x1FF, 0x0A5, 0x15A, 0x080, 0x001]
    frames, expect = [], []
    for i, v in enumerate(vals):
        good = _ninth(v, mode) if mode != "9n1" else v >> 8
        perr = i == 2 and mode != "9n1"            # one frame with a wrong parity bit
        ferr = i == 4                              # one frame with a 0 stop bit
        nine = good ^ perr
        frames.append(((v & 0xFF) | nine << 8, 0 if ferr else 1))
        expect.append((v & 0xFF) | nine << 8 | ferr << 9 | perr << 10)
    wave = P.uart_wave9(frames, bit * skew)

    def world():
        return WaveWorld(wave)

    def build():
        b = Bench([example("uart9_rx", BIT=bit, **MODES[mode])], world())
        return b.run(len(wave) + 100)

    def check(r):
        assert r.words(0) == expect, ([hex(w) for w in r.words(0)], [hex(w) for w in expect])
    return build, check, world


for _m in MODES:
    CASES[f"uart9_rx_{_m}"] = Case(f"uart9_rx_{_m}", *_uart9_rx_case(_m, 391))
CASES["uart9_rx_8o1_fast_skewed"] = Case("uart9_rx_8o1_fast_skewed", *_uart9_rx_case("8o1", 8, skew=1.03))
CASES["uart9_rx_8e1_slow_sender"] = Case("uart9_rx_8e1_slow_sender", *_uart9_rx_case("8e1", 391, skew=0.97))


def _uart9_e2e_case(mode, bit):
    data = [0x1A5, 0x05A, 0x100, 0x0FF, 0x000, 0x1FF, 0x0C3, 0x13C] if mode == "9n1" else UART_DATA

    def build():
        tx = example("uart9_tx", BIT=bit, TX="v0", **MODES[mode])
        rx = example("uart9_rx", BIT=bit, RX="v0", **MODES[mode])
        b = Bench([tx, rx])
        b.host.push(0, *data, at=b.start + 10)
        return b.run(bit * 11 * (len(data) + 3) + 300, until=lambda b: len(b.host.rx[1]) == len(data))

    def check(r):
        want = [(v & 0xFF) | _ninth(v, mode) << 8 for v in data]
        assert r.words(1) == want, [hex(w) for w in r.words(1)]
        if r.vpins is not None:              # the frames really were back to back on the wire
            starts = [f[2] for f in P.uart_decode9(r.vtrace(0), bit, r.start + 1)]
            assert {b - a for a, b in zip(starts, starts[1:])} == {11 * bit}
    return build, check, None


CASES["uart9_e2e_9n1_fast"] = Case("uart9_e2e_9n1_fast", *_uart9_e2e_case("9n1", 3))
CASES["uart9_e2e_8o1"] = Case("uart9_e2e_8o1", *_uart9_e2e_case("8o1", 391))


# ============================================================================ DMX512
def _dmx_case():
    p1 = [0x00, 0xFF, 0x80, 0x01, 0x10, 0x7F, 0x00, 0xAA]
    p2 = [0x00, 0x11, 0x22]

    def build():
        b = Bench([example("dmx512_tx")])
        b.host.push(0, 0x200 | p1[0], *p1[1:], 0x200 | p2[0], *p2[1:])
        return b.run((108 + 44 * len(p1) + 108 + 44 * len(p2) + 20) * P.US)

    def check(r):
        pk = P.dmx_decode(r.trace(8), r.start + 1)
        assert [p[2] for p in pk] == [p1, p2], pk
        for brk, mab, _ in pk:
            assert 92 * P.US <= brk <= 1000 * P.US and 12 * P.US <= mab < 1000 * P.US, (brk, mab)
    return build, check, None


CASES["dmx512_tx"] = Case("dmx512_tx", *_dmx_case())


# ============================================================================ CAN
def can_words(bits):
    words = [len(bits) - 1]
    for i in range(0, len(bits), 32):
        words.append(sum(b << j for j, b in enumerate(bits[i:i + 32])))
    return words


CAN_FRAMES = [(0x123, [0x11, 0x22, 0x33]), (0x7FF, []), (0x000, [0x00] * 8), (0x555, [0xFF, 0xFF, 0x0F]),
              (0x0F0, [0xF0, 0x0F, 0xAA, 0x55, 0x00, 0xFF])]


def _can_case(bit, frames):
    def build():
        b = Bench([example("can_tx", BIT=bit)])
        for ident, data in frames:
            b.host.push(0, *can_words(P.can_frame_bits(ident, data)))
        return b.run(bit * 160 * len(frames) + 500)

    def check(r):
        got = P.can_decode(r.trace(8), bit, r.start + 1)
        assert [(g[0], g[2]) for g in got] == [(i, d) for i, d in frames], got
        assert all(g[3] for g in got), "CRC-15 mismatch"
        assert all(g[4] for g in got), "edges off the bit grid"
    return build, check, None


CASES["can_tx_1m"] = Case("can_tx_1m", *_can_case(45, CAN_FRAMES))              # 1 Mbit/s at 45 MHz
CASES["can_tx_fast"] = Case("can_tx_fast", *_can_case(13, CAN_FRAMES))
# Remote-less data frames with DLC 0 whose CRC-15 ends in a run of 5 equal bits, so a stuff bit is owed after
# the last CRC bit: id 0x009 ends in 00000 (stuff bit 1), id 0x017 in 11111 (stuff bit 0). Each is followed
# back to back by another frame, so a missing stuff 1 shows up as a short intermission before the next SOF.
CAN_CRC_STUFF_FRAMES = [(0x009, []), (0x123, [0x11]), (0x017, []), (0x123, [0x11])]
CASES["can_tx_crc_stuff"] = Case("can_tx_crc_stuff", *_can_case(45, CAN_CRC_STUFF_FRAMES))
# The fastest BIT that works with the tx_empty status bit (9 fails: the CRC is pushed too late)
CASES["can_tx_bit10"] = Case("can_tx_bit10", *_can_case(10, CAN_FRAMES + CAN_CRC_STUFF_FRAMES))


# ============================================================================ Manchester
def man_words(payload):
    words = [len(payload)]
    for i in range(0, len(payload), 4):
        words.append(sum(b << (8 * j) for j, b in enumerate(payload[i:i + 4])))
    return words


MAN_P1 = [0x00, 0xFF, 0x12, 0x34, 0x56]
MAN_P2 = [0xA5]


def _man_tx_case(bit, enc):
    thomas = enc == "enc_manchester_inv"

    def build():
        b = Bench([example("manchester_tx", BIT=bit, ENC=enc, IDLE=int(thomas))])
        b.host.push(0, *man_words(MAN_P1))
        b.host.push(0, *man_words(MAN_P2), at=b.start + bit * 8 * 12)
        return b.run(bit * 8 * 25)

    def check(r):
        tr = r.trace(8)
        want = P.manchester_bits_of_frame(MAN_P1)
        bits, grid = P.manchester_decode(tr, bit, r.start + 1, thomas)
        assert bits[:len(want)] == want, "first frame"
        assert grid, "edges must sit on the half-bit grid"
        assert tr[-1] == int(thomas), "line back at idle"
        # second frame: decode from its first edge
        e2 = [x for x in P.edges(tr) if x > r.start + bit * 8 * 12]
        bits2, _ = P.manchester_decode(tr, bit, e2[0], thomas)
        want2 = P.manchester_bits_of_frame(MAN_P2)
        assert bits2[:len(want2)] == want2
    return build, check, None


CASES["manchester_tx_ieee"] = Case("manchester_tx_ieee", *_man_tx_case(90, "enc_manchester"))    # 500 kbit/s
CASES["manchester_tx_thomas"] = Case("manchester_tx_thomas", *_man_tx_case(90, "enc_manchester_inv"))


def _man_rx_case(bit, skew):
    wave = P.manchester_wave(P.manchester_bits_of_frame(MAN_P1), bit * skew, lead=60, tail=4 * bit)
    wave += P.manchester_wave(P.manchester_bits_of_frame(MAN_P2), bit * skew, lead=0, tail=4 * bit)

    def world():
        return WaveWorld(wave)

    def build():
        return Bench([example("manchester_rx", BIT=bit)], world()).run(len(wave) + 50)

    def check(r):
        assert r.words(0) == [len(MAN_P1)] + MAN_P1 + [len(MAN_P2)] + MAN_P2, [hex(w) for w in r.words(0)]
    return build, check, world


CASES["manchester_rx_fast_sender"] = Case("manchester_rx_fast_sender", *_man_rx_case(90, 0.98))
CASES["manchester_rx_slow_sender"] = Case("manchester_rx_slow_sender", *_man_rx_case(90, 1.02))


def _man_e2e_case(bit, enc):
    def build():
        tx = example("manchester_tx", BIT=bit, ENC=enc, IDLE=int(enc == "enc_manchester_inv"), TX="v0")
        rx = example("manchester_rx", BIT=bit, ENC=enc, RX="v0")
        b = Bench([tx, rx])
        b.host.push(0, *man_words(MAN_P1), at=b.start + 5)
        return b.run(bit * 8 * 15, until=lambda b: len(b.host.rx[1]) == len(MAN_P1) + 1)

    def check(r):
        assert r.words(1) == [len(MAN_P1)] + MAN_P1
    return build, check, None


CASES["manchester_e2e_ieee_fast"] = Case("manchester_e2e_ieee_fast", *_man_e2e_case(4, "enc_manchester"))
CASES["manchester_e2e_thomas"] = Case("manchester_e2e_thomas", *_man_e2e_case(90, "enc_manchester_inv"))


# ============================================================================ NEC IR
def nec_word(addr, cmd):
    return addr | (addr ^ 0xFF) << 8 | cmd << 16 | (cmd ^ 0xFF) << 24


def _nec_case(carrier, unit):
    frames = [nec_word(0x04, 0x08), nec_word(0xFF, 0x00)]

    def build():
        b = Bench([example("nec_tx", CARRIER=carrier, UNIT=unit)])
        b.host.push(0, frames[0])
        b.host.push(0, frames[1], at=b.start + 125 * unit)
        return b.run(250 * unit)

    def check(r):
        tr = r.trace(8)
        w1, per1 = P.nec_decode(tr[:r.start + 125 * unit], r.start, unit, carrier)
        w2, per2 = P.nec_decode(tr, r.start + 125 * unit, unit, carrier)
        assert [w1, w2] == frames, (hex(w1), hex(w2))
        assert per1 == per2 == {carrier}, (per1, per2)
        # every burst starts exactly on the unit grid of its frame
        b = P.ir_bursts(tr[:r.start + 125 * unit], r.start, carrier)
        assert all((x[0] - b[0][0]) % unit == 0 for x in b)
    return build, check, None


CASES["nec_tx"] = Case("nec_tx", *_nec_case(1184, 25313), tags=["model-only"])   # 38.007 kHz, 562.51 us
CASES["nec_tx_scaled"] = Case("nec_tx_scaled", *_nec_case(20, 440))


# ============================================================================ PS/2 device
class Ps2World(World):
    def __init__(self, host):
        self.host = host
        self.h_out = (1, 1)
        self.idle = (0, 3)

    def pads(self, k, uo, uio_out, uio_oe):
        clk = od_level(uio_out, uio_oe, 0, self.h_out[0] == 0)
        data = od_level(uio_out, uio_oe, 1, self.h_out[1] == 0)
        self.h_out = self.host.step(clk, data)
        return 0, clk | data << 1


def _ps2_case():
    codes = [0x1C, 0xF0, 0x1C, 0x00, 0xFF]
    cmd_at = 1100 * P.US * 6

    def world():
        return Ps2World(P.Ps2Host(commands=[(cmd_at, 0xED), (cmd_at + 3000 * P.US, 0x02)]))

    def build():
        b = Bench([example("ps2_device")], world())
        b.host.push(0, *codes[:3], at=b.start + 100 * P.US)
        b.host.push(0, 0xFA, at=b.start + cmd_at + 1500 * P.US)        # reply to the host's command
        b.host.push(0, *codes[3:], at=b.start + cmd_at + 5000 * P.US)
        return b.run(cmd_at + 9000 * P.US)

    def check(r):
        h = r.world.host
        assert h.rx == codes[:3] + [0xFA] + codes[3:], [hex(v) for v in h.rx]
        assert h.acks == [True, True]
        par = lambda v: 1 ^ (bin(v).count("1") & 1)
        assert r.words(0) == [0xED | par(0xED) << 8 | 1 << 9, 0x02 | par(0x02) << 8 | 1 << 9]
        assert all(60 * P.US <= p <= 100 * P.US for p in h.periods), (min(h.periods), max(h.periods))
        assert min(h.setups) >= 5 * P.US, min(h.setups)
    return build, check, world


CASES["ps2_device"] = Case("ps2_device", *_ps2_case())


# ============================================================================ JTAG
IDCODE = 0x4BA00477


class JtagWorld(World):
    def __init__(self):
        self.tap = P.JtagTap(IDCODE, latency=2)      # TDO 2 clocks (44 ns) after TCK falls
        self.idle = (0, 0)

    def pads(self, k, uo, uio_out, uio_oe):
        return self.tap.step(P.bit(uo, 0), P.bit(uo, 1), P.bit(uo, 2)), 0


def _jtag_case():
    h = P.JtagHost()
    h.reset()
    h.shift(False, 0, 32)                     # IDCODE is selected after reset
    h.shift(True, 0b1111, 4)                  # BYPASS (TDO = captured 0001)
    h.shift(False, 0b10110011, 9)             # through the 1-bit bypass register: delayed by one bit
    h.shift(True, 0b1000, 4)                  # USER
    h.shift(False, 0xA5, 8)                   # read the old value (0x3C), write 0xA5
    h.shift(False, 0x00, 8)                   # read back 0xA5
    words = h.words()

    def world():
        return JtagWorld()

    def build():
        b = Bench([example("jtag")], world())
        b.host.push(0, *words)
        return b.run(len(h.cycles) * 9 + len(words) * 10 + 200, until=lambda b: len(b.host.rx[0]) == len(words))

    def check(r):
        res = h.results(r.words(0))
        assert res == [IDCODE, 0b0001, 0b10110011 << 1, 0b0001, 0x3C, 0xA5], [hex(v) for v in res]
        tap = r.world.tap
        assert tap.setup_viol == 0 and tap.user == 0x00 and tap.state == "RTI"     # last shift wrote 0
        tck = r.trace(8)
        e = P.edges(tck)
        assert {b - a for a, b in zip(e, e[1:]) if b - a < 8} == {4, 5}       # low 5, high 4 clocks: 5 MHz
    return build, check, world


CASES["jtag"] = Case("jtag", *_jtag_case())


# ============================================================================ SWD
SWD_IDCODE = 0x0BB11477


class SwdWorld(World):
    """SWDIO on uio0 with a pull-up: whoever drives sets the level; both driving is a test failure."""

    def __init__(self):
        self.t = P.SwdTarget(SWD_IDCODE, latency=2)    # drives SWDIO 2 clocks (44 ns) after SWCLK rises
        self.t_drive = None
        self.idle = (0, 1)
        self.conflicts = 0

    def pads(self, k, uo, uio_out, uio_oe):
        host = P.bit(uio_out, 0) if P.bit(uio_oe, 0) else None
        if host is not None and self.t_drive is not None:
            self.conflicts += 1
        level = host if host is not None else (self.t_drive if self.t_drive is not None else 1)
        self.t_drive = self.t.step(P.bit(uo, 0), level)        # the target's own pipe adds its latency
        if host is None:
            level = self.t_drive if self.t_drive is not None else 1
        return 0, level


def _swd_case():
    h = P.SwdHost()
    h.line_reset()
    h.read(0, 0x0)                         # DP IDCODE
    h.write(0, 0x4, 0x50000000)            # CTRL/STAT: CSYSPWRUPREQ | CDBGPWRUPREQ
    h.write_bits(0, 8)
    h.read(0, 0x4)
    h.write_bits(0, 8)

    def world():
        return SwdWorld()

    def build():
        b = Bench([example("swd")], world())
        b.host.push(0, *h.words)
        return b.run(5000, until=lambda b: len(b.host.rx[0]) == len(h.reads) and not b.host.txq[0]
                     and b.chip.engines[0].pc == 0 and not b.chip.engines[0].txf)

    def check(r):
        res = h.decode(r.words(0))
        assert res == [("ACK", 1), ("DATA", SWD_IDCODE, True), ("ACK", 1), ("ACK", 1),
                       ("DATA", 0xF0000000, True)], res
        t = r.world.t
        assert t.errors == 0 and r.world.conflicts == 0
        assert t.setup_viol == 0, f"{t.setup_viol} SWDIO changes on a SWCLK rising edge"
        assert t.log == [("R", 0, SWD_IDCODE), ("W", 4, 0x50000000), ("R", 4, 0xF0000000)], t.log
    return build, check, world


CASES["swd"] = Case("swd", *_swd_case())


# ============================================================================ USB low speed
def usb_words(pid, data=None, handshake=False):
    data = data or []
    w = [pid | len(data) << 8 | handshake << 12]
    for i in range(0, len(data), 4):
        w.append(sum(b << (8 * j) for j, b in enumerate(data[i:i + 4])))
    return w


USB_PACKETS = [(0xC3, [0x80, 0x06, 0x00, 0x01, 0x00, 0x00, 0x40, 0x00]), (0xD2, None),   # DATA0 8 bytes, ACK
               (0x4B, []), (0x4B, [0xFF, 0xFF, 0xFF, 0x7F]), (0x5A, None)]               # ZLP, stuffing, NAK


def _usb_case(bit, two_engines=False):
    def build():
        if two_engines:     # usb_ls_tx_2eng: one engine per data line, same words to both
            progs = [example("usb_ls_tx_2eng", BIT=bit, ROLE=0, LINE="uo1"),
                     example("usb_ls_tx_2eng", BIT=bit, ROLE=1, LINE="uo2")]
        else:               # usb_ls_tx: one engine, D+ on line_out and D- on line_comp
            progs = [example("usb_ls_tx", BIT=bit)]
        b = Bench(progs)
        t = b.start + 5
        for pid, data in USB_PACKETS:
            ws = usb_words(pid, data, handshake=data is None)
            for e in range(len(progs)):
                b.host.push(e, *ws, at=t)
            t += bit * 120
        return b.run(t - b.start + bit * 40)

    def check(r):
        dm, dp = r.trace(9), r.trace(10)
        got = P.usb_ls_decode(dp, dm, bit, r.start + 5)
        assert [(g[0], g[1]) for g in got] == [(p, d or []) for p, d in USB_PACKETS], got
        assert all(g[2] in (True, None) for g in got), "CRC16"
        assert all(2 * bit - 2 <= g[3] <= 2 * bit + 2 for g in got), [g[3] for g in got]
        assert all(g[4] for g in got), "transitions off the bit grid"
    return build, check, None


# BIT = 30 clocks is exactly 1.5 Mbit/s at the 45 MHz project clock. BIT 16, 13 and 12 check the same
# program at shorter bit periods in clocks (12 is the fastest that works; 11 fails).
CASES["usb_ls_tx_bit30_45mhz"] = Case("usb_ls_tx_bit30_45mhz", *_usb_case(30))
CASES["usb_ls_tx_bit16"] = Case("usb_ls_tx_bit16", *_usb_case(16))
CASES["usb_ls_tx_bit13"] = Case("usb_ls_tx_bit13", *_usb_case(13))
CASES["usb_ls_tx_bit12"] = Case("usb_ls_tx_bit12", *_usb_case(12))       # the fastest BIT that works (11 fails)
CASES["usb_ls_tx_2eng_bit30"] = Case("usb_ls_tx_2eng_bit30", *_usb_case(30, two_engines=True))   # 1.5 Mbit/s
CASES["usb_ls_tx_2eng_bit13"] = Case("usb_ls_tx_2eng_bit13", *_usb_case(13, two_engines=True))  # its fastest BIT
