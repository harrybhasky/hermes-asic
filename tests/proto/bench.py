"""Model bench for the native protocol programs (examples/*.kasm).

A *case* is: programs per engine, a *world* (the board around the chip: pull-ups, wiring and reference peer
devices written from the protocol specs) and a host script (words pushed into the engines' TX FIFOs). The
bench runs the golden model clock by clock. Before each clock the world turns the chip outputs after the
previous clock into pad inputs, and the host issues FIFO requests. Everything is recorded as a list of
kairos.fuzz.Step, so the identical stimulus can be replayed on the RTL in lockstep (test/lockstep), where
the model and the RTL are compared every clock and the checks are re-run on the RTL pin trace.

Loading uses kairos.fuzz.load_ops, the same bus sequence as the lockstep harness, so the clock numbering of
a model-only run equals that of the RTL run.
"""
from dataclasses import dataclass, field

from kairos.fuzz import Step, apply_host_ops, apply_load_op, load_ops
from kairos.model import Chip

FIFO_DEPTH = 4


def pin_of(outs, pads, idx, k):
    """Level of pin `idx` around clock k as an outside observer sees it: uo pins from the outputs after
    clock k, uio/ui pins from the pad values the world produced for clock k+1 (i.e. the resolved bus after
    clock k)."""
    uo, _, _ = outs[k]
    if 8 <= idx < 16:
        return (uo >> (idx - 8)) & 1
    nxt = pads[k + 1] if k + 1 < len(pads) else pads[k]
    if idx < 8:
        return (nxt[1] >> idx) & 1
    if 16 <= idx < 24:
        return (nxt[0] >> (idx - 16)) & 1
    raise ValueError("virtual pins are not visible outside the chip")


@dataclass
class Result:
    outs: list                     # (uo, uio_out, uio_oe) after each clock
    pads: list                     # (ui, uio) applied during each clock
    rx: list                       # per engine: [(clock, word)] popped by the host
    world: object
    vpins: list = None             # model only: v0-v7 after each clock (None for RTL results)
    start: int = 0                 # first clock after loading

    def trace(self, idx):
        return [pin_of(self.outs, self.pads, idx, k) for k in range(len(self.outs))]

    def vtrace(self, n):
        assert self.vpins is not None, "virtual pins are only visible in the model"
        return [(v >> n) & 1 for v in self.vpins]

    def words(self, e):
        return [w for _, w in self.rx[e]]


class Host:
    """Pushes queued words (at most one FIFO request per clock, one engine per clock, like the loader bus)
    and pops every word the engines produce."""

    def __init__(self, n):
        self.txq = [[] for _ in range(n)]      # (not_before_clock, word)
        self.rx = [[] for _ in range(n)]

    def push(self, e, *words, at=0):
        self.txq[e] += [(at, w) for w in words]

    def ops(self, chip, k):
        n = len(chip.engines)
        for d in range(n):
            e = (k + d) % n
            eng = chip.engines[e]
            ops = []
            if self.txq[e] and self.txq[e][0][0] <= k and len(eng.txf) < FIFO_DEPTH:
                ops.append(("push", e, self.txq[e][0][1]))
            if eng.rxf:
                ops.append(("pop", e))
            if ops:
                return ops
        return []

    def done(self):
        return not any(self.txq)


class World:
    """Default world: nothing connected; subclasses compute pads from the outputs."""
    idle = (0, 0)

    def pads(self, k, uo, uio_out, uio_oe):
        return self.idle


def od_level(uio_out, uio_oe, pin, *pull_low):
    """Open-drain/pull-up bus level on uio `pin`: low if the chip drives it low or any device pulls low."""
    chip_low = (uio_oe >> pin) & 1 and not (uio_out >> pin) & 1
    return 0 if chip_low or any(pull_low) else 1


class Bench:
    def __init__(self, programs, world=None, n_engines=2):
        self.programs = list(programs) + [None] * (n_engines - len(programs))
        self.world = world or World()
        self.chip = Chip(n_engines=n_engines)
        self.host = Host(n_engines)
        self.steps, self.outs, self.pads, self.vpins = [], [], [], []
        for op in load_ops(self.programs):
            self._clock(Step(*self.world.idle, []), op)
        self.start = len(self.steps)

    def _clock(self, st, load_op=None):
        c = self.chip
        c.ui_in, c.uio_in = st.ui, st.uio
        res = apply_host_ops(c, st)
        c.clock()
        if load_op:
            apply_load_op(c, load_op)
        k = len(self.steps)
        for kind, e, _, r in res:
            if kind == "pop" and r is not None:
                self.host.rx[e].append((k, r))
            elif kind == "push" and r:
                self.host.txq[e].pop(0)
        self.steps.append(st)
        self.outs.append(c.outputs())
        self.pads.append((st.ui, st.uio))
        self.vpins.append(sum(c.out_val[24 + i] << i for i in range(8)))

    def run(self, cycles, until=None):
        """Run up to `cycles` clocks; stop early when until(bench) is true (checked every clock)."""
        for _ in range(cycles):
            k = len(self.steps)
            ui, uio = self.world.pads(k, *self.outs[-1])
            self._clock(Step(ui, uio, self.host.ops(self.chip, k)))
            if until and until(self):
                break
        return self

    def result(self):
        return Result(self.outs, self.pads, self.host.rx, self.world, self.vpins, self.start)

    @property
    def now(self):
        return len(self.steps)


def replay_world(world, outs, pads, start):
    """Re-run a fresh world on an output trace (e.g. from the RTL) and check it produces the recorded pads.
    This closes the loop for reactive peers: the RTL's outputs would have produced the same stimulus."""
    for k in range(start, len(outs)):
        got = world.pads(k, *outs[k - 1])
        if got != pads[k]:
            raise AssertionError(f"replayed world gives pads {got} at clock {k}, recorded {pads[k]}")
    return world


@dataclass
class Case:
    """A named protocol scenario. build() -> Bench already run; check(Result) asserts on the outcome.
    make_world() must return a fresh world (used again to replay the RTL trace)."""
    name: str
    build: object
    check: object
    make_world: object = None
    tags: list = field(default_factory=list)
