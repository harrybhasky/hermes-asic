"""Lockstep tests: kairos_core with the real engines vs the golden model. See lockstep.py and the Makefile."""
import os
import pathlib
import random

import cocotb
from cocotb.triggers import ReadOnly, RisingEdge, Timer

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


# Flops that rst_n must define (everything except the imem array, whose power-on contents are undefined by
# design, see kairos_imem.v). Checked by reset_defines_every_flop.
ENGINE_FLOPS = ["cfg0_q", "cfg1_q", "cfg2_q", "cfg3_q", "pc_q", "x_q", "y_q", "isr_q", "osr_q", "t_q", "p_q",
                "isr_cnt_q", "osr_cnt_q", "lt_q", "eq_q", "to_q", "ret_q", "delay_q", "div_cnt_q", "issued_q",
                "halted_q", "txf_q", "txf_cnt", "rxf_q", "rxf_cnt", "pc_oh"]
LINE_FLOPS = ["poly", "wm1", "crc_r", "crc_en", "stuff_len", "smode", "enc", "period", "nidle", "txq", "txc", "tx_v",
              "tx_b", "tx_cnt", "tx_lvl", "tx_run", "tx_last", "tx_sn", "rxq", "rxc", "rx_cnt", "rx_pv", "rx_p",
              "rx_np", "rx_run", "rx_last", "rx_drop", "rx_sync", "serr"]
IMEM_LATCH_FLOPS = ["we_n", "waddr_n", "wdata_q"]
CORE_FLOPS = ["ui_s1", "ui_s2", "ui_s3", "uio_s1", "uio_s2", "uio_s3", "out_val", "prev_val", "out_dir", "now", "irq"]


@cocotb.test()
async def reset_defines_every_flop(dut):
    """Design rule (Tiny Tapeout: async-reset flops only; silicon powers up random): after rst_n alone, every
    flop of the core, the engines and their line units holds 0/1, never X. Must stay the FIRST test of this
    module: it is the only one that sees the simulator's power-up X values. Added by the mutation campaign
    (docs/mutation.md): a flop whose reset assignment is dropped reads as X, which Verilog `if` treats as
    false, so the model comparisons alone did not notice (e.g. LT/TO/return register)."""
    from lockstep import Lockstep

    def undefined():
        bad = [n for n in CORE_FLOPS if not getattr(dut, n).value.is_resolvable]
        for i in range(NENG):
            eng = dut.g_eng[i].u_eng
            bad += [f"e{i}.{n}" for n in ENGINE_FLOPS if not getattr(eng, n).value.is_resolvable]
            bad += [f"e{i}.line.{n}" for n in LINE_FLOPS if not getattr(eng.u_line, n).value.is_resolvable]
            try:
                lat = eng.u_imem.g_latches          # IMEM_LATCH=1 (the default, as shipped)
            except AttributeError:
                lat = None
            if lat is not None:
                bad += [f"e{i}.imem.{n}" for n in IMEM_LATCH_FLOPS if not getattr(lat, n).value.is_resolvable]
        return bad

    ls = Lockstep(dut, NENG)
    rst = cocotb.start_soon(ls.reset())
    # While rst_n is still low (clock running): a flop the reset does not assign is still X here, even if the
    # first clock after the release would overwrite it (pc_oh <= pc_oh_next runs every clock, so a dropped
    # pc_oh reset is invisible once rst_n is released; found by the mutation campaign on e3b121f).
    await Timer(2 * ls.period_ns + 1, unit="ns")
    await ReadOnly()
    assert int(dut.rst_n.value) == 0
    bad = undefined()
    assert not bad, f"not defined while rst_n is low: {bad}"
    await rst
    await RisingEdge(dut.clk)
    await ReadOnly()
    bad = undefined()
    assert not bad, f"not defined by rst_n: {bad}"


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


POWER_ON_PROGRAMS = ["power_on_regs.kasm", "power_on_defaults.kasm"]
PROGRAMS = pathlib.Path(__file__).resolve().parent / "programs"


def _prog(name):
    return assemble((PROGRAMS / name).read_text(), name)


def _quiet_stimulus(seed, cycles):
    """Random pads, no host FIFO traffic (so an engine can fill its RX FIFO)."""
    return gen_stimulus(random.Random(seed), cycles, NENG, p_push=0.0, p_pop=0.0)


def _power_on_ops(programs):
    """The usual load sequence minus everything that would hide the rst_n values: no soft reset, and config
    words that are 0 are not written (they must already be 0 after rst_n, as in the model's constructor)."""
    from kairos.fuzz import load_ops
    from kairos.isa_tables import SPEC
    depth = SPEC["imem_depth"]
    return [op for op in load_ops(programs, True, fill=True)
            if op[0] != "srst" and not (op[0] == "wr" and op[2] >= depth and op[3] == 0)]


