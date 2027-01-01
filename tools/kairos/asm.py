"""Kairos assembler.

Syntax is close to RP2040 pioasm:

    .program uart_tx
    .side_set 1                 ; side-set width (add "pindirs" to drive directions)
    .side_base uo4
    .out_base  uo4 1
    .shift out right auto 32
    .clkdiv 434
    .wrap_target
        pull block      side 1      ; idle high while waiting
        set x, 7        side 0 [0]  ; start bit
    bit:
        out pins, 1
        jmp x--, bit
        nop             side 1      ; stop bit
    .wrap

Every instruction may end with `side N` and/or `[delay]`. Comments start with ';' or '//'.
Pin names: uio0-7 (0-7), uo0-7 (8-15), ui0-7 (16-23), v0-7 (24-31), or plain numbers.

Kept dependency-free (no yaml, no ast) so it can also run under MicroPython.
"""
from .isa_tables import SPEC

HDR = SPEC["header"]
INS = SPEC["instructions"]
ENUMS = {k: v["values"] for k, v in SPEC["enums"].items()}
CFGW = SPEC["engine_config"]
DEPTH = SPEC["imem_depth"]

PIN_GROUPS = {"uio": 0, "uo": 8, "ui": 16, "v": 24}

JMP_ALIASES = {
    "!x": "x_zero", "x--": "x_dec", "!y": "y_zero", "y--": "y_dec", "x!=y": "x_ne_y",
    "!osre": "osr_not_empty",
}
ALU_OPS = ("add", "sub", "and", "or", "xor", "shl", "shr", "cmp")


class AsmError(Exception):
    def __init__(self, msg, line=None, text=None):
        self.line = line
        self.text = text
        super().__init__(f"line {line}: {msg}" + (f"\n    {text}" if text else "") if line else msg)


def put(word, field, value, what="field"):
    width = field["msb"] - field["lsb"] + 1
    if value < 0 or value >= (1 << width):
        raise AsmError(f"{what} value {value} does not fit in {width} bits")
    return word | (value << field["lsb"])


def get(word, field):
    return (word >> field["lsb"]) & ((1 << (field["msb"] - field["lsb"] + 1)) - 1)


def encode(name, fields=None, side=None, delay=0):
    """Encode one instruction. `fields` maps operand field names to integers (enum names allowed)."""
    ins = INS[name]
    w = put(0, HDR["opcode"], ins["opcode"])
    if side is not None:
        w = put(w, HDR["side_en"], 1)
        w = put(w, HDR["side"], side, "side")
    w = put(w, HDR["delay"], delay, "delay")
    for fname, val in (fields or {}).items():
        f = ins["fields"][fname]
        if isinstance(val, str):
            val = ENUMS[f["enum"]][val]
        w = put(w, f, val, f"{name}.{fname}")
    return w


OPCODE_NAMES = {v["opcode"]: k for k, v in INS.items()}


def decode(word):
    """Return (name, fields, side_or_None, delay)."""
    name = OPCODE_NAMES.get(get(word, HDR["opcode"]))
    if name is None:
        raise ValueError(f"unknown opcode in 0x{word:08x}")
    fields = {f: get(word, spec) for f, spec in INS[name]["fields"].items()}
    side = get(word, HDR["side"]) if get(word, HDR["side_en"]) else None
    return name, fields, side, get(word, HDR["delay"])


