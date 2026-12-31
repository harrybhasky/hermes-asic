"""kairos_core unit tests (core + behavioural engine stub) checked against the golden model's Chip rules.

The oracle is tools/kairos/model.py's Chip itself: every engine's clock() is replaced by a Python twin of
kairos_engine_stub.v that stages pin/dir/IRQ/peer writes through the real Chip methods, so the model's own
sync pipeline, stage_pin priority, loader-pin protection, outputs() open-drain mapping, IRQ commit order,
peer FIFO staging, host push/pop and timestamp are what the RTL is compared against, every clock.
On top of the per-clock comparison, each test makes directed assertions about the rule it targets.

Bus/model equivalences (docs/rtl-interfaces.md), with RTL "clock m" = the clock ended by rising edge m:
  write during clock m                -> applied to the model after model clock m
  soft_reset during clock m           -> stub does not act in clock m; Engine.reset() after model clock m
  host_push / host_pop during clock m -> Chip.host_push / Chip.host_pop before model clock m
"""
import os
import pathlib
import random
import sys
import types

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
from kairos.isa_tables import SPEC  # noqa: E402
from kairos.model import Chip, FIFO_DEPTH  # noqa: E402

NENG = int(os.environ.get("KAIROS_NENG", "2"))
M32 = 0xFFFFFFFF

# stub write-bus map (see kairos_engine_stub.v)
A_PIN_WE, A_PIN_WV, A_DIR_WE, A_DIR_WV, A_IRQ, A_PEER_DATA, A_PEER_REQ, A_MOVE, A_HALT, A_PC = range(10)
DEPTH = SPEC["imem_depth"]                # cfg0..cfg3 sit at DEPTH..DEPTH+3 on the write bus
A_CFG2 = DEPTH + 2


class StubState:
    """Python twin of kairos_engine_stub.v, plugged into a model Engine."""

    def __init__(self, chip, e):
        self.chip, self.e = chip, e
        self.clear()
        self.move = False
        self.skip = False

    def clear(self):
        self.pin_we = self.pin_wv = self.dir_we = self.dir_wv = self.irq = 0
        self.peer_data = self.peer_req = self.halted = self.pc = 0

    def clock(self, _engine=None):
        chip, e = self.chip, self.e
        if self.skip:                            # soft_reset clock: the engine does not execute
            self.skip = self.move = False
            return
        if self.move and e.txf and len(e.rxf) < FIFO_DEPTH:      # engine-side pop happens during the clock
            e.rxf.append(e.txf.pop(0))
        self.move = False
        for p in range(32):
            if (self.pin_we >> p) & 1:
                chip.stage_pin(p, (self.pin_wv >> p) & 1, False, e.index, 1)
            if (self.dir_we >> p) & 1:
                chip.stage_pin(p, (self.dir_wv >> p) & 1, True, e.index, 1)
        for b in range(8):                       # one engine never sets and clears one flag; stub: clear wins
            if (self.irq >> b) & 1:
                chip.stage_irq(b, 1)
        for b in range(8):
            if (self.irq >> (8 + b)) & 1:
                chip.stage_irq(b, 0)
        if self.peer_req:
            peer = chip.engines[(e.index + 1) % len(chip.engines)]
            if chip.peer_room(peer):
                chip.stage_peer(peer, self.peer_data)

    def write(self, addr, data):
        if addr == A_PIN_WE:
            self.pin_we = data
        elif addr == A_PIN_WV:
            self.pin_wv = data
        elif addr == A_DIR_WE:
            self.dir_we = data
        elif addr == A_DIR_WV:
            self.dir_wv = data
        elif addr == A_IRQ:
            self.irq = data
        elif addr == A_PEER_DATA:
            self.peer_data = data
        elif addr == A_PEER_REQ:
            self.peer_req = data & 1
        elif addr == A_HALT:
            self.halted = data & 1
        elif addr == A_PC:
            self.pc = data % DEPTH
        elif DEPTH <= addr < DEPTH + 4:
            self.e.cfgw[f"cfg{addr - DEPTH}"] = data