@cocotb.test()
async def power_on(dut):
    """Start from rst_n alone (no soft reset, zero config words left unwritten): every register, FIFO, line
    unit and core power-on value must equal the model's constructor values. Directed programs that show
    each register before writing it (test/lockstep/programs/power_on_*.kasm), then random programs
    (POWER_ON_SEEDS, default 0-49) loaded the same way. Added by the mutation campaign (docs/mutation.md):
    the normal load sequence always soft-resets, so no other test saw the rst_n reset values."""
    from kairos.fuzz import Step
    from lockstep import Lockstep
    cases = []
    for name in POWER_ON_PROGRAMS:
        path = pathlib.Path(__file__).resolve().parent / "programs" / name
        prog = assemble(path.read_text(), name)
        for e in sorted({0, NENG - 1}):
            programs = [None] * NENG
            programs[e] = prog
            stim = gen_stimulus(random.Random(name), CYCLES or 600, NENG)
            for st in stim:
                st.ops = [(op[0], e) + tuple(op[2:]) for op in st.ops]
            cases.append((f"power-on {name} on engine {e}", programs, stim))
    if NENG >= 2:                       # IRQ SETWAIT as the first instruction after rst_n (issued starts at 0)
        pair = [None] * NENG
        pair[0], pair[1] = _prog("irq_setwait.kasm"), _prog("irq_clear.kasm")
        cases.append(("power-on irq_setwait/irq_clear", pair, _quiet_stimulus(7, CYCLES or 200)))
    spec = os.environ.get("POWER_ON_SEEDS", "0-49")
    for part in spec.split(","):
        a, _, b = part.partition("-")
        for seed in range(int(a), int(b or a) + 1):
            case = gen_case(seed, n_engines=NENG, cycles=CYCLES or 300)
            cases.append((f"power-on fuzz seed {seed}", case.programs, case.stimulus))
    first = True
    for label, programs, stim in cases:
        ls = Lockstep(dut, NENG)
        ls.label = label
        await ls.reset(start_clock=first)
        first = False
        for op in _power_on_ops(programs):
            await ls.step(Step(0, 0, []), bus=op)
        await ls.run(stim)


@cocotb.test()
async def soft_reset_mid_run(dut):
    """Soft reset of a dirty engine: run a random case (SOFT_RESET_SEEDS, default 0-49) for 250 clocks, then per
    engine disable it (cfg1 with enable cleared) and pulse soft_reset, re-enable every engine and run 250 more
    clocks with new stimulus. Registers, FIFOs, flags, delay/clkdiv counters and the line unit must all be
    back at their reset values (model Engine.reset()), otherwise the restarted programs diverge. Added by the
    mutation campaign (docs/mutation.md): before it, soft_reset only ever hit an engine straight after rst_n."""
    from kairos.isa_tables import SPEC
    from lockstep import Lockstep
    from kairos.fuzz import Step
    depth = SPEC["imem_depth"]
    enable = 1 << SPEC["engine_config"]["cfg1"]["enable"]["lsb"]
    spec = os.environ.get("SOFT_RESET_SEEDS", "0-49")
    first = True
    for part in spec.split(","):
        a, _, b = part.partition("-")
        for seed in range(int(a), int(b or a) + 1):
            case = gen_case(seed, n_engines=NENG, cycles=CYCLES or 250)
            ls = Lockstep(dut, NENG)
            ls.label = f"soft reset mid-run, fuzz seed {seed}"
            await ls.reset(start_clock=first)
            first = False
            await ls.load(case.programs, fill=True)
            await ls.run(case.stimulus)
            ops = []
            for e, p in enumerate(case.programs):
                if p is None:
                    continue
                cfg1 = p.config_words()["cfg1"]
                ops += [("wr", e, depth + 1, cfg1 & ~enable), ("srst", e)]
            for e, p in enumerate(case.programs):
                if p is not None:
                    ops.append(("wr", e, depth + 1, p.config_words()["cfg1"]))
            for op in ops:
                await ls.step(Step(0, 0, []), bus=op)
            await ls.run(gen_stimulus(random.Random(10_000 + seed), CYCLES or 250, NENG))


@cocotb.test()
async def soft_reset_while_enabled(dut):
    """Soft reset of a running engine with cfg1.enable left at 1. The loader accepts CTRL in any state, and the
    model restarts the program at pc 0 in the next clock. programs/srst_running.kasm loops at pc 4-5; the soft
    reset lands at 8 different clocks (both loop phases), on engine 0 and on the last engine. The documented
    load flow always disables first (docs/loader-protocol.md), so before this test no soft reset ever met an
    enabled engine. Added by the mutation campaign on e3b121f (docs/mutation.md): a mutant that dropped the soft
    reset of the one-hot fetch register pc_oh (pc_q back at 0, pc_oh still at the old pc) survived, because
    with the engine disabled pc_oh catches up with pc_q one clock later.
    Harness limit: Lockstep.step models a soft reset as "clock the chip, then Engine.reset()", so the model engine
    still executes in the soft-reset clock, while the RTL holds it (active = !soft_reset). The loop is idempotent
    (set pins 3 / jmp loop), so that extra model step is invisible here; random programs soft-reset while
    enabled do diverge on it (e.g. a pin write in the reset clock), which is why this test is directed."""
    from lockstep import Lockstep
    from kairos.fuzz import Step
    prog = _prog("srst_running.kasm")
    first = True
    for e in sorted({0, NENG - 1}):
        for k in range(8):
            programs = [None] * NENG
            programs[e] = prog
            ls = Lockstep(dut, NENG)
            ls.label = f"soft reset while enabled, engine {e}, offset {k}"
            await ls.reset(start_clock=first)
            first = False
            await ls.load(programs, fill=True)
            await ls.run(_quiet_stimulus(100 + k, 30 + k))
            await ls.step(Step(0, 0, []), bus=("srst", e))
            await ls.run(_quiet_stimulus(200 + k, 30))


