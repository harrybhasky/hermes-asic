#!/usr/bin/env python3
"""pio2kairos: translate RP2040/RP2350 pioasm programs into Kairos assembly.

    python tools/pio2kairos.py file.pio [--program NAME] [--setup setup.json] [-o out.kasm] [--report]

A `.pio` file only holds the instructions. Pin mapping, shift direction, thresholds, the jump pin, clkdiv and
the start address live in the C init code (pio_sm_config + pio_sm_exec). They are given here as an `SmSetup`
(pin numbers are Kairos pin indices: uio0-7 = 0-7, uo0-7 = 8-15, ui0-7 = 16-23, v0-7 = 24-31).

Every PIO instruction gets one mapping-report entry:
    exact       one Kairos word, same cycle count in every situation
    timing      one Kairos word, same function, but cycle timing differs in a stated situation
    expanded    several Kairos words (the report says whether timing is preserved)
    unsupported no Kairos equivalent; the reason is stated

The translation is written so that the Kairos program sees the same pins in the same cycles as the PIO
program; tests/test_pio2kairos.py checks this against tools/pio_ref.py (an independent PIO interpreter).
"""
import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field, asdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kairos.asm import assemble as kasm_assemble, AsmError  # noqa: E402

M32 = 0xFFFFFFFF
KAIROS_DEPTH = 64
KAIROS_SIDE_MAX = 4
PIN_NAMES = ["uio%d" % i for i in range(8)] + ["uo%d" % i for i in range(8)] + \
            ["ui%d" % i for i in range(8)] + ["v%d" % i for i in range(8)]


@dataclass
class SmSetup:
    """What the C side configures. Pin numbers are Kairos pin indices (also used as GPIO numbers by pio_ref)."""
    in_base: int = None
    out_base: int = None
    out_count: int = 0
    set_base: int = None
    set_count: int = 0
    sideset_base: int = None
    jmp_pin: int = None
    in_shift_right: bool = True
    out_shift_right: bool = True
    autopush: bool = False
    autopull: bool = False
    push_thresh: int = 32
    pull_thresh: int = 32
    clkdiv: float = 1
    status_sel: str = "tx"
    status_n: int = 0
    sm: int = 0                       # SM number, used to resolve `irq ... rel`
    entry: object = None              # start label or address (pio_sm_init initial_pc), default = origin
    init: list = field(default_factory=list)      # pioasm instructions run by pio_sm_exec before enabling
    init_pins: dict = field(default_factory=dict)  # pin -> level set by pio_sm_set_pins before enabling
    init_dirs: dict = field(default_factory=dict)  # pin -> direction set by pio_sm_set_pindirs before enabling
    oe_inverted: list = field(default_factory=list)  # pins with GPIO_OVERRIDE_INVERT on OE (open-drain idiom)
    out_inverted: list = field(default_factory=list)  # pins with GPIO_OVERRIDE_INVERT on the output level
    sync_bypass: list = field(default_factory=list)  # pins with INPUT_SYNC_BYPASS
    in_inverted: list = field(default_factory=list)  # pins with GPIO_OVERRIDE_INVERT on the input
    fifo_join: str = ""
    gpio_map: dict = field(default_factory=dict)   # absolute GPIO (wait gpio) -> Kairos pin; default identity


# --------------------------------------------------------------------------------------------- parsing
class PioSyntaxError(Exception):
    pass


_BINOPS = {"|": lambda a, b: a | b, "^": lambda a, b: a ^ b, "&": lambda a, b: a & b, "<<": lambda a, b: a << b,
           ">>": lambda a, b: a >> b, "+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b,
           "/": lambda a, b: abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)}   # C: truncate toward 0


def _expr(s, sym):
    toks = re.findall(r"0x[0-9a-fA-F]+|0b[01]+|\d+|[A-Za-z_]\w*|<<|>>|::|[-+*/()|&^~]", s)
    if re.sub(r"\s+", "", s) != "".join(toks):
        raise PioSyntaxError(f"cannot parse expression {s!r}")
    i = [0]

    def nxt():
        i[0] += 1
        return toks[i[0] - 1]

    def unary():
        t = nxt()
        if t == "(":
            v = binary(0)
            if nxt() != ")":
                raise PioSyntaxError(f"missing ) in {s!r}")
            return v
        if t == "-":
            return -unary()
        if t == "~":
            return ~unary() & M32
        if t == "::":
            return int(format(unary() & M32, "032b")[::-1], 2)
        if t[0].isdigit():
            return int(t, 0)
        if t not in sym:
            raise PioSyntaxError(f"undefined symbol {t!r}")
        return sym[t]

    levels = [("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*", "/")]

    def binary(lv):
        if lv == len(levels):
            return unary()
        v = binary(lv + 1)
        while i[0] < len(toks) and toks[i[0]] in levels[lv]:
            op = nxt()
            r = binary(lv + 1)
            v = _BINOPS[op](v, r)      # evaluate only the operator used (`x + 0` must not divide by 0)
        return v

    v = binary(0)
    if i[0] != len(toks):
        raise PioSyntaxError(f"trailing tokens in {s!r}")
    return v