def sig(h):
    v = h.value
    return int(v) if not hasattr(v, "to_unsigned") else v.to_unsigned()


class Bench:
    def __init__(self, dut, seed=0):
        self.dut = dut
        self.chip = Chip(n_engines=NENG)
        self.stubs = [StubState(self.chip, e) for e in self.chip.engines]
        for e, s in zip(self.chip.engines, self.stubs):
            e.clock = types.MethodType(s.clock, e)
        self.cycle = 0
        self.ui = 0
        self.uio = 0
        self.ops = []          # bus ops queued for the coming clocks (one per clock)
        self.trace = []        # per-clock RTL observations for directed checks
        self.rng = random.Random(seed)

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 20, unit="ns").start())
        for s in (d.ui_in, d.uio_in, d.eng, d.wr_en, d.wr_addr, d.wr_data, d.soft_reset, d.host_push,
                  d.host_wdata, d.host_pop):
            s.value = 0
        d.rst_n.value = 0
        await Timer(55, unit="ns")
        await FallingEdge(d.clk)
        d.rst_n.value = 1

    def eng_h(self, i):
        return self.dut.g_eng[i].u_eng

    # ---- one clock in lockstep
    async def step(self, ui=None, uio=None, op=None):
        d, chip = self.dut, self.chip
        # after edge m-1, mid clock m: outputs vs model after clock m-1
        uo, uio_out, uio_oe = chip.outputs()
        got = (sig(d.uo_out), sig(d.uio_out), sig(d.uio_oe))
        assert got == (uo, uio_out, uio_oe), \
            f"clock {self.cycle}: outputs RTL {[hex(x) for x in got]} model {[hex(x) for x in (uo, uio_out, uio_oe)]}"
        assert sig(d.halted) == sum(s.halted << i for i, s in enumerate(self.stubs)), f"clock {self.cycle}: halted"
        # what the engines see during clock m vs the model at the start of clock m
        exp_in = sum(chip.pin_in(i) << i for i in range(32))
        exp_prev = sum(chip.pin_prev(i) << i for i in range(32))
        obs = {}
        for i in range(NENG):
            h = self.eng_h(i)
            obs_i = (sig(h.pin_in), sig(h.pin_prev), sig(h.now), sig(h.irq_in))
            assert obs_i == (exp_in, exp_prev, chip.now, sum(b << k for k, b in enumerate(chip.irq))), \
                f"clock {self.cycle} eng {i}: pin_in/pin_prev/now/irq RTL {[hex(x) for x in obs_i]} " \
                f"model {[hex(exp_in), hex(exp_prev), hex(chip.now), chip.irq]}"
            me = chip.engines[i]
            fifo = (sig(h.txf_n), sig(h.rxf_n), sig(h.overflow))
            assert fifo == (len(me.txf), len(me.rxf), 0), \
                f"clock {self.cycle} eng {i}: txf/rxf count/overflow RTL {fifo} model {len(me.txf), len(me.rxf)}"
            obs = {"pin_in": obs_i[0], "pin_prev": obs_i[1], "now": obs_i[2], "irq": obs_i[3]}
        obs.update(uo=got[0], uio_out=got[1], uio_oe=got[2])
        self.trace.append(obs)

        # stimulus for clock m
        if ui is not None:
            self.ui = ui
        if uio is not None:
            self.uio = uio
        d.ui_in.value = self.ui
        d.uio_in.value = self.uio
        chip.ui_in, chip.uio_in = self.ui, self.uio
        if op is None and self.ops:
            op = self.ops.pop(0)
        d.wr_en.value = d.soft_reset.value = d.host_push.value = d.host_pop.value = 0
        post = None
        if op:
            kind, e = op[0], op[1]
            d.eng.value = e
            if kind == "wr":
                d.wr_en.value, d.wr_addr.value, d.wr_data.value = 1, op[2], op[3]
                if e < NENG:
                    if op[2] == A_MOVE:
                        self.stubs[e].move = True
                    else:
                        post = lambda: self.stubs[e].write(op[2], op[3])  # noqa: E731
            elif kind == "srst":
                d.soft_reset.value = 1
                if e < NENG:
                    self.stubs[e].skip = True

                    def post(e=e):
                        self.stubs[e].clear()
                        self.chip.engines[e].txf.clear()
                        self.chip.engines[e].rxf.clear()
            elif kind == "push":
                d.host_push.value, d.host_wdata.value = 1, op[2]
                await Timer(1, unit="ns")
                if e < NENG:
                    ok = chip.host_push(e, op[2])
                    assert sig(d.txf_full) == (not ok), f"clock {self.cycle}: txf_full vs model acceptance"
                else:
                    assert sig(d.txf_full) == 1
            elif kind == "pop":
                d.host_pop.value = 1
                await Timer(1, unit="ns")
                if e < NENG:
                    want = chip.host_pop(e)
                    assert sig(d.rxf_empty) == (want is None), f"clock {self.cycle}: rxf_empty"
                    if want is not None:
                        assert sig(d.host_rdata) == want, \
                            f"clock {self.cycle}: host_rdata {sig(d.host_rdata):#x} model {want:#x}"
                    obs["popped"] = want
                else:
                    assert (sig(d.rxf_empty), sig(d.txf_full), sig(d.host_rdata)) == (1, 1, 0)
        chip.clock()
        if post:
            post()
        self.cycle += 1
        await RisingEdge(d.clk)
        await FallingEdge(d.clk)
        return obs

    async def run(self, n, **kw):
        for _ in range(n):
            await self.step(**kw)

    async def flush(self):
        while self.ops:
            await self.step()

    def wr(self, e, addr, data):
        self.ops.append(("wr", e, addr, data & M32))


