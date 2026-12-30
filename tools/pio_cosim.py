"""Run a PIO program on tools/pio_ref.py and its pio2kairos translation on the Kairos model, same stimulus.

Both simulators get identical inputs every clock: external pad levels from a device model (which sees what
that simulator drives, so open-drain buses and handshakes work), host TX FIFO words pushed whenever there is
room, and host RX FIFO words popped as soon as they appear. Recorded per clock (after the clock edge):
  * the pad state of every compared pin: '0', '1' or 'Z' (output disabled)
  * the 8 IRQ flags
  * host pops (cycle, engine, value)

C-side init is modelled on both sides: words the C code pushes before enabling (`pre`) are put in the TX FIFO
before clock 0 (on Kairos: the loader pushes them while cfg1.enable = 0); pio_sm_exec instructions run on the
reference with StateMachine.exec_now and on Kairos as the translator's prologue. The reference SM is enabled
at the clock the Kairos engine starts the first instruction that the reference could not complete at once
(or the original entry point), so both run the original program from the same clock.
"""
import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pio_ref  # noqa: E402
import pio2kairos  # noqa: E402
from kairos.model import Chip  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIO_DIR = os.path.join(ROOT, "examples", "pio")


@dataclass
class SmSpec:
    program: str
    setup: pio2kairos.SmSetup
    tx: list = field(default_factory=list)      # streamed host words (pushed whenever there is room)
    pre: list = field(default_factory=list)     # words in the TX FIFO before the SM is enabled
    init_dirs: dict = field(default_factory=dict)  # reference only: pindirs set by C before enabling
    tx_start: int = 0                           # first clock at which streamed words may be pushed
    pio_file: str = None                        # if the program lives in another file than the case's


@dataclass
class Case:
    name: str
    pio_file: str
    sms: list
    cycles: int
    compare_pins: list
    device: object = None          # callable() -> object with .step(t, drive) -> {pin: level}
    mode: str = "exact"            # exact | shift | decoded
    max_shift: int = 2
    decode: object = None          # callable(result) -> comparable protocol content (for mode 'decoded')
    check: object = None           # callable(result) -> None; asserts the reference output is the protocol
    host_irq_clear: list = field(default_factory=list)   # flags the host clears whenever they are set
    note: str = ""
    expect_unsupported: bool = False
    irq_stim: dict = None          # clock -> IRQ flag set by the harness (stands in for another SM)
    known_gap: str = ""            # expected mismatch caused by a documented Kairos gap
    rx_mask: int = 0xFFFFFFFF      # RX word bits that carry meaning (e.g. MOV ISR, PINS reads unmapped pins)


@dataclass
class SimResult:
    trace: list                    # per clock: tuple of pad chars for compare_pins
    irqs: list                     # per clock: tuple of 8 flags
    pops: list                     # (cycle, engine, value)
    start: int = 0                 # first clock of the original program


class _Idle:
    def step(self, t, drive):
        return {}


def _pad_char(oe, val):
    return ("1" if val else "0") if oe else "Z"


# ----------------------------------------------------------------------------------------- Kairos side
def run_kairos(case, translations):
    chip = Chip(n_engines=max(2, len(case.sms)))
    for i, tr in enumerate(translations):
        chip.load(i, tr.program)
        chip.engines[i].txf.extend(case.sms[i].pre)       # loader pushes before enable
    ui0, uio0 = _pads_to_ports(_initial_pads(case, _kairos_drive(chip)))
    chip._sync = [(ui0, uio0)] * len(chip._sync)     # inputs were stable long before the SM was enabled
    chip._prev_in = (ui0, uio0, list(chip.out_val))
    dev = (case.device or _Idle)()
    feeds = [list(sm.tx) for sm in case.sms]
    pro_len = [len(tr.prologue) for tr in translations]
    begin = [[0] for _ in translations]                  # clock at which prologue word k begins
    res = SimResult([], [], [])
    for t in range(case.cycles):
        drive = _kairos_drive(chip)
        pads = dev.step(t, drive)
        chip.ui_in, chip.uio_in = _pads_to_ports(_resolve(pads, drive))
        for i, sm in enumerate(case.sms):
            if feeds[i] and t >= sm.tx_start and chip.host_push(i, feeds[i][0]):
                feeds[i].pop(0)
            v = chip.host_pop(i)
            if v is not None:
                res.pops.append((t, i, v))
        if case.irq_stim and t in case.irq_stim:
            chip.irq[case.irq_stim[t]] = 1
        for f in case.host_irq_clear:
            if chip.irq[f]:
                chip.irq[f] = 0     # host interrupt handler (Kairos has no host IRQ access: harness only)
        chip.clock()
        for i, e in enumerate(chip.engines[:len(translations)]):
            k = len(begin[i])
            if e.retired >= k and k <= pro_len[i] + 1:
                begin[i].append(t + 1 + e.delay)
        drive = _kairos_drive(chip)
        res.trace.append(tuple(_pad_char(*drive[p]) for p in case.compare_pins))
        res.irqs.append(tuple(chip.irq))
    res.begin = begin
    return res


