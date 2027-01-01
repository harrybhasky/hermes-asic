"""Independent RP2040 PIO reference interpreter (with its own assembler for the pioasm language).

This file deliberately shares no code with tools/kairos/* or tools/pio2kairos.py: it assembles pioasm text to
real 16-bit PIO machine code and executes that machine code, so a translator bug and a reference bug are
unlikely to cancel out. Semantics follow the RP2040 datasheet ch. 3 / RP2350 datasheet ch. 11 (summarised in
research/prior-art.md section 1). Points the datasheet leaves open, and the choice made here, are marked
[ASSUME] and are listed in docs/pio-compatibility.md:

[ASSUME] Input synchronizer: 2 flops, same pipeline convention as the Kairos model (an external change applied
         before clock k is visible to the SM at clock k+2). INPUT_SYNC_BYPASS pins are read combinationally.
[ASSUME] Integer clock divider: the SM ticks on clocks where a counter that starts at 0 reaches clkdiv (the
         same phase convention as the Kairos model). Fractional dividers are rejected.
[ASSUME] Host FIFO access: a host push in clock k is visible to the SM from clock k+1; a host pop returns the
         head at the start of the clock and removes it at its end (same convention as the Kairos model).
[ASSUME] After SM restart the OSR is empty (shift count = 32) and the ISR count is 0. Evidence: the
         pico-examples SPI init enables an autopull SM with no drain step, which only works if the first OUT
         stalls.
Datasheet rules implemented (RP2040 DS 3.5.4 / 3.4.7):
  * Autopull refills the OSR "in the background" on any cycle that is not an executing OUT, as soon as the
    shift count is >= PULL_THRESH and the TX FIFO has data. An OUT can refill in parallel with shifting out
    the last bits, but "cannot fill an empty OSR and OUT it on the same cycle": an OUT that finds the OSR
    empty stalls for (at least) one cycle while the refill happens.
  * With autopull enabled, PULL is a no-op when the OSR is full (shift count 0) - it acts as a fence.
  * Autopush happens in the same cycle as the IN that reaches PUSH_THRESH; the IN stalls (without shifting)
    if the RX FIFO is full.
  * Side-set is applied on the first cycle an instruction issues, even if it then stalls; delay cycles start
    after the instruction completes. Side-set beats OUT/SET/MOV within an SM; the highest SM wins across SMs.
  * OUT/MOV EXEC: the instruction runs on the next cycle; the delay of the OUT/MOV EXEC itself is ignored.
"""
import re
from dataclasses import dataclass, field

M32 = 0xFFFFFFFF


class PioAsmError(Exception):
    pass


# --------------------------------------------------------------------------------------------- assembler
# A transcription of the pioasm grammar (pico-sdk tools/pioasm lexer.ll / parser.yy / pio_assembler.cpp, SDK
# 2.3.1), written from those sources and cross-checked against the official binary on every public program
# (tools/pio_census.py refasm, docs/pio-census.md). Lexing is pioasm's: keywords are case-insensitive, commas
# between operands are optional, `;`, `//` and `/* */` comments, `%` code blocks. Expressions use pioasm's
# (bison) operator precedence, which is not C's: `& | ^` bind tightest, then `* /`, `+ -`, `<< >>`, and `::`
# loosest; values are 32-bit C ints. Symbols (.define and labels) resolve lazily, global defines first.
# Encoding quirks kept on purpose, because the machine code pioasm emits is what runs on real chips:
#   * `side N` in a program without `.side_set` sets bit 12 (pioasm's side-set state defaults to
#     "optional", so the enable bit is ORed in); with no side-set configured the hardware reads that bit as
#     delay bit 4, i.e. 16 extra delay cycles.
#   * `wait gpio N` with N >= 32 (RP2350B): the 16-bit word holds N & 31 (the SDK loader rebases it by
#     flipping bit 4 when GPIOBASE = 16). pioasm's JSON output prints a 17th bit for N >= 32; the C header,
#     and these words, do not. used_gpio_ranges (bit per 16 GPIOs) is kept for comparison with pioasm.
# PIO version 1 features are accepted regardless of `.pio_version` (the census tries pioasm -v 0, then -v 1).
# Lenient where it does not change the code: only the selected program is encoded, and the SM-configuration
# directives (.in .out .set .fifo .mov_status .clock_div .lang_opt) are not checked. The assembler encodes
# `irq prev/next`, `mov rxfifo[]` and `in status`; the interpreter below does not execute them.
M16 = 0xFFFF


@dataclass
class PioProgram:
    name: str
    words: list
    origin: int = 0
    wrap_target: int = 0
    wrap: int = 0
    side_bits: int = 0          # data bits of side-set
    side_opt: bool = False
    side_pindirs: bool = False
    has_origin: bool = False
    labels: dict = field(default_factory=dict)
    defines: dict = field(default_factory=dict)
    used_gpio_ranges: int = 0   # pioasm's usedGPIORanges: bit k set = a `wait gpio` in 16k..16k+15
    pio_version: int = 0
    _asm: object = field(default=None, repr=False, compare=False)


_KEYWORDS = {k: k for k in (
    "jmp wait in out push pull mov irq set nop public side pin gpio osre pins null pindirs x y pc exec isr "
    "osr status block noblock iffull ifempty rel clear nowait jmppin next prev txrx tx rx txput txget putget "
    "rp2040 rp2350 rxfifo txfifo left right auto manual").split()}
