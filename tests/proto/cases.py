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
