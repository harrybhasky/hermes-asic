"""Lockstep tests: kairos_engine (RTL, via tb_engine.v) against kairos.model.Chip with one engine.

Every clock the full engine state (pc, X, Y, ISR, OSR, shift counters, T, P, flags, return register, delay and
clkdiv counters, issued/halted, both FIFOs), the resolved pin values and directions, the IRQ flags, the
timestamp, the retired-instruction count and the host FIFO flags are compared. The first mismatch fails the
test with cycle, signal, model value and RTL value.

Timing equivalences (docs/rtl-interfaces.md): host push/pop requested before model clock k == RTL host_push /
host_pop high during clock k; inputs set before model clock k == RTL inputs stable during clock k.
"""
import os
import pathlib
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

REPO = pathlib.Path(os.environ.get("KAIROS_REPO", pathlib.Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(REPO / "tools"))

from kairos.asm import assemble, encode, ENUMS, INS  # noqa: E402
from kairos.isa_tables import SPEC  # noqa: E402
from kairos.model import Chip  # noqa: E402

M32 = 0xFFFFFFFF
DBG_FIELDS = [("pc", 6), ("x", 32), ("y", 32), ("isr", 32), ("osr", 32), ("isr_cnt", 6), ("osr_cnt", 6),
              ("t", 32), ("p", 32), ("lt", 1), ("eq", 1), ("to", 1), ("ret", 6), ("delay", 5), ("div_cnt", 16),
              ("issued", 1), ("halted", 1), ("txf_cnt", 3), ("rxf_cnt", 3), ("txf_mem", 128), ("rxf_mem", 128),
              ("out_val", 32), ("out_dir", 32), ("irq", 8), ("now", 32), ("retired", 32)]
assert sum(w for _, w in DBG_FIELDS) == 640


class RawProgram:
    def __init__(self, words, cfg):
        self.words = words
        self._cfg = cfg

    def config_words(self):
        return dict(self._cfg)


def unpack(v):
    out = {}
    for name, w in DBG_FIELDS:
        out[name] = v & ((1 << w) - 1)
        v >>= w
    return out


def bits(lst):
    return sum(int(b) << i for i, b in enumerate(lst))


def model_state(chip):
    e = chip.engines[0]
    return {
        "pc": e.pc, "x": e.x, "y": e.y, "isr": e.isr, "osr": e.osr, "isr_cnt": e.isr_cnt, "osr_cnt": e.osr_cnt,
        "t": e.t, "p": e.p, "lt": e.lt, "eq": e.eq, "to": e.to, "ret": e.ret, "delay": e.delay,
        "div_cnt": e.div_cnt, "issued": int(e.issued), "halted": int(e.halted),
        "txf_cnt": len(e.txf), "rxf_cnt": len(e.rxf), "txf": list(e.txf), "rxf": list(e.rxf),
        "out_val": bits(chip.out_val), "out_dir": bits(chip.out_dir), "irq": bits(chip.irq),
        "now": chip.now, "retired": e.retired,
    }


def rtl_state(dut):
    s = unpack(dut.dbg.value.to_unsigned())
    s["txf"] = [(s["txf_mem"] >> (32 * i)) & M32 for i in range(s["txf_cnt"])]
    s["rxf"] = [(s["rxf_mem"] >> (32 * i)) & M32 for i in range(s["rxf_cnt"])]
    return s


class Mismatch(AssertionError):
    pass


def compare(dut, chip, cycle, tag):
    m, r = model_state(chip), rtl_state(dut)
    for k in m:
        if m[k] != r[k]:
            fmt = (lambda v: [hex(x) for x in v]) if isinstance(m[k], list) else hex
            raise Mismatch(f"[{tag}] first mismatch after clock {cycle - 1} (check {cycle}): {k}: "
                           f"model={fmt(m[k])} rtl={fmt(r[k])} (model pc={m['pc']} rtl pc={r['pc']})")
    e = chip.engines[0]
    flags = {"txf_full": int(len(e.txf) >= 4), "txf_afull": int(len(e.txf) >= 3), "rxf_empty": int(not e.rxf)}
    for k, v in flags.items():
        rv = int(getattr(dut, k).value)
        if rv != v:
            raise Mismatch(f"[{tag}] check {cycle}: {k}: model={v} rtl={rv}")
    if e.rxf and dut.host_rdata.value.to_unsigned() != e.rxf[0]:
        raise Mismatch(f"[{tag}] check {cycle}: host_rdata model={e.rxf[0]:#x} rtl={dut.host_rdata.value}")
    od = e.c("od_mask")
    if int(dut.od_mask.value) != od:
        raise Mismatch(f"[{tag}] check {cycle}: od_mask model={od:#x} rtl={int(dut.od_mask.value):#x}")


def start_clock(dut):
    """Call once at the top of every test (cocotb cancels tasks started by a test when it ends)."""
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())