async def make(dut, seed=0):
    b = Bench(dut, seed)
    await b.start()
    return b


LAST = NENG - 1


# ------------------------------------------------------------------------------------------------ tests
@cocotb.test()
async def reset_state(dut):
    b = await make(dut)
    await b.run(3)
    assert b.trace[0]["uo"] == 0x10, "uo_out[4] (loader TX) idles high"
    assert b.trace[0]["uio_oe"] == 0 and b.trace[0]["uio_out"] == 0
    assert [t["now"] for t in b.trace] == [0, 1, 2], "timestamp starts at 0 in the first clock"


@cocotb.test()
async def sync_latency_is_two_clocks(dut):
    b = await make(dut)
    await b.run(4)
    await b.step(ui=0xA5, uio=0x3C)          # pads change during clock m = 4
    for _ in range(5):
        await b.step()
    t = b.trace
    m = 4
    assert t[m + 1]["pin_in"] >> 16 & 0xFF == 0 and t[m + 2]["pin_in"] >> 16 & 0xFF == 0xA5, \
        "ui change during clock m is visible in clock m+2, not earlier"
    assert t[m + 1]["pin_in"] & 0xFF == 0 and t[m + 2]["pin_in"] & 0xFF == 0x3C
    assert t[m + 2]["pin_prev"] >> 16 & 0xFF == 0 and t[m + 3]["pin_prev"] >> 16 & 0xFF == 0xA5, \
        "pin_prev is pin_in one clock later"
    assert t[m + 3]["pin_prev"] & 0xFF == 0x3C
    # a one-clock pulse is seen for exactly one clock, and as an edge
    await b.run(3, ui=0x00)
    b.trace.clear()
    await b.step(ui=0x01)
    await b.step(ui=0x00)
    for _ in range(4):
        await b.step()
    seen = [(t["pin_in"] >> 16) & 1 for t in b.trace]
    assert seen == [0, 0, 1, 0, 0, 0]


