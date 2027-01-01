"""Propose the C-side setup (pins, shifts, autopull, start label...) for a .pio program.

A .pio file only holds instructions, so this reads what it can from the `% c-sdk` block and from which pin groups
the program uses, and picks Kairos pins. It is a starting point for the form, not part of the translation:
every choice ends up in the setup box, and anything it could not work out is listed in `notes`.
"""
import ast
import operator
import re

import pio2kairos
from pio2kairos import PIN_NAMES, SmSetup

UIO, UO, UI = list(range(0, 8)), [8, 9, 10, 11, 13, 14, 15], [16, 17, 18, 20, 21, 22, 23]   # no loader UART pins
DEFAULT_BITS = 8            # value assumed for C variables such as n_bits
WORDS = [0x55A30FF0, 0x12345678, 0xC3A55A3C]
BYTES = [0x55, 0xA3, 0x0F]


# ------------------------------------------------------------------------------------ reading the C block
def _c_block(source, program):
    """(init code, whole block) of the c-sdk block that follows `program`; sibling programs may share one."""
    parts = re.split(r"^\s*\.program\s+(\S+).*$", source, flags=re.M)
    names, bodies = parts[1::2], parts[2::2]
    for body in bodies[names.index(program):]:
        blocks = re.findall(r"^%\s*c-sdk\s*\{(.*?)^%\}", body, re.M | re.S)
        if blocks:
            code = re.sub(r"/\*.*?\*/|//[^\n]*", "", "\n".join(blocks), flags=re.S)
            # keep only functions that build an SM config, and prefer the ones that name this program
            fns = [f for f in re.split(r"^\}", code, flags=re.M) if "sm_config_set_" in f or "pio_sm_init" in f]
            own = [f for f in fns if re.search(rf"\b{re.escape(program)}_program_get_default_config\b", f)]
            return "\n".join(own or fns), code
    return "", ""


def _calls(code, name):
    """Argument lists of every call to a function whose name matches `name`."""
    for m in re.finditer(rf"\b(?:{name})\s*\(", code):
        depth, args, cur = 1, [], ""
        for ch in code[m.end():]:
            depth += (ch == "(") - (ch == ")")
            if depth == 0:
                break
            if ch == "," and depth == 1:
                args.append(cur.strip())
                cur = ""
            else:
                cur += ch
        yield args + [cur.strip()]


def _inline_locals(code):
    """Replace variables that are assigned once from a literal or a pin mask by their value."""
    for name, value in re.findall(r"^\s*(?:const\s+)?\w+\s+(\w+)\s*=\s*(\d+|[^;]*<<[^;]*);", code, re.M):
        if len(re.findall(rf"\b{name}\s*=[^=]", code)) == 1:
            code = re.sub(rf"\b{name}\b(?!\s*=[^=])", value if value.isdigit() else f"({value})", code)
    return code


def _number(text, notes, what):
    """An integer C argument; for `a ? 32 : 24` the last literal, for a variable DEFAULT_BITS."""
    nums = re.findall(r"\b\d+\b", text)
    if re.fullmatch(r"\d+", text):
        return int(text)
    v = int(nums[-1]) if nums and "?" in text else DEFAULT_BITS
    notes.append(f"{what} is `{text}` in the C code; assumed {v}")
    return v


def _bool(text, default, notes, what):
    if text in ("true", "1"):
        return True
    if text in ("false", "0"):
        return False
    notes.append(f"{what} is `{text}` in the C code; assumed {str(default).lower()}")
    return default