@dataclass
class PioInstr:
    line: int
    text: str            # original source text (comment stripped)
    op: str
    args: str            # operand text without side / delay
    side: str = None
    delay: str = None
    addr: int = 0


@dataclass
class PioSource:
    name: str
    instrs: list
    labels: dict
    public: set
    defines: dict
    origin: int = None
    side_bits: int = 0
    side_opt: bool = False
    side_pindirs: bool = False
    side_set_given: bool = False   # a `.side_set` directive is present (even `.side_set 0`)
    wrap_target: int = None
    wrap: int = None
    version: int = 0
    v1_shift: dict = field(default_factory=dict)   # from .in/.out/.set (pio_version 1)
    clock_div: float = None


def programs_in(src):
    return re.findall(r"^\s*\.program\s+(\S+)", src, re.M)


def _canon_args(op, a):
    """Operand text in the canonical spelling the translator expects. pioasm makes the comma between
    operands optional and allows blanks inside `x != y`, `x --`, `! x`, and `~` for `!`."""
    if op in ("in", "out", "set", "mov") and a and "," not in a:
        parts = re.split(r"\s+", a, maxsplit=1)
        if len(parts) == 2:
            a = parts[0] + ", " + parts[1]
    if op == "jmp":
        a = re.sub(r"\s*!=\s*", "!=", a)
        a = re.sub(r"(^|\s)[!~]\s*(?=\w)", r"\1!", a)
        a = re.sub(r"\b([xyXY])\s+--", r"\1--", a)
    return a


def parse(src, program=None):
    """Parse one program of a pioasm file."""
    out, skip, kept = [], False, []
    for n, raw in enumerate(src.splitlines(), 1):
        st = raw.strip()
        if re.match(r"^%\s*[\w-]+\s*\{", st):
            skip = True
            kept.append("")
            continue
        if skip:
            skip = not st.startswith("%}")
            kept.append("")
            continue
        kept.append(raw)
    # block comments may span lines (pioasm accepts that); keep the line numbering
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), "\n".join(kept), flags=re.S)
    for n, raw in enumerate(text.split("\n"), 1):
        st = raw.split("//", 1)[0].split(";", 1)[0].strip()
        if st:
            out.append((n, st))
    names = [s.split()[1] for _, s in out if s.lower().startswith(".program")]
    if not names:
        raise PioSyntaxError("no .program")
    program = program or names[0]
    if program not in names:
        raise PioSyntaxError(f"program {program!r} not found (have {names})")
    cur, chosen, glob = None, [], []
    for n, s in out:
        if s.lower().startswith(".program"):
            cur = s.split()[1]
            continue
        if cur is None:
            glob.append((n, s))
        elif cur == program:
            chosen.append((n, s))
    ps = PioSource(program, [], {}, set(), {})
    sym = {}
    for n, s in glob + chosen:
        low = s.lower()
        if low.startswith(".define"):
            parts = s.split()[1:]
            if parts[0].lower() == "public":
                parts = parts[1:]
            sym[parts[0]] = _expr(" ".join(parts[1:]), sym)
            ps.defines[parts[0]] = sym[parts[0]]
            continue
        while True:
            m = re.match(r"^(public\s+)?([A-Za-z_]\w*)\s*:\s*(.*)$", s, re.I)
            if not m or s.startswith("."):
                break
            sym[m.group(2)] = len(ps.instrs)
            ps.labels[m.group(2)] = len(ps.instrs)
            if m.group(1):
                ps.public.add(m.group(2))
            s = m.group(3).strip()
            low = s.lower()
        if not s:
            continue
        if s.startswith("."):
            d = low.split()
            args = s.split()[1:]
            if d[0] == ".side_set":
                ps.side_bits = _expr(args[0], sym)
                ps.side_set_given = True
                ps.side_opt = "opt" in d[2:] or "optional" in d[2:]
                ps.side_pindirs = "pindirs" in d[2:]
            elif d[0] == ".origin":
                ps.origin = _expr(" ".join(args), sym)
            elif d[0] == ".wrap_target":
                ps.wrap_target = len(ps.instrs)
            elif d[0] == ".wrap":
                ps.wrap = len(ps.instrs) - 1
            elif d[0] == ".pio_version":
                try:
                    ps.version = {"rp2040": 0, "rp2350": 1}.get(args[0].lower()) if args[0].lower() in (
                        "rp2040", "rp2350") else _expr(args[0], sym)
                except PioSyntaxError:      # informational only; the instructions decide what is supported
                    ps.version = 1
            elif d[0] in (".in", ".out", ".set"):
                ps.v1_shift[d[0][1:]] = d[1:]
            elif d[0] == ".clock_div":
                ps.clock_div = float(args[0])
            elif d[0] in (".lang_opt", ".fifo", ".mov_status"):
                ps.v1_shift[d[0][1:]] = d[1:]
            elif d[0] == ".word":
                ps.instrs.append(PioInstr(n, s, ".word", " ".join(args), addr=len(ps.instrs)))
            else:
                raise PioSyntaxError(f"line {n}: unknown directive {s}")
            continue
        side = delay = None
        body = s
        m = re.search(r"(?<!rxfifo)\[([^\]]*)\]", body, re.I)      # not the rxfifo[i] operand (RP2350)
        if m:
            delay = m.group(1).strip()
            body = (body[:m.start()] + " " + body[m.end():]).strip()
        m = re.search(r"\b(?:side|sideset|side_set)\s+(.+)$", body, re.I)
        if m:
            side = m.group(1).strip()
            body = body[:m.start()].strip()
        op, rest = (re.split(r"\s+", body, maxsplit=1) + [""])[:2]
        m = re.match(r"(?i)(jmp|wait|mov|in|out|set|irq|push|pull)([!~,].*)$", op)
        if m:                  # pioasm's lexer needs no blank between the mnemonic and `!x`, `~x`, `,`
            op, rest = m.group(1), (m.group(2).lstrip(",") + " " + rest).strip()
        ps.instrs.append(PioInstr(n, s, op.lower(), _canon_args(op.lower(), rest.strip()), side, delay,
                                  len(ps.instrs)))
    ps.defines.update({k: v for k, v in sym.items() if k not in ps.labels})
    ps._sym = sym
    return ps


