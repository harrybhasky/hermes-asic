"""Lockstep tests: kairos_core with the real engines vs the golden model. See lockstep.py and the Makefile."""
import os
import pathlib
import random

import cocotb

from lockstep import REPO, run_case
from kairos.asm import assemble
from kairos.fuzz import gen_case, gen_stimulus

NENG = int(os.environ.get("KAIROS_NENG", "2"))
CYCLES = int(os.environ.get("LOCKSTEP_CYCLES", "0"))


def seeds():
    spec = os.environ.get("LOCKSTEP_SEEDS", "0-49")
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        elif part.strip():
            out.append(int(part))
    return out


@cocotb.test()
async def examples(dut):
    """Every examples/*.kasm on engine 0 (and again on the last engine) with random pads and host traffic."""
    first = True
    for path in sorted((REPO / "examples").glob("*.kasm")):
        prog = assemble(path.read_text(), path.name)
        for e in sorted({0, NENG - 1}):
            programs = [None] * NENG
            programs[e] = prog
            stim = gen_stimulus(random.Random(path.name), CYCLES or 3000, NENG)
            for st in stim:                       # host traffic only for the engine that runs
                st.ops = [(op[0], e) + tuple(op[2:]) for op in st.ops]
            await run_case(dut, programs, stim, label=f"{path.name} on engine {e}", start_clock=first)
            first = False


@cocotb.test()
async def fuzz(dut):
    """Random programs from tools/kairos/fuzz.py (LOCKSTEP_SEEDS, default 0-49, 500 clocks each)."""
    first = True
    for seed in seeds():
        case = gen_case(seed, n_engines=NENG, cycles=CYCLES or 500)
        try:
            await run_case(dut, case.programs, case.stimulus, label=f"fuzz seed {seed}", start_clock=first)
        except AssertionError as exc:
            raise AssertionError(f"{exc}\n\nReproduce: make COCOTB_TEST_FILTER=fuzz LOCKSTEP_SEEDS={seed}\n"
                                 f"{case.describe()}") from None
        first = False


@cocotb.test(skip=not os.environ.get("LOCKSTEP_PROGRAM"))
async def program(dut):
    """LOCKSTEP_PROGRAM=a.kasm[,b.kasm...]: file i runs on engine i."""
    files = [pathlib.Path(f) for f in os.environ["LOCKSTEP_PROGRAM"].split(",")]
    programs = [assemble(f.read_text(), f.name) for f in files] + [None] * (NENG - len(files))
    stim = gen_stimulus(random.Random(int(os.environ.get("SEED", "1"))), CYCLES or 3000, NENG)
    await run_case(dut, programs[:NENG], stim, label=",".join(f.name for f in files))


@cocotb.test(skip=not os.environ.get("LOCKSTEP_CENSUS"))
async def census(dut):
    """LOCKSTEP_CENSUS=list.txt (one .kasm path per line), written by `tools/pio_census.py rtl`: each
    translated census program on engine 0 with random pads and host traffic for engine 0. Every program is
    run (a mismatch does not stop the list); per-program results go to LOCKSTEP_CENSUS_OUT (JSON)."""
    import json
    files = [pathlib.Path(x) for x in pathlib.Path(os.environ["LOCKSTEP_CENSUS"]).read_text().split() if x]
    results, first = {}, True
    for path in files:
        prog = assemble(path.read_text(), path.name)
        stim = gen_stimulus(random.Random(path.name), CYCLES or 3000, NENG)
        for st in stim:
            st.ops = [(op[0], 0) + tuple(op[2:]) for op in st.ops]
        try:
            await run_case(dut, [prog] + [None] * (NENG - 1), stim, label=path.name, start_clock=first)
            results[path.name] = "pass"
        except AssertionError as exc:
            results[path.name] = "FAIL: " + str(exc)[:2000]
        first = False
    out = os.environ.get("LOCKSTEP_CENSUS_OUT")
    if out:
        pathlib.Path(out).write_text(json.dumps(results, indent=1))
    bad = [k for k, v in results.items() if v != "pass"]
    assert not bad, f"{len(bad)} census programs differ between RTL and model: {bad}"


@cocotb.test()
async def protocols(dut):
    """Native protocol cases (tests/proto/cases.py): the stimulus recorded from the model run with reference
    peers is replayed on the RTL in lockstep; then the case's protocol checks run on the RTL pin trace, and
    the peers are re-run on the RTL outputs to confirm they would have produced the same stimulus.
    PROTO_CASES=name[,name...] or a prefix like spi_ selects cases (default: all)."""
    import sys
    sys.path.insert(0, str(REPO / "tests"))
    from proto.bench import Result, replay_world
    from proto.cases import CASES
    from lockstep import Lockstep

    sel = [s for s in os.environ.get("PROTO_CASES", "").split(",") if s]
    names = [n for n in sorted(CASES) if not sel or any(n == s or n.startswith(s) for s in sel)]
    first = True
    for name in names:
        case = CASES[name]
        if "model-only" in case.tags:            # full-scale timing too long for RTL simulation
            continue
        bench = case.build()
        programs = bench.programs[:NENG]
        if len(bench.programs) > NENG and any(bench.programs[NENG:]):
            continue
        ls = Lockstep(dut, NENG)
        ls.label = f"protocol {name}"
        await ls.reset(start_clock=first)
        first = False
        ls.record = []
        await ls.load(programs, pads=bench.world.idle)
        assert len(ls.record) == bench.start, "load sequence differs from the model bench"
        await ls.run(bench.steps[bench.start:])
        res = Result(ls.record, bench.pads, bench.host.rx, bench.world, None, bench.start)
        if case.make_world:
            res.world = replay_world(case.make_world(), res.outs, res.pads, res.start)
        case.check(res)
        dut._log.info(f"protocol {name}: {len(bench.steps)} clocks, RTL == model, checks pass on the RTL trace")