_KEYWORDS.update({"optional": "opt", "opt": "opt", "sideset": "side", "side_set": "side"})
_DIRECTIVES = {".program", ".wrap_target", ".wrap", ".word", ".define", ".side_set", ".origin", ".lang_opt",
               ".pio_version", ".clock_div", ".fifo", ".mov_status", ".set", ".out", ".in"}
_PUNCT = ["::", "--", "−−", "!=", ">>", "<<", ",", ":", "[", "]", "(", ")", "+", "-", "*", "/", "|",
          "&", "^", "!", "~", "<"]
_NUM = [("int", re.compile(r"[0-9]+")), ("float", re.compile(r"[0-9]*\.[0-9]+")),
        ("hex", re.compile(r"0[xX][0-9a-fA-F]+")), ("bin", re.compile(r"0[bB][01]+"))]
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DIR = re.compile(r"\.[A-Za-z_][A-Za-z0-9_]*")
_CODE_START = re.compile(r"%[^%\n]*\{")
_CODE_END = re.compile(r"%\}[ \t\r]*$")


def _lex(src):
    """pioasm's lexer. Returns a list of lines (pioasm NEWLINE-separated); each line is a list of tokens
    (kind, value). Kinds: 'int', 'float', 'id', 'kw' (lower-case keyword), 'dir' (lower-case directive),
    'code' (a % code block), or the punctuation itself ('!' also stands for '~', '--' for the Unicode '−−')."""
    lines, cur, i, n = [], [], 0, len(src)
    while i < n:
        c = src[i]
        if c in " \t\r":
            i += 1
        elif c == "\n":
            lines.append(cur)
            cur = []
            i += 1
        elif c == ";" or src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):           # newlines inside a C comment do not end the line
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == "%" and _CODE_START.match(src, i) and len(_CODE_START.match(src, i).group(0)) > 2:
            j = src.find("\n", i)              # the block ends at a line that is exactly `%}` (+ blanks)
            while True:
                if j < 0:
                    raise PioAsmError("unterminated % code block")
                k = src.find("\n", j + 1)
                end = n if k < 0 else k
                if _CODE_END.match(src[j + 1:end]):
                    i = end
                    break
                j = k
            cur.append(("code", None))
        elif c == ".":
            m = _DIR.match(src, i)
            f = _NUM[1][1].match(src, i)
            if m:
                d = m.group(0).lower()
                cur.append(("dir", d if d in _DIRECTIVES else "unknown:" + m.group(0)))
                i = m.end()
                if d == ".lang_opt":            # its own lexer state: the rest of the line is not ours
                    j = src.find("\n", i)
                    i = n if j < 0 else j
            elif f:
                cur.append(("float", float(f.group(0))))
                i = f.end()
            else:
                raise PioAsmError(f"invalid character {c!r}")
        elif "0" <= c <= "9":
            best = max(((m.end(), -k, kind, m.group(0)) for k, (kind, rx) in enumerate(_NUM)
                        for m in [rx.match(src, i)] if m))
            end, _, kind, t = best
            if kind == "float":
                cur.append(("float", float(t)))
            else:
                v = int(t, 10) if kind == "int" else int(t[2:], 16 if kind == "hex" else 2)
                if v > 0x7FFFFFFF:
                    raise PioAsmError(f"integer is out of range: {t}")
                cur.append(("int", v))
            i = end
        elif _ID.match(src, i):
            m = _ID.match(src, i)
            w = m.group(0)
            lw = w.lower()
            if lw in ("one", "zero"):
                cur.append(("int", int(lw == "one")))
            elif lw in _KEYWORDS:
                cur.append(("kw", _KEYWORDS[lw]))
            else:
                cur.append(("id", w))
            i = m.end()
        else:
            for p in _PUNCT:
                if src.startswith(p, i):
                    cur.append(({"~": "!", "−−": "--"}.get(p, p), None))
                    i += len(p)
                    break
            else:
                raise PioAsmError(f"invalid character {c!r}")
    lines.append(cur)
    return lines


def _i32(v):
    v &= M32
    return v - (1 << 32) if v & 0x80000000 else v


class _Toks:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else (None, None)

    def kind(self, k=0):
        return self.peek(k)[0]

    def at_kw(self, *kws):
        return self.kind() == "kw" and self.peek()[1] in kws

    def take(self):
        self.i += 1
        return self.t[self.i - 1]

    def opt(self, kind, val=None):
        tk = self.peek()
        if tk[0] == kind and (val is None or tk[1] == val):
            self.i += 1
            return True
        return False

    def kw(self, *kws):
        if not self.at_kw(*kws):
            raise PioAsmError(f"expected {'/'.join(kws)}, got {self.peek()}")
        return self.take()[1]

    def comma(self):                           # pioasm: `comma: COMMA | %empty`
        self.opt(",")

    def end(self):
        if self.i != len(self.t):
            raise PioAsmError(f"syntax error at {self.peek()}")


# pioasm operator precedence (parser.yy %left lines, later = tighter)
_PREC = {"::": 1, "<<": 2, ">>": 2, "+": 3, "-": 3, "*": 4, "/": 4, "&": 5, "|": 5, "^": 5}


def _value(tk):
    """pioasm `value`: INT | ID | ( expression )."""
    k, v = tk.peek()
    if k == "int":
        tk.take()
        return ("int", v)
    if k == "id":
        tk.take()
        return ("name", v)
    if k == "(":
        tk.take()
        e = _expr(tk)
        if not tk.opt(")"):
            raise PioAsmError("expected )")
        return e
    raise PioAsmError(f"expected a value, got {tk.peek()}")


