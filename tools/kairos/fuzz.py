"""Seeded constrained-random program and stimulus generator for Kairos.

Programs are emitted as assembler source (so tools/kairos/asm.py validates every encoding and a failing case
can be read and re-assembled), with these constraints so they do not trivially hang:
  - control flow is structured: bounded counted loops (`set x|y, n` ... `jmp x--|y--, L`) whose bodies never
    write the loop counter, forward-only conditional jumps, and leaf subroutines (`call`/`ret`) placed after
    `.wrap` so they are only reachable by `call`;
  - WAIT on a pin/IRQ usually carries a timeout with a small Y loaded just before it;
  - WAITT is always armed (`set y, n` / `mov p, y` / `mov t, now` / `waitt` / `waitt`);
  - line ops are only used after the prologue configured a non-zero bit period, with the line RX looped back
    to the line TX pin by default, so OUT LINE drains and IN LINE eventually gets bits; line ops include
    STATUS tests (tx_empty, line_busy, rx_avail), nrzi_idle and line_reset writes, and about a third of the
    programs drive a complementary pin (.line_comp, sometimes the line_out pin itself);
  - MOV PC / OUT PC (computed jumps) and BRK are rare and can be switched off through the op mix.

A case (`gen_case`) holds one program per engine plus per-clock stimulus: pad inputs and host FIFO operations.
Host operations follow the RTL bus (one engine per clock, at most one push and one pop for it) and are
*requests*: `apply_host_ops` turns them into Chip.host_push/host_pop calls made before the model clock, which
the RTL harness maps to host_push/host_pop during the same clock (docs/rtl-interfaces.md).

    python -m kairos.fuzz --seed 7            (from tools/) prints the case's programs and runs it on the model
"""
import random
from dataclasses import dataclass, field

from .asm import assemble

DEFAULT_MIX = {
    "alu": 10, "set": 8, "mov": 10, "in": 6, "out": 6, "push": 5, "pull": 7, "wait": 5, "irq": 4,
    "jmp": 6, "loop": 6, "call": 2, "waitt": 2, "peer": 1.5, "line": 6, "pc": 1, "brk": 0.3, "nop": 3,
}

PINS = list(range(32))
JMP_CONDS = ["!x", "!y", "x!=y", "pin", "!pin", "!osre", "lt", "eq", "ne", "timeout", "line_busy",
             "rx_avail", "fifo_avail"]
IN_SRCS = ["pins", "x", "y", "null", "isr", "osr"]
OUT_DSTS = ["pins", "x", "y", "null", "pindirs", "isr"]
MOV_DSTS = ["pins", "x", "y", "pindirs", "isr", "osr", "crc"]
MOV_SRCS = ["pins", "x", "y", "null", "isr", "osr", "now", "t", "crc", "status"]
ALU_OPS = ["add", "sub", "and", "or", "xor", "shl", "shr", "cmp"]


@dataclass
class Step:
    ui: int
    uio: int
    ops: list = field(default_factory=list)   # [("push", e, value), ("pop", e)], one engine per clock


@dataclass
class Case:
    seed: int
    sources: list
    programs: list
    stimulus: list

    def describe(self):
        out = [f"; fuzz case seed={self.seed}"]
        for i, (src, p) in enumerate(zip(self.sources, self.programs)):
            out.append(f"; ---- engine {i}: {len(p.words)} words, cfg "
                       + " ".join(f"{k}={v:08x}" for k, v in p.config_words().items()))
            out.append(src)
        return "\n".join(out)