# ------------------------------------------------------------------------------------ what the program uses
def _usage(ps):
    """Pin count per group as far as the instructions show it, and which groups switch direction."""
    n = {"out": 0, "set": 0, "side": ps.side_bits, "in": 0, "jmp": 0}
    bidir = {"side"} if ps.side_bits and ps.side_pindirs else set()
    fifo = {"tx": False, "rx": False}

    def ev(e, default):
        try:
            return pio2kairos._expr(e, ps._sym)
        except (pio2kairos.PioSyntaxError, IndexError, ValueError, ZeroDivisionError):
            return default
    for i in ps.instrs:
        a = [x.strip() for x in i.args.lower().split(",")]
        raw = [x.strip() for x in i.args.split(",")]
        if i.op == "out":
            fifo["tx"] = True
            if a[0] in ("pins", "pindirs"):
                n["out"] = max(n["out"], min(ev(raw[1], 1), 8))
        elif i.op == "mov":
            if a[0] in ("pins", "pindirs"):
                n["out"] = max(n["out"], 1)
            if len(a) > 1 and a[1].lstrip("~!: ") == "pins":
                n["in"] = max(n["in"], 1)
        elif i.op == "set" and a[0] in ("pins", "pindirs"):
            n["set"] = max(n["set"], 1, ev(raw[1], 1).bit_length())
        elif i.op == "in" and a[0] == "pins":
            n["in"] = max(n["in"], min(ev(raw[1], 1), 8))
        elif i.op == "wait":
            m = re.match(r"(?:[01]\s+)?pin\b[\s,]*(.+)", i.args, re.I)
            if m:
                n["in"] = max(n["in"], ev(m.group(1), 0) + 1)
            if "jmppin" in a[0]:
                n["jmp"] = 1
        elif i.op == "jmp" and re.match(r"pin\b", a[0]):
            n["jmp"] = 1
        elif i.op == "pull":
            fifo["tx"] = True
        if i.op in ("out", "mov") and a[0] == "exec":
            n["set"] = max(n["set"], 1)      # exec'd instructions may SET (i2c); dropped if the C code has no group
        if i.op in ("out", "mov", "set") and a[0] == "pindirs":
            bidir.add("set" if i.op == "set" else "out")
    return n, bidir, fifo


# ------------------------------------------------------------------------------------ pins
def _take(pool, n):
    """First run of n consecutive free pins in pool, or None."""
    for i in range(len(pool) - n + 1):
        run = pool[i:i + n]
        if run[-1] - run[0] == n - 1:
            del pool[i:i + n]
            return run[0]
    return None


def _place(groups, bidir, uio_names, notes):
    """groups: group -> (C variable, offset, count). Returns variable -> first Kairos pin."""
    width, drives, reads = {}, set(), set()
    for g, (var, off, n) in groups.items():
        width[var] = max(width.get(var, 0), off + n)
        (reads if g in ("in", "jmp") else drives).add(var)
    both = (drives & reads) | {groups[g][0] for g in bidir if g in groups} | (uio_names & set(width))
    uio, uo, ui, base = list(UIO), list(UO), list(UI), {}
    for var in sorted(width, key=lambda v: v not in both):       # pins that must be uio first
        pools = [uio] if var in both else [uo, uio] if var in drives else [ui, uio]
        for pool in pools:
            base[var] = _take(pool, width[var])
            if base[var] is not None:
                break
        else:
            base[var] = (UIO if var in both else UO if var in drives else UI)[0]
            notes.append(f"no free run of {width[var]} Kairos pins for `{var}`; it shares "
                         f"{PIN_NAMES[base[var]]} with another group")
    return base


_C_OPS = {ast.BitOr: operator.or_, ast.BitAnd: operator.and_, ast.BitXor: operator.xor, ast.Add: operator.add,
          ast.Sub: operator.sub, ast.Mult: operator.mul, ast.LShift: operator.lshift, ast.RShift: operator.rshift}


def _c_int(text, names):
    """Evaluate a C integer expression such as `(1ull << pin_sck) | (1ull << pin_mosi)`; None if it is not one."""
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return n.value
        if isinstance(n, ast.Name):
            return names[n.id]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.Invert, ast.USub)):
            return ~ev(n.operand) if isinstance(n.op, ast.Invert) else -ev(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in _C_OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, (ast.LShift, ast.RShift)) and not 0 <= b < 64:
                raise ValueError("shift")
            return _C_OPS[type(n.op)](a, b)
        raise ValueError("not an integer expression")
    try:
        return ev(ast.parse(re.sub(r"\b(0[xX][0-9a-fA-F]+?|\d+)[uUlL]+\b", r"\1", text.strip()), mode="eval").body)
    except (SyntaxError, KeyError, ValueError):
        return None


def _bits(mask):
    return [p for p in range(32) if (mask >> p) & 1]