# --------------------------------------------------------------------------- expressions
def _tokens(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c.isspace():
            i += 1
        elif s[i:i + 2] in ("<<", ">>"):
            out.append(s[i:i + 2]); i += 2
        elif c in "+-*/()|&^~":
            out.append(c); i += 1
        else:
            j = i
            while j < len(s) and (s[j].isalnum() or s[j] in "_."):
                j += 1
            if j == i:
                raise AsmError(f"bad character {c!r} in expression {s!r}")
            out.append(s[i:j]); i = j
    return out


def evaluate(expr, symbols):
    toks = _tokens(expr)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def atom():
        t = take()
        if t == "(":
            v = binop(0)
            if take() != ")":
                raise AsmError(f"missing ')' in {expr!r}")
            return v
        if t == "-":
            return -atom()
        if t == "~":
            return ~atom()
        if t[0].isdigit():
            return int(t, 0)
        v = pin_index(t, quiet=True)
        if v is not None:
            return v
        if t in symbols:
            return symbols[t]
        raise AsmError(f"unknown symbol {t!r}")

    prec = {"|": 1, "^": 2, "&": 3, "<<": 4, ">>": 4, "+": 5, "-": 5, "*": 6, "/": 6}

    def binop(minp):
        lhs = atom()
        while peek() in prec and prec[peek()] >= minp:
            op = take()
            rhs = binop(prec[op] + 1)
            lhs = {"|": lhs | rhs, "^": lhs ^ rhs, "&": lhs & rhs, "<<": lhs << rhs, ">>": lhs >> rhs,
                   "+": lhs + rhs, "-": lhs - rhs, "*": lhs * rhs, "/": lhs // rhs if rhs else 0}[op]
        return lhs

    if not toks:
        raise AsmError("empty expression")
    v = binop(0)
    if pos[0] != len(toks):
        raise AsmError(f"trailing tokens in {expr!r}")
    return v


def pin_index(tok, quiet=False):
    t = tok.lower()
    for g, base in PIN_GROUPS.items():
        if t.startswith(g) and t[len(g):].isdigit():
            n = int(t[len(g):])
            if n > 7:
                raise AsmError(f"pin {tok} out of range")
            return base + n
    if quiet:
        return None
    raise AsmError(f"not a pin name: {tok}")


# --------------------------------------------------------------------------- program
class Program:
    def __init__(self, name):
        self.name = name
        self.words = []
        self.listing = []      # (addr, word, source line)
        self.labels = {}
        self.cfg = {"cfg0": {}, "cfg1": {}, "cfg2": {}, "cfg3": {}}
        self.line_cfg = []     # not used by hardware, kept for documentation
        self.wrap_bottom = 0
        self.wrap_top = None

    def config_words(self):
        """Return the four 32-bit engine configuration words."""
        out = {}
        c1 = dict(self.cfg["cfg1"])
        c1.setdefault("wrap_bottom", self.wrap_bottom)
        c1.setdefault("wrap_top", self.wrap_top if self.wrap_top is not None else max(len(self.words) - 1, 0))
        c1.setdefault("enable", 1)
        merged = dict(self.cfg)
        merged["cfg1"] = c1
        for cname, fields in CFGW.items():
            w = 0
            for fname, val in merged[cname].items():
                w = put(w, fields[fname], val, f"{cname}.{fname}")
            out[cname] = w
        return out

    def to_hex(self):
        return "".join(f"{w:08x}\n" for w in self.words)

    def to_dict(self):
        return {"name": self.name, "words": list(self.words), "config": self.config_words(),
                "labels": dict(self.labels)}

    def format_listing(self):
        return "\n".join(f"{a:02x}: {w:08x}    {src}" for a, w, src in self.listing)


def _split_suffix(text):
    """Strip trailing `side N` and `[delay]`. Returns (body, side_expr, delay_expr)."""
    delay = None
    body = text.rstrip()
    if body.endswith("]"):
        i = body.rfind("[")
        if i < 0:
            raise AsmError("unbalanced ']'")
        delay = body[i + 1:-1].strip()
        body = body[:i].rstrip()
    side = None
    low = body.lower()
    i = low.rfind(" side ")
    if i >= 0:
        side = body[i + 6:].strip()
        body = body[:i].rstrip()
    return body, side, delay


def _args(s):
    return [a.strip() for a in s.split(",")] if s.strip() else []


def assemble(source, name="program"):
    """Assemble source text and return a Program."""
    lines = source.splitlines()
    # line encodings as named constants (enc_nrz, enc_nrzi, enc_manchester, enc_manchester_inv), so a .define
    # can pick one without hard-coding its number
    symbols = {f"enc_{k}": v for k, v in ENUMS["enc_mode"].items()}
    # MOV STATUS bit masks (status_tx_empty, status_line_busy, ...) for `and x, status_<name>`
    symbols.update({f"status_{k}": 1 << v["bit"] for k, v in SPEC["status_bits"].items()})
    prog = Program(name)

    # pass 1: labels and defines, count words
    pc = 0
    cleaned = []
    for n, raw in enumerate(lines, 1):
        text = raw
        for c in (";", "//"):
            k = text.find(c)
            if k >= 0:
                text = text[:k]
        text = text.strip()
        if not text:
            continue
        while ":" in text.split()[0] if text else False:
            lab, _, text = text.partition(":")
            lab = lab.strip()
            if not lab.replace("_", "").isalnum() or lab[0].isdigit():
                raise AsmError(f"bad label {lab!r}", n, raw)
            if lab in prog.labels or lab in symbols:
                raise AsmError(f"duplicate label {lab!r}", n, raw)
            prog.labels[lab] = pc
            symbols[lab] = pc
            text = text.strip()
        if not text:
            continue
        cleaned.append((n, raw, text))
        if text.startswith("."):
            parts = text.split(None, 2)
            if parts[0] == ".define":
                if len(parts) < 3:
                    raise AsmError(".define needs a name and a value", n, raw)
                symbols[parts[1]] = evaluate(parts[2], symbols)
            elif parts[0] == ".word":
                pc += 1
            continue
        pc += _word_count(text)

    if pc > DEPTH:
        raise AsmError(f"program has {pc} words; the engine holds {DEPTH}")

    # pass 2: encode
    for n, raw, text in cleaned:
        try:
            if text.startswith("."):
                _directive(prog, text, symbols, n)
            else:
                for w in _instruction(text, symbols, prog):
                    prog.listing.append((len(prog.words), w, raw.strip()))
                    prog.words.append(w)
        except AsmError as e:
            if e.line is None:
                raise AsmError(str(e), n, raw) from None
            raise
    if prog.wrap_top is None and prog.words:
        prog.wrap_top = len(prog.words) - 1
    return prog


def _word_count(text):
    op = text.split(None, 1)[0].lower()
    if op == "cfg":
        rest = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""
        field = rest.split(",")[0].strip().lower()
        return {"crc_poly": 3, "bit_period": 2}.get(field, 1)
    return 1


def _directive(prog, text, sym, n):
    parts = text.split()
    d, args = parts[0].lower(), parts[1:]
    c0, c1, c2, c3 = (prog.cfg[k] for k in ("cfg0", "cfg1", "cfg2", "cfg3"))

    def ev(s):
        return evaluate(s, sym)

    if d == ".program":
        prog.name = args[0] if args else prog.name
    elif d in (".define",):
        pass
    elif d == ".word":
        w = ev(" ".join(args)) & 0xFFFFFFFF
        prog.listing.append((len(prog.words), w, text))
        prog.words.append(w)
    elif d == ".side_set":
        c0["side_count"] = ev(args[0])
        if not 0 <= c0["side_count"] <= 4:
            raise AsmError("side_set width must be 0-4")
        c0["side_pindir"] = 1 if "pindirs" in [a.lower() for a in args[1:]] else 0
    elif d == ".side_base":
        c0["side_base"] = ev(args[0])
    elif d == ".in_base":
        c0["in_base"] = ev(args[0])
    elif d == ".out_base":
        c0["out_base"] = ev(args[0])
        c0["out_count"] = ev(args[1]) if len(args) > 1 else 1
    elif d == ".set_base":
        c0["set_base"] = ev(args[0])
        c0["set_count"] = ev(args[1]) if len(args) > 1 else 1
    elif d == ".line_in":
        c3["line_in"] = ev(args[0])
    elif d == ".line_out":
        c3["line_out"] = ev(args[0])
    elif d == ".line_comp":                       # differential output: complement of line_out on this pin
        c3["line_comp"] = ev(args[0])
        c3["line_comp_en"] = 1
    elif d == ".clkdiv":
        c2["clkdiv"] = ev(args[0])
    elif d == ".od":
        mask = c2.get("od_mask", 0)
        for a in " ".join(args).split(","):
            p = ev(a.strip())                     # pin name or .define symbol
            if p > 7:
                raise AsmError("open-drain is only available on uio pins")
            mask |= 1 << p
        c2["od_mask"] = mask
    elif d == ".shift":
        if len(args) < 2 or args[0] not in ("in", "out") or args[1] not in ("left", "right"):
            raise AsmError(".shift in|out left|right [auto] [threshold]")
        rest = args[2:]
        auto = 1 if rest and rest[0] == "auto" else 0
        if auto:
            rest = rest[1:]
        thresh = ev(rest[0]) if rest else 32
        if not 1 <= thresh <= 32:
            raise AsmError("shift threshold must be 1-32")
        if args[0] == "in":
            c1["in_shift_right"] = int(args[1] == "right")
            c1["autopush"] = auto
            c1["push_thresh"] = thresh & 31
        else:
            c1["out_shift_right"] = int(args[1] == "right")
            c1["autopull"] = auto
            c1["pull_thresh"] = thresh & 31
    elif d == ".wrap_target":
        prog.wrap_bottom = len(prog.words)
    elif d == ".wrap":
        if not prog.words:
            raise AsmError(".wrap before any instruction")
        prog.wrap_top = len(prog.words) - 1
    else:
        raise AsmError(f"unknown directive {d}")


def _instruction(text, sym, prog):
    body, side_e, delay_e = _split_suffix(text)
    side = evaluate(side_e, sym) if side_e is not None else None
    delay = evaluate(delay_e, sym) if delay_e is not None else 0
    parts = body.split(None, 1)
    op = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""
    a = _args(rest)

    def ev(s):
        return evaluate(s, sym)

    def one(name, fields=None):
        return [encode(name, fields, side, delay)]

    if op == "nop":
        return one("mov", {"dst": "y", "op": "none", "src": "y"})
    if op == "jmp":
        if len(a) == 1:
            return one("jmp", {"cond": "always", "addr": ev(a[0])})
        cond = a[0].lower()
        idx = 0
        if cond.startswith("pin ") or cond.startswith("!pin "):
            neg = cond.startswith("!")
            idx = ev(a[0].split()[1])             # pin name, number or .define symbol
            cond = "npin" if neg else "pin"
        cond = JMP_ALIASES.get(cond, cond)
        if cond not in ENUMS["jmp_cond"]:
            raise AsmError(f"unknown jmp condition {a[0]!r}")
        return one("jmp", {"cond": cond, "idx": idx, "addr": ev(a[1])})
    if op == "call":
        return one("call", {"addr": ev(a[0])})
    if op == "ret":
        return one("ret")
    if op == "waitt":
        return one("waitt")
    if op == "brk":
        return one("brk")
    if op == "wait":
        words = rest.replace(",", " ").split()
        to = 0
        if words and words[-1].lower() == "timeout":
            to, words = 1, words[:-1]
        kind = words[0].lower()
        if kind == "irq":
            pol = ev(words[2]) if len(words) > 2 else 1
            return one("wait", {"src": "irq", "pol": pol, "idx": ev(words[1]), "to": to})
        if kind == "level":                    # wait level <pin> <0|1|expression>: polarity from a .define
            return one("wait", {"src": "level", "pol": ev(words[2]) & 1, "idx": ev(words[1]), "to": to})
        src, pol = {"high": ("level", 1), "low": ("level", 0), "rise": ("rise", 0),
                    "fall": ("fall", 0), "edge": ("edge", 0)}.get(kind, (None, None))
        if src is None:
            raise AsmError("wait high|low|rise|fall|edge <pin> | wait level <pin> <pol> | wait irq <n> [pol] [timeout]")
        return one("wait", {"src": src, "pol": pol, "idx": ev(words[1]), "to": to})
    if op in ("in", "out"):
        if len(a) != 2:
            raise AsmError(f"{op} needs <src/dst>, <count>")
        cnt = ev(a[1])
        if not 1 <= cnt <= 32:
            raise AsmError("bit count must be 1-32")
        key = "src" if op == "in" else "dst"
        return one(op, {key: a[0].lower(), "count": cnt & 31})
    if op in ("push", "pull"):
        flags = [w.lower() for w in rest.split()]
        cond = "iffull" if op == "push" else "ifempty"
        unknown = set(flags) - {cond, "block", "noblock"}
        if unknown:
            raise AsmError(f"unknown {op} option {unknown.pop()!r}")
        return one(op, {cond: int(cond in flags), "block": int("noblock" not in flags)})
    if op == "mov":
        if len(a) != 2:
            raise AsmError("mov needs <dst>, <src>")
        src, mop = a[1].lower(), "none"
        if src.startswith("~") or src.startswith("!"):
            src, mop = src[1:].strip(), "invert"
        elif src.startswith("::"):
            src, mop = src[2:].strip(), "reverse"
        return one("mov", {"dst": a[0].lower(), "op": mop, "src": src})
    if op == "set":
        return one("set", {"dst": a[0].lower(), "imm": ev(a[1])})
    if op in ALU_OPS:
        if len(a) != 2 or a[0].lower() not in ("x", "y"):
            raise AsmError(f"{op} needs x|y, <reg or immediate>")
        dst = 0 if a[0].lower() == "x" else 1
        if a[1].lower() in ENUMS["alu_reg"]:
            return one("alu", {"aop": op, "dst": dst, "src": a[1].lower()})
        return one("alui", {"aop": op, "dst": dst, "imm": ev(a[1])})
    if op == "irq":
        words = rest.split()
        mode = words[0].lower() if len(words) > 1 else "set"
        mode = {"wait": "setwait", "clr": "clear"}.get(mode, mode)
        return one("irq", {"mode": mode, "idx": ev(words[-1])})
    if op == "cfg":
        if len(a) != 2:
            raise AsmError("cfg needs <field>, <value>")
        field = a[0].lower()
        if field == "enc_mode" and a[1].lower() in ENUMS["enc_mode"]:
            return one("cfg", {"field": field, "value": ENUMS["enc_mode"][a[1].lower()]})
        value = ev(a[1])
        if field in ("crc_poly", "bit_period"):
            if side is not None or delay:
                raise AsmError(f"cfg {field} expands to several words; side/delay not allowed")
            parts = ([("crc_poly_lo", 0), ("crc_poly_mid", 12), ("crc_poly_hi", 24)] if field == "crc_poly"
                     else [("bit_period_lo", 0), ("bit_period_hi", 12)])
            return [encode("cfg", {"field": f, "value": (value >> sh) & 0xFFF}) for f, sh in parts]
        if field not in ENUMS["line_field"]:
            raise AsmError(f"unknown cfg field {field!r}")
        return one("cfg", {"field": field, "value": value})
    raise AsmError(f"unknown instruction {op!r}")
