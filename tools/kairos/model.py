"""Cycle-accurate golden model of the Kairos engines.

This model *is* the behavioural specification: the RTL must match it cycle for cycle (lockstep tests).
It models the chip as seen from the tt_um pins, without the loader: programs and config are poked
directly with Chip.load(). Rules that the RTL has to follow are marked [RULE].

[RULE] Inputs pass through a 2-flop synchronizer: an external change at clock k is visible to engines
       at clock k+2.
[RULE] All state updates in a clock use values from the start of that clock. Pin outputs, IRQ flags
       and FIFO pushes from other engines become visible on the next clock.
[RULE] Inside an engine, the instruction sees the line unit as it was at the start of the clock
       (TX room/busy, RX bits, CRC). Bits pushed by OUT LINE can be sent from the next clock, bits
       decoded this clock can be read by IN LINE from the next clock, and CFG writes take effect
       from the next clock. If MOV CRC and a line CRC update hit the same clock, the MOV wins.
[RULE] FIFOs are judged at the start of the clock and change at its end: a push (host or peer) is
       accepted if count_at_start + earlier accepted pushes this clock < 4 (host before peer), and
       pushed words become visible next clock. A host pop returns the head as of the start of the
       clock and removes it at the end. Engine PULL/OUT-autopull pop inside the clock.
[RULE] IRQ flags: set/clear requests commit at the end of the clock in engine-index order, so the
       highest-numbered engine wins a same-clock conflict.
[RULE] soft reset (Chip.load / Engine.reset) clears all engine registers, both FIFOs and the line
       unit (back to power-on values); it keeps imem and cfg words. IRQ flags and pins are kept.
[RULE] Operand enum values that isa.yaml does not assign are harmless no-ops: JMP not taken, WAIT never
       met (a timeout still counts down Y), IN/MOV sources read 0, MOV op = plain copy, MOV destination
       = no write, IRQ mode = nothing, CFG field = ignored. Unassigned opcodes halt (see Engine._exec).
[RULE] For each pin, the highest-numbered engine that writes it in a clock wins. Inside one engine,
       line TX beats side-set, which beats OUT/SET/MOV. Pins hold their last value (sticky).
"""
from .asm import decode, get
from .isa_tables import SPEC

M32 = 0xFFFFFFFF
FIFO_DEPTH = 4
LINE_TX_CAP = 32
LINE_RX_CAP = 32
CFGW = SPEC["engine_config"]
E = {k: v["values"] for k, v in SPEC["enums"].items()}
INV = {k: {v: n for n, v in vals.items()} for k, vals in E.items()}
LOADER_TX_PIN = SPEC["reserved_pins"]["loader_tx"]
STATUS_BITS = {k: v["bit"] for k, v in SPEC["status_bits"].items()}


def _cfg(word, cname, fname):
    return get(word, CFGW[cname][fname])


def _mask(n):
    return M32 if n >= 32 else (1 << n) - 1


def _rev32(v):
    r = 0
    for i in range(32):
        r |= ((v >> i) & 1) << (31 - i)
    return r