def _resolve(pads, drive):
    """Pad levels for pins 0-31: device level if the device drives the pin, else what the chip drives, else 0."""
    out = {}
    for p in range(32):
        if p in pads:
            out[p] = pads[p]
        elif drive[p][0]:
            out[p] = drive[p][1]
        else:
            out[p] = 0
    return out


def _pads_to_ports(levels):
    ui = sum((levels[p] & 1) << (p - 16) for p in range(16, 24))
    uio = sum((levels[p] & 1) << p for p in range(8))
    return ui, uio


def _initial_pads(case, drive):
    return _resolve((case.device or _Idle)().step(0, drive), drive)


def _kairos_drive(chip):
    uo, uio_out, uio_oe = chip.outputs()
    d = {}
    for p in range(8):
        d[p] = ((uio_oe >> p) & 1, (uio_out >> p) & 1)
    for p in range(8, 16):
        d[p] = (1, (uo >> (p - 8)) & 1)
    for p in range(16, 24):
        d[p] = (0, 0)
    for p in range(24, 32):
        d[p] = (1, chip.out_val[p])
    return d


# ----------------------------------------------------------------------------------------- reference side
def _ref_cfg(setup, prog, entry):
    s = setup
    return pio_ref.SmConfig(
        clkdiv=int(round(s.clkdiv)), in_base=s.in_base or 0, out_base=s.out_base or 0, out_count=s.out_count,
        set_base=s.set_base or 0, set_count=s.set_count, sideset_base=s.sideset_base or 0,
        jmp_pin=s.jmp_pin or 0, in_shift_right=s.in_shift_right, out_shift_right=s.out_shift_right,
        autopush=s.autopush, autopull=s.autopull, push_thresh=s.push_thresh, pull_thresh=s.pull_thresh,
        status_sel=s.status_sel, status_n=s.status_n, fifo_join=s.fifo_join, sm=s.sm, entry=entry)


def run_ref(case, enable_at):
    bypass = 0
    for sm in case.sms:
        for p in sm.setup.sync_bypass:
            bypass |= 1 << p
    blk = pio_ref.PioBlock(sync_bypass_mask=bypass)
    sms = []
    for spec in case.sms:
        prog = pio_ref.assemble(_src(case, spec), spec.program)
        e = spec.setup.entry
        entry = prog.labels[e] if isinstance(e, str) else ((e - prog.origin) if e is not None else 0)
        sm = blk.add(prog, _ref_cfg(spec.setup, prog, entry))
        sm.txf.extend(spec.pre)
        sms.append((sm, prog, spec))
    inv = {p for spec in case.sms for p in spec.setup.oe_inverted}
    outinv = {p for spec in case.sms for p in spec.setup.out_inverted}
    for p in list(range(8, 16)) + list(range(24, 32)):
        blk.out_dir[p] = 1              # C: pio_sm_set_consecutive_pindirs(out) for output-only pins
    for sm, prog, spec in sms:
        for p, v in spec.setup.init_pins.items():
            blk.out_val[int(p)] = v
        for p, v in {**spec.setup.init_dirs, **spec.init_dirs}.items():
            blk.out_dir[int(p)] = v
        for p in inv:
            blk.out_dir[p] = 1          # C: pio_sm_set_pindirs(1) on OE-inverted pins = released
        for text in spec.setup.init:
            if not sm.exec_now(pio_ref.assemble_instr(text, prog)):
                break
        sm.enabled = False
    def drive_of():
        d = {}
        for p in range(32):
            oe = blk.out_dir[p] ^ (p in inv)
            d[p] = (oe, blk.out_val[p] ^ (p in outinv))
        return d

    in_inv = {p for spec in case.sms for p in spec.setup.in_inverted}
    pads0 = _initial_pads(case, drive_of())
    blk._sync = [[pads0[p] ^ (p in in_inv) for p in range(32)] for _ in blk._sync]
    dev = (case.device or _Idle)()
    feeds = [list(spec.tx) for spec in case.sms]
    res = SimResult([], [], [], start=min(enable_at))

    for t in range(case.cycles):
        for i, (sm, _, _) in enumerate(sms):
            sm.enabled = t >= enable_at[i]
        drive = drive_of()
        lv = _resolve(dev.step(t, drive), drive)
        for p in range(32):
            blk.pad_in[p] = lv[p] ^ (p in in_inv)       # GPIO input override (before the synchronizer)
        for i, (sm, _, spec) in enumerate(sms):
            if feeds[i] and t >= spec.tx_start and blk.host_push(i, feeds[i][0]):
                feeds[i].pop(0)
            v = blk.host_pop(i)
            if v is not None:
                res.pops.append((t, i, v))
        if case.irq_stim and t in case.irq_stim:
            blk.irq[case.irq_stim[t]] = 1
        for f in case.host_irq_clear:
            if blk.irq[f]:
                blk.irq[f] = 0
        blk.clock()
        drive = drive_of()
        res.trace.append(tuple(_pad_char(*drive[p]) for p in case.compare_pins))
        res.irqs.append(tuple(blk.irq))
    return res