def _expr(tk, minp=1):
    k = tk.kind()
    if k == "-":                               # `MINUS expression` has MINUS's precedence
        tk.take()
        e = ("neg", _expr(tk, _PREC["-"] + 1))
    elif k == "::":
        tk.take()
        e = ("rev", _expr(tk, _PREC["::"] + 1))
    else:
        e = _value(tk)
    while tk.kind() in _PREC and tk.kind() != "::" and _PREC[tk.kind()] >= minp:
        op = tk.take()[0]
        e = ("bin", op, e, _expr(tk, _PREC[op] + 1))
    return e


class _AsmProg:
    def __init__(self, name):
        self.name = name
        self.instrs = []                       # parsed instructions (dicts)
        self.symbols = {}                      # name -> (is_label, ast)
        self.labels = {}
        self.side_set = None                   # ast of `.side_set N`
        self.side_opt, self.side_pindirs = True, False   # pioasm's defaults (see the note above)
        self.origin = self.wrap = self.wrap_target = None
        self.pio_version = None
        self.used_gpio_ranges = 0


class _Asm:
    def __init__(self, src):
        self.glob = _AsmProg(None)
        self.progs = {}
        self.order = []
        cur = None
        for ln, toks in enumerate(_lex(src), 1):
            try:
                cur = self._line(_Toks(toks), cur)
            except PioAsmError as e:
                raise PioAsmError(f"line {ln}: {e}") from None

    # ---- symbols
    def lookup(self, name, prog):
        for p in (self.glob, prog):
            if p is not None and name in p.symbols:
                return p.symbols[name]
        raise PioAsmError(f"undefined symbol {name!r}")

    def resolve(self, e, prog, busy=()):
        k = e[0]
        if k == "int":
            return e[1]
        if k == "name":
            if e[1] in busy:
                raise PioAsmError(f"circular dependency in definition of {e[1]!r}")
            return self.resolve(self.lookup(e[1], prog)[1], prog, busy + (e[1],))
        if k == "neg":
            return _i32(-self.resolve(e[1], prog, busy))
        if k == "rev":
            return _i32(int(f"{self.resolve(e[1], prog, busy) & M32:032b}"[::-1], 2))
        a, b = self.resolve(e[2], prog, busy), self.resolve(e[3], prog, busy)
        op = e[1]
        if op == "/":
            if b == 0:
                raise PioAsmError("division by zero")
            q = abs(a) // abs(b)                # C: truncate toward zero
            return _i32(q if (a < 0) == (b < 0) else -q)
        if op == "<<":
            return _i32(a << (b & 31))          # what the host C compiler's shift does (x86)
        if op == ">>":
            return _i32(a >> (b & 31))
        return _i32({"+": a + b, "-": a - b, "*": a * b, "&": a & b, "|": a | b, "^": a ^ b}[op])

    def _add_symbol(self, prog, name, is_label, ast):
        if self.glob.symbols.get(name) or name in prog.symbols:
            raise PioAsmError(f"{name!r} already defined")
        prog.symbols[name] = (is_label, ast)

    # ---- lines
    def _need(self, cur, what, before_instrs=False):
        if cur is None:
            raise PioAsmError(f"{what} is invalid outside of a program")
        if before_instrs and cur.instrs:
            raise PioAsmError(f"{what} must precede any program instructions")
        return cur

    def _symbol_def(self, tk):
        tk.opt("kw", "public") or tk.opt("*")   # public marker (`public NAME` or `*NAME`)
        if tk.kind() != "id":
            raise PioAsmError(f"expected a symbol name, got {tk.peek()}")
        return tk.take()[1]

    def _line(self, tk, cur):
        k, v = tk.peek()
        if k is None or k == "code":
            return cur
        if k == "dir":
            tk.take()
            if v == ".program":
                if tk.kind() != "id":
                    raise PioAsmError("expected a program name")
                name = tk.take()[1]
                tk.end()
                if name in self.progs:
                    raise PioAsmError(f"program {name} already exists")
                cur = self.progs[name] = _AsmProg(name)
                self.order.append(name)
                return cur
            self._directive(tk, v, cur)
            return cur
        if (k == "id" and tk.kind(1) == ":") or (
                (tk.at_kw("public") or k == "*") and tk.kind(1) == "id" and tk.kind(2) == ":"):
            name = self._symbol_def(tk)
            tk.take()
            p = self._need(cur, "label")
            self._add_symbol(p, name, True, ("int", len(p.instrs)))
            p.labels[name] = len(p.instrs)
            if tk.kind() is None:
                return cur
        p = self._need(cur, "instruction")
        ins = self._instruction(tk)
        if len(p.instrs) >= 32:
            raise PioAsmError("program instruction limit of 32 instruction(s) exceeded")
        if not p.side_opt and ins.get("side") is None:
            raise PioAsmError("instruction requires 'side' (non-optional side-set)")
        p.instrs.append(ins)
        return cur

    def _directive(self, tk, d, cur):
        if d.startswith("unknown:"):
            raise PioAsmError(f"unknown directive {d[8:]}")
        if d == ".define":
            name = self._symbol_def(tk)
            e = _expr(tk)
            tk.end()
            self._add_symbol(cur if cur is not None else self.glob, name, False, e)
        elif d == ".origin":
            self._need(cur, d, True).origin = _value(tk)
            tk.end()
        elif d == ".side_set":
            p = self._need(cur, d, True)
            p.side_set = _value(tk)
            p.side_opt = tk.opt("kw", "opt")
            p.side_pindirs = tk.opt("kw", "pindirs")
            tk.end()
        elif d == ".wrap_target":
            p = self._need(cur, d)
            if p.wrap_target is not None:
                raise PioAsmError(".wrap_target was already specified")
            p.wrap_target = len(p.instrs)
            tk.end()
        elif d == ".wrap":
            p = self._need(cur, d)
            if p.wrap is not None:
                raise PioAsmError(".wrap was already specified")
            if not p.instrs:
                raise PioAsmError(".wrap cannot be placed before the first program instruction")
            p.wrap = len(p.instrs) - 1
            tk.end()
        elif d == ".word":
            p = self._need(cur, "instruction")
            if not p.side_opt:                  # pioasm checks this for .word too
                raise PioAsmError("instruction requires 'side' (non-optional side-set)")
            p.instrs.append({"op": "word", "value": _value(tk)})
            tk.end()
        elif d == ".pio_version":
            k, v = tk.take()
            ver = {"rp2040": 0, "rp2350": 1}.get(v) if k == "kw" else v if k == "int" else None
            if ver not in (0, 1):
                raise PioAsmError("only PIO versions 0 (rp2040) and 1 (rp2350) are supported")
            (cur if cur is not None else self.glob).pio_version = ver
        # .lang_opt .clock_div .fifo .mov_status .in .out .set: SM configuration, read by the harness

    def _instruction(self, tk):
        op = tk.kw("nop", "jmp", "wait", "in", "out", "push", "pull", "mov", "irq", "set")
        ins = {"op": op}
        if op == "jmp":
            cond = 0
            if tk.opt("!"):
                cond = {"x": 1, "y": 3, "osre": 7}[tk.kw("x", "y", "osre")]
            elif tk.at_kw("x", "y"):
                r = tk.take()[1]
                if tk.opt("--"):
                    cond = 2 if r == "x" else 4
                elif r == "x" and tk.opt("!="):
                    tk.kw("y")
                    cond = 5
                else:
                    raise PioAsmError("bad jmp condition")
            elif tk.opt("kw", "pin"):
                cond = 6
            tk.comma()
            ins.update(cond=cond, target=_expr(tk))
        elif op == "wait":
            pol = ("int", 1) if tk.at_kw("irq", "gpio", "pin", "jmppin") else _value(tk)
            src = tk.kw("irq", "gpio", "pin", "jmppin")
            irq_type = 0
            if src == "jmppin":
                idx = _value(tk) if tk.opt("+") else ("int", 0)
            else:
                if src == "irq" and tk.at_kw("prev", "next"):
                    irq_type = 1 if tk.take()[1] == "prev" else 3
                tk.comma()
                idx = _value(tk)
                if src == "irq" and irq_type == 0 and tk.opt("kw", "rel"):
                    irq_type = 2
            ins.update(pol=pol, src={"gpio": 0, "pin": 1, "irq": 2, "jmppin": 3}[src], idx=idx, irq_type=irq_type)
        elif op in ("in", "out"):
            tbl = ({"pins": 0, "x": 1, "y": 2, "null": 3, "isr": 6, "osr": 7, "status": 5} if op == "in" else
                   {"pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "isr": 6, "pc": 5, "exec": 7})
            ins["dst"] = tbl[tk.kw(*tbl)]
            tk.comma()
            ins["count"] = _value(tk)
        elif op in ("push", "pull"):
            cond = tk.opt("kw", "iffull" if op == "push" else "ifempty")
            blk = not tk.opt("kw", "noblock")
            if blk:
                tk.opt("kw", "block")
            ins["arg1"] = int(blk) | (2 if cond else 0) | (4 if op == "pull" else 0)
        elif op == "mov":
            ins["dst"] = self._mov_loc(tk, {"pins": 0, "x": 1, "y": 2, "exec": 4, "pc": 5, "isr": 6, "osr": 7,
                                            "pindirs": 3})
            tk.comma()
            ins["mop"] = 1 if tk.opt("!") else 2 if tk.opt("::") else 0
            ins["src"] = self._mov_loc(tk, {"pins": 0, "x": 1, "y": 2, "null": 3, "status": 5, "isr": 6, "osr": 7})
        elif op == "irq":
            irq_type = 0
            if tk.at_kw("prev", "next"):
                irq_type = 1 if tk.take()[1] == "prev" else 3
            mod = {"clear": 2, "wait": 1, "nowait": 0, "set": 0}[tk.take()[1]] \
                if tk.at_kw("clear", "wait", "nowait", "set") else 0
            ins["num"] = _value(tk)
            if tk.opt("kw", "rel"):
                if irq_type:
                    raise PioAsmError("'rel' is not supported for 'irq prev/next'")
                irq_type = 2
            ins.update(mod=mod, irq_type=irq_type)
        elif op == "set":
            tbl = {"pins": 0, "x": 1, "y": 2, "pindirs": 4}
            ins["dst"] = tbl[tk.kw(*tbl)]
            tk.comma()
            ins["value"] = _value(tk)
        # `side value` and `[expression]`, in either order, each at most once
        for _ in range(2):
            if "side" not in ins and tk.opt("kw", "side"):
                ins["side"] = _value(tk)
            elif "delay" not in ins and tk.opt("["):
                ins["delay"] = _expr(tk)
                if not tk.opt("]"):
                    raise PioAsmError("expected ]")
        tk.end()
        return ins

    def _mov_loc(self, tk, tbl):
        if tk.opt("kw", "rxfifo"):              # RP2350 FIFO-as-RAM: rxfifo[y] / rxfifo[index]
            if not tk.opt("["):
                raise PioAsmError("expected [")
            loc = ("fifo_y",) if tk.opt("kw", "y") else ("fifo", _value(tk))
            if not tk.opt("]"):
                raise PioAsmError("expected ]")
            return loc
        return tbl[tk.kw(*tbl)]

    # ---- encoding (pio_assembler.cpp instruction::encode / raw_encode)
    def encode(self, p, ins):
        r = lambda e: self.resolve(e, p)      # noqa: E731
        op = ins["op"]
        if op == "word":
            v = r(ins["value"])
            if not 0 <= v <= M16:
                raise PioAsmError(".word value must be a positive 16 bit value")
            return v
        arg1 = arg2 = 0
        if op == "nop":
            t, arg1, arg2 = 5, 2, 2
        elif op == "jmp":
            t, arg1, arg2 = 0, ins["cond"], r(ins["target"])
            if not 0 <= arg2 < len(p.instrs):
                raise PioAsmError(f"jmp target address {arg2} is outside the program")
        elif op == "wait":
            t, pol, src, v = 1, r(ins["pol"]), ins["src"], r(ins["idx"])
            if pol not in (0, 1):
                raise PioAsmError("'wait' polarity must be 0 or 1")
            lim = {0: 47, 1: 31, 2: 7, 3: 3}[src]
            if not 0 <= v <= lim:
                raise PioAsmError(f"wait index {v} out of range")
            if src == 0:
                bitmap = 1 << (v >> 4)
                if (bitmap == 4 and p.used_gpio_ranges & 1) or (bitmap == 1 and p.used_gpio_ranges & 4):
                    raise PioAsmError("absolute GPIO numbers < 16 and >= 32 in one program")
                p.used_gpio_ranges |= bitmap
            arg1, arg2 = (pol << 2) | src, v | (ins["irq_type"] << 3)
        elif op in ("in", "out"):
            t, arg1, n = (2 if op == "in" else 3), ins["dst"], r(ins["count"])
            if not 1 <= n <= 32:
                raise PioAsmError(f"'{op}' bit count must be >= 1 and <= 32")
            arg2 = n & 31
        elif op in ("push", "pull"):
            t, arg1 = 4, ins["arg1"]
        elif op == "mov":
            d, s = ins["dst"], ins["src"]
            if isinstance(d, tuple) or isinstance(s, tuple):
                f = d if isinstance(d, tuple) else s
                idx = 0 if f[0] == "fifo_y" else r(f[1])
                if not 0 <= idx <= 7:
                    raise PioAsmError("FIFO index must be between 0 and 7")
                t, arg1, arg2 = 4, (0 if isinstance(d, tuple) else 4), 0x10 | (idx | 8 if f[0] == "fifo" else 0)
            else:
                t, arg1, arg2 = 5, d, s | (ins["mop"] << 3)
        elif op == "irq":
            n = r(ins["num"])
            if not 0 <= n <= 7:
                raise PioAsmError("irq number must be >= 0 and <= 7")
            t, arg1, arg2 = 6, ins["mod"], n | (ins["irq_type"] << 3)
        else:
            v = r(ins["value"])
            if not 0 <= v <= 31:
                raise PioAsmError("'set' value must be >= 0 and <= 31")
            t, arg1, arg2 = 7, ins["dst"], v
        if p.side_set is not None:
            bits = r(p.side_set)
            side_max = (1 << bits) - 1
            bits += int(p.side_opt)
            if bits > 5:
                raise PioAsmError("too many side-set bits")
        else:
            bits, side_max = 0, 0
        delay = r(ins["delay"]) if "delay" in ins else 0
        if not 0 <= delay <= (1 << (5 - bits)) - 1:
            raise PioAsmError(f"instruction delay {delay} out of range")
        side = 0
        if "side" in ins:
            side = r(ins["side"])
            if not 0 <= side <= side_max:
                raise PioAsmError(f"side-set value {side} out of range")
            side <<= 5 - bits
            if p.side_opt:                      # true by default: also without .side_set (see above)
                side |= 0x10
        return (t << 13) | ((delay | side) << 8) | (arg1 << 5) | (arg2 & 31)


def list_programs(src):
    return _Asm(src).order


def assemble(src, program=None):
    """Assemble one `.program` from pioasm source text to 16-bit words."""
    a = _Asm(src)
    if program is None:
        if not a.order:
            raise PioAsmError("no program")
        program = a.order[0]
    if program not in a.progs:
        raise PioAsmError(f"no program {program!r}")
    q = a.progs[program]
    words = [a.encode(q, ins) for ins in q.instrs]
    wrap_target = q.wrap_target or 0
    if q.wrap_target is not None and wrap_target >= len(words):
        raise PioAsmError(".wrap_target cannot be placed after the last program instruction")
    has_side = q.side_set is not None
    p = PioProgram(program, words, wrap_target=wrap_target,
                   wrap=q.wrap if q.wrap is not None else max(len(words) - 1, 0),
                   side_bits=a.resolve(q.side_set, q) if has_side else 0, side_opt=has_side and q.side_opt,
                   side_pindirs=has_side and q.side_pindirs, labels=dict(q.labels))
    if q.origin is not None:
        p.origin, p.has_origin = a.resolve(q.origin, q), True
    p.used_gpio_ranges = q.used_gpio_ranges
    ver = q.pio_version if q.pio_version is not None else a.glob.pio_version
    p.pio_version = ver or 0
    p._asm = (a, q)
    for scope in (q, a.glob):
        for name in scope.symbols:
            if name not in p.defines:
                try:
                    p.defines[name] = a.resolve(("name", name), q)
                except PioAsmError:
                    pass                        # pioasm only resolves a symbol where it is used
    return p


def assemble_instr(text, prog):
    """Encode one instruction (e.g. a pio_sm_exec argument) in the side-set context of `prog`."""
    if prog.side_bits and not prog.side_opt and not re.search(r"\bside\b", text, re.I):
        text += " side 0"           # pio_encode_* leaves the side-set bits at 0
    lines = [ln for ln in _lex(text) if ln]
    if len(lines) != 1:
        raise PioAsmError(f"expected one instruction: {text!r}")
    a, q = getattr(prog, "_asm", (None, None))
    if a is None:
        a, q = _Asm(""), _AsmProg(prog.name)
        q.symbols = {k: (k in prog.labels, ("int", v)) for k, v in {**prog.defines, **prog.labels}.items()}
        if prog.side_bits or prog.side_opt:
            q.side_set, q.side_opt, q.side_pindirs = ("int", prog.side_bits), prog.side_opt, prog.side_pindirs
    ins = a._instruction(_Toks(lines[0]))
    if ins["op"] == "jmp":                      # a jmp target may be any address of the loaded program
        n = len(q.instrs)
        q.instrs.extend([None] * 32)
        try:
            return a.encode(q, ins)
        finally:
            del q.instrs[n:]
    return a.encode(q, ins)


# --------------------------------------------------------------------------------------------- execution
@dataclass
class SmConfig:
    clkdiv: int = 1
    in_base: int = 0
    out_base: int = 0
    out_count: int = 0
    set_base: int = 0
    set_count: int = 0
    sideset_base: int = 0
    jmp_pin: int = 0
    in_shift_right: bool = True
    out_shift_right: bool = True
    autopush: bool = False
    autopull: bool = False
    push_thresh: int = 32
    pull_thresh: int = 32
    status_sel: str = "tx"          # "tx" or "rx": STATUS = all-ones if that FIFO level < status_n
    status_n: int = 0
    fifo_join: str = ""             # "", "tx" or "rx"
    sm: int = 0                     # state machine number (for IRQ rel)
    entry: int = None               # initial PC (default: program origin)


def _rev(v):
    return int(f"{v & M32:032b}"[::-1], 2)


class StateMachine:
    def __init__(self, block, prog, cfg):
        self.b = block
        self.p = prog
        self.c = cfg
        self.pc = cfg.entry or 0
        self.wrap_target, self.wrap = prog.wrap_target, prog.wrap
        self.x = self.y = self.isr = self.osr = 0
        self.isr_cnt, self.osr_cnt = 0, 32
        self.delay = 0
        self.div_cnt = 0
        self.exec_pending = None
        self.irq_waiting = False
        self.enabled = True
        self.txf, self.rxf = [], []
        self.tx_depth = 8 if cfg.fifo_join == "tx" else 0 if cfg.fifo_join == "rx" else 4
        self.rx_depth = 8 if cfg.fifo_join == "rx" else 0 if cfg.fifo_join == "tx" else 4
        self.side_total = prog.side_bits + (1 if prog.side_opt else 0)
        self.retired = 0

    # ---- helpers
    def pin(self, i):
        return self.b.pin_in(i % 32)

    def read_pins(self, base, n):
        return sum(self.pin(base + i) << i for i in range(n))

    def _irq_idx(self, f):
        idx = f & 7
        if f & 0x10:
            idx = (idx & 4) | ((idx + self.c.sm) & 3)
        return idx

    def _next_pc(self):
        if self.pc == self.wrap:
            return self.wrap_target
        return (self.pc + 1) & 31

    def _bg_pull(self):
        c = self.c
        if c.autopull and self.osr_cnt >= c.pull_thresh and self.txf:
            self.osr, self.osr_cnt = self.txf.pop(0), 0

    def status(self):
        lvl = len(self.txf) if self.c.status_sel == "tx" else len(self.rxf)
        return M32 if lvl < self.c.status_n else 0

    # ---- one clock
    def clock(self):
        if not self.enabled:
            return
        self.div_cnt += 1
        if self.div_cnt < self.c.clkdiv:
            return
        self.div_cnt = 0
        if self.delay:
            self.delay -= 1
            self._bg_pull()
            return
        forced = self.exec_pending is not None
        word = self.exec_pending if forced else self.b.imem[self.pc]
        delay = self._side(word)
        res = self._execute(word)
        if res == "stall":
            self._bg_pull()        # a stalled cycle is a non-OUT cycle: an OUT on an empty OSR refills here
            return
        self.retired += 1
        target, new_exec, did_out = res
        if forced:
            self.exec_pending = None
        if target is not None:
            self.pc = target
        elif not forced:
            self.pc = self._next_pc()
        if new_exec is not None:
            self.exec_pending = new_exec
            self.delay = 0
        else:
            self.delay = delay
        if not did_out:
            self._bg_pull()

    def _side(self, word):
        """Apply the side-set of `word` (if any) and return its delay."""
        field5 = (word >> 8) & 31
        side_en = bool(self.p.side_bits) and (not self.p.side_opt or field5 & 0x10)
        if side_en:
            side = (field5 >> (5 - self.side_total)) & ((1 << self.p.side_bits) - 1)
            for i in range(self.p.side_bits):
                self.b.stage((self.c.sideset_base + i) % 32, (side >> i) & 1, self.p.side_pindirs,
                             (self.c.sm, 1))
        return field5 & ((1 << (5 - self.side_total)) - 1)

    def exec_now(self, word):
        """pio_sm_exec on a disabled SM: run `word` immediately. If it stalls it is latched and completes
        once the SM is enabled (returns False). Delay cycles of an instruction that completes here are
        considered elapsed while the SM is disabled."""
        b = self.b
        b._staged, b._irq_staged = {}, []
        self._side(word)
        res = self._execute(word)
        if res == "stall":
            self.exec_pending = word
        else:
            target, new_exec, _ = res
            if target is not None:
                self.pc = target
            if new_exec is not None:
                self.exec_pending = new_exec
        b._commit()
        return res != "stall"

    def _execute(self, w):
        """Return 'stall' or (jump_target|None, exec_word|None, executed_out)."""
        op = w >> 13
        c = self.c
        b = self.b
        if op == 0:                                    # JMP
            cond, addr = (w >> 5) & 7, w & 31
            if cond == 2:
                take, self.x = self.x != 0, (self.x - 1) & M32
            elif cond == 4:
                take, self.y = self.y != 0, (self.y - 1) & M32
            else:
                take = [True, self.x == 0, None, self.y == 0, None, self.x != self.y,
                        self.pin(c.jmp_pin) == 1, self.osr_cnt < c.pull_thresh][cond]
            return (addr if take else None, None, False)
        if op == 1:                                    # WAIT
            pol, src, idx = (w >> 7) & 1, (w >> 5) & 3, w & 31
            if src == 0:
                met = self.pin(idx) == pol
            elif src == 1:
                met = self.pin(c.in_base + idx) == pol
            elif src == 2:
                i = self._irq_idx(idx)
                met = b.irq[i] == pol
                if met and pol:
                    b.stage_irq(i, 0)
            else:                                      # JMPPIN (RP2350): JMP_PIN + index (0-3), mod 32
                met = self.pin(c.jmp_pin + (idx & 3)) == pol
            return (None, None, False) if met else "stall"
        if op == 2:                                    # IN
            src, n = (w >> 5) & 7, (w & 31) or 32
            mask = M32 if n == 32 else (1 << n) - 1
            data = {0: lambda: self.read_pins(c.in_base, n), 1: lambda: self.x, 2: lambda: self.y,
                    3: lambda: 0, 6: lambda: self.isr, 7: lambda: self.osr}[src]() & mask
            if n == 32:
                isr = data
            elif c.in_shift_right:
                isr = ((self.isr >> n) | (data << (32 - n))) & M32
            else:
                isr = ((self.isr << n) | data) & M32
            cnt = min(32, self.isr_cnt + n)
            if c.autopush and cnt >= c.push_thresh:
                if len(self.rxf) >= self.rx_depth:
                    return "stall"
                b.push_rx(self, isr)
                isr, cnt = 0, 0
            self.isr, self.isr_cnt = isr, cnt
            return (None, None, False)
        if op == 3:                                    # OUT
            dst, n = (w >> 5) & 7, (w & 31) or 32
            if c.autopull and self.osr_cnt >= c.pull_thresh:
                return "stall"
            mask = M32 if n == 32 else (1 << n) - 1
            if c.out_shift_right:
                data = self.osr & mask
                self.osr = (self.osr >> n) & M32 if n < 32 else 0
            else:
                data = (self.osr >> (32 - n)) & mask
                self.osr = (self.osr << n) & M32 if n < 32 else 0
            self.osr_cnt = min(32, self.osr_cnt + n)
            target = new_exec = None
            if dst == 0:
                b.stage_group(c.out_base, c.out_count, data, False, c.sm)
            elif dst == 1:
                self.x = data
            elif dst == 2:
                self.y = data
            elif dst == 4:
                b.stage_group(c.out_base, c.out_count, data, True, c.sm)
            elif dst == 5:
                target = data & 31
            elif dst == 6:
                self.isr, self.isr_cnt = data, n
            elif dst == 7:
                new_exec = data & 0xFFFF
            # refill in parallel with shifting out the last bits
            if c.autopull and self.osr_cnt >= c.pull_thresh and self.txf:
                self.osr, self.osr_cnt = self.txf.pop(0), 0
            return (target, new_exec, True)
        if op == 4:                                    # PUSH / PULL
            is_pull, cond, blk = (w >> 7) & 1, (w >> 6) & 1, (w >> 5) & 1
            if not is_pull:
                if cond and self.isr_cnt < c.push_thresh:
                    return (None, None, False)
                if len(self.rxf) >= self.rx_depth:
                    if blk:
                        return "stall"
                else:
                    b.push_rx(self, self.isr)
                self.isr, self.isr_cnt = 0, 0
                return (None, None, False)
            if cond and self.osr_cnt < c.pull_thresh:
                return (None, None, False)
            if c.autopull and self.osr_cnt == 0:
                return (None, None, False)         # PULL is a no-op on a full OSR when autopull is on
            if not self.txf:
                if blk:
                    return "stall"
                self.osr = self.x
            else:
                self.osr = self.txf.pop(0)
            self.osr_cnt = 0
            return (None, None, False)
        if op == 5:                                    # MOV
            dst, mop, src = (w >> 5) & 7, (w >> 3) & 3, w & 7
            v = {0: lambda: self.read_pins(c.in_base, 32), 1: lambda: self.x, 2: lambda: self.y,
                 3: lambda: 0, 5: self.status, 6: lambda: self.isr, 7: lambda: self.osr}[src]() & M32
            if mop == 1:
                v = ~v & M32
            elif mop == 2:
                v = _rev(v)
            target = new_exec = None
            if dst == 0:
                b.stage_group(c.out_base, c.out_count, v, False, c.sm)
            elif dst == 1:
                self.x = v
            elif dst == 2:
                self.y = v
            elif dst == 3:
                b.stage_group(c.out_base, c.out_count, v, True, c.sm)
            elif dst == 4:
                new_exec = v & 0xFFFF
            elif dst == 5:
                target = v & 31
            elif dst == 6:
                self.isr, self.isr_cnt = v, 0
            elif dst == 7:
                self.osr, self.osr_cnt = v, 0
            return (target, new_exec, False)
        if op == 6:                                    # IRQ
            clr, wait = (w >> 6) & 1, (w >> 5) & 1
            i = self._irq_idx(w & 31)
            if clr:
                b.stage_irq(i, 0)
                return (None, None, False)
            if not wait:
                b.stage_irq(i, 1)
                return (None, None, False)
            if not self.irq_waiting:
                b.stage_irq(i, 1)
                self.irq_waiting = True
                return "stall"
            if b.irq[i]:
                return "stall"
            self.irq_waiting = False
            return (None, None, False)
        # SET
        dst, data = (w >> 5) & 7, w & 31
        if dst == 0:
            b.stage_group(c.set_base, c.set_count, data, False, c.sm)
        elif dst == 1:
            self.x = data
        elif dst == 2:
            self.y = data
        elif dst == 4:
            b.stage_group(c.set_base, c.set_count, data, True, c.sm)
        return (None, None, False)


class PioBlock:
    """One PIO block: shared 32-word instruction memory, up to 4 SMs, 8 IRQ flags, 32 GPIOs."""

    def __init__(self, sync_bypass_mask=0):
        self.imem = [0] * 32
        self.next_free = 0
        self.sms = []
        self.irq = [0] * 8
        self.out_val = [0] * 32
        self.out_dir = [0] * 32
        self.pad_in = [0] * 32          # external pad levels set by the harness before each clock
        self._sync = [[0] * 32, [0] * 32]
        self.sync_bypass = sync_bypass_mask
        self.rx_log = []                # (cycle, sm, value) for every RX FIFO push
        self.now = 0
        self._push_req = {}
        self._pop_req = set()

    def load(self, prog):
        """pio_add_program: place at .origin if given, else at the next free address; JMP targets are
        relocated by the load offset (as the SDK does). Returns the offset."""
        off = prog.origin if prog.has_origin else self.next_free
        if off + len(prog.words) > 32:
            raise PioAsmError("instruction memory full")
        for i, wd in enumerate(prog.words):
            if wd >> 13 == 0:
                wd = (wd & ~31) | ((wd + off) & 31)
            self.imem[off + i] = wd
        self.next_free = max(self.next_free, off + len(prog.words))
        return off

    def add(self, prog, cfg, offset=None):
        """Add an SM running `prog` (loaded at `offset`, see load()); cfg.entry is program-relative."""
        if offset is None:
            offset = self.load(prog)
        cfg.entry = offset + (cfg.entry or 0)
        sm = StateMachine(self, prog, cfg)
        sm.wrap_target, sm.wrap = prog.wrap_target + offset, prog.wrap + offset
        self.sms.append(sm)
        return sm

    # ---- pins
    def pin_in(self, i):
        if (self.sync_bypass >> i) & 1:
            return self.pad_in[i]
        return self._sync[-1][i]

    def stage(self, pin, val, is_dir, prio):
        key = (pin, is_dir)
        cur = self._staged.get(key)
        if cur is None or prio >= cur[1]:
            self._staged[key] = (val, prio)

    def stage_group(self, base, count, value, is_dir, sm):
        for i in range(count):
            self.stage((base + i) % 32, (value >> i) & 1, is_dir, (sm, 0))

    def stage_irq(self, i, v):
        self._irq_staged.append((i, v))

    def push_rx(self, sm, v):
        sm.rxf.append(v)
        self.rx_log.append((self.now, self.sms.index(sm), v))

    # ---- host
    def host_push(self, smi, value):
        sm = self.sms[smi]
        if smi in self._push_req or len(sm.txf) >= sm.tx_depth:
            return False
        self._push_req[smi] = value & M32
        return True

    def host_pop(self, smi):
        sm = self.sms[smi]
        if smi in self._pop_req or not sm.rxf:
            return None
        self._pop_req.add(smi)
        return sm.rxf[0]

    def _commit(self):
        for (pin, is_dir), (v, _) in self._staged.items():
            (self.out_dir if is_dir else self.out_val)[pin] = v
        for i, v in self._irq_staged:
            self.irq[i] = v

    def clock(self):
        self._staged, self._irq_staged = {}, []
        for sm in self.sms:
            sm.clock()
        self._commit()
        for i in sorted(self._pop_req):
            self.sms[i].rxf.pop(0)
        for i, v in sorted(self._push_req.items()):
            self.sms[i].txf.append(v)
        self._pop_req, self._push_req = set(), {}
        self._sync = [list(self.pad_in), self._sync[0]]
        self.now += 1