# --------------------------------------------------------------------------------------------- translation
@dataclass
class Mapping:
    addr: int
    line: int
    pio: str
    kasm: list
    kind: str            # exact | timing | expanded | unsupported
    note: str = ""


@dataclass
class Translation:
    name: str
    kasm: str = ""
    program: object = None           # kairos.asm.Program, None if unsupported
    mappings: list = field(default_factory=list)
    prologue: list = field(default_factory=list)   # kasm lines run before the original entry point
    prologue_cycles: int = 0
    notes: list = field(default_factory=list)       # program-level notes (config, semantics)
    unsupported: list = field(default_factory=list)
    timing_notes: list = field(default_factory=list)
    pio_words: int = 0
    kairos_words: int = 0

    @property
    def ok(self):
        return not self.unsupported

    @property
    def timing_preserved(self):
        return self.ok and not self.timing_notes

    def report(self):
        lines = [f"program {self.name}: {self.pio_words} PIO words -> "
                 f"{self.kairos_words if self.ok else '-'} Kairos words; "
                 + ("UNSUPPORTED" if not self.ok else
                    "timing preserved" if self.timing_preserved else "timing differs")]
        for m in self.mappings:
            tag = f"{m.kind}" + (f"({len(m.kasm)})" if m.kind == "expanded" else "")
            lines.append(f"  {m.addr:2d} {tag:12s} {m.pio:40s} -> {' | '.join(m.kasm) or '-'}"
                         + (f"   # {m.note}" if m.note else ""))
        for t in self.prologue:
            lines.append(f"  prologue: {t}")
        for n in self.notes:
            lines.append(f"  note: {n}")
        for n in self.timing_notes:
            lines.append(f"  timing: {n}")
        for n in self.unsupported:
            lines.append(f"  UNSUPPORTED: {n}")
        return "\n".join(lines)


class _Ctx:
    def __init__(self, ps, setup):
        self.ps = ps
        self.s = setup
        self.sym = ps._sym
        self.labels = {}

    def ev(self, e):
        return _expr(e, self.sym)

    def pin(self, p):
        return PIN_NAMES[p % 32]

    def label(self, name):
        if name not in self.labels:
            ln = name
            if re.fullmatch(r"(uio|uo|ui|v)\d+", name.lower()) or name.lower() in ("x", "y", "pins", "isr", "osr"):
                ln = "L_" + name
            self.labels[name] = ln
        return self.labels[name]

    def target(self, e):
        e = e.strip()
        if e in self.ps.labels:
            return self.label(e)
        v = self.ev(e)        # numeric jump target: program-relative address
        name = next((k for k, a in self.ps.labels.items() if a == v), None)
        if name:
            return self.label(name)
        lab = f"A{v}"
        self.labels.setdefault(lab, lab)
        self.extra_addr_labels.add(v)
        return lab


def _phantom_side(ps, ins):
    """`side N` in a program without any `.side_set`: pioasm accepts it (its side-set state defaults to
    "optional") and sets the side-set enable bit, bit 12. With side-set count 0 the SM reads that bit as delay
    bit 4. An explicit `.side_set 0` is not optional, so pioasm leaves bit 12 alone there."""
    return ins.side is not None and not ps.side_set_given


def _delay(ctx, ins):
    """The delay the SM executes: the written delay, with bit 4 forced on by a phantom `side` (see above)."""
    d = ctx.ev(ins.delay) if ins.delay else 0
    return d | 0x10 if _phantom_side(ctx.ps, ins) else d


def _suffix(ctx, ins, side_override=None, delay_override=None):
    ps = ctx.ps
    side = None
    if side_override is not None:
        side = side_override
    elif ins.side is not None:
        side = ctx.ev(ins.side)
    elif ps.side_bits and not ps.side_opt:
        side = 0      # pioasm rejects this; the hardware would apply side value 0
    delay = delay_override if delay_override is not None else _delay(ctx, ins)
    st = ctx.s
    if side is not None and st.out_inverted and st.sideset_base is not None and not ps.side_pindirs:
        side ^= sum(1 << i for i in range(ps.side_bits) if (st.sideset_base + i) % 32 in st.out_inverted)
    s = ""
    if side is not None and ps.side_bits:
        s += f" side {side}"
    if delay:
        s += f" [{delay}]"
    return s