# ------------------------------------------------------------------------------------ pio_sm_exec
def _exec_text(arg, notes):
    """pioasm text for one pio_sm_exec argument, '' for a jump to an offset, None if not recognised."""
    if "pio_encode_" not in arg:
        return ""
    delay = next((f" [{a[0]}]" for a in _calls(arg, "pio_encode_delay")), "")

    def reg(s):
        return s.replace("pio_", "")
    for a in _calls(arg, "pio_encode_set"):
        v = re.sub(r"\b[a-zA-Z_]\w*\b", str(DEFAULT_BITS), a[1])
        if v != a[1]:
            notes.append(f"`{a[1]}` in pio_sm_exec(set {reg(a[0])}): assumed {v}")
        n = _c_int(v, {})
        return None if n is None else f"set {reg(a[0])}, {n & 31}{delay}"
    for a in _calls(arg, "pio_encode_pull"):
        return "pull" + (" ifempty" if a[0] == "true" else "") + (" block" if a[1] == "true" else " noblock") + delay
    for a in _calls(arg, "pio_encode_out"):
        return f"out {reg(a[0])}, {a[1]}{delay}" if a[1].isdigit() else None
    for a in _calls(arg, "pio_encode_mov_not"):
        return f"mov {reg(a[0])}, ~{reg(a[1])}{delay}"
    for a in _calls(arg, "pio_encode_mov"):
        return f"mov {reg(a[0])}, {reg(a[1])}{delay}"
    for a in _calls(arg, "pio_encode_wait_pin"):
        pol = {"true": "1", "false": "0"}.get(a[0], a[0])
        return f"wait {pol} pin {a[1]}{delay}" if pol in "01" and a[1].isdigit() else None
    return None