@cocotb.test()
async def priority_highest_engine_wins(dut):
    b = await make(dut)
    pin = 9                                       # uo1
    if NENG >= 2:
        b.wr(0, A_PIN_WE, 1 << pin)
        b.wr(0, A_PIN_WV, 1 << pin)
        b.wr(LAST, A_PIN_WE, 1 << pin)
        b.wr(LAST, A_PIN_WV, 0)                   # engine LAST writes 0, engine 0 writes 1
        await b.flush()
        await b.run(2)
        assert (b.trace[-1]["uo"] >> 1) & 1 == 0, "highest engine wins the value"
        b.wr(LAST, A_PIN_WE, 0)                   # LAST stops writing -> engine 0's 1 lands
        await b.flush()
        await b.run(2)
        assert (b.trace[-1]["uo"] >> 1) & 1 == 1
        # value and direction are arbitrated separately: engine 0 drives dir, LAST drives value
        b.wr(0, A_PIN_WE, 0)
        b.wr(0, A_DIR_WE, 1 << 3)
        b.wr(0, A_DIR_WV, 1 << 3)
        b.wr(LAST, A_PIN_WE, 1 << 3)
        b.wr(LAST, A_PIN_WV, 1 << 3)
        b.wr(LAST, A_DIR_WE, 0)
        await b.flush()
        await b.run(2)
        assert (b.trace[-1]["uio_oe"] >> 3) & 1 == 1 and (b.trace[-1]["uio_out"] >> 3) & 1 == 1
    else:
        b.wr(0, A_PIN_WE, 1 << pin)
        b.wr(0, A_PIN_WV, 1 << pin)
        await b.flush()
        await b.run(2)
        assert (b.trace[-1]["uo"] >> 1) & 1 == 1


@cocotb.test()
async def sticky_and_virtual_pin_timing(dut):
    b = await make(dut)
    b.wr(0, A_PIN_WV, (1 << 26) | (1 << 0) | (1 << 14))
    b.wr(0, A_DIR_WV, 1 << 0)
    b.wr(0, A_DIR_WE, 1 << 0)
    await b.flush()
    b.trace.clear()
    await b.step(op=("wr", 0, A_PIN_WE, (1 << 26) | (1 << 0) | (1 << 14)))   # clock 0: write lands, active from 1
    await b.step(op=("wr", 0, A_PIN_WE, 0))                                    # clock 1: engine writes
    for _ in range(4):
        await b.step()
    t = b.trace
    assert (t[1]["pin_in"] >> 26) & 1 == 0 and (t[2]["pin_in"] >> 26) & 1 == 1, \
        "v pin write is visible to engines the next clock (no synchronizer)"
    assert (t[2]["pin_prev"] >> 26) & 1 == 0 and (t[3]["pin_prev"] >> 26) & 1 == 1
    assert (t[2]["pin_in"] >> 14) & 1 == 1, "uo pins read back the driven value"
    assert (t[2]["pin_prev"] >> 14) & 1 == 0 and (t[3]["pin_prev"] >> 14) & 1 == 1, \
        "pin_prev of a uo pin is the driven value one clock earlier"
    assert all((x["pin_in"] >> 26) & 1 for x in t[2:]), "sticky after the writer stops"
    assert all((x["uo"] >> 6) & 1 and x["uio_out"] & 1 and x["uio_oe"] & 1 for x in t[2:])


@cocotb.test()
async def loader_and_ui_pins_protected(dut):
    b = await make(dut)
    b.wr(LAST, A_PIN_WV, 0)
    b.wr(LAST, A_PIN_WE, (1 << 12) | 0x00FF0000)     # try to drive loader TX low and the ui pins
    b.wr(LAST, A_DIR_WE, 0xFFFFFFFF)
    b.wr(LAST, A_DIR_WV, 0xFFFFFFFF)
    await b.flush()
    await b.run(3, ui=0xFF)
    await b.run(2)
    for t in b.trace:
        assert (t["uo"] >> 4) & 1 == 1, "loader TX pin stays high"
    assert (b.trace[-1]["pin_in"] >> 16) & 0xFF == 0xFF, "ui pins still read the pads"


