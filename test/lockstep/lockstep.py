"""Reusable lockstep harness: kairos_core RTL against the golden model (tools/kairos/model.py Chip).

Usage from a cocotb test (toplevel kairos_core):

    ls = Lockstep(dut, n_engines)
    await ls.reset()
    await ls.load([prog0, prog1])            # Programs from kairos.asm.assemble (None = leave engine empty)
    await ls.run(stimulus)                   # list of kairos.fuzz.Step (pads + host requests per clock)

The model is clocked from the first clock after reset, alongside the RTL, including the loading phase, so the
timestamp, synchronizer and pins line up without any fix-ups. Equivalences (docs/rtl-interfaces.md), with RTL
"clock m" = the clock ended by rising edge m:
  - loader write (imem word / cfg word) during clock m  -> applied to model Engine.imem/cfgw after model clock m
  - soft_reset during clock m                           -> model Engine.reset() after model clock m (engine
                                                           disabled at that point, so it does not execute)
  - host_push / host_pop during clock m                 -> Chip.host_push / Chip.host_pop before model clock m;
    RTL txf_full must equal "model refused the push", rxf_empty "model had nothing", host_rdata the model head
  - pad inputs stable during clock m                    -> model ui_in/uio_in before model clock m
  - uo_out/uio_out/uio_oe/halted (and pc per engine, via core.g_eng[i].pc) after edge m == model after clock m
Loading order per engine: imem words, cfg0, cfg2, cfg3, cfg1 with enable cleared, soft_reset; then cfg1 with
its real enable for every engine (engines start on consecutive clocks; the model mirrors that exactly).
The first mismatch raises LockstepMismatch with a window of the preceding clocks.
"""
import collections
import os
import pathlib
import sys

from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from kairos.asm import get  # noqa: E402
from kairos.disasm import disassemble_word  # noqa: E402
from kairos.fuzz import Step, apply_host_ops  # noqa: E402
from kairos.isa_tables import SPEC  # noqa: E402
from kairos.model import Chip  # noqa: E402

ENABLE_BIT = SPEC["engine_config"]["cfg1"]["enable"]["lsb"]
DEPTH = SPEC["imem_depth"]          # write bus: imem words 0..DEPTH-1, cfg0..cfg3 at DEPTH..DEPTH+3
CFG_ADDR = {f"cfg{i}": DEPTH + i for i in range(4)}
M32 = 0xFFFFFFFF


class LockstepMismatch(AssertionError):
    pass


def _v(h):
    v = h.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


