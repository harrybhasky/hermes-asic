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

    def __init__(self, cpol, cpha, replies):
        self.t = P.SpiTarget(cpol, cpha, replies)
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
        # every SCK half period inside a byte is exactly 1 + D = 4 clocks
        e = [x for x in P.edges(sck)]
        gaps = {b - a for a, b in zip(e, e[1:]) if b - a < 8}
        assert gaps == {4}, gaps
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


for _n, _cd, _tm, _st in (("i2c_ctrl_100k", 16, P.I2C_STD, 0), ("i2c_ctrl_100k_stretch", 16, P.I2C_STD, 300),
                          ("i2c_ctrl_300k", 5, P.I2C_FAST, 0), ("i2c_ctrl_300k_stretch", 5, P.I2C_FAST, 100)):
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


for _n, _tq in (("i2c_target_100k", 62), ("i2c_target_400k", 16), ("i2c_target_1m", 6)):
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
        ctrl = with_clkdiv("i2c_ctrl", 5)
        tgt = example("i2c_target", SCL="uio2", SDA="uio3")
        b = Bench([ctrl, tgt], world())
        b.host.push(1, 0x31, 0x32)
        b.host.push(0, *words)
        return b.run(20000, until=lambda b: len(b.host.rx[0]) == len(words) and b.pads[-1][1] & 3 == 3
                     and not b.chip.engines[0].txf and b.chip.engines[0].pc == 1)

    def check(r):
        assert r.words(0) == expect_ctrl, [hex(w) for w in r.words(0)]
        assert r.words(1) == [0x1A0, 0x5A, 0xA5, 0x1A1], [hex(w) for w in r.words(1)]
        ev, _ = P.i2c_decode(r.trace(0), r.trace(1), P.I2C_FAST, start=r.start + 2)
        assert [e[0] for e in ev] == ["S", "B", "B", "B", "P", "S", "B", "B", "B", "P", "S", "B", "P"]
    return build, check, world


CASES["i2c_e2e"] = Case("i2c_e2e", *_i2c_e2e_case())