async def setup(dut):
    for s in ("run", "ui_in", "uio_in", "wr_en", "wr_addr", "wr_data", "host_push", "host_wdata", "host_pop",
              "ext_irq_set", "ext_irq_clr"):
        getattr(dut, s).value = 0


async def load(dut, words, cfg):
    """Power-on reset, write imem and cfg over the loader bus while the engine is held in soft reset."""
    await setup(dut)
    dut.rst_n.value = 0
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    words = list(words) + [0] * (SPEC["imem_depth"] - len(words))
    writes = [(a, w) for a, w in enumerate(words)]
    writes += [(64 + i, cfg.get(f"cfg{i}", 0)) for i in (0, 2, 3, 1)]
    # Drive the write bus just after rising edges, like the real loader (its outputs are posedge flops). The
    # latch imem samples we/waddr on the falling edge, so driving at falling edges would race it.
    await RisingEdge(dut.clk)
    for a, w in writes:
        dut.wr_en.value = 1
        dut.wr_addr.value = a
        dut.wr_data.value = w
        await RisingEdge(dut.clk)
    dut.wr_en.value = 0
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)      # one more soft-reset clock


OPNAMES = {v["opcode"]: k for k, v in INS.items()}


async def lockstep(dut, words, cfg, cycles, tag, feed=None, hist=None):
    """Load a program into both RTL and model and run `cycles` clocks comparing every clock.
    feed(chip, k, rng_ctl) returns a dict of stimulus for clock k (ui, uio, push, pop, irq_set, irq_clr)."""
    await load(dut, words, cfg)
    chip = Chip(n_engines=1)
    chip.load(0, RawProgram(words, cfg))
    # The od release on a cfg2 write (Chip.write_cfg) is done by kairos_core, not by the engine; this bench
    # has no core, so start the model's pins from the same power-on values as the bench's pin registers.
    chip.out_val = [0] * 32
    chip.out_val[SPEC["reserved_pins"]["loader_tx"]] = 1
    chip.now = rtl_state(dut)["now"]
    for k in range(cycles):
        compare(dut, chip, k, tag)
        st = feed(chip, k) if feed else {}
        dut.run.value = 1
        ui, uio = st.get("ui", 0), st.get("uio", 0)
        chip.ui_in, chip.uio_in = ui, uio
        dut.ui_in.value = ui
        dut.uio_in.value = uio
        pop = st.get("pop", False)
        if pop:
            chip.host_pop(0)
        dut.host_pop.value = int(pop)
        push = st.get("push")
        if push is not None:
            chip.host_push(0, push)      # rejected by the model when full; the RTL must reject it too
            dut.host_wdata.value = push
        dut.host_push.value = int(push is not None)
        wr = st.get("wr")                # loader-bus write while running (test_write_interlock)
        dut.wr_en.value = int(wr is not None)
        if wr is not None:
            dut.wr_addr.value, dut.wr_data.value = wr
        iset, iclr = st.get("irq_set", 0), st.get("irq_clr", 0)
        dut.ext_irq_set.value = iset
        dut.ext_irq_clr.value = iclr
        if hist is not None:
            e = chip.engines[0]
            name = OPNAMES.get(e.imem[e.pc] >> 27, "undef")
            before = e.retired
        chip.clock()
        if hist is not None:
            key = name + (":retire" if e.retired != before else "")
            hist[key] = hist.get(key, 0) + 1
        for i in range(8):               # test pokes land after the engine's own requests
            if (iset >> i) & 1:
                chip.irq[i] = 1
            if (iclr >> i) & 1:
                chip.irq[i] = 0
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
    compare(dut, chip, cycles, tag)
    dut.run.value = 0
    return chip