class Lockstep:
    def __init__(self, dut, n_engines=None, compare_pc=None, history=12, period_ns=20):
        self.dut = dut
        self.n = n_engines or int(os.environ.get("KAIROS_NENG", "2"))
        self.compare_pc = (os.environ.get("LOCKSTEP_PC", "1") != "0") if compare_pc is None else compare_pc
        self.chip = Chip(n_engines=self.n)
        self.cycle = 0
        self.hist = collections.deque(maxlen=history)
        self.period_ns = period_ns
        self.label = ""
        self._pc_handles = None

    # ------------------------------------------------------------------ setup
    async def reset(self, start_clock=True):
        """Pulse rst_n. Start the clock only once per cocotb test (start_clock=False for later cases)."""
        d = self.dut
        if start_clock:
            Clock(d.clk, self.period_ns, unit="ns").start()
        for s in (d.ui_in, d.uio_in, d.eng, d.wr_en, d.wr_addr, d.wr_data, d.soft_reset, d.host_push,
                  d.host_wdata, d.host_pop):
            s.value = 0
        d.rst_n.value = 0
        await Timer(3 * self.period_ns, unit="ns")
        await FallingEdge(d.clk)
        d.rst_n.value = 1
        if self.compare_pc:
            try:
                self._pc_handles = [d.g_eng[i].pc for i in range(self.n)]
                _v(self._pc_handles[0])
            except Exception as exc:  # noqa: BLE001 - hierarchy naming differs between simulators
                d._log.warning(f"lockstep: per-engine pc not reachable ({exc}); comparing pins/halted only")
                self._pc_handles = None

    async def load(self, programs, start=True):
        """Load programs through the loader-side bus, mirrored into the model clock by clock."""
        bus = []
        cfgs = {}
        for e, p in enumerate(programs):
            if p is None:
                continue
            cfg = p.config_words()
            cfgs[e] = cfg
            for a, w in enumerate(p.words):
                bus.append(("wr", e, a, w))
            for c in ("cfg0", "cfg2", "cfg3"):
                bus.append(("wr", e, CFG_ADDR[c], cfg[c]))
            bus.append(("wr", e, CFG_ADDR["cfg1"], cfg["cfg1"] & ~(1 << ENABLE_BIT)))
            bus.append(("srst", e))
        if start:
            for e, cfg in cfgs.items():
                bus.append(("wr", e, CFG_ADDR["cfg1"], cfg["cfg1"]))
        for op in bus:
            await self.step(Step(0, 0, []), bus=op)

    # ------------------------------------------------------------------ one clock
    def _rtl_state(self):
        d = self.dut
        st = {"out": (_v(d.uo_out), _v(d.uio_out), _v(d.uio_oe)), "halted": _v(d.halted)}
        if self._pc_handles:
            st["pc"] = [_v(h) for h in self._pc_handles]
        return st

    def _model_state(self):
        c = self.chip
        st = {"out": c.outputs(), "halted": sum(int(e.halted) << i for i, e in enumerate(c.engines))}
        if self._pc_handles:
            st["pc"] = [e.pc for e in c.engines]
        return st

    def _fail(self, what):
        lines = [f"LOCKSTEP MISMATCH {self.label} at clock {self.cycle - 1} (after its edge): {what}",
                 "  clk   ui  uio  bus/host                      model uo/uio_out/uio_oe hlt pc        "
                 "| rtl uo/uio_out/uio_oe hlt pc"]
        for h in self.hist:
            m, r = h["model"], h["rtl"]
            mark = "*" if m != r else " "
            lines.append(
                f"{mark}{h['cycle']:5d}  {h['ui']:02x}  {h['uio']:02x}  {h['bus']:<30.30s}"
                f"{m['out'][0]:02x}/{m['out'][1]:02x}/{m['out'][2]:02x}    {m['halted']:x}  "
                f"{str(m.get('pc', '')):<10s}| {r['out'][0]:02x}/{r['out'][1]:02x}/{r['out'][2]:02x}    "
                f"{r['halted']:x}  {r.get('pc', '')}")
        lines.append("  model engines now:")
        for i, e in enumerate(self.chip.engines):
            try:
                ins = disassemble_word(e.imem[e.pc])
            except Exception:  # noqa: BLE001
                ins = f"{e.imem[e.pc]:08x}"
            lines.append(f"    e{i}: pc={e.pc} '{ins}' x={e.x:#x} y={e.y:#x} isr={e.isr:#x} osr={e.osr:#x} "
                         f"delay={e.delay} issued={e.issued} halted={e.halted} txf={len(e.txf)} rxf={len(e.rxf)}"
                         f" irq={self.chip.irq}")
        raise LockstepMismatch("\n".join(lines))

    async def step(self, st, bus=None):
        """One clock. `st` is a kairos.fuzz.Step; `bus` an optional loader op ("wr", e, addr, data) | ("srst", e)
        (a loader op and host requests never share a clock)."""
        d, chip = self.dut, self.chip
        d.ui_in.value = st.ui
        d.uio_in.value = st.uio
        chip.ui_in, chip.uio_in = st.ui, st.uio
        d.wr_en.value = d.soft_reset.value = d.host_push.value = d.host_pop.value = 0
        post = None
        desc = ""
        if bus is not None:
            assert not st.ops
            e = bus[1]
            d.eng.value = e
            if bus[0] == "wr":
                _, e, addr, data = bus
                d.wr_en.value, d.wr_addr.value, d.wr_data.value = 1, addr, data & M32
                desc = f"wr e{e} [{addr}]={data & M32:08x}"

                def post(e=e, addr=addr, data=data):
                    eng = chip.engines[e]
                    if addr < DEPTH:
                        eng.imem[addr] = data & M32
                    elif addr < DEPTH + 4:
                        eng.cfgw[f"cfg{addr - DEPTH}"] = data & M32
            else:
                d.soft_reset.value = 1
                desc = f"soft_reset e{e}"

                def post(e=e):
                    chip.engines[e].reset()
        elif st.ops:
            engs = {op[1] for op in st.ops}
            assert len(engs) == 1, "host requests for one engine per clock (loader bus)"
            e = engs.pop()
            d.eng.value = e
            for op in st.ops:
                if op[0] == "push":
                    d.host_push.value, d.host_wdata.value = 1, op[2] & M32
                else:
                    d.host_pop.value = 1
            await Timer(1, unit="ns")
            for kind, e, val, result in apply_host_ops(chip, st):
                if kind == "push":
                    desc += f"push e{e} {val:08x}{'' if result else ' (full)'} "
                    if _v(d.txf_full) != (0 if result else 1):
                        self._pre_fail(f"txf_full={_v(d.txf_full)} but the model "
                                       f"{'accepted' if result else 'refused'} the push", desc)
                else:
                    desc += f"pop e{e} -> {'empty' if result is None else f'{result:08x}'} "
                    if _v(d.rxf_empty) != (1 if result is None else 0):
                        self._pre_fail(f"rxf_empty={_v(d.rxf_empty)}, model rxf "
                                       f"{'empty' if result is None else 'not empty'}", desc)
                    if result is not None and _v(d.host_rdata) != result:
                        self._pre_fail(f"host_rdata={_v(d.host_rdata):08x}, model head {result:08x}", desc)
        chip.clock()
        if post:
            post()
        self.cycle += 1
        await RisingEdge(d.clk)
        await FallingEdge(d.clk)
        m, r = self._model_state(), self._rtl_state()
        self.hist.append({"cycle": self.cycle - 1, "ui": st.ui, "uio": st.uio, "bus": desc, "model": m, "rtl": r})
        if m != r:
            diffs = [k for k in m if m[k] != r[k]]
            self._fail(", ".join(f"{k}: model {m[k]} rtl {r[k]}" for k in diffs))

    def _pre_fail(self, what, desc):
        self.cycle += 1
        self.hist.append({"cycle": self.cycle - 1, "ui": 0, "uio": 0, "bus": desc,
                          "model": self._model_state(), "rtl": self._rtl_state()})
        self._fail("host port: " + what)

    async def run(self, stimulus):
        for st in stimulus:
            await self.step(st)


async def run_case(dut, programs, stimulus, label="", n_engines=None, start_clock=True):
    """Reset, load and run one case; raises LockstepMismatch on the first difference."""
    ls = Lockstep(dut, n_engines)
    ls.label = label
    await ls.reset(start_clock)
    await ls.load(programs)
    await ls.run(stimulus)
    return ls