@cocotb.test()
async def open_drain_mapping(dut):
    b = await make(dut)
    if NENG > 1:
        b.wr(0, A_CFG2, 0x04 << 16)                   # od on uio2 from engine 0
        b.wr(LAST, A_CFG2, 0x20 << 16)                # od on uio5 from the last engine (OR of masks)
    else:
        b.wr(0, A_CFG2, 0x24 << 16)
    b.wr(0, A_PIN_WE, 0xFF)
    b.wr(0, A_PIN_WV, 0b00100100)                     # uio2 = 1 (release), uio5 = 1 (release)
    b.wr(0, A_DIR_WE, 0xFF)
    b.wr(0, A_DIR_WV, 0xFF)
    await b.flush()
    await b.run(2)
    t = b.trace[-1]
    assert (t["uio_oe"] >> 2) & 1 == 0 and (t["uio_oe"] >> 5) & 1 == 0, "od pin at 1 is released"
    assert t["uio_out"] & 0x24 == 0
    assert t["uio_oe"] & 0xDB == 0xDB, "push-pull pins follow their direction"
    b.wr(0, A_PIN_WV, 0)
    await b.flush()
    await b.run(2)
    t = b.trace[-1]
    assert (t["uio_oe"] >> 2) & 1 == 1 and (t["uio_out"] >> 2) & 1 == 0, "od pin at 0 drives low"


@cocotb.test()
async def irq_set_clear_race(dut):
    b = await make(dut)
    if NENG < 2:
        b.wr(0, A_IRQ, 0x0001)
        await b.flush()
        await b.run(2)
        assert b.trace[-1]["irq"] & 1
        return
    # engine 0 sets flag 3 and the last engine clears it in the same clocks: highest engine wins -> 0
    b.wr(LAST, A_IRQ, 0x0800)
    await b.flush()
    await b.step(op=("wr", 0, A_IRQ, 0x0008))
    await b.run(3)
    assert all((t["irq"] >> 3) & 1 == 0 for t in b.trace[-3:]), "later engine's clear wins"
    # swap: engine 0 clears, last engine sets -> 1
    b.wr(0, A_IRQ, 0x0800)
    b.wr(LAST, A_IRQ, 0x0008)
    await b.flush()
    await b.run(3)
    assert (b.trace[-1]["irq"] >> 3) & 1 == 1, "later engine's set wins"
    # nobody writes -> flag holds
    b.wr(0, A_IRQ, 0)
    b.wr(LAST, A_IRQ, 0)
    await b.flush()
    await b.run(3)
    assert (b.trace[-1]["irq"] >> 3) & 1 == 1
    # a set is visible to engines from the next clock
    b.trace.clear()
    await b.step(op=("wr", 0, A_IRQ, 0x0001))
    await b.step(op=("wr", 0, A_IRQ, 0))
    await b.run(2)
    assert [t["irq"] & 1 for t in b.trace] == [0, 0, 1, 1]


@cocotb.test()
async def timestamp_counts_clocks(dut):
    b = await make(dut)
    await b.run(50)
    assert [t["now"] for t in b.trace] == list(range(50))


