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