def _translate_one(ctx, ins):
    """Return (kind, [kasm bodies without suffix] or full lines, note)."""
    s, ps = ctx.s, ctx.ps
    op, a = ins.op, ins.args
    args = [x.strip() for x in a.split(",")] if a else []
    sfx = _suffix(ctx, ins)
    od = set(s.oe_inverted)

    def grp_pins(base, count):
        return set(((base or 0) + i) % 32 for i in range(count))

    if op == ".word":
        return "unsupported", [], "raw .word: a PIO machine-code word has no Kairos meaning"
    if op == "nop":
        return "exact", ["nop" + sfx], ""
    if op == "jmp":
        w = a.replace(",", " ").split()
        if len(w) == 1:
            return "exact", [f"jmp {ctx.target(w[0])}" + sfx], ""
        cond, tgt = w[0].lower(), ctx.target(w[1])
        if cond == "pin":
            if s.jmp_pin is None:
                return "unsupported", [], "jmp pin used but no jmp_pin configured"
            note = "JMP_PIN folded into the instruction's pin index"
            if s.jmp_pin in s.in_inverted:
                return "exact", [f"jmp !pin {ctx.pin(s.jmp_pin)}, {tgt}" + sfx], \
                    note + "; input-inverted pin: JMP PIN becomes JMP !PIN"
            if s.jmp_pin in s.sync_bypass:
                note += "; INPUT_SYNC_BYPASS not available (Kairos samples 2 clocks later)"
                return "timing", [f"jmp pin {ctx.pin(s.jmp_pin)}, {tgt}" + sfx], note
            return "exact", [f"jmp pin {ctx.pin(s.jmp_pin)}, {tgt}" + sfx], note
        if cond == "!osre" and s.autopull:
            d = _delay(ctx, ins)
            s1 = _suffix(ctx, ins, delay_override=0)
            return ("expanded", [f"jmp !osre, {tgt}" + s1, f"jmp fifo_avail, {tgt}" + sfx],
                    "with autopull, PIO refills an empty OSR in the background so !OSRE is also true when the "
                    "TX FIFO has data; Kairos refills only at the next OUT, so the FIFO is tested explicitly. "
                    f"Timing: same when the OSR still has bits{'' if d == 0 else ' except the delay is lost'}; "
                    "+1 cycle when the jump is taken on FIFO data or falls through")
        kc = {"!x": "!x", "x--": "x--", "!y": "!y", "y--": "y--", "x!=y": "x!=y", "!osre": "!osre"}.get(cond)
        if kc is None:
            return "unsupported", [], f"unknown jmp condition {cond}"
        return "exact", [f"jmp {kc}, {tgt}" + sfx], ""
    if op == "wait":
        w = a.replace(",", " ").split()
        pol = 1
        if w and w[0].lower() not in ("gpio", "pin", "irq", "jmppin"):
            pol = ctx.ev(w[0]) & 1          # pioasm: the polarity is any expression (often a .define)
            w = w[1:]
        src = w[0].lower()
        lvl = "high" if pol else "low"
        flip = "high" if not pol else "low"
        if src == "gpio":
            g = ctx.ev(" ".join(w[1:]))
            p = s.gpio_map.get(g, g)
            if p in s.in_inverted:
                return "exact", [f"wait {flip} {ctx.pin(p)}" + sfx], "input-inverted pin: polarity flipped"
            return "exact", [f"wait {lvl} {ctx.pin(p)}" + sfx], "absolute GPIO mapped to a Kairos pin index"
        if src == "pin":
            if s.in_base is None:
                return "unsupported", [], "wait pin without in_base"
            p = (s.in_base + ctx.ev(" ".join(w[1:]))) % 32
            if p in s.in_inverted:
                lvl = flip
            kind = "timing" if p in s.sync_bypass else "exact"
            return kind, [f"wait {lvl} {ctx.pin(p)}" + sfx], "IN_BASE-relative index resolved statically" + (
                "; INPUT_SYNC_BYPASS not available" if kind == "timing" else "")
        if src == "irq":
            rest = w[1:]
            mode = None
            if rest[-1].lower() in ("rel", "prev", "next"):
                mode = rest[-1].lower()
                rest = rest[:-1]
            if rest and rest[0].lower() in ("prev", "next"):
                mode = rest[0].lower()
                rest = rest[1:]
            if mode in ("prev", "next"):
                return "unsupported", [], f"wait irq {mode}: cross-PIO-block IRQ (RP2350) has no Kairos target"
            idx = ctx.ev(" ".join(rest))
            if mode == "rel":
                idx = (idx & 4) | ((idx + s.sm) & 3)
            return "exact", [f"wait irq {idx & 7}, {pol}" + sfx], "irq rel resolved for SM %d" % s.sm if mode else ""
        if src == "jmppin":
            if s.jmp_pin is None:
                return "unsupported", [], "wait jmppin without jmp_pin"
            rest = " ".join(w[1:]).replace("+", " ").strip()
            p = (s.jmp_pin + (ctx.ev(rest) if rest else 0)) % 32
            if p in s.in_inverted:
                lvl = flip
            return "exact", [f"wait {lvl} {ctx.pin(p)}" + sfx], "WAIT JMPPIN (RP2350): JMP_PIN + offset folded"
        return "unsupported", [], f"unknown wait source {src}"
    if op in ("in", "out"):
        what, n = args[0].lower(), ctx.ev(args[1])
        if op == "out" and what == "exec":
            return "unsupported", [], "OUT EXEC: Kairos cannot execute a data word as an instruction"
        if op == "in" and what not in ("pins", "x", "y", "null", "isr", "osr"):
            return "unsupported", [], f"in source {what}"
        kind, note = "exact", ""
        if op == "out" and what == "pindirs" and grp_pins(s.out_base, s.out_count) <= od and od:
            what, note = "pins", "OE-inverted pin: pindirs mapped to open-drain pin value"
        if op == "out" and what == "pc" and n > 5:
            note = "PIO truncates the PC to 5 bits, Kairos to 6: exact only if the data is < 32"
        if op == "out" and s.autopull:
            kind = "timing"
            note = (note + "; " if note else "") + \
                "autopull: Kairos refills and shifts in the same cycle; PIO stalls one extra cycle when the " \
                "OSR is already empty at the OUT (start-up and after every TX FIFO underrun)"
        if op == "in" and what == "pins" and set(s.in_inverted) & set((s.in_base + i) % 32 for i in range(n)):
            return "unsupported", [], "IN PINS from an input-inverted pin (GPIO_OVERRIDE_INVERT): Kairos has no " \
                                      "input inversion and the data cannot be inverted statically"
        if op == "in" and what == "pins" and s.in_base in s.sync_bypass:
            kind, note = "timing", "INPUT_SYNC_BYPASS not available (Kairos samples 2 clocks later)"
        if op == "out" and what in ("pins",) and set(s.out_inverted) & grp_pins(s.out_base, s.out_count):
            return "unsupported", [], "OUT PINS to an output-inverted pin (GPIO_OVERRIDE_INVERT): data cannot " \
                                      "be inverted statically and Kairos has no output inversion"
        if op == "out" and what == "pins" and s.out_count > 16:
            return "unsupported", [], "OUT pin count > 16"
        return kind, [f"{op} {what}, {n}" + sfx], note
    if op in ("push", "pull"):
        f = a.lower().split()
        cond = ("iffull" if op == "push" else "ifempty") in f
        blk = "noblock" not in f
        body = op + (" iffull" if cond and op == "push" else " ifempty" if cond else "") + \
            ("" if blk else " noblock")
        if op == "pull" and s.autopull and not cond:
            return "timing", [body + sfx], "PULL with autopull: PIO makes it a no-op when the OSR is full " \
                "(e.g. just background-refilled); Kairos always loads the next FIFO word. Equivalent when the " \
                "OSR is empty at the PULL (the fence idiom), since PIO's refilled word is Kairos's FIFO head"
        return "exact", [body + sfx], ""
    if op == "mov":
        if len(args) != 2:
            return "unsupported", [], "mov syntax"
        dst, src = args[0].lower(), args[1].lower().replace(" ", "")
        if "rxfifo" in dst or "rxfifo" in src:
            return "unsupported", [], "mov rxfifo[] (RP2350 FIFO random access) not available"
        pre = ""
        if src.startswith("!") or src.startswith("~"):
            pre, src = "~", src[1:]
        elif src.startswith("::"):
            pre, src = "::", src[2:]
        if dst == "exec":
            return "unsupported", [], "MOV EXEC: Kairos cannot execute a register as an instruction"
        if src == "status":
            return "unsupported", [], (
                f"MOV ... STATUS: PIO gives all-ones/all-zeros for "
                f"'{s.status_sel.upper()} FIFO level < {s.status_n}'; Kairos STATUS is a bit field "
                "(bit0 TX empty, bit1 RX full, ...) and has no FIFO-level compare")
        if dst not in ("pins", "x", "y", "pindirs", "pc", "isr", "osr") or \
                src not in ("pins", "x", "y", "null", "isr", "osr"):
            return "unsupported", [], f"mov {dst}, {src}"
        note = ""
        if dst == "pindirs" and grp_pins(s.out_base, s.out_count) <= od and od:
            dst, note = "pins", "OE-inverted pin: pindirs mapped to open-drain pin value"
        if dst == "pins" and set(s.out_inverted) & grp_pins(s.out_base, s.out_count):
            return "unsupported", [], "MOV PINS to an output-inverted pin: no Kairos output inversion"
        if dst == "pc":
            if pre:
                return "unsupported", [], "MOV PC from an inverted/reversed value relies on PIO's 5-bit PC " \
                                          "truncation; Kairos keeps 6 bits"
            prev = ctx.prev_mov_inverted.get(src)
            if prev:
                return "unsupported", [], f"MOV PC, {src}: {src} was loaded inverted ({prev}); the jump " \
                                          "relies on PIO's 5-bit PC truncation, Kairos keeps 6 bits"
            note = f"exact if {src} < 32 (PIO truncates PC to 5 bits, Kairos to 6)"
        if src == "pins" and s.in_inverted:
            return "unsupported", [], "MOV from PINS with input-inverted pins: no Kairos input inversion"
        if src == "pins":
            note = (note + "; " if note else "") + "reads 32 pins from IN_BASE: bits above the mapped pins " \
                "come from different pins on Kairos"
        return "exact", [f"mov {dst}, {pre}{src}" + sfx], note
    if op == "irq":
        w = a.split()
        mode = "set"
        if w[0].lower() in ("set", "nowait", "wait", "clear"):
            mode = w[0].lower()
            w = w[1:]
        rel = None
        if w[-1].lower() in ("rel", "prev", "next"):
            rel = w[-1].lower()
            w = w[:-1]
        if w and w[0].lower() in ("prev", "next"):
            rel = w[0].lower()
            w = w[1:]
        if rel in ("prev", "next"):
            return "unsupported", [], f"irq {rel}: cross-PIO-block IRQ (RP2350) has no Kairos target"
        idx = ctx.ev(" ".join(w))
        if rel == "rel":
            idx = (idx & 4) | ((idx + s.sm) & 3)
        km = {"set": "set", "nowait": "set", "wait": "wait", "clear": "clear"}[mode]
        return "exact", [f"irq {km} {idx & 7}" + sfx], ("irq rel resolved for SM %d" % s.sm) if rel else ""
    if op == "set":
        dst, v = args[0].lower(), ctx.ev(args[1])
        note = ""
        base, cnt = s.set_base, s.set_count
        if dst == "pindirs" and grp_pins(base, cnt) <= od and od:
            dst, note = "pins", "OE-inverted pin: pindirs mapped to open-drain pin value"
        elif dst in ("pins",) and set(s.out_inverted) & grp_pins(base, cnt):
            mask = sum(1 << i for i in range(cnt) if (base + i) % 32 in s.out_inverted)
            v ^= mask
            note = "output-inverted pin: immediate inverted statically"
        return "exact", [f"set {dst}, {v}" + sfx], note
    return "unsupported", [], f"unknown instruction {op}"