@cocotb.test()
async def peer_fifo_and_host_ops(dut):
    """FIFO counts and contents are compared with the model every clock inside step()."""
    b = await make(dut)
    tgt = 1 % NENG
    # engine 0 pushes 0xC0DE into its peer every clock it has room: fills it to 4, then stalls
    b.wr(0, A_PEER_DATA, 0xC0DE)
    b.wr(0, A_PEER_REQ, 1)
    await b.flush()
    await b.run(6)
    assert len(b.chip.engines[tgt].txf) == 4
    b.wr(0, A_PEER_REQ, 0)
    await b.flush()
    b.ops.append(("push", tgt, 0x1111))           # refused: txf_full
    b.wr(tgt, A_MOVE, 0)
    b.wr(tgt, A_MOVE, 0)
    b.ops.append(("pop", tgt))
    b.ops.append(("pop", tgt))
    b.ops.append(("pop", tgt))                     # empty pop
    await b.flush()
    assert len(b.chip.engines[tgt].txf) == 2
    # peer request held; host pushes race it. count 2 + host -> peer still fits; count 3 + host -> peer waits
    b.wr(0, A_PEER_DATA, 0xBEEF)
    b.ops.append(("push", tgt, 0x2222))            # count 2 -> 3 (peer not yet requesting)
    b.wr(0, A_PEER_REQ, 1)                         # peer request active from the next clock
    b.ops.append(("push", tgt, 0x3333))            # same clock as the first peer request, count 3: host wins
    await b.flush()
    await b.run(3)
    assert b.chip.engines[tgt].txf[-1] == 0x3333 and len(b.chip.engines[tgt].txf) == 4
    b.wr(0, A_PEER_REQ, 0)
    for _ in range(4):
        b.wr(tgt, A_MOVE, 0)
    await b.flush()
    pops = [(await b.step(op=("pop", tgt))).get("popped") for _ in range(5)]
    assert pops == [0xC0DE, 0xC0DE, 0x2222, 0x3333, None]
    # pop + move in the same clock on a full rxf: the move sees the start-of-clock count (no room)
    for _ in range(4):
        b.ops.append(("push", tgt, b.rng.randrange(1 << 32)))
    await b.flush()
    for _ in range(4):
        b.wr(tgt, A_MOVE, 0)
    await b.flush()
    b.ops.append(("pop", tgt))
    await b.run(3)


@cocotb.test()
async def nonexistent_engine_select(dut):
    b = await make(dut)
    if NENG >= 4:
        return
    await b.step(op=("wr", 3, A_PIN_WE, 0xFFFFFFFF))
    await b.step(op=("pop", 3))
    await b.step(op=("push", 3, 5))
    await b.run(2)
    assert b.trace[-1]["uo"] == 0x10


@cocotb.test()
async def halted_and_soft_reset(dut):
    b = await make(dut)
    b.wr(LAST, A_HALT, 1)
    b.wr(LAST, A_PIN_WE, 1 << 8)
    b.wr(LAST, A_PIN_WV, 1 << 8)
    await b.flush()
    await b.run(2)
    b.ops.append(("srst", LAST))
    await b.flush()
    await b.run(2)
    assert b.trace[-1]["uo"] & 1 == 1, "soft reset does not touch the sticky pins"


@cocotb.test()
async def random_lockstep(dut):
    b = await make(dut, seed=int(os.environ.get("SEED", "12345")))
    r = b.rng
    hot = [0, 1, 2, 7, 8, 9, 12, 15, 16, 19, 24, 25, 31]
    for _ in range(3000):
        op = None
        if r.random() < 0.6:
            e = r.randrange(min(4, NENG + 1))
            k = r.random()
            if k < 0.45:
                addr = r.choice([A_PIN_WE, A_PIN_WV, A_DIR_WE, A_DIR_WV, A_IRQ, A_PEER_DATA, A_PEER_REQ,
                                 A_MOVE, A_HALT, A_CFG2])
                if addr in (A_PIN_WE, A_DIR_WE):
                    data = sum(1 << p for p in r.sample(hot, r.randrange(4)))
                else:
                    data = r.randrange(1 << 32)
                op = ("wr", e, addr, data)
            elif k < 0.7:
                op = ("push", e, r.randrange(1 << 32))
            elif k < 0.95:
                op = ("pop", e)
            else:
                op = ("srst", e)
        ui = r.randrange(256) if r.random() < 0.3 else None
        uio = r.randrange(256) if r.random() < 0.3 else None
        await b.step(ui=ui, uio=uio, op=op)
