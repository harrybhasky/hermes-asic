"""Glue between the page and the repo's tools. Runs inside Pyodide, and under plain CPython in the tests.

There is no PIO or Kairos logic here: translation is pio2kairos.translate, simulation and matching are
pio_cosim.run_case. This file turns the page's form into a pio_cosim.Case and the outcome into JSON.

A "request" is the page's form as a dict:
    source    pioasm text
    sms       one dict per state machine / engine: program, setup (SmSetup fields, pins as names or indices),
              pre (TX words queued before enable), tx (TX words streamed while there is room)
    cycles    clocks to simulate
    stimulus  text, one pin per line (see parse_stimulus)
    example   name of the pio_corpus case the form was filled from, or None
"""
import dataclasses
import json
import os
import re
import tempfile
import traceback

import pio2kairos
import pio_corpus
import pio_cosim
import pio_ref
from kairos.disasm import disassemble
from pio2kairos import PIN_NAMES, SmSetup

MAX_CYCLES = 50000
MAX_ENGINES = 2
PIN_FIELDS = ("in_base", "out_base", "set_base", "sideset_base", "jmp_pin")
PIN_LISTS = ("oe_inverted", "out_inverted", "sync_bypass", "in_inverted")
PIN_DICTS = ("init_pins", "init_dirs", "gpio_map")
SIM_FILE = os.path.join(tempfile.gettempdir(), "playground.pio")


class UserError(Exception):
    """Something in the form is wrong; the message is shown as is."""


# ------------------------------------------------------------------------------------ setup <-> JSON
def pin_index(p):
    if isinstance(p, str) and p.strip().lower() in PIN_NAMES:
        return PIN_NAMES.index(p.strip().lower())
    try:
        n = int(p)
    except (TypeError, ValueError):
        n = -1
    if isinstance(p, bool) or not 0 <= n < 32:
        raise UserError(f"unknown pin {p!r}: use uio0-7, uo0-7, ui0-7, v0-7 or an index 0-31")
    return n


def setup_to_json(setup):
    """Non-default SmSetup fields, with pin names instead of indices."""
    out, ref = {}, SmSetup()
    for f in dataclasses.fields(SmSetup):
        v = getattr(setup, f.name)
        if v == getattr(ref, f.name):
            continue
        if f.name in PIN_FIELDS:
            v = PIN_NAMES[v]
        elif f.name in PIN_LISTS:
            v = [PIN_NAMES[p] for p in v]
        elif f.name in PIN_DICTS:
            v = {(str(k) if f.name == "gpio_map" else PIN_NAMES[int(k)]):
                 (PIN_NAMES[x] if f.name == "gpio_map" else x) for k, x in v.items()}
        out[f.name] = v
    return out


def setup_from_json(d):
    if not isinstance(d, dict):
        raise UserError("the setup must be a JSON object")
    d = dict(d)
    known = {f.name for f in dataclasses.fields(SmSetup)}
    for k in d:
        if k not in known:
            raise UserError(f"unknown setup field {k!r}; known: {', '.join(sorted(known))}")
    for k in PIN_FIELDS:
        if d.get(k) is not None:
            d[k] = pin_index(d[k])
    for k in PIN_LISTS:
        if k in d:
            d[k] = [pin_index(p) for p in d[k]]
    for k in PIN_DICTS:
        if k in d:
            d[k] = {(int(a) if k == "gpio_map" else pin_index(a)): (pin_index(b) if k == "gpio_map" else int(b))
                    for a, b in d[k].items()}
    return pio2kairos.setup_from_dict(d)


# ------------------------------------------------------------------------------------ stimulus
class Stimulus:
    """Input levels for the pins named in the stimulus text, as a pio_cosim device."""

    def __init__(self, pins):
        self.pins = pins            # pin -> function(t, drive)

    def __call__(self):
        return self

    def step(self, t, drive):
        return {p: f(t, drive) for p, f in self.pins.items()}