# ------------------------------------------------------------------------------------ the guess
def guess(source, program):
    """Return {setup, pre, tx, cycles, stimulus, notes} for the page's form."""
    from playground import setup_to_json
    ps = pio2kairos.parse(source, program)
    (code, block), notes = _c_block(source, program), []
    code = _inline_locals(code)
    use, bidir, fifo = _usage(ps)
    s = SmSetup()
    if not code:
        notes.append("no usable c-sdk block for this program: shift direction, autopull/autopush and thresholds "
                     "are PIO defaults, check them")

    # shifts and thresholds: c-sdk calls, or the PIO v1 directives
    for a in _calls(code, "sm_config_set_out_shift"):
        s.out_shift_right = _bool(a[1], True, notes, "OUT shift direction")
        s.autopull = _bool(a[2], False, notes, "autopull")
        s.pull_thresh = _number(a[3], notes, "pull threshold")
    for a in _calls(code, "sm_config_set_in_shift"):
        s.in_shift_right = _bool(a[1], True, notes, "IN shift direction")
        s.autopush = _bool(a[2], False, notes, "autopush")
        s.push_thresh = _number(a[3], notes, "push threshold")
    for a in _calls(code, "sm_config_set_fifo_join"):
        s.fifo_join = {"PIO_FIFO_JOIN_TX": "tx", "PIO_FIFO_JOIN_RX": "rx"}.get(a[1], "")
    for d, right, auto, th in (("out", "out_shift_right", "autopull", "pull_thresh"),
                               ("in", "in_shift_right", "autopush", "push_thresh")):
        t = ps.v1_shift.get(d)
        if t:
            nums = [int(x) for x in t if x.isdigit()]
            setattr(s, right, "left" not in t)
            setattr(s, auto, "auto" in t)
            setattr(s, th, nums[1] if len(nums) > 1 else 32)
            use[d] = max(use[d], min(nums[0], 8)) if nums and use[d] else use[d]
    if ps.v1_shift.get("fifo", [""])[0] in ("tx", "rx"):
        s.fifo_join = ps.v1_shift["fifo"][0]
    if ps.clock_div:
        s.clkdiv = ps.clock_div
    elif any(True for _ in _calls(code, "sm_config_set_clkdiv")):
        notes.append("the C code sets a clock divider; the simulation runs undivided (clkdiv 1)")

    # pin groups: same C variable = same pin
    groups, counts = {}, {}
    for g, fn in (("out", "out_pins|sm_config_set_out_pin_base"), ("set", "set_pins|sm_config_set_set_pin_base"),
                  ("side", "sideset_pins|sm_config_set_sideset_pin_base"),
                  ("in", "in_pins|sm_config_set_in_pin_base"), ("jmp", "jmp_pin")):
        if not use[g] or (g == "set" and not any(i.op == "set" for i in ps.instrs)
                          and not any(_calls(code, "sm_config_set_" + fn))):
            use[g] = 0
            continue
        expr = g
        calls = list(_calls(code, "sm_config_set_" + fn))
        if not calls:       # pin helpers that take (pio, sm, pin[, count]) instead of a config
            calls = [a[1:] for a in _calls(block, "pio_sm_set_" + fn.split("|")[0])][:1]
        for a in calls:
            expr = re.sub(r"\s+", "", a[1])
            if g in ("out", "set") and len(a) > 2:
                use[g] = min(int(a[2]), 16) if a[2].isdigit() else max(use[g], 1)
                if not a[2].isdigit():
                    notes.append(f"{g.upper()} pin count is `{a[2]}` in the C code; assumed {use[g]}")
        if g == "jmp" and expr == "jmp" and "in" in groups:
            groups[g] = (groups["in"][0], groups["in"][1], 1)       # JMP pin not given: same as the first IN pin
            continue
        m = re.fullmatch(r"(.+)\+(\d+)", expr)
        groups[g] = (m.group(1), int(m.group(2)), use[g]) if m else (expr, 0, use[g])
    for a, b, k in re.findall(r"(\w+)\s*==\s*(\w+)\s*\+\s*(\d+)", code):        # hard_assert(pin_scl == pin_sda + 1)
        groups = {g: (b, off + int(k), n) if v == a else (v, off, n) for g, (v, off, n) in groups.items()}
    inverted = {k: [a[0] for a in _calls(block, fn) if len(a) > 1 and a[1] == "GPIO_OVERRIDE_INVERT"]
                for k, fn in (("oe_inverted", "gpio_set_oeover"), ("out_inverted", "gpio_set_outover"),
                              ("in_inverted", "gpio_set_inover"))}
    for a in _calls(block, "gpio_set_(?:oe|out|in)over"):
        if len(a) > 1 and "?" in a[1]:
            notes.append(f"`{a[0]}` may be inverted ({a[1]}); assumed not inverted")
    base = _place(groups, bidir, set(inverted["oe_inverted"]), notes)
    pin = {g: base[v] + off for g, (v, off, n) in groups.items()}
    if "out" in pin:
        s.out_base, s.out_count = pin["out"], use["out"]
    if "set" in pin:
        s.set_base, s.set_count = pin["set"], min(use["set"], 5)
    s.sideset_base, s.in_base, s.jmp_pin = pin.get("side"), pin.get("in"), pin.get("jmp")
    cvars = {v: p for v, p in base.items() if re.fullmatch(r"\w+", v)}
    for a, b, k in re.findall(r"(\w+)\s*==\s*(\w+)\s*\+\s*(\d+)", code):
        if b in cvars:
            cvars[a] = cvars[b] + int(k)
    for k, names in inverted.items():
        setattr(s, k, sorted({cvars[n] for n in names if n in cvars}))

    # initial levels and directions, synchronizer bypass
    driven = {pin[g] + i for g in ("out", "set", "side") if g in pin for i in range(use[g])}
    for a in _calls(code, "pio_sm_set_pins_with_mask(?:64)?"):
        val, mask = _c_int(a[2], cvars), _c_int(a[3], cvars)
        if val is None or mask is None:
            notes.append(f"initial pin levels `{a[2]}` not understood; pins start low")
            continue
        s.init_pins = {p: 1 for p in _bits(val & mask) if p in driven}
    s.init_dirs = {p: 1 for p in sorted(driven) if p < 8} if not bidir and not s.oe_inverted else {}
    for a in _calls(code, "pio_set_input_sync_bypass_with_mask(?:64)?"):
        s.sync_bypass = _bits((_c_int(a[1], cvars) or 0) & 0xFFFFFFFF)

    # start address and instructions forced before enabling
    for label in re.findall(rf"\b{re.escape(program)}_offset_(\w+)", code):
        if label in ps.labels:
            s.entry = label
    for a in _calls(code, "pio_sm_init"):
        m = re.fullmatch(r"\w+\s*\+\s*(\d+)", a[2]) if len(a) > 2 else None
        if m:
            s.entry = int(m.group(1)) + (ps.origin or 0)
    for a in _calls(code, "pio_sm_exec(?:_wait_blocking)?"):
        text = _exec_text(a[2], notes) if len(a) > 2 else None
        if text:
            s.init.append(text)
        elif text is None:
            notes.append(f"pio_sm_exec({', '.join(a[2:])}) not understood; add it to `init` by hand if it matters")

    # stimulus
    tx = []
    if fifo["tx"]:
        if s.out_shift_right:
            tx = [w >> (32 - s.pull_thresh) for w in WORDS] if s.autopull else list(BYTES)
        else:
            keep = s.pull_thresh if s.autopull else 8
            tx = [(w >> (32 - keep)) << (32 - keep) for w in WORDS]
    lines, seen = [], set()
    for g in ("in", "jmp"):
        for p in range(pin[g], pin[g] + use[g]) if g in pin else ():
            if p in seen or p in driven and p >= 8:
                continue
            seen.add(p)
            shared = p in driven
            lines.append(f"{PIN_NAMES[p]}: " + ("pullup" if shared else f"random {7 + 2 * len(seen)}"))
    return {"setup": setup_to_json(s), "pre": [], "tx": tx, "cycles": 600, "stimulus": "\n".join(lines),
            "notes": notes}
