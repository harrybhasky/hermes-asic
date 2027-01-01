"""Independent RP2040 PIO reference interpreter (with its own pioasm subset assembler).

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
OPS = {"jmp": 0, "wait": 1, "in": 2, "out": 3, "push": 4, "pull": 4, "mov": 5, "irq": 6, "set": 7}
JMP_COND = {"": 0, "!x": 1, "x--": 2, "!y": 3, "y--": 4, "x!=y": 5, "pin": 6, "!osre": 7}
IN_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "isr": 6, "osr": 7}
OUT_DST = {"pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "pc": 5, "isr": 6, "exec": 7}
MOV_DST = {"pins": 0, "x": 1, "y": 2, "pindirs": 3, "exec": 4, "pc": 5, "isr": 6, "osr": 7}
MOV_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "status": 5, "isr": 6, "osr": 7}
SET_DST = {"pins": 0, "x": 1, "y": 2, "pindirs": 4}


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


def _strip(line):
    line = re.sub(r"//.*", "", line)
    return line.split(";", 1)[0].strip()


def _eval(expr, sym):
    expr = expr.strip()
    toks = re.findall(r"0x[0-9a-fA-F]+|0b[01]+|\d+|[A-Za-z_][A-Za-z0-9_]*|<<|>>|::|[-+*/()|&^~]", expr)
    if "".join(toks).replace(" ", "") != expr.replace(" ", ""):
        raise PioAsmError(f"bad expression {expr!r}")
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def atom():
        t = take()
        if t == "(":
            v = bop(0)
            take()
            return v
        if t == "-":
            return -atom()
        if t == "~":
            return ~atom() & M32
        if t == "::":
            v = atom() & M32
            return int(f"{v:032b}"[::-1], 2)
        if t[0].isdigit():
            return int(t, 0)
        if t in sym:
            return sym[t]
        raise PioAsmError(f"unknown symbol {t!r}")

    prec = {"|": 1, "^": 2, "&": 3, "<<": 4, ">>": 4, "+": 5, "-": 5, "*": 6, "/": 6}

    def bop(minp):
        v = atom()
        while peek() in prec and prec[peek()] >= minp:
            op = take()
            r = bop(prec[op] + 1)
            v = {"|": v | r, "^": v ^ r, "&": v & r, "<<": v << r, ">>": v >> r, "+": v + r, "-": v - r,
                 "*": v * r, "/": v // r}[op]
        return v

    v = bop(0)
    if pos[0] != len(toks):
        raise PioAsmError(f"trailing tokens in {expr!r}")
    return v


def list_programs(src):
    return re.findall(r"^\s*\.program\s+(\S+)", src, re.M)


def assemble(src, program=None):
    """Assemble one `.program` from pioasm source text to 16-bit words."""
    lines, in_block = [], False
    for raw in src.splitlines():
        s = raw.strip()
        if s.startswith("%") and "{" in s:
            in_block = True
            continue
        if in_block:
            if s.startswith("%}"):
                in_block = False
            continue
        lines.append(_strip(raw))
    # split into programs; global defines (before the first .program) apply to all
    glob, progs, cur = [], {}, None
    for s in lines:
        if s.startswith(".program"):
            cur = s.split()[1]
            progs[cur] = []
        elif cur is None:
            glob.append(s)
        else:
            progs[cur].append(s)
    if program is None:
        program = next(iter(progs))
    if program not in progs:
        raise PioAsmError(f"no program {program!r}")
    body = glob + progs[program]
    p = PioProgram(program, [])
    sym = {}
    # pass 1: defines, labels, side-set config
    pc, items = 0, []
    for s in body:
        if not s:
            continue
        low = s.lower()
        if low.startswith(".define"):
            parts = s.split(None, 1)[1].split()
            if parts[0].lower() == "public":
                parts = parts[1:]
            sym[parts[0]] = _eval(" ".join(parts[1:]), sym)
            continue
        m = re.match(r"^(?:public\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:(.*)$", s, re.I)
        if m and not low.startswith("."):
            sym[m.group(1)] = pc
            p.labels[m.group(1)] = pc
            s = m.group(2).strip()
            low = s.lower()
            if not s:
                continue
        if low.startswith("."):
            d = low.split()
            if d[0] == ".side_set":
                p.side_bits = _eval(s.split()[1], sym)
                p.side_opt = "opt" in d[2:]
                p.side_pindirs = "pindirs" in d[2:]
            elif d[0] == ".origin":
                p.origin = _eval(s.split(None, 1)[1], sym)
                p.has_origin = True
            elif d[0] == ".wrap_target":
                items.append(("wrap_target", pc))
            elif d[0] == ".wrap":
                items.append(("wrap", pc - 1))
            elif d[0] == ".word":
                items.append(("word", s.split(None, 1)[1]))
                pc += 1
            elif d[0] in (".pio_version", ".lang_opt", ".clock_div", ".fifo", ".mov_status", ".in", ".out",
                          ".set"):
                pass                       # configuration hints, handled by the harness
            else:
                raise PioAsmError(f"unknown directive {s}")
            continue
        items.append(("ins", s))
        pc += 1
    p.defines = dict(sym)
    p.wrap_target, p.wrap = 0, pc - 1
    for kind, val in items:
        if kind == "wrap_target":
            p.wrap_target = val
        elif kind == "wrap":
            p.wrap = val
        elif kind == "word":
            p.words.append(_eval(val, sym) & 0xFFFF)
        else:
            p.words.append(_encode(val, sym, p))
    if len(p.words) > 32:
        raise PioAsmError("program longer than 32 instructions")
    return p


def assemble_instr(text, prog):
    """Encode one instruction (e.g. a pio_sm_exec argument) in the side-set context of `prog`."""
    if prog.side_bits and not prog.side_opt and not re.search(r"\bside\b", text):
        text += " side 0"           # pio_encode_* leaves the side-set bits at 0
    return _encode(text, dict(prog.defines), prog)


def _encode(s, sym, p):
    # suffixes: `side <expr>` and `[<expr>]`, in either order
    delay, side = 0, None
    m = re.search(r"\[([^\]]*)\]", s)
    if m:
        delay = _eval(m.group(1), sym)
        s = (s[:m.start()] + " " + s[m.end():]).strip()
    m = re.search(r"\bside\b\s*(.+)$", s, re.I)
    if m:
        side = _eval(m.group(1), sym)
        s = s[:m.start()].strip()
    total = p.side_bits + (1 if p.side_opt else 0)
    if delay >= (1 << (5 - total)):
        raise PioAsmError(f"delay {delay} too large with {total} side-set bits")
    if side is None and p.side_bits and not p.side_opt:
        raise PioAsmError(f"side-set required: {s}")
    field5 = delay
    if side is not None:
        if side >= (1 << p.side_bits):
            raise PioAsmError("side-set value too large")
        field5 |= side << (5 - total)
        if p.side_opt:
            field5 |= 1 << 4
    op, _, rest = s.partition(" ")
    op = op.lower()
    rest = rest.strip()
    args = [a.strip() for a in rest.split(",")] if rest else []
    if op == "nop":
        return (5 << 13) | (field5 << 8) | (2 << 5) | 2           # mov y, y
    if op not in OPS:
        raise PioAsmError(f"unknown instruction {op}")
    hdr = (OPS[op] << 13) | (field5 << 8)
    if op == "jmp":
        words = rest.replace(",", " ").split()
        if len(words) == 1:
            cond, tgt = "", words[0]
        else:
            cond, tgt = words[0].lower(), words[1]
        return hdr | (JMP_COND[cond] << 5) | (_eval(tgt, sym) & 31)
    if op == "wait":
        w = rest.replace(",", " ").split()
        pol = 1
        if w[0][0].isdigit():
            pol = int(w[0])
            w = w[1:]
        src = w[0].lower()
        if src == "gpio":
            return hdr | (pol << 7) | (0 << 5) | (_eval(w[1], sym) & 31)
        if src == "pin":
            return hdr | (pol << 7) | (1 << 5) | (_eval(w[1], sym) & 31)
        if src == "irq":
            idx = _eval(w[1], sym)
            rel = 0x10 if len(w) > 2 and w[2].lower() == "rel" else 0
            return hdr | (pol << 7) | (2 << 5) | rel | (idx & 7)
        raise PioAsmError(f"unsupported wait source {src}")
    if op in ("in", "out"):
        tbl = IN_SRC if op == "in" else OUT_DST
        n = _eval(args[1], sym)
        return hdr | (tbl[args[0].lower()] << 5) | (n & 31)
    if op in ("push", "pull"):
        f = rest.lower().split()
        cond = ("iffull" if op == "push" else "ifempty") in f
        blk = "noblock" not in f
        return hdr | ((op == "pull") << 7) | (cond << 6) | (blk << 5)
    if op == "mov":
        dst, src = args[0].lower(), args[1].lower().replace(" ", "")
        mop = 0
        if src.startswith("!") or src.startswith("~"):
            mop, src = 1, src[1:]
        elif src.startswith("::"):
            mop, src = 2, src[2:]
        return hdr | (MOV_DST[dst] << 5) | (mop << 3) | MOV_SRC[src]
    if op == "irq":
        w = rest.split()
        mode = "set"
        if w[0].lower() in ("set", "nowait", "wait", "clear"):
            mode = w[0].lower()
            w = w[1:]
        idx = _eval(w[0], sym)
        rel = 0x10 if len(w) > 1 and w[1].lower() == "rel" else 0
        return hdr | ((mode == "clear") << 6) | ((mode == "wait") << 5) | rel | (idx & 7)
    if op == "set":
        return hdr | (SET_DST[args[0].lower()] << 5) | (_eval(args[1], sym) & 31)
    raise PioAsmError(op)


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