@cocotb.test()
async def imem_write_interlock(dut):
    """Program memory ignores loader writes while the engine is enabled (kairos_imem.v `wlock`, docs/loader-protocol.md),
    here with the shipped latch imem (the engine unit test_write_interlock runs the flop imem). srst_running.kasm
    loops at pc 4-5; the host overwrites word 4 with word 0 (`set pins, 1 [3]`) while the engine runs, on engine 0
    and on the last engine, at 4 offsets. The model keeps the old word; a write that got through changes the pins.
    Added by the mutation campaign on e3b121f: the generated mutants cannot drop the interlock outright (no
    operator deletes one term of `we & ~wlock`), and no chip-level test wrote to a running engine."""
    from lockstep import Lockstep
    from kairos.fuzz import Step
    prog = _prog("srst_running.kasm")
    first = True
    for e in sorted({0, NENG - 1}):
        for k in range(4):
            programs = [None] * NENG
            programs[e] = prog
            ls = Lockstep(dut, NENG)
            ls.label = f"imem write while enabled, engine {e}, offset {k}"
            await ls.reset(start_clock=first)
            first = False
            await ls.load(programs, fill=True)
            await ls.run(_quiet_stimulus(300 + k, 20 + k))
            imem = ls.chip.engines[e].imem
            keep = imem[4]
            await ls.step(Step(0, 0, []), bus=("wr", e, 4, imem[0]))
            imem[4] = keep                      # the model applies every write; the RTL must drop this one
            await ls.run(_quiet_stimulus(400 + k, 30))


@cocotb.test()
async def status_bits(dut):
    """programs/status_bits.kasm: every MOV STATUS bit in both states (EQ, LT, TO, RX FIFO full, line busy,
    tx_empty ...), on engine 0 and on the last engine, with no host FIFO traffic. Added by the mutation
    campaign (docs/mutation.md): mutants that dropped the rxf_full, line_busy or eq status bits survived."""
    prog = _prog("status_bits.kasm")
    first = True
    for e in sorted({0, NENG - 1}):
        programs = [None] * NENG
        programs[e] = prog
        await run_case(dut, programs, _quiet_stimulus(e, CYCLES or 400), label=f"status_bits on engine {e}",
                       start_clock=first)
        first = False


@cocotb.test()
async def soft_reset_directed(dut):
    """The documented reload flow on a dirty engine: programs/dirty.kasm leaves every register, flag and counter
    away from its reset value and parks stalled; the host then disables the engine and loads a new program
    (imem words, cfg, soft reset, enable; kairos.fuzz.load_ops). The new program must see reset values only:
    power_on_regs.kasm shows every register; irq_setwait.kasm (with irq_clear.kasm on engine 1) needs
    issued = 0. Added by the mutation campaign (docs/mutation.md)."""
    from kairos.fuzz import Step, load_ops
    from kairos.isa_tables import SPEC
    from lockstep import Lockstep
    depth = SPEC["imem_depth"]
    enable = 1 << SPEC["engine_config"]["cfg1"]["enable"]["lsb"]
    regs = [_prog("power_on_regs.kasm")] + [None] * (NENG - 1)
    seqs = [(_prog("dirty.kasm"), regs), (_prog("dirty_eq.kasm"), regs)]
    if NENG >= 2:
        pair = [_prog("irq_setwait.kasm"), _prog("irq_clear.kasm")] + [None] * (NENG - 2)
        seqs.append((_prog("dirty.kasm"), pair))
    first = True
    for k, (dirty, nxt) in enumerate(seqs):
        ls = Lockstep(dut, NENG)
        ls.label = f"soft reset directed, {dirty.name} -> {nxt[0].name}"
        await ls.reset(start_clock=first)
        first = False
        await ls.load([dirty] + [None] * (NENG - 1), fill=True)
        await ls.run(_quiet_stimulus(100 + k, 200))
        ops = [("wr", 0, depth + 1, dirty.config_words()["cfg1"] & ~enable)] + load_ops(nxt, True, fill=True)
        for op in ops:
            await ls.step(Step(0, 0, []), bus=op)
        await ls.run(_quiet_stimulus(200 + k, CYCLES or 300))