def translate(src, program=None, setup=None, name=None):
    setup = setup or SmSetup()
    ps = parse(src, program)
    tr = Translation(name or ps.name)
    ctx = _Ctx(ps, setup)
    ctx.extra_addr_labels = set()
    ctx.prev_mov_inverted = {}
    tr.pio_words = len(ps.instrs)
    s = setup

    # ---- program-level checks
    if ps.side_bits > KAIROS_SIDE_MAX:
        tr.unsupported.append(f".side_set {ps.side_bits}: Kairos side-set drives at most {KAIROS_SIDE_MAX} pins")
    if ps.side_bits and s.sideset_base is None:
        tr.unsupported.append("side-set used but no sideset_base configured")
    if ps.version >= 1 or ps.v1_shift:
        tr.notes.append(f"pio_version {ps.version} directives: {ps.v1_shift}")
    if s.fifo_join:
        tr.notes.append(f"FIFO join ({s.fifo_join}) not available: Kairos FIFOs are 4 deep (no effect on the "
                        "pin waveform while the host keeps up)")
    div = ps.clock_div or s.clkdiv
    if round(div) > 0xFFFF:
        tr.unsupported.append(f"clkdiv {div}: the Kairos divider is 16 bits (max 65535)")
    if div != int(div):
        tr.timing_notes.append(f"fractional clkdiv {div} rounded to {round(div)} (Kairos divider is integer)")
    od_pins = sorted(set(s.oe_inverted))
    if any(p > 7 for p in od_pins):
        tr.unsupported.append("OE-inverted pins must map to uio pins (Kairos open-drain)")
    if s.out_inverted:
        tr.notes.append(f"output inversion on pins {s.out_inverted} (GPIO_OVERRIDE_INVERT): SET immediates and "
                        "side-set values are inverted statically; the idle-high level is driven from the "
                        "prologue's first clock (Kairos pins power up low)")
    computed = [i for i in ps.instrs if (i.op == "out" and i.args.lower().startswith("pc")) or
                (i.op == "mov" and i.args.replace(" ", "").lower().startswith("pc,"))]
    if s.in_inverted:
        tr.notes.append(f"input inversion on pins {s.in_inverted}: WAIT polarity and JMP PIN/!PIN flipped "
                        "statically")
    if s.sync_bypass:
        tr.timing_notes.append(f"INPUT_SYNC_BYPASS on pins {s.sync_bypass}: Kairos always synchronizes "
                               "(+2 clocks input latency)")

    # ---- per-instruction translation
    body = []          # (addr, labels, lines)
    expanded_before_computed = False
    for ins in ps.instrs:
        kind, lines, note = _translate_one(ctx, ins)
        if _phantom_side(ps, ins) and kind != "unsupported":
            d = ctx.ev(ins.delay) if ins.delay else 0
            eff = f"the delay is {d | 0x10}, not {d}" if not d & 0x10 else f"the delay stays {d} (bit 4 is set)"
            tr.notes.append(f"line {ins.line} `{ins.text}`: `side` without `.side_set`. pioasm sets bit 12, which "
                            f"the SM reads as delay bit 4, so {eff}, and no pin changes; translated as the "
                            "hardware runs it")
        if ins.op == "mov":
            a = [x.strip().lower() for x in ins.args.split(",")]
            if len(a) == 2:
                inv = a[1].replace(" ", "").startswith(("~", "!", "::"))
                if inv:
                    ctx.prev_mov_inverted[a[0]] = ins.text
                else:
                    ctx.prev_mov_inverted.pop(a[0], None)
        if ins.op == "out" and ins.args.lower().replace(" ", "").startswith(("x,", "y,", "isr,", "osr,")):
            ctx.prev_mov_inverted.pop(ins.args.split(",")[0].strip().lower(), None)
        m = Mapping(ins.addr, ins.line, ins.text, lines, kind, note)
        tr.mappings.append(m)
        if kind == "unsupported":
            tr.unsupported.append(f"line {ins.line} `{ins.text}`: {note}")
        elif kind == "timing":
            tr.timing_notes.append(f"line {ins.line} `{ins.text}`: {note}")
        elif kind == "expanded":
            tr.timing_notes.append(f"line {ins.line} `{ins.text}` expanded to {len(lines)} words: {note}")
            expanded_before_computed = True
        body.append((ins.addr, lines))
    if computed and expanded_before_computed:
        tr.unsupported.append("computed jump (OUT/MOV PC) needs every instruction at its PIO address, but an "
                              "instruction was expanded to several words")

    # ---- start address and C-side init (pio_sm_exec, pio_sm_set_pins)
    origin = ps.origin or 0
    entry = s.entry
    entry_addr = ps.labels[entry] if isinstance(entry, str) else (entry - origin if entry is not None else 0)
    pro = []
    # initial pin levels Kairos cannot preset (power-on 0): emit SET/side writes in the prologue
    want = {int(p): 1 for p in s.out_inverted}      # pin value 0 inverted by the IO override = level 1
    for p, v in s.init_pins.items():
        if int(p) in od_pins:
            continue
        want[int(p)] = v ^ (int(p) in s.out_inverted)
    for p in od_pins:          # open-drain idiom: pindir 1 (= released with inverted OE) -> pin value 1
        want[p] = 1
    want = {p: v for p, v in want.items() if v}
    # initial output enables on uio pins (uo pins are always driven on Kairos)
    dirs = sorted(int(p) for p, v in s.init_dirs.items() if v and int(p) < 8 and int(p) not in od_pins)
    if dirs:
        out_grp = [((s.out_base or 0) + i) % 32 for i in range(s.out_count)] if s.out_base is not None else []
        set_grp = [((s.set_base or 0) + i) % 32 for i in range(s.set_count)] if s.set_base is not None else []
        if set(dirs) == set(out_grp):
            pro.append("mov pindirs, ~null")
        elif set(dirs) <= set(set_grp):
            pro.append(f"set pindirs, {sum(1 << set_grp.index(p) for p in dirs)}")
        else:
            tr.notes.append(f"initial output enable on uio pins {dirs} cannot be set from the prologue")
    if want:
        side_grp = set(((s.sideset_base or 0) + i) % 32 for i in range(ps.side_bits)) if ps.side_bits else set()
        set_grp = set(((s.set_base or 0) + i) % 32 for i in range(s.set_count)) if s.set_base is not None else set()
        left = set(want)
        if left & set_grp:
            v = sum(want.get((s.set_base + i) % 32, 0) << i for i in range(s.set_count))
            pro.append(f"set pins, {v}")
            left -= set_grp
        if left & side_grp:
            v = sum(want.get((s.sideset_base + i) % 32, 0) << i for i in range(ps.side_bits))
            pro.append(f"nop side {v}")
            left -= side_grp
        if left:
            tr.notes.append(f"initial high level on pins {sorted(left)} cannot be preset on Kairos (pins power "
                            "up low); waveforms differ until the program first drives them")
    for init in s.init:
        ip = PioInstr(0, init, *(init.split(None, 1) + [""])[:2])
        m = re.search(r"\[([^\]]*)\]", ip.args)
        if m:
            ip.delay = m.group(1)
            ip.args = (ip.args[:m.start()] + ip.args[m.end():]).strip()
        m = re.search(r"\bside\s+(.+)$", ip.args, re.I)
        if m:
            ip.side = m.group(1)
            ip.args = ip.args[:m.start()].strip()
        ip.op = ip.op.lower()
        kind, lines, note = _translate_one(ctx, ip)
        if kind == "unsupported":
            tr.unsupported.append(f"init `{init}`: {note}")
        pro.extend(lines)
    pad = None
    if computed and origin and len(pro) + 1 <= origin:
        # `.origin n` with a computed jump: the n padding words below the program are free, so the prologue
        # (C-side init, then a jump to the entry point) lives there and every instruction keeps its address
        ent_lab = next((ctx.label(k) for k, v in ps.labels.items() if v == entry_addr), None)
        if ent_lab is None:
            ent_lab = f"A{entry_addr}"
            ctx.extra_addr_labels.add(entry_addr)
        pro = pro + [f"jmp {ent_lab}"]
        pad = pro + [f"jmp {ent_lab}    ; .origin padding"] * (origin - len(pro))
    elif pro or entry_addr != 0:
        if computed:
            tr.unsupported.append("computed jump (OUT/MOV PC) needs every instruction at its PIO address, but "
                                  "Kairos always starts at PC 0 and this program needs "
                                  + ("init instructions" if pro else f"start address {entry_addr}")
                                  + " first (no start-PC config field / host exec)")
        else:
            ent_lab = next((ctx.label(k) for k, v in ps.labels.items() if v == entry_addr), None)
            if ent_lab is None:
                ent_lab = f"A{entry_addr}"
                ctx.extra_addr_labels.add(entry_addr)
            if entry_addr != 0:
                pro.append(f"jmp {ent_lab}")
    tr.prologue = pro
    if computed and origin:
        tr.notes.append(f".origin {origin}: padded with {origin} words so computed jumps keep their addresses")

    # ---- emit kasm
    out = [f"; Translated by tools/pio2kairos.py from PIO program '{ps.name}'. Do not edit by hand.",
           f".program {tr.name}"]
    if ps.side_bits and s.sideset_base is not None:
        out.append(f".side_set {ps.side_bits}" + (" pindirs" if ps.side_pindirs and
                                                   not (set(range(s.sideset_base, s.sideset_base + ps.side_bits))
                                                        <= set(od_pins) and od_pins) else ""))
        out.append(f".side_base {ctx.pin(s.sideset_base)}")
    if s.in_base is not None:
        out.append(f".in_base {ctx.pin(s.in_base)}")
    if s.out_base is not None and s.out_count:
        out.append(f".out_base {ctx.pin(s.out_base)} {s.out_count}")
    if s.set_base is not None and s.set_count:
        out.append(f".set_base {ctx.pin(s.set_base)} {s.set_count}")
    out.append(f".shift in {'right' if s.in_shift_right else 'left'}{' auto' if s.autopush else ''} "
               f"{s.push_thresh}")
    out.append(f".shift out {'right' if s.out_shift_right else 'left'}{' auto' if s.autopull else ''} "
               f"{s.pull_thresh}")
    if int(round(div)) > 1:
        out.append(f".clkdiv {int(round(div))}")
    if od_pins:
        out.append(".od " + ", ".join(ctx.pin(p) for p in od_pins))
    if pad is not None:
        out.append("; --- prologue in the .origin padding: C-side init and start address")
        out.extend("    " + p for p in pad)
    elif pro:
        out.append("; --- prologue: C-side init (pio_sm_set_pins / pio_sm_exec / start address)")
        out.extend("    " + p for p in pro)
    inv_labels = {}
    for k, v in ps.labels.items():
        inv_labels.setdefault(v, []).append(ctx.label(k))
    for v in ctx.extra_addr_labels:
        inv_labels.setdefault(v, []).append(f"A{v}")
    pio_wrap_target = ps.wrap_target if ps.wrap_target is not None else 0
    pio_wrap = ps.wrap if ps.wrap is not None else len(ps.instrs) - 1
    for (addr, lines), m in zip(body, tr.mappings):
        if addr == pio_wrap_target:
            out.append(".wrap_target")
        for lab in inv_labels.get(addr, []):
            out.append(f"{lab}:")
        if not lines:
            out.append(f"    ; UNSUPPORTED: {m.pio}")
        for j, ln in enumerate(lines):
            cmt = f"    ; {m.kind}: {m.pio}" if j == 0 else "    ;   (expansion)"
            out.append(f"    {ln:34s}{cmt}")
        if addr == pio_wrap:
            out.append(".wrap")
    tr.kasm = "\n".join(out) + "\n"
    if tr.ok:
        try:
            tr.program = kasm_assemble(tr.kasm, tr.name)
        except AsmError as e:
            tr.unsupported.append(f"Kairos assembler rejected the translation: {e}")
            tr.program = None
    if tr.program is not None:
        tr.kairos_words = len(tr.program.words)
        tr.prologue_cycles = _prologue_cycles(pro, ctx)
        if len(tr.program.words) > KAIROS_DEPTH:
            tr.unsupported.append("translation longer than 64 words")
    return tr