def random_feed(rng, p_toggle=0.05, p_push=0.3, p_pop=0.3, p_irq=0.02):
    state = {"ui": rng.randrange(256), "uio": rng.randrange(256)}

    def feed(chip, k):
        for key in ("ui", "uio"):
            for b in range(8):
                if rng.random() < p_toggle:
                    state[key] ^= 1 << b
        st = {"ui": state["ui"], "uio": state["uio"]}
        if rng.random() < p_push:
            st["push"] = rng.choice([rng.getrandbits(32), rng.randrange(64), 0, M32])
        if rng.random() < p_pop:
            st["pop"] = True
        if rng.random() < p_irq:
            st["irq_set"] = 1 << rng.randrange(8)
        if rng.random() < p_irq:
            st["irq_clr"] = 1 << rng.randrange(8)
        return st
    return feed


def asm(src):
    p = assemble(src)
    return p.words, p.config_words()


# --------------------------------------------------------------------------- example programs
@cocotb.test()
async def test_uart_tx(dut):
    start_clock(dut)
    words, cfg = asm((REPO / "examples" / "uart_tx.kasm").read_text())
    data = [0x48, 0x00, 0xFF, 0xA5, 0x5A]
    queue = list(data)

    def feed(chip, k):
        if queue and len(chip.engines[0].txf) < 4:
            return {"push": queue.pop(0)}
        return {}
    chip = await lockstep(dut, words, cfg, 8 * 49 * 11 * (len(data) + 1), "uart_tx", feed)
    assert not queue and not chip.engines[0].txf


@cocotb.test()
async def test_uart_tx_deadline(dut):
    start_clock(dut)
    words, cfg = asm((REPO / "examples" / "uart_tx_deadline.kasm").read_text())
    queue = list(range(0x30, 0x30 + 6))

    def feed(chip, k):
        if queue and len(chip.engines[0].txf) < 4:
            return {"push": queue.pop(0)}
        return {}
    await lockstep(dut, words, cfg, 391 * 11 * 7, "uart_tx_deadline", feed)


@cocotb.test()
async def test_uart_rx(dut):
    start_clock(dut)
    words, cfg = asm((REPO / "examples" / "uart_rx.kasm").read_text())
    bit = 8 * 49
    data = [0x48, 0x69, 0x00, 0xFF, 0x81]
    wave = [1] * 300
    for b in data:
        wave += [0] * bit + sum(([(b >> k) & 1] * bit for k in range(8)), []) + [1] * bit * 2
    wave += [1] * 2000
    got = []

    def feed(chip, k):
        st = {"ui": wave[k]}
        if chip.engines[0].rxf:
            got.append(chip.engines[0].rxf[0] >> 24)
            st["pop"] = True
        return st
    await lockstep(dut, words, cfg, len(wave), "uart_rx", feed)
    assert got == data, got