def _levels(seq):
    return lambda t, drive: seq[t] if t < len(seq) else seq[-1]


def parse_stimulus(text, cycles):
    """One input per line, `pin: kind args`. Returns a Stimulus, or None if there is none.

        ui0: high | low                   constant level
        ui0: clock 6                      square wave, 6 clocks per half period
        ui0: uart 8 0x41 0x7e             8n1 bytes, 8 clocks per bit, idle high
        ui0: bits 8 1011001               one level per 8 clocks, holds the last one
        ui0: runs 1*20 0*8 1*8            level*clocks
        ui0: random 6 [seed]              a new random level every 6 clocks (repeatable)
        uio0: pullup                      high unless the chip drives it low (open-drain bus)
        ui0: wire uo1                     connected to one of the chip's own pins (loopback)
    """
    pins = {}
    for n, raw in enumerate((text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name, colon, spec = line.partition(":")
        w = spec.split()
        if not colon or not w:
            raise UserError(f"stimulus line {n}: expected `pin: kind args`, got {line!r}")
        pin = pin_index(name.strip())
        if 8 <= pin < 16 or pin >= 24:
            raise UserError(f"stimulus line {n}: {PIN_NAMES[pin]} is not an input (use ui0-7 or uio0-7)")
        try:
            pins[pin] = _stimulus_kind(w[0].lower(), w[1:], pin, cycles)
        except (ValueError, IndexError):
            raise UserError(f"stimulus line {n}: cannot read {spec.strip()!r}") from None
    return Stimulus(pins) if pins else None


def _stimulus_kind(kind, a, pin, cycles):
    def period(s):
        v = int(s, 0)
        if v < 1:
            raise ValueError
        return v
    if kind in ("high", "low"):
        return _levels([1 if kind == "high" else 0])
    if kind == "clock":
        h = period(a[0])
        return lambda t, drive: (t // h) & 1
    if kind == "uart":
        return _levels(pio_corpus.uart_levels([int(x, 0) & 0xFF for x in a[1:]], min(period(a[0]), cycles)))
    if kind == "bits":
        h, bits = period(a[0]), [int(c, 2) for c in "".join(a[1:])]
        if not bits:
            raise ValueError
        return lambda t, drive: bits[min(t // h, len(bits) - 1)]
    if kind == "runs":
        seq = []
        for r in a:
            lv, _, cnt = r.partition("*")
            seq += [int(lv, 2)] * min(int(cnt), cycles)
        if not seq:
            raise ValueError
        return _levels(seq)
    if kind == "random":
        h, s, seq = period(a[0]), int(a[1], 0) if len(a) > 1 else pin + 1, []
        s = (s * 2654435761 & 0xFFFFFFFF) or 1
        for _ in range(cycles // h + 1):         # xorshift32: same levels on every platform
            s ^= (s << 13) & 0xFFFFFFFF
            s ^= s >> 17
            s ^= (s << 5) & 0xFFFFFFFF
            seq.append((s >> 16) & 1)
        return lambda t, drive: seq[min(t // h, len(seq) - 1)]
    if kind == "pullup":
        return lambda t, drive: drive[pin][1] if drive[pin][0] else 1
    if kind == "wire":
        src = pin_index(a[0])
        return lambda t, drive: drive[src][1] if drive[src][0] else 0
    raise UserError(f"unknown stimulus kind {kind!r}")


class _Recorder:
    """Wraps a device factory and keeps the input levels each simulation run was given."""

    def __init__(self, factory):
        self.factory, self.runs = factory, []

    def __call__(self):
        dev, log = self.factory(), []
        self.runs.append(log)

        class Rec:
            def step(self, t, drive):
                lv = dev.step(t, drive)
                log.append(dict(lv))
                return lv
        return Rec()


# ------------------------------------------------------------------------------------ examples
def _case_source(case):
    """The case's .pio text. Two-SM cases that use two files get both, one after the other."""
    files = list(dict.fromkeys(sm.pio_file or case.pio_file for sm in case.sms))
    return "\n".join(open(os.path.join(pio_cosim.PIO_DIR, f)).read() for f in files)


def example_request(name):
    """The form contents for a pio_corpus case."""
    case = pio_corpus.CASES_BY_NAME[name]
    return {"source": _case_source(case), "cycles": case.cycles, "example": name,
            "stimulus": f"example {name}" if case.device or case.irq_stim else "",
            "sms": [{"program": sm.program, "setup": setup_to_json(sm.setup), "pre": list(sm.pre),
                     "tx": list(sm.tx)} for sm in case.sms]}


def examples():
    return [{"name": c.name, "file": c.pio_file, "unsupported": c.expect_unsupported, "gap": bool(c.known_gap)}
            for c in pio_corpus.CASES]


def programs(source):
    return pio2kairos.programs_in(source)


# ------------------------------------------------------------------------------------ building a case
def _words(v, what):
    try:
        return [int(str(x), 0) & 0xFFFFFFFF for x in v]
    except (ValueError, TypeError):
        raise UserError(f"{what}: expected numbers like 0x55 or 85") from None


def _used_pins(req_sms, source):
    """Pins the program can drive: its OUT, SET and side-set groups."""
    pins = set()
    for sm in req_sms:
        s, ps = sm.setup, pio2kairos.parse(source, sm.program)
        for base, n in ((s.out_base, s.out_count), (s.set_base, s.set_count), (s.sideset_base, ps.side_bits)):
            if base is not None:
                pins |= {(base + i) % 32 for i in range(n)}
    return sorted(pins)


def build_case(req):
    """Return (case, notes). An untouched example is its pio_corpus case, protocol checks included."""
    name = req.get("example")
    if name and req == example_request(name):
        return pio_corpus.CASES_BY_NAME[name], []
    notes = []
    source, cycles = req["source"], int(req["cycles"])
    if not 1 <= cycles <= MAX_CYCLES:
        raise UserError(f"clocks must be between 1 and {MAX_CYCLES}")
    if not 1 <= len(req["sms"]) <= MAX_ENGINES:
        raise UserError("Kairos has 2 engines: give one or two programs")
    with open(SIM_FILE, "w") as f:
        f.write(source)
    sms = []
    for d in req["sms"]:
        setup = setup_from_json(d["setup"])
        ps = pio2kairos.parse(source, d["program"])
        if ps.clock_div and ps.clock_div != setup.clkdiv:
            # the translator reads .clock_div from the file; the reference only reads the setup
            notes.append(f"{ps.name}: .clock_div {ps.clock_div:g} in the file overrides clkdiv {setup.clkdiv:g}")
            setup.clkdiv = ps.clock_div
        sms.append(pio_cosim.SmSpec(d["program"], setup, tx=_words(d.get("tx", []), "TX words"),
                                    pre=_words(d.get("pre", []), "preloaded words")))
    extra = {}
    m = re.fullmatch(r"\s*example\s+(\S+)\s*", req.get("stimulus") or "")
    if m:
        ex = pio_corpus.CASES_BY_NAME.get(m.group(1))
        if ex is None:
            raise UserError(f"stimulus: no example {m.group(1)!r}")
        extra = {"device": ex.device, "irq_stim": ex.irq_stim, "rx_mask": ex.rx_mask}
    else:
        extra = {"device": parse_stimulus(req.get("stimulus"), cycles)}
    # absolute path: pio_cosim joins it to examples/pio, which leaves an absolute path unchanged
    return pio_cosim.Case("playground", SIM_FILE, sms, cycles, _used_pins(sms, source), mode="shift",
                          **extra), notes


# ------------------------------------------------------------------------------------ results -> JSON
def rle(levels):
    """[[start, level], ...] for a sequence of levels."""
    out = []
    for t, v in enumerate(levels):
        if not out or out[-1][1] != v:
            out.append([t, v])
    return out


def _spans(a, b, start, d):
    """[[from, to), ...] in reference clocks where Kairos, moved d clocks later, differs from the reference."""
    out = []
    for t in range(start + d, len(a)):
        if a[t] != b[t - d]:
            if out and out[-1][1] == t:
                out[-1][1] = t + 1
            else:
                out.append([t, t + 1])
    return out


def _first_pop_difference(ref, kai, start, d, n, mask):
    """Same window and mask as pio_cosim._compare. Returns (reference clock, text) or None."""
    r = [(c, e, v & mask) for c, e, v in ref.pops if c >= start + d and c < n]
    k = [(c + d, e, v & mask) for c, e, v in kai.pops if c >= start and c + d < n]
    for i in range(max(len(r), len(k))):
        x, y = (q[i] if i < len(q) else None for q in (r, k))
        if x != y:
            def show(p):
                return f"0x{p[2]:08x} at clock {p[0]}" if p else "nothing"
            return min(p[0] for p in (x, y) if p), f"RX word {i}: PIO {show(x)}, Kairos {show(y)}"
    return None


def _view(case, oc, lanes, d):
    """Differences with the Kairos traces drawn d clocks later."""
    start, n = oc.kai.start, case.cycles
    spans = {ln["id"]: _spans(ln["_ref"], ln["_kai"], start, d) for ln in lanes if ln["kind"] != "in"}
    firsts = [(s[0][0], 0, ln["label"]) for ln in lanes if (s := spans.get(ln["id"]))]
    pop = _first_pop_difference(oc.ref, oc.kai, start, d, n, case.rx_mask)
    first = None
    if firsts:
        t = min(firsts)[0]
        first = {"clock": t, "what": ", ".join(lb for c, _, lb in firsts if c == t)}
        for ln in lanes:
            if ln["label"] == first["what"].split(", ")[0]:
                first["detail"] = f"{ln['label']}: PIO {ln['_ref'][t]}, Kairos {ln['_kai'][t - d]}"
    if pop and (first is None or pop[0] < first["clock"]):
        first = {"clock": pop[0], "what": "RX FIFO", "detail": pop[1]}
    return {"shift": d, "first": first, "spans": spans}


def _lanes(case, ref, kai, inputs):
    """One lane per compared pin, per input pin the stimulus drives, and per IRQ flag that is ever set."""
    lanes = []
    for i, p in enumerate(case.compare_pins):
        lanes.append({"id": f"p{p}", "label": PIN_NAMES[p], "kind": "out", "_ref": [s[i] for s in ref.trace],
                      "_kai": [s[i] for s in kai.trace] if kai else None})
    ref_in, kai_in = inputs
    for p in sorted({p for p in (ref_in[0] if ref_in else {})}):
        lanes.append({"id": f"i{p}", "label": PIN_NAMES[p] + " in", "kind": "in",
                      "_ref": [str(s[p]) for s in ref_in], "_kai": [str(s[p]) for s in kai_in] if kai_in else None})
    for f in range(8):
        r = [str(s[f]) for s in ref.irqs]
        k = [str(s[f]) for s in kai.irqs] if kai else None
        if "1" in r or (k and "1" in k):
            lanes.append({"id": f"f{f}", "label": f"irq {f}", "kind": "irq", "_ref": r, "_kai": k})
    return lanes


def _translation_json(tr):
    return {"name": tr.name, "ok": tr.ok, "timing_preserved": tr.timing_preserved, "pio_words": tr.pio_words,
            "kairos_words": tr.kairos_words, "mappings": [dataclasses.asdict(m) for m in tr.mappings],
            "prologue": tr.prologue, "notes": tr.notes, "timing_notes": tr.timing_notes,
            "unsupported": tr.unsupported, "report": tr.report(), "kasm": tr.kasm,
            "listing": disassemble(tr.program.words) if tr.program else []}


def _verdict(case, oc):
    if oc.match and case.mode == "decoded":
        return "decoded", "The bits on the wire decode to the same data. The clock-by-clock timing differs."
    if oc.match and not oc.shift:
        return "exact", "Every pin, IRQ flag and RX word matches on every clock."
    if oc.match:
        return "shifted", f"Same waveform, with Kairos {oc.shift} clock{'s' * (oc.shift > 1)} earlier."
    if case.known_gap:
        return "gap", case.known_gap
    return "diverges", oc.detail


def run(req):
    """Translate, simulate both sides, compare. Always returns a dict; `error` is set if a stage failed."""
    out = {"translations": [], "notes": [], "error": None, "sim": None}
    try:
        case, out["notes"] = build_case(req)
        trs = pio_cosim.translate_case(case)
        out["translations"] = [_translation_json(t) for t in trs]
    except (UserError, pio2kairos.PioSyntaxError) as e:
        out["error"] = {"stage": "input", "message": str(e)}
        return out
    except Exception as e:      # the parser raises plain Index/Key/ValueErrors on input it does not expect
        hint = (" (known limit of the tools' expression evaluator: a 0 on the right of an operator, as in `1 << 0`)"
                if isinstance(e, ZeroDivisionError) else "")
        out["error"] = {"stage": "translator", "message": f"{type(e).__name__}: {e}{hint}",
                        "trace": traceback.format_exc()}
        return out

    rec = _Recorder(case.device) if case.device else None
    traced = dataclasses.replace(case, device=rec) if rec else case
    try:
        if all(t.ok for t in trs):
            oc = pio_cosim.run_case(traced)
            ref, kai = oc.ref, oc.kai
            # run_case makes two devices per side (initial pads, then the run): Kairos first
            inputs = (rec.runs[3], rec.runs[1]) if rec else (None, None)
        else:                   # nothing to run on Kairos, but the original still runs
            ref, kai, oc = pio_cosim.run_ref(traced, [0] * len(case.sms)), None, None
            inputs = (rec.runs[1], None) if rec else (None, None)
    except pio_ref.PioAsmError as e:
        out["error"] = {"stage": "pio_ref", "message": str(e)}
        return out
    except Exception as e:
        out["error"] = {"stage": "simulation", "message": f"{type(e).__name__}: {e}",
                        "trace": traceback.format_exc()}
        return out

    lanes = _lanes(case, ref, kai, inputs)
    sim = {"cycles": case.cycles, "start": ref.start, "views": [],
           "pops": {"ref": ref.pops, "kai": kai.pops if kai else None}}
    if oc:
        sim["verdict"], sim["verdict_text"] = _verdict(case, oc)
        sim["views"] = [_view(case, oc, lanes, d) for d in range(case.max_shift + 1)]
        sim["match_shift"] = oc.shift
        if case.mode == "decoded":
            sim["decoded"] = {"ref": case.decode(ref), "kai": case.decode(kai)}
        if case.check:
            sim["checked"] = True       # run_case ran it on the reference output; it raises on failure
    else:
        sim["verdict"], sim["verdict_text"] = "unsupported", "Only the original program was run."
    sim["lanes"] = [{"id": ln["id"], "label": ln["label"], "kind": ln["kind"], "ref": rle(ln["_ref"]),
                     "kai": rle(ln["_kai"]) if ln["_kai"] else None} for ln in lanes]
    out["sim"] = sim
    return out


# ------------------------------------------------------------------------------------ entry point for JS
def call(name, arg):
    """JSON in, JSON out, so no Python object proxies cross into JavaScript."""
    from setup_guess import guess
    fn = {"run": run, "guess": lambda a: guess(a["source"], a["program"]), "programs": programs,
          "examples": lambda a: examples(), "example": example_request}[name]
    return json.dumps(fn(json.loads(arg)), default=str)