def _prologue_cycles(pro, ctx):
    n = 0
    for p in pro:
        m = re.search(r"\[(\d+)\]", p)
        n += 1 + (int(m.group(1)) if m else 0)
    return n


def setup_from_dict(d):
    return SmSetup(**d)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pio")
    ap.add_argument("--program")
    ap.add_argument("--setup", help="JSON file with SmSetup fields")
    ap.add_argument("-o", "--output")
    ap.add_argument("--report", action="store_true", help="print the per-instruction mapping report")
    args = ap.parse_args(argv)
    src = open(args.pio).read()
    if args.setup:
        setup = setup_from_dict(json.load(open(args.setup)))
    else:   # no C-side setup given: map every pin group to uo0 / ui0 so the program at least assembles
        setup = SmSetup(in_base=16, out_base=8, out_count=1, set_base=8, set_count=1, sideset_base=8, jmp_pin=16)
        print("; no --setup: OUT/SET/side-set mapped to uo0, IN and JMP pin to ui0", file=sys.stderr)
    progs = [args.program] if args.program else programs_in(src)
    rc = 0
    for p in progs:
        tr = translate(src, p, setup)
        if args.report or not args.output:
            print(tr.report())
        if args.output and tr.ok:
            with open(args.output if len(progs) == 1 else f"{args.output}.{p}.kasm", "w") as f:
                f.write(tr.kasm)
        rc |= 0 if tr.ok else 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