class _Gen:
    def __init__(self, rng, mix, line, n_engines):
        self.r = rng
        self.mix = dict(DEFAULT_MIX if mix is None else mix)
        self.line = line
        self.n_engines = n_engines
        self.lines = []
        self.words = 0
        self.nlabel = 0
        self.subs = []
        self.side_count = 0

    # ---- helpers
    def label(self, stem="L"):
        self.nlabel += 1
        return f"{stem}{self.nlabel}"

    def suffix(self):
        s = ""
        if self.side_count and self.r.random() < 0.3:
            s += f" side {self.r.randrange(1 << self.side_count)}"
        k = self.r.random()
        if k < 0.15:
            s += f" [{self.r.randrange(1, 4)}]"
        elif k < 0.18:
            s += f" [{self.r.randrange(4, 32)}]"
        return s

    def emit(self, text, suffix=True, words=1):
        self.lines.append("    " + text + (self.suffix() if suffix else ""))
        self.words += words

    def pin(self):
        return self.r.choice(PINS)

    def pick(self, avoid):
        cats = [c for c, w in self.mix.items() if w > 0]
        if not self.line:
            cats = [c for c in cats if c != "line"]
        if "x" in avoid or "y" in avoid:          # inside a loop body: no nested control flow
            cats = [c for c in cats if c not in ("loop", "jmp", "call", "pc", "waitt")]
        return self.r.choices(cats, weights=[self.mix[c] for c in cats])[0]

    # ---- one operation (never writes a register in `avoid`)
    def op(self, avoid=frozenset(), fwd_label=None):
        r = self.r
        regs = [x for x in ("x", "y") if x not in avoid]
        c = self.pick(avoid)
        if c == "nop":
            self.emit("nop")
        elif c == "alu":
            if not regs:
                return self.emit("nop")
            dst, op = r.choice(regs), r.choice(ALU_OPS)
            if r.random() < 0.5:
                self.emit(f"{op} {dst}, {r.choice(['x', 'y', 'isr', 'osr'])}")
            else:
                self.emit(f"{op} {dst}, {r.randrange(1 << 13) if r.random() < 0.3 else r.randrange(40)}")
        elif c == "set":
            dst = r.choice(regs + ["pins", "pindirs"])
            self.emit(f"set {dst}, {r.randrange(1 << 15) if dst in ('x', 'y') and r.random() < 0.2 else r.randrange(32)}")
        elif c == "mov":
            dst = r.choice([d for d in MOV_DSTS if d not in avoid] + ["p"])
            pre = r.choice(["", "", "~", "::"])
            self.emit(f"mov {dst}, {pre}{r.choice(MOV_SRCS)}")
        elif c == "in":
            self.emit(f"in {r.choice(IN_SRCS)}, {r.randrange(1, 33)}")
        elif c == "out":
            dst = r.choice([d for d in OUT_DSTS if d not in avoid])
            self.emit(f"out {dst}, {r.randrange(1, 33)}")
        elif c == "push":
            self.emit("push" + r.choice(["", " iffull", " noblock", " iffull noblock"]))
        elif c == "pull":
            self.emit("pull" + r.choice(["", " ifempty", " noblock", " ifempty noblock"]))
        elif c == "wait":
            to = r.random() < 0.7 and "y" not in avoid
            if to:
                self.emit(f"set y, {r.randrange(1, 24)}", suffix=False)
            kind = r.choice(["high", "low", "rise", "fall", "edge", "irq"])
            if kind == "irq":
                txt = f"wait irq {r.randrange(8)} {r.randrange(2)}"
            else:
                txt = f"wait {kind} {self.pin()}"
            self.emit(txt + (" timeout" if to else ""))
        elif c == "irq":
            mode = r.choices(["set", "clear", "wait"], weights=[5, 5, 1])[0]
            self.emit(f"irq {mode} {r.randrange(8)}")
        elif c == "jmp":
            if fwd_label is None:
                return self.emit("nop")
            cond = r.choice(JMP_CONDS + ["always"])
            if cond == "always":
                self.emit(f"jmp {fwd_label}")
            elif cond in ("pin", "!pin"):
                self.emit(f"jmp {cond} {self.pin()}, {fwd_label}")
            else:
                self.emit(f"jmp {cond}, {fwd_label}")
        elif c == "loop":
            reg = r.choice(regs)
            lab = self.label("loop")
            self.emit(f"set {reg}, {r.randrange(0, 6)}", suffix=False)
            self.lines.append(f"{lab}:")
            for _ in range(r.randrange(1, 4)):
                self.op(avoid=frozenset(avoid) | {reg})
            self.emit(f"jmp {reg}--, {lab}")
        elif c == "call":
            if len(self.subs) < 2 and r.random() < 0.5:
                self.subs.append(self.label("sub"))
            if self.subs:
                self.emit(f"call {r.choice(self.subs)}")
        elif c == "waitt":
            self.emit(f"set y, {r.randrange(1, 40)}", suffix=False)
            self.emit("mov p, y", suffix=False)
            self.emit("mov t, now", suffix=False)
            self.emit("waitt")
            self.emit("waitt")
        elif c == "peer":
            self.emit(f"mov peer, {r.choice(MOV_SRCS)}")
        elif c == "line":
            k = r.random()
            if k < 0.30:
                self.emit(f"out line, {r.randrange(1, 17)}")
            elif k < 0.48:
                self.emit(f"in line, {r.randrange(1, 9)}")
            elif k < 0.63 and fwd_label is not None:
                self.emit(f"jmp {r.choice(['line_busy', 'rx_avail'])}, {fwd_label}")
            elif k < 0.72:
                self.emit(f"mov {r.choice([x for x in ('x', 'y', 'isr') if x not in avoid] or ['isr'])}, "
                          f"{r.choice(['crc', '::crc', '~crc'])}")
            elif k < 0.87:
                # test a STATUS line bit (tx_empty most often): mov / and mask / forward jmp
                reg = r.choice([x for x in ("x", "y") if x not in avoid] or [None])
                bit = r.choice(["tx_empty", "tx_empty", "line_busy", "rx_avail"])
                if reg is None:
                    self.emit("mov isr, status")
                else:
                    self.emit(f"mov {reg}, status", suffix=False)
                    self.emit(f"and {reg}, status_{bit}", suffix=fwd_label is None)
                    if fwd_label is not None:
                        self.emit(f"jmp !{reg}, {fwd_label}")
            elif k < 0.92:
                self.emit(f"cfg nrzi_idle, {r.randrange(2)}")
            elif k < 0.95:
                self.emit("cfg line_reset, 0")
            else:
                self.emit(f"cfg crc_init, {r.randrange(2)}")
        elif c == "pc":
            if "x" in avoid or "y" in avoid:
                return self.emit("nop")
            self.emit(r.choice(["mov pc, x", "mov pc, y", "out pc, 6"]))
        elif c == "brk":
            self.emit("brk")
        return None


