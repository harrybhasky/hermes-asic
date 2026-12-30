"""Model-only fuzzing with tools/kairos/fuzz.py: random valid programs and stimulus must keep the model's
invariants. The same generator drives the RTL lockstep tests (test/lockstep)."""
import collections

import pytest

from kairos.fuzz import DEFAULT_MIX, gen_case, run_model
from kairos.model import FIFO_DEPTH, LOADER_TX_PIN

N_CASES = 320
CYCLES = 500


def check_case(seed, mix=None, n_engines=2):
    case = gen_case(seed, n_engines=n_engines, cycles=CYCLES, mix=mix)
    st = [dict(last=None, delay=0, stalled=False, retires=0, exact=0) for _ in case.programs]
    stats = collections.Counter()

    def on_clock(chip, k, res):
        for e in chip.engines:
            assert len(e.txf) <= FIFO_DEPTH and len(e.rxf) <= FIFO_DEPTH, f"seed {seed} clock {k}: FIFO depth"
        for p in range(16, 24):
            assert chip.out_val[p] == 0 and chip.out_dir[p] == 0, f"seed {seed} clock {k}: ui pin {p} driven"
        assert chip.out_val[LOADER_TX_PIN] == 1 and chip.out_dir[LOADER_TX_PIN] == 0, \
            f"seed {seed} clock {k}: loader TX pin written"
        assert (chip.outputs()[0] >> 4) & 1 == 1
        for i, e in enumerate(chip.engines):
            s = st[i]
            div = e.c("clkdiv") or 1
            if e.retired != s["retires"]:
                assert e.retired == s["retires"] + 1, f"seed {seed} clock {k}: engine {i} retired twice"
                if s["last"] is not None:
                    gap = k - s["last"]
                    need = (1 + s["delay"]) * div
                    assert gap >= need, \
                        f"seed {seed} clock {k}: engine {i} retired after {gap} clocks, needs >= {need}"
                    if not s["stalled"]:
                        assert gap == need, \
                            f"seed {seed} clock {k}: engine {i} unstalled retire after {gap} clocks, want {need}"
                        stats["exact"] += 1
                s.update(last=k, delay=e.delay, stalled=False, retires=e.retired)
            elif e.issued:
                s["stalled"] = True
        for r in res:
            stats[r[0] + ("_ok" if r[3] not in (None, False) else "_refused")] += 1

    chip = run_model(case, on_clock=on_clock)
    stats["retired"] = sum(e.retired for e in chip.engines)
    stats["halted"] = sum(e.halted for e in chip.engines)
    return stats


def test_fuzz_model_invariants():
    total = collections.Counter()
    for seed in range(N_CASES):
        total.update(check_case(seed))
    # the generator must actually exercise things, not just stall
    assert total["retired"] > N_CASES * 100, total
    assert total["exact"] > N_CASES * 50, total
    assert total["push_ok"] > 1000 and total["pop_ok"] > 500, total


@pytest.mark.parametrize("cat", ["line", "peer", "irq", "wait", "loop"])
def test_fuzz_heavy_mix(cat):
    mix = dict(DEFAULT_MIX)
    mix[cat] = 40
    for seed in range(1000, 1030):
        check_case(seed, mix=mix)


@pytest.mark.parametrize("n", [1, 3, 4])
def test_fuzz_engine_counts(n):
    for seed in range(2000, 2020):
        check_case(seed, n_engines=n)


def test_fuzz_is_deterministic():
    a, b = gen_case(42), gen_case(42)
    assert a.sources == b.sources and [s.__dict__ for s in a.stimulus] == [s.__dict__ for s in b.stimulus]
    assert gen_case(43).sources != a.sources