class LineUnit:
    """Serializer/deserializer with CRC, bit stuffing and NRZ/NRZI/Manchester coding."""

    def __init__(self):
        self.poly = 0
        self.width = 32
        self.init_ones = 0
        self.crc = 0
        self.crc_enable = 0
        self.stuff_len = 0
        self.stuff_mode = 0
        self.enc = E["enc_mode"]["nrz"]    # power-on encoding is NRZ by name, whatever its number
        self.period = 0
        self.crc_written = False
        self.nrzi_idle = 1     # NRZI level restored by line_reset (cfg nrzi_idle)
        self.reset_state()

    def reset_state(self):
        self.txq = []          # queued data bits
        self.tx_bit = None     # bit currently on the wire (logical, before encoding)
        self.tx_cnt = 0        # clocks spent in the current bit
        self.tx_level = self.nrzi_idle   # NRZI line level
        self.tx_run = 0        # stuffing run length
        self.tx_last = None
        self.tx_stuff_next = False
        self.rx_bits = []
        self.rx_cnt = 0
        self.rx_prev = None
        self.rx_nrzi_prev = self.nrzi_idle
        self.rx_run = 0
        self.rx_last = None
        self.rx_drop_next = False
        self.rx_synced = False
        self.stuff_err = 0

    # ---- configuration
    def cfg(self, field, value):
        f = INV["line_field"].get(field)     # unassigned fields are ignored
        if f == "crc_poly_lo":
            self.poly = (self.poly & ~0xFFF) | value
        elif f == "crc_poly_mid":
            self.poly = (self.poly & ~(0xFFF << 12)) | (value << 12)
        elif f == "crc_poly_hi":
            self.poly = (self.poly & 0xFFFFFF) | ((value & 0xFF) << 24)
        elif f == "crc_width":
            self.width = value if 1 <= value <= 32 else 32
        elif f == "crc_init":
            self.init_ones = value & 1
            self.crc = _mask(self.width) if self.init_ones else 0
        elif f == "stuff_len":
            self.stuff_len = value & 0xF
        elif f == "stuff_mode":
            self.stuff_mode = value & 1
        elif f == "enc_mode":
            self.enc = value & 3
        elif f == "bit_period_lo":
            self.period = (self.period & ~0xFFF) | value
        elif f == "bit_period_hi":
            self.period = (self.period & 0xFFF) | ((value & 0xF) << 12)   # 16-bit period
        elif f == "crc_enable":
            self.crc_enable = value & 3          # 0 off, 1 follow TX bits, 2 follow RX bits, 3 = off
        elif f == "line_reset":
            self.reset_state()
        elif f == "nrzi_idle":
            # [RULE] sets the NRZI TX and RX levels now (over this clock's line step) and after every line_reset
            self.nrzi_idle = value & 1
            self.tx_level = self.rx_nrzi_prev = self.nrzi_idle

    def crc_bit(self, b, src):
        """Serial MSB-first Galois LFSR (the usual hardware CRC; reflection is a firmware concern).
        `src` is 1 for TX bits, 2 for RX bits; only the selected source updates the CRC."""
        if self.crc_enable != src or self.crc_written:
            return
        top = (self.crc >> (self.width - 1)) & 1
        self.crc = (self.crc << 1) & _mask(self.width)
        if top ^ b:
            self.crc ^= self.poly & _mask(self.width)

    # ---- stuffing helpers (shared rule for TX and RX)
    def _run_update(self, run, last, b):
        if self.stuff_mode == 0:
            return (run + 1 if b else 0), b
        return (run + 1 if b == last else 1), b

    def _stuff_due(self, run):
        return self.stuff_len and run >= self.stuff_len

    # ---- TX
    def busy(self):
        return bool(self.txq) or self.tx_bit is not None or self.tx_stuff_next

    def tx_empty(self):
        """[RULE] No data bits queued (start-of-clock view): the last queued bit has started on the wire.
        Unlike busy() it ignores the bit in flight and a stuff bit still owed."""
        return not self.txq

    def tx_room(self):
        return LINE_TX_CAP - len(self.txq)

    def tx_step(self, avail=None):
        """Advance one clock. Returns the level to drive on line_out, or None if idle.
        `avail` = queued bits that existed at the start of the clock (later ones wait a clock)."""
        if self.period == 0:
            return None
        if avail is None:
            avail = len(self.txq)
        if self.tx_bit is None:
            stuffing = self.tx_stuff_next
            if stuffing:
                b = 0 if self.stuff_mode == 0 else 1 - self.tx_last
                self.tx_stuff_next = False
            elif avail:
                b = self.txq.pop(0)
                self.crc_bit(b, 1)
            else:
                return None
            self.tx_run, self.tx_last = self._run_update(self.tx_run, self.tx_last, b)
            if not stuffing and self._stuff_due(self.tx_run):
                self.tx_stuff_next = True     # the stuff bit restarts the run and is never itself checked
            self.tx_bit = b
            self.tx_cnt = 0
            if self.enc == E["enc_mode"]["nrzi"] and b == 0:
                self.tx_level ^= 1
        b = self.tx_bit
        half = self.tx_cnt >= self.period // 2
        if self.enc == E["enc_mode"]["nrz"]:
            level = b
        elif self.enc == E["enc_mode"]["nrzi"]:
            level = self.tx_level
        elif self.enc == E["enc_mode"]["manchester"]:
            level = b if half else 1 - b
        else:
            level = 1 - b if half else b
        self.tx_cnt += 1
        if self.tx_cnt >= self.period:
            self.tx_bit = None
        return level

    # ---- RX
    def _rx_accept(self, b):
        if self.rx_drop_next:
            self.rx_drop_next = False
            expect = 0 if self.stuff_mode == 0 else 1 - self.rx_last
            if b != expect:
                self.stuff_err = 1
            self.rx_run, self.rx_last = self._run_update(0, None, b) if self.stuff_mode == 0 else (1, b)
            return
        self.rx_run, self.rx_last = self._run_update(self.rx_run, self.rx_last, b)
        if self._stuff_due(self.rx_run):
            self.rx_drop_next = True
            self.rx_run = 0
        if len(self.rx_bits) < LINE_RX_CAP:
            self.rx_bits.append(b)
        self.crc_bit(b, 2)

    def rx_step(self, level):
        if self.period == 0:
            return
        edge = self.rx_prev is not None and level != self.rx_prev
        self.rx_prev = level
        if self.enc in (E["enc_mode"]["nrz"], E["enc_mode"]["nrzi"]):
            if edge:
                self.rx_cnt = 0
                self.rx_synced = True
            if self.rx_synced and self.rx_cnt == self.period // 2:
                if self.enc == E["enc_mode"]["nrz"]:
                    b = level
                else:
                    b = 1 if level == self.rx_nrzi_prev else 0
                    self.rx_nrzi_prev = level
                self._rx_accept(b)
            if self.rx_synced:
                self.rx_cnt = 0 if self.rx_cnt + 1 >= self.period else self.rx_cnt + 1
            else:
                self.rx_cnt = 0
        else:
            # Manchester: resync on mid-bit edges; boundary edges arrive about half a bit after one.
            # rx_cnt is (clocks since the last mid-bit edge) - 1, hence the +1
            if edge and (not self.rx_synced or self.rx_cnt + 1 > (3 * self.period) // 4):
                self.rx_synced = True
                self.rx_cnt = 0
                b = level if self.enc == E["enc_mode"]["manchester"] else 1 - level
                self._rx_accept(b)
            elif self.rx_synced:
                self.rx_cnt += 1
                if self.rx_cnt > 2 * self.period:
                    self.rx_synced = False     # carrier lost


class Engine:
    def __init__(self, chip, index):
        self.chip = chip
        self.index = index
        self.imem = [0] * SPEC["imem_depth"]
        self.cfgw = {"cfg0": 0, "cfg1": 0, "cfg2": 0, "cfg3": 0}
        self.reset()

    def reset(self):
        self.line = LineUnit()   # power-on values: poly 0, width 32, init 0, period 0, all queues empty
        self.txf = []            # host/peer -> engine
        self.rxf = []            # engine -> host
        self.pc = 0
        self.x = self.y = 0
        self.isr = self.osr = 0
        self.isr_cnt = 0
        self.osr_cnt = 32
        self.t = self.p = 0
        self.lt = self.eq = self.to = 0
        self.ret = 0
        self.delay = 0
        self.div_cnt = 0
        self.issued = False
        self.halted = False
        self.retired = 0

    def c(self, fname):
        for cname, fields in CFGW.items():
            if fname in fields:
                return _cfg(self.cfgw[cname], cname, fname)
        raise KeyError(fname)

    # ---- helpers
    def next_pc(self):
        if self.pc == self.c("wrap_top"):
            return self.c("wrap_bottom")
        return (self.pc + 1) % SPEC["imem_depth"]

    def write_pins(self, base, count, value, dirs, prio):
        for i in range(count):
            self.chip.stage_pin((base + i) % 32, (value >> i) & 1, dirs, self.index, prio)

    def read_pins(self, base, n):
        v = 0
        for i in range(n):
            v |= self.chip.pin_in((base + i) % 32) << i
        return v

    def status(self):
        lu = self.line
        bits = {"txf_empty": not self.txf, "rxf_full": len(self.rxf) >= FIFO_DEPTH, "line_busy": lu.busy(),
                "rx_avail": bool(lu.rx_bits), "timeout": self.to, "lt": self.lt, "eq": self.eq,
                "stuff_err": lu.stuff_err, "tx_empty": lu.tx_empty()}
        assert bits.keys() == STATUS_BITS.keys()
        return sum(int(b) << STATUS_BITS[k] for k, b in bits.items())

    def mov_src(self, src):
        s = INV["mov_src"].get(src, "null")          # unassigned source reads 0
        return {"pins": lambda: self.read_pins(self.c("in_base"), 32), "x": lambda: self.x,
                "y": lambda: self.y, "null": lambda: 0, "isr": lambda: self.isr, "osr": lambda: self.osr,
                "now": lambda: self.chip.now, "t": lambda: self.t, "crc": lambda: self.line.crc,
                "status": self.status}[s]()

    # ---- one clock
    def clock(self):
        line = self.line
        self._cfg_q = []
        line.crc_written = False
        avail = len(line.txq)
        level_in = self.chip.pin_in(self.c("line_in"))
        self._exec()                       # sees the line unit as it was at the start of the clock
        line_level = line.tx_step(avail)   # bits queued by this clock's OUT LINE wait one clock
        line.rx_step(level_in)             # bits decoded now are readable from the next clock
        for field, value in self._cfg_q:   # CFG writes take effect from the next clock
            line.cfg(field, value)
        if line_level is not None:
            # [RULE] differential output: line_comp gets the complement in the same clocks, at line priority;
            # staged first so that line_out wins if both name the same pin
            if self.c("line_comp_en"):
                self.chip.stage_pin(self.c("line_comp"), 1 - line_level, False, self.index, 3)
            self.chip.stage_pin(self.c("line_out"), line_level, False, self.index, 3)

    def _exec(self):
        if self.halted or not self.c("enable"):
            return
        div = self.c("clkdiv") or 1
        self.div_cnt += 1
        if self.div_cnt < div:
            return
        self.div_cnt = 0
        if self.delay:
            self.delay -= 1
            return
        word = self.imem[self.pc]
        try:
            name, f, side, delay = decode(word)
        except ValueError:             # [RULE] opcodes not assigned in isa.yaml halt the engine like BRK
            self.halted = True
            return
        if side is not None and self.c("side_count"):
            self.write_pins(self.c("side_base"), self.c("side_count"), side, bool(self.c("side_pindir")), 2)
        result = getattr(self, "op_" + name)(f)
        if result is False:          # stalled
            self.issued = True
            return
        self.issued = False
        self.retired += 1
        self.pc = self.next_pc() if result is None else result
        self.delay = delay

    # ---- instructions: return None (next pc), an int (jump target) or False (stall)
    def op_jmp(self, f):
        cond = INV["jmp_cond"].get(f["cond"])
        if cond is None:
            return None                      # unassigned condition: not taken
        if cond == "x_dec":
            take = self.x != 0
            self.x = (self.x - 1) & M32
        elif cond == "y_dec":
            take = self.y != 0
            self.y = (self.y - 1) & M32
        else:
            take = {
                "always": True, "x_zero": self.x == 0, "y_zero": self.y == 0, "x_ne_y": self.x != self.y,
                "pin": self.chip.pin_in(f["idx"]) == 1, "npin": self.chip.pin_in(f["idx"]) == 0,
                "osr_not_empty": self.osr_cnt < (self.c("pull_thresh") or 32),
                "lt": self.lt == 1, "eq": self.eq == 1, "ne": self.eq == 0, "timeout": self.to == 1,
                "line_busy": self.line.busy(), "rx_avail": bool(self.line.rx_bits),
                "fifo_avail": bool(self.txf),
            }[cond]
        return f["addr"] if take else None

    def op_call(self, f):
        self.ret = self.next_pc()
        return f["addr"]

    def op_ret(self, f):
        return self.ret

    def op_wait(self, f):
        src = INV["wait_src"].get(f["src"])
        idx = f["idx"]
        if src is None:
            met = False                      # unassigned source: never met
        elif src == "irq":
            flag = self.chip.irq[idx & 7]
            met = flag == f["pol"] if f["pol"] == 0 else flag == 1
            if met and f["pol"] == 1:
                self.chip.stage_irq(idx & 7, 0)
        else:
            cur, prev = self.chip.pin_in(idx), self.chip.pin_prev(idx)
            met = {"level": cur == f["pol"], "rise": cur == 1 and prev == 0, "fall": cur == 0 and prev == 1,
                   "edge": cur != prev}[src]
        if met:
            self.to = 0
            return None
        if f["to"]:
            if self.y == 0:
                self.to = 1
                return None
            self.y = (self.y - 1) & M32
        return False

    def op_waitt(self, f):
        diff = (self.chip.now - self.t) & M32
        if diff & 0x80000000:
            return False
        self.t = (self.t + self.p) & M32
        return None

    def _shift_in(self, data, n):
        if self.c("in_shift_right"):
            isr = ((self.isr >> n) | (data << (32 - n))) & M32 if n < 32 else data & M32
        else:
            isr = ((self.isr << n) | data) & M32 if n < 32 else data & M32
        return isr, min(32, self.isr_cnt + n)

    def op_in(self, f):
        n = f["count"] or 32
        src = INV["in_src"].get(f["src"], "null")   # unassigned source reads 0
        if src == "line":
            if len(self.line.rx_bits) < n:
                return False
            bits = self.line.rx_bits[:n]
            if self.c("in_shift_right"):
                data = sum(b << i for i, b in enumerate(bits))
            else:
                data = sum(b << (n - 1 - i) for i, b in enumerate(bits))
        else:
            data = {"pins": lambda: self.read_pins(self.c("in_base"), n), "x": lambda: self.x,
                    "y": lambda: self.y, "null": lambda: 0, "isr": lambda: self.isr,
                    "osr": lambda: self.osr}[src]() & _mask(n)
        isr, cnt = self._shift_in(data, n)
        thresh = self.c("push_thresh") or 32
        if self.c("autopush") and cnt >= thresh:
            if len(self.rxf) >= FIFO_DEPTH:
                return False
            self.rxf.append(isr)
            isr, cnt = 0, 0
        if src == "line":
            del self.line.rx_bits[:n]
        self.isr, self.isr_cnt = isr, cnt
        return None

    def op_out(self, f):
        n = f["count"] or 32
        dst = INV["out_dst"][f["dst"]]
        thresh = self.c("pull_thresh") or 32
        if self.c("autopull") and self.osr_cnt >= thresh:
            if not self.txf:
                return False
            self.osr, self.osr_cnt = self.txf.pop(0), 0
        if dst == "line" and self.line.tx_room() < n:
            return False
        if self.c("out_shift_right"):
            data = self.osr & _mask(n)
            self.osr = (self.osr >> n) & M32 if n < 32 else 0
            order = [(data >> i) & 1 for i in range(n)]
        else:
            data = (self.osr >> (32 - n)) & _mask(n)
            self.osr = (self.osr << n) & M32 if n < 32 else 0
            order = [(data >> (n - 1 - i)) & 1 for i in range(n)]
        self.osr_cnt = min(32, self.osr_cnt + n)
        if dst == "pins":
            self.write_pins(self.c("out_base"), self.c("out_count"), data, False, 1)
        elif dst == "pindirs":
            self.write_pins(self.c("out_base"), self.c("out_count"), data, True, 1)
        elif dst == "x":
            self.x = data
        elif dst == "y":
            self.y = data
        elif dst == "isr":
            self.isr, self.isr_cnt = data, n
        elif dst == "pc":
            return data % SPEC["imem_depth"]
        elif dst == "line":
            self.line.txq.extend(order)
        return None

    def op_push(self, f):
        if f["iffull"] and self.isr_cnt < (self.c("push_thresh") or 32):
            return None
        if len(self.rxf) >= FIFO_DEPTH:
            if f["block"]:
                return False
        else:
            self.rxf.append(self.isr)
        self.isr, self.isr_cnt = 0, 0
        return None

    def op_pull(self, f):
        if f["ifempty"] and self.osr_cnt < (self.c("pull_thresh") or 32):
            return None
        if not self.txf:
            if f["block"]:
                return False
            self.osr = self.x
        else:
            self.osr = self.txf.pop(0)
        self.osr_cnt = 0
        return None

    def op_mov(self, f):
        v = self.mov_src(f["src"]) & M32
        op = INV["mov_op"].get(f["op"], "none")
        if op == "invert":
            v = ~v & M32
        elif op == "reverse":
            v = _rev32(v)
        dst = INV["mov_dst"].get(f["dst"])
        if dst is None:
            return None                      # unassigned destination: no write
        if dst == "peer":
            peer = self.chip.engines[(self.index + 1) % len(self.chip.engines)]
            if not self.chip.peer_room(peer):
                return False
            self.chip.stage_peer(peer, v)
        elif dst == "pins":
            self.write_pins(self.c("out_base"), self.c("out_count"), v, False, 1)
        elif dst == "pindirs":
            self.write_pins(self.c("out_base"), self.c("out_count"), v, True, 1)
        elif dst == "pc":
            return v % SPEC["imem_depth"]
        elif dst == "isr":
            self.isr, self.isr_cnt = v, 0
        elif dst == "osr":
            self.osr, self.osr_cnt = v, 0
        elif dst == "crc":
            self.line.crc = v & _mask(self.line.width)
            self.line.crc_written = True
        else:
            setattr(self, dst, v)
        return None

    def op_set(self, f):
        dst = INV["set_dst"][f["dst"]]
        if dst == "pins":
            self.write_pins(self.c("set_base"), self.c("set_count"), f["imm"], False, 1)
        elif dst == "pindirs":
            self.write_pins(self.c("set_base"), self.c("set_count"), f["imm"], True, 1)
        else:
            setattr(self, dst, f["imm"])
        return None

    def _alu(self, aop, a, b):
        op = INV["alu_op"][aop]
        if op == "cmp":
            self.lt, self.eq = int(a < b), int(a == b)
            return a
        return {"add": a + b, "sub": a - b, "and": a & b, "or": a | b, "xor": a ^ b,
                "shl": a << (b % 32), "shr": a >> (b % 32)}[op] & M32

    def op_alu(self, f):
        src = getattr(self, INV["alu_reg"][f["src"]])
        dst = "y" if f["dst"] else "x"
        setattr(self, dst, self._alu(f["aop"], getattr(self, dst), src))
        return None

    def op_alui(self, f):
        dst = "y" if f["dst"] else "x"
        setattr(self, dst, self._alu(f["aop"], getattr(self, dst), f["imm"]))
        return None

    def op_irq(self, f):
        mode = INV["irq_mode"].get(f["mode"])
        idx = f["idx"]
        if mode is None:
            return None                      # unassigned mode: nothing
        if mode == "set":
            self.chip.stage_irq(idx, 1)
        elif mode == "clear":
            self.chip.stage_irq(idx, 0)
        else:
            if not self.issued:
                self.chip.stage_irq(idx, 1)
                return False
            if self.chip.irq[idx]:
                return False
        return None

    def op_cfg(self, f):
        self._cfg_q.append((f["field"], f["value"]))
        return None

    def op_brk(self, f):
        self.halted = True
        return False


class Chip:
    def __init__(self, n_engines=SPEC["engines"], sync_stages=2):
        self.engines = [Engine(self, i) for i in range(n_engines)]
        self.sync_stages = sync_stages
        self.now = 0
        self.irq = [0] * 8
        # external inputs
        self.ui_in = 0
        self.uio_in = 0
        self._sync = [(0, 0)] * sync_stages     # (ui, uio) pipeline
        # outputs (sticky)
        self.out_val = [0] * 32
        self.out_dir = [0] * 32
        self.out_val[LOADER_TX_PIN] = 1
        self._prev_in = (0, 0, list(self.out_val))
        self._host_push_req = {}
        self._host_pop_req = set()

    # ---- program loading (stands in for the UART loader)
    def load(self, engine, program):
        e = self.engines[engine]
        words = program.words if hasattr(program, "words") else program
        cfg = program.config_words() if hasattr(program, "config_words") else {}
        e.imem = list(words) + [0] * (SPEC["imem_depth"] - len(words))
        for cname, word in cfg.items():
            self.write_cfg(engine, cname, word)
        e.reset()

    def write_cfg(self, engine, cname, word):
        """Loader write of one config word.
        [RULE] Writing the word that holds od_mask releases every uio pin whose od_mask bit is 1 in the
               written word: its output value becomes 1 in the same clock (after, so over, any engine pin
               write of that clock). A pin made open-drain is never pulled low before its program drives
               it low."""
        self.engines[engine].cfgw[cname] = word & M32
        if "od_mask" in CFGW[cname]:
            od = _cfg(word, cname, "od_mask")
            for i in range(8):
                if (od >> i) & 1:
                    self.out_val[i] = 1

    # ---- pin plumbing
    def _synced(self):
        ui, uio = self._sync[-1]
        return ui, uio

    def _pin_from(self, ui, uio, vpins, idx):
        if idx < 8:
            return (uio >> idx) & 1
        if idx < 16:
            return vpins[idx]          # uo pins: the driven value (current for pin_in, previous for pin_prev)
        if idx < 24:
            return (ui >> (idx - 16)) & 1
        return vpins[idx]

    def pin_in(self, idx):
        ui, uio = self._synced()
        return self._pin_from(ui, uio, self.out_val, idx % 32)

    def pin_prev(self, idx):
        ui, uio, vals = self._prev_in
        return self._pin_from(ui, uio, vals, idx % 32)

    def stage_pin(self, idx, val, is_dir, engine, prio):
        if 16 <= idx < 24 or idx == LOADER_TX_PIN:
            return
        key = (idx, is_dir)
        cur = self._staged.get(key)
        if cur is None or (engine, prio) >= cur[1]:
            self._staged[key] = (val, (engine, prio))

    def stage_irq(self, idx, val):
        self._irq_staged.append((idx, val))

    def peer_room(self, peer):
        # start-of-clock count, so the answer does not depend on the order engines run in
        host = 1 if peer.index in self._host_push_req else 0
        return self._txf_len0[peer.index] + host + self._peer_staged.count(peer) < FIFO_DEPTH

    def stage_peer(self, peer, val):
        self._peer_staged.append(peer)
        self._peer_vals.append((peer, val))

    # ---- host side
    def host_push(self, engine, value):
        """Request a push for the next clock (RTL: host_push high during that clock).
        Accepted if the FIFO is not full now; the word is visible to the engine one clock later."""
        e = self.engines[engine]
        if engine in self._host_push_req or len(e.txf) >= FIFO_DEPTH:
            return False
        self._host_push_req[engine] = value & M32
        return True

    def host_pop(self, engine):
        """Pop during the next clock (RTL: host_pop high during that clock, host_rdata combinational).
        Returns the current head; it is removed at the end of that clock."""
        e = self.engines[engine]
        if engine in self._host_pop_req or not e.rxf:
            return None
        self._host_pop_req.add(engine)
        return e.rxf[0]

    # ---- outputs as seen on the tt_um ports
    def outputs(self):
        od = 0
        for e in self.engines:
            od |= e.c("od_mask")
        uo = sum(self.out_val[8 + i] << i for i in range(8))
        uio_out = uio_oe = 0
        for i in range(8):
            if (od >> i) & 1:
                uio_oe |= (1 - self.out_val[i]) << i
            else:
                uio_out |= self.out_val[i] << i
                uio_oe |= self.out_dir[i] << i
        return uo, uio_out, uio_oe

    # ---- one clock
    def clock(self):
        self._staged = {}
        self._irq_staged = []
        self._peer_staged = []
        self._peer_vals = []
        self._txf_len0 = [len(e.txf) for e in self.engines]
        for e in self.engines:
            e.clock()
        # commit
        prev_vals = list(self.out_val)
        for (idx, is_dir), (val, _) in self._staged.items():
            (self.out_dir if is_dir else self.out_val)[idx] = val
        for idx, val in self._irq_staged:
            self.irq[idx] = val
        for i in sorted(self._host_pop_req):
            self.engines[i].rxf.pop(0)
        for i, val in sorted(self._host_push_req.items()):
            self.engines[i].txf.append(val)
        for peer, val in self._peer_vals:
            peer.txf.append(val)
        self._host_pop_req = set()
        self._host_push_req = {}
        self._prev_in = (*self._synced(), prev_vals)
        self._sync = [(self.ui_in, self.uio_in)] + self._sync[:-1]
        self.now = (self.now + 1) & M32

    def run(self, cycles, on_cycle=None):
        for _ in range(cycles):
            if on_cycle:
                on_cycle(self)
            self.clock()