def gen_program(rng, engine=0, n_engines=2, mix=None, line=None, max_words=56):
    """Return assembler source for one random program (valid by construction; asm.py checks it)."""
    r = rng
    line = (r.random() < 0.5) if line is None else line
    g = _Gen(r, mix, line, n_engines)
    hdr = [f".program fuzz{engine}"]
    sc = r.choice([0, 0, 1, 2, 3])
    g.side_count = sc
    if sc:
        hdr.append(f".side_set {sc}" + (" pindirs" if r.random() < 0.2 else ""))
        hdr.append(f".side_base {r.randrange(32)}")
    hdr.append(f".in_base {r.randrange(32)}")
    hdr.append(f".out_base {r.randrange(32)} {r.randrange(0, 17)}")
    hdr.append(f".set_base {r.randrange(32)} {r.randrange(0, 6)}")
    hdr.append(f".shift in {r.choice(['left', 'right'])}" + (" auto" if r.random() < 0.4 else "")
               + f" {r.randrange(1, 33)}")
    hdr.append(f".shift out {r.choice(['left', 'right'])}" + (" auto" if r.random() < 0.4 else "")
               + f" {r.randrange(1, 33)}")
    hdr.append(f".clkdiv {r.choice([0, 1, 1, 1, 1, 2, 3, 5])}")
    od = [f"uio{i}" for i in range(8) if r.random() < 0.15]
    if od:
        hdr.append(".od " + ",".join(od))
    lout = r.randrange(32)
    lin = lout if r.random() < 0.8 else r.randrange(32)
    hdr.append(f".line_out {lout}")
    hdr.append(f".line_in {lin}")
    if r.random() < 0.35:                         # differential output on a random second pin (may equal lout)
        hdr.append(f".line_comp {lout if r.random() < 0.1 else r.randrange(32)}")

    if line:
        g.emit(f"cfg bit_period, {r.randrange(2, 12)}", suffix=False, words=2)
        g.emit(f"cfg enc_mode, {r.choice(['nrz', 'nrzi', 'manchester', 'manchester_inv'])}", suffix=False)
        if r.random() < 0.4:
            g.emit(f"cfg nrzi_idle, {r.randrange(2)}", suffix=False)
        if r.random() < 0.5:
            g.emit(f"cfg stuff_len, {r.randrange(0, 7)}", suffix=False)
            g.emit(f"cfg stuff_mode, {r.randrange(2)}", suffix=False)
        if r.random() < 0.5:
            g.emit(f"cfg crc_poly, {r.randrange(1 << 16)}", suffix=False, words=3)
            g.emit(f"cfg crc_width, {r.choice([5, 8, 16, 32])}", suffix=False)
            g.emit(f"cfg crc_enable, {r.choice([1, 2, 2, 0])}", suffix=False)
        g.emit(f"set pins, {r.randrange(2)}", suffix=False)
    g.lines.append(".wrap_target")
    budget = r.randrange(4, max_words - 16)
    while g.words < budget:
        fwd = g.label("f") if r.random() < 0.25 else None
        n = r.randrange(1, 4)
        for i in range(n):
            g.op(fwd_label=fwd if i == 0 else None)
        if fwd:
            g.lines.append(f"{fwd}:")
            g.emit("nop", suffix=False)
    g.lines.append(".wrap")
    for s in g.subs:
        g.lines.append(f"{s}:")
        for _ in range(r.randrange(1, 3)):
            g.op(avoid=frozenset({"x", "y"}))
        g.emit("ret")
    return "\n".join(hdr + g.lines) + "\n"