# ----------------------------------------------------------------------------------------- run + compare
@dataclass
class Outcome:
    case: Case
    translations: list
    ref: SimResult = None
    kai: SimResult = None
    shift: int = None
    match: bool = False
    detail: str = ""


def _src(case, spec):
    return open(os.path.join(PIO_DIR, spec.pio_file or case.pio_file)).read()


def translate_case(case):
    return [pio2kairos.translate(_src(case, sm), sm.program, sm.setup) for sm in case.sms]


def _enable_points(case, translations, kai):
    """Clock at which each reference SM is enabled (see module docstring)."""
    out = []
    for i, (spec, tr) in enumerate(zip(case.sms, translations)):
        prog = pio_ref.assemble(_src(case, spec), spec.program)
        # find the first init instruction the reference cannot finish at once (dry run on a scratch block)
        blk = pio_ref.PioBlock()
        e = spec.setup.entry
        entry = prog.labels[e] if isinstance(e, str) else ((e - prog.origin) if e is not None else 0)
        sm = blk.add(prog, _ref_cfg(spec.setup, prog, entry))
        sm.txf.extend(spec.pre)
        stall_at = None
        for j, text in enumerate(spec.setup.init):
            if not sm.exec_now(pio_ref.assemble_instr(text, prog)):
                stall_at = j
                break
        n_pin = len(tr.prologue) - len(spec.setup.init) - (1 if tr.prologue and
                                                            tr.prologue[-1].startswith("jmp ") else 0)
        k = len(tr.prologue) if stall_at is None else n_pin + stall_at
        b = kai.begin[i]
        out.append(b[k] if k < len(b) else b[-1])
    return out


def run_case(case):
    trs = translate_case(case)
    oc = Outcome(case, trs)
    if not all(t.ok for t in trs):
        oc.detail = "; ".join(u for t in trs for u in t.unsupported)
        return oc
    oc.kai = run_kairos(case, trs)
    en = _enable_points(case, trs, oc.kai)
    oc.ref = run_ref(case, en)
    start = min(en)
    oc.kai.start = start
    if case.check:
        case.check(oc.ref)
    if case.mode == "decoded":
        a, b = case.decode(oc.ref), case.decode(oc.kai)
        oc.match = a == b and bool(a)
        oc.detail = f"decoded ref={a!r} kairos={b!r}"
        return oc
    shifts = [0] if case.mode == "exact" else range(case.max_shift + 1)
    for d in shifts:
        ok, why = _compare(oc.ref, oc.kai, start, d, case.cycles, case.rx_mask)
        if ok:
            oc.shift, oc.match, oc.detail = d, True, f"match with Kairos {d} clock(s) ahead" if d else "exact"
            return oc
        if d == 0:
            first = why
    oc.detail = first
    return oc


def _compare(ref, kai, start, d, n, mask=0xFFFFFFFF):
    for t in range(start, n - d):
        if kai.trace[t] != ref.trace[t + d]:
            return False, f"pins differ at clock {t}: kairos {kai.trace[t]} ref {ref.trace[t + d]}"
        if kai.irqs[t] != ref.irqs[t + d]:
            return False, f"irq flags differ at clock {t}: kairos {kai.irqs[t]} ref {ref.irqs[t + d]}"
    kp = [(c + d, e, v & mask) for c, e, v in kai.pops if c >= start and c + d < n]
    rp = [(c, e, v & mask) for c, e, v in ref.pops if c >= start + d and c < n]
    if kp != rp:
        return False, f"RX FIFO pops differ: kairos {kp[:6]} ref {rp[:6]}"
    return True, ""


def waveform(res, pin_index):
    return "".join(step[pin_index] for step in res.trace)