# --------------------------------------------------------------------------- directed programs
DIRECTED = {
    "jmp_conds": """
.in_base ui0
    set x, 3
    set y, 3
l1: jmp x--, l1
    jmp !x, a
    nop
a:  jmp x!=y, b
    nop
b:  jmp y--, b
    jmp !y, c
    nop
c:  jmp pin ui0, d
    jmp !pin ui1, d
d:  jmp !osre, e
    pull noblock
e:  jmp fifo_avail, f
    nop
f:  jmp timeout, g
g:  cmp x, y
    jmp lt, h
h:  jmp eq, i
i:  jmp ne, j
j:  jmp line_busy, k
k:  jmp rx_avail, 0
    set y, 5
    jmp x!=y, 0
""",
    "call_ret_side_delay_wrap_clkdiv": """
.side_set 2
.side_base uo1
.clkdiv 3
    set x, 5        side 1 [2]
    call sub        side 2
    jmp x--, 1
.wrap_target
    nop             side 3 [5]
    nop             side 0
    call sub
.wrap
sub: add x, 7 [1]
    ret             side 1
""",
    "side_pindirs_od": """
.side_set 3 pindirs
.side_base uio5
.set_base uio4 4
.od uio0, uio3
    set pindirs, 15 side 7
    set pins, 9     side 2 [3]
    set pins, 6     side 5
    jmp 1           side 0
""",
    "wait_all": """
.set_base v1 2
    wait high ui1
    wait low ui1
    wait rise ui2
    wait fall ui2
    wait edge ui3
    set y, 20
    wait high ui4 timeout
    jmp timeout, t1
    nop
t1: wait irq 2
    wait irq 3, 0
    irq set 5
    irq clear 5
    irq wait 6
    set pins, 1
    wait rise v1
    set pins, 0
    wait fall v1 [2]
    set y, 0
    wait edge uio7 timeout
    mov x, status
""",
    "wait_uo_edges": """
.set_base uo2 1
    set pins, 1
    wait rise uo2
    set pins, 0
    wait fall uo2
    set pins, 1 [3]
    wait edge uo2
""",
    "waitt": """
.set_base uo0 1
    set x, 20
    mov p, x
    mov t, now
    waitt
    waitt
    set pins, 1
    waitt
    set pins, 0 [7]
    waitt
    mov x, t
    jmp 4
""",
    "mov_set_alu": """
.set_base uio2 5
.out_base v0 8
.in_base uio0
    set x, 0x7abc
    set y, 1234
    mov t, now
    mov p, x
    mov pins, ::x
    mov pindirs, ~y
    set pins, 0x15
    set pindirs, 0x1f
    mov y, pins
    mov x, status
    mov isr, t
    mov osr, now
    add x, y
    sub y, 77
    and x, osr
    or y, isr
    xor x, 0x1fff
    shl y, 3
    shr x, y
    cmp x, y
    cmp x, x
    shl x, isr
    add y, osr
    sub x, isr
    cmp y, 7
    shr y, 31
    mov y, ~null
    add y, 1
    mov x, ::now
    mov osr, null
    mov pc, null
""",
    "brk": """
    set x, 1
    brk side 1
    set x, 2
""",
    "unused_opcode": """
    nop
.word 0x80000000
    nop
""",
    "out_pc": """
.shift out right
    pull block
    out pc, 3
    nop
    nop
    jmp 0
    jmp 0
    jmp 0
    jmp 0
    jmp 0
""",
}

SHIFT_BODY = """
.in_base ui0
.out_base uo0 8
{shift}
    in pins, 3
    in x, 5
    in null, 7
    out pins, 5
    out x, 4
    out y, 7
    out isr, 3
    in osr, 4
    push iffull
    push noblock
    pull ifempty
    pull noblock
    out pindirs, 9
    in isr, 32
    out null, 32
    mov isr, ~x
    mov osr, ::y
    in y, 1
    in pins, 32
    out x, 32
    push block
    pull block
    out y, 13
    in osr, 19
    push iffull block
    pull ifempty block
"""
SHIFT_VARIANTS = [
    ".shift in right auto 8\n.shift out left auto 12",
    ".shift in left auto 32\n.shift out right auto 32",
    ".shift in left\n.shift out left",
    ".shift in right auto 1\n.shift out right auto 5",
    ".shift in right 20\n.shift out left 7",
]
for i, v in enumerate(SHIFT_VARIANTS):
    DIRECTED[f"shift_fifo_{i}"] = SHIFT_BODY.format(shift=v)


@cocotb.test()
async def test_directed(dut):
    start_clock(dut)
    rng = random.Random(1234)
    for name, src in DIRECTED.items():
        words, cfg = asm(src)
        for rep in range(3):                     # a few stimulus seeds per program
            await lockstep(dut, words, cfg, 400, f"{name}#{rep}", random_feed(rng))
        dut._log.info(f"directed {name}: ok")