def gen_stimulus(rng, cycles, n_engines=2, p_in=0.2, p_push=0.08, p_pop=0.15):
    """Per-clock pad inputs and host FIFO requests (one engine per clock, like the loader bus)."""
    r = rng
    ui = r.randrange(256)
    uio = r.randrange(256)
    out = []
    for _ in range(cycles):
        if r.random() < p_in:
            ui ^= 1 << r.randrange(8)
        if r.random() < p_in:
            uio ^= 1 << r.randrange(8)
        if r.random() < 0.02:
            ui, uio = r.randrange(256), r.randrange(256)
        ops = []
        e = r.randrange(n_engines)
        if r.random() < p_push:
            ops.append(("push", e, r.choice([r.randrange(1 << 32), r.randrange(64), 0, 0xFFFFFFFF])))
        if r.random() < p_pop:
            ops.append(("pop", e))
        out.append(Step(ui, uio, ops))
    return out


def gen_case(seed, n_engines=2, cycles=500, mix=None, line=None):
    r = random.Random(seed)
    sources = [gen_program(r, i, n_engines, mix, line) for i in range(n_engines)]
    programs = [assemble(s, f"fuzz{seed}_{i}") for i, s in enumerate(sources)]
    return Case(seed, sources, programs, gen_stimulus(r, cycles, n_engines))


def apply_host_ops(chip, step):
    """Issue a step's host requests to the model before its clock. Returns [(op, engine, value, result)]."""
    res = []
    for op in step.ops:
        if op[0] == "push":
            res.append(("push", op[1], op[2], chip.host_push(op[1], op[2])))
        else:
            res.append(("pop", op[1], None, chip.host_pop(op[1])))
    return res


def load_ops(programs, start=True, fill=False):
    """The loader-bus sequence the lockstep harness uses to load programs, one op per clock:
    ("wr", e, addr, word) | ("srst", e). Per engine: imem words, cfg0, cfg2, cfg3, cfg1 with enable cleared,
    soft_reset; then cfg1 with its real enable for every engine (engines start on consecutive clocks).
    fill=True also writes 0 to every imem word after the program. The latch-array imem (the one the chip
    ships with) is not cleared by reset, so a program that runs past its last word would otherwise read
    whatever was there before, while the model reads 0."""
    from .isa_tables import SPEC
    depth = SPEC["imem_depth"]
    cfg_addr = {f"cfg{i}": depth + i for i in range(4)}
    enable = 1 << SPEC["engine_config"]["cfg1"]["enable"]["lsb"]
    ops, cfgs = [], {}
    for e, p in enumerate(programs):
        if p is None:
            continue
        cfg = cfgs[e] = p.config_words()
        ops += [("wr", e, a, w) for a, w in enumerate(p.words)]
        if fill:
            ops += [("wr", e, a, 0) for a in range(len(p.words), depth)]
        ops += [("wr", e, cfg_addr[c], cfg[c]) for c in ("cfg0", "cfg2", "cfg3")]
        ops += [("wr", e, cfg_addr["cfg1"], cfg["cfg1"] & ~enable), ("srst", e)]
    if start:
        ops += [("wr", e, cfg_addr["cfg1"], cfg["cfg1"]) for e, cfg in cfgs.items()]
    return ops


def apply_load_op(chip, op):
    """Apply one load op to the model, *after* the model clock of the bus cycle that carries it."""
    from .isa_tables import SPEC
    depth = SPEC["imem_depth"]
    eng = chip.engines[op[1]]
    if op[0] == "srst":
        eng.reset()
        return
    _, _, addr, data = op
    if addr < depth:
        eng.imem[addr] = data & 0xFFFFFFFF
    elif addr < depth + 4:
        chip.write_cfg(op[1], f"cfg{addr - depth}", data)


def run_model(case, chip=None, on_clock=None):
    """Load the case into a model Chip and run its stimulus. on_clock(chip, k, host_results) after each clock."""
    from .model import Chip
    chip = chip or Chip(n_engines=len(case.programs))
    for i, p in enumerate(case.programs):
        chip.load(i, p)
    for k, st in enumerate(case.stimulus):
        chip.ui_in, chip.uio_in = st.ui, st.uio
        res = apply_host_ops(chip, st)
        chip.clock()
        if on_clock:
            on_clock(chip, k, res)
    return chip


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--engines", type=int, default=2)
    ap.add_argument("--cycles", type=int, default=500)
    a = ap.parse_args(argv)
    case = gen_case(a.seed, a.engines, a.cycles)
    print(case.describe())
    chip = run_model(case)
    print(f"; ran {a.cycles} clocks: retired " + ", ".join(str(e.retired) for e in chip.engines)
          + "; pc " + ", ".join(str(e.pc) for e in chip.engines))


if __name__ == "__main__":
    main()