@cocotb.test()
async def test_write_interlock(dut):
    """Program memory ignores loader writes while the engine is enabled (kairos_imem.v wlock, driven by cfg1.enable). Every clock
    of the run writes a random word to a random imem address, often the word being fetched; the model sees no
    write, so any write that lands shows up as a lockstep mismatch."""
    start_clock(dut)
    rng = random.Random(4242)
    for name in list(DIRECTED)[:6]:
        words, cfg = asm(DIRECTED[name])
        base = random_feed(rng)

        def feed(chip, k, base=base):
            st = base(chip, k)
            e = chip.engines[0]
            a = e.pc if rng.random() < 0.5 else rng.randrange(64)
            st["wr"] = (a, rng.getrandbits(32))
            return st
        await lockstep(dut, words, cfg, 300, f"interlock:{name}", feed)
    dut.wr_en.value = 0
    dut._log.info("write interlock: ok")


# --------------------------------------------------------------------------- random programs
EXCLUDE_IN = {ENUMS["in_src"]["line"]}
EXCLUDE_OUT = {ENUMS["out_dst"]["line"]}
EXCLUDE_MOV_DST = {ENUMS["mov_dst"]["crc"], ENUMS["mov_dst"]["peer"]}
EXCLUDE_MOV_SRC = {ENUMS["mov_src"]["crc"]}
OP_WEIGHTS = {"jmp": 10, "call": 2, "ret": 2, "wait": 5, "waitt": 3, "in": 8, "out": 8, "push": 5, "pull": 5,
              "mov": 10, "set": 6, "alu": 6, "alui": 6, "irq": 3, "brk": 0.3}


def random_word(rng, length):
    name = rng.choices(list(OP_WEIGHTS), weights=list(OP_WEIGHTS.values()))[0]
    fields = {}
    for f, spec in INS[name]["fields"].items():
        width = spec["msb"] - spec["lsb"] + 1
        if "enum" in spec:
            vals = list(ENUMS[spec["enum"]].values())
            excl = {("in", "src"): EXCLUDE_IN, ("out", "dst"): EXCLUDE_OUT, ("mov", "dst"): EXCLUDE_MOV_DST,
                    ("mov", "src"): EXCLUDE_MOV_SRC}.get((name, f), set())
            fields[f] = rng.choice([v for v in vals if v not in excl])
        elif f == "addr":
            fields[f] = rng.randrange(length) if rng.random() < 0.9 else rng.randrange(64)
        else:
            fields[f] = rng.randrange(1 << width)
    if name == "wait" and rng.random() < 0.5:
        fields["to"] = 1                          # keep most waits from blocking forever
    side = rng.randrange(16) if rng.random() < 0.4 else None
    delay = rng.choice([0, 0, 0, 0, 0, 0, 1, 2, 3, rng.randrange(32)])
    return encode(name, fields, side, delay)


def random_cfg(rng, length):
    def put(word, cname, fname, v):
        f = SPEC["engine_config"][cname][fname]
        return word | ((v & ((1 << (f["msb"] - f["lsb"] + 1)) - 1)) << f["lsb"])
    cfg0 = rng.getrandbits(32)
    top = length - 1 if rng.random() < 0.8 else rng.randrange(64)
    cfg1 = rng.getrandbits(14)                    # shift dirs, auto flags, thresholds
    cfg1 = put(cfg1, "cfg1", "wrap_top", top)
    cfg1 = put(cfg1, "cfg1", "wrap_bottom", rng.randrange(top + 1))
    cfg1 = put(cfg1, "cfg1", "enable", 1 if rng.random() < 0.97 else 0)
    cfg2 = put(0, "cfg2", "clkdiv", rng.choice([0, 0, 0, 0, 1, 2, 3, rng.randrange(8)]))
    cfg2 = put(cfg2, "cfg2", "od_mask", rng.randrange(256))
    cfg3 = rng.getrandbits(32)                    # line pins, line_comp (the stub line unit never drives)
    return {"cfg0": cfg0, "cfg1": cfg1, "cfg2": cfg2, "cfg3": cfg3}


@cocotb.test()
async def test_random(dut):
    start_clock(dut)
    seed = int(os.environ.get("RANDOM_SEED", "20261230"))
    nprog = int(os.environ.get("RANDOM_PROGRAMS", "200"))
    cycles = int(os.environ.get("RANDOM_CYCLES", "300"))
    rng = random.Random(seed)
    total_retired = 0
    halted = 0
    hist = {}
    for i in range(nprog):
        length = rng.randrange(4, 65)
        words = [random_word(rng, length) for _ in range(length)]
        cfg = random_cfg(rng, length)
        feed = random_feed(rng, p_toggle=rng.choice([0.01, 0.05, 0.2]), p_push=rng.random(), p_pop=rng.random(),
                           p_irq=rng.choice([0.0, 0.02, 0.1]))
        chip = await lockstep(dut, words, cfg, cycles, f"random seed={seed} prog={i}", feed, hist)
        total_retired += chip.engines[0].retired
        halted += chip.engines[0].halted
    dut._log.info(f"random lockstep: seed={seed} programs={nprog} clocks/program={cycles} "
                  f"retired={total_retired} halted_programs={halted} mismatches=0")
    dut._log.info("retired per opcode: " + ", ".join(f"{n}={hist.get(n + ':retire', 0)}" for n in OP_WEIGHTS))
    assert hist.get("brk", 0) > 0 and halted > 0, "random test never executed BRK"
    for n in OP_WEIGHTS:
        if n == "brk":
            continue                      # BRK never retires; it halts
        assert hist.get(n + ":retire", 0) > 0, f"random test never retired {n}"


def raw_word(rng, length):
    """An instruction word with a defined opcode and every other bit random: unassigned enum codes (JMP
    conditions, WAIT sources, MOV/IN sources, IRQ modes, ...), unused operand bits and random side/delay.
    The line unit (a stub here) and the peer link are excluded as in random_word."""
    from kairos.asm import decode
    while True:
        w = random_word(rng, length)
        olsb = SPEC["header"]["opcode"]["lsb"]                # keep the opcode, randomize everything below it
        low = (1 << olsb) - 1
        w = (w & ~low) | (rng.getrandbits(olsb) if rng.random() < 0.7 else (w & low))
        name, f, _, _ = decode(w)
        if name == "cfg":
            continue
        if name == "in" and f["src"] in EXCLUDE_IN or name == "out" and f["dst"] in EXCLUDE_OUT:
            continue
        if name == "mov" and (f["dst"] in EXCLUDE_MOV_DST or f["src"] in EXCLUDE_MOV_SRC):
            continue
        if name == "jmp" and rng.random() < 0.9:             # keep most jumps inside the program
            a = SPEC["instructions"]["jmp"]["fields"]["addr"]
            amask = ((1 << (a["msb"] - a["lsb"] + 1)) - 1) << a["lsb"]
            w = (w & ~amask) | (rng.randrange(length) << a["lsb"])
        return w


@cocotb.test()
async def test_random_raw_words(dut):
    """Like test_random, but every operand bit is random: unassigned encodings (the model's [RULE]s: unassigned
    JMP condition = not taken, WAIT source = never met, MOV/IN source = 0, ...) and don't-care bits must
    behave exactly as in the model. Added by the mutation campaign (docs/mutation.md): the assembler-built
    programs of test_random never contain such words, so mutants of the default branches survived."""
    start_clock(dut)
    seed = int(os.environ.get("RAW_SEED", "20270101"))
    nprog = int(os.environ.get("RAW_PROGRAMS", "150"))
    cycles = int(os.environ.get("RAW_CYCLES", "200"))
    rng = random.Random(seed)
    for i in range(nprog):
        length = rng.randrange(4, 65)
        words = [raw_word(rng, length) for _ in range(length)]
        cfg = random_cfg(rng, length)
        feed = random_feed(rng, p_toggle=rng.choice([0.01, 0.05, 0.2]), p_push=rng.random(), p_pop=rng.random(),
                           p_irq=rng.choice([0.0, 0.02, 0.1]))
        await lockstep(dut, words, cfg, cycles, f"raw seed={seed} prog={i}", feed)
