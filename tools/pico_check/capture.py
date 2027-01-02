"""Logic-analyser capture readers (and writers, for synthetic test captures). Pure Python, no dependencies.

Readers produce a Capture: per channel name, the level at the capture start and the list of (time_s, level)
changes. Supported inputs:
  * sigrok session files (.sr, what PulseView saves; a zip with a `metadata` INI and raw `logic-1-*` chunks),
    read directly, so sigrok-cli is not needed;
  * VCD (.vcd; PulseView "Export > Value Change Dump", Saleae Logic 2 "Export data > VCD");
  * CSV (.csv): sigrok/PulseView CSV export (one row per sample, optional time column, `;` comment lines
    with the samplerate) and Saleae Logic 2 digital CSV (`Time [s],Channel 0,...`, one row per change).
The formats are implemented from their public descriptions; they have been exercised here only with files
written by this module (no real PulseView / Logic 2 export was available), see docs/pico-check.md.
"""
import bisect
import configparser
import io
import re
import zipfile


class CaptureError(ValueError):
    pass


class Capture:
    def __init__(self, t_start, t_end, samplerate=None):
        self.t_start, self.t_end, self.samplerate = t_start, t_end, samplerate
        self.end_known = True
        self.init = {}        # name -> level at t_start
        self.times = {}       # name -> [t, ...] change times (ascending)
        self.levels = {}      # name -> [level after change, ...]

    def add(self, name, init, changes):
        self.init[name] = init
        self.times[name] = [t for t, _ in changes]
        self.levels[name] = [v for _, v in changes]

    @property
    def names(self):
        return list(self.init)

    def level(self, name, t):
        i = bisect.bisect_right(self.times[name], t)
        return self.levels[name][i - 1] if i else self.init[name]

    def edges(self, name, t0=float("-inf"), t1=float("inf")):
        ts = self.times[name]
        a, b = bisect.bisect_left(ts, t0), bisect.bisect_right(ts, t1)
        return [(ts[i], self.levels[name][i]) for i in range(a, b)]


def channel_index(name):
    m = re.search(r"(\d+)\s*$", name)
    return int(m.group(1)) if m else None


def parse_rate(s):
    """'24 MHz', '24MHz', '500 kHz', '24000000' -> Hz."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([kKmMgG]?)(?:[hH][zZ])?\s*", s)
    if not m:
        raise CaptureError(f"cannot parse samplerate {s!r}")
    return float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[m.group(2).lower()]


def _from_samples(data, unitsize, names, rate):
    """Per-sample bytes (bit i of each little-endian sample word = channel i) -> Capture."""
    n = len(data) // unitsize
    cap = Capture(0.0, n / rate, rate)
    if unitsize == 1:
        vals = data
    else:
        vals = [int.from_bytes(data[i * unitsize:(i + 1) * unitsize], "little") for i in range(n)]
    changes = {nm: [] for nm in names}
    if n == 0:
        raise CaptureError("capture has no samples")
    prev = vals[0]
    for i in range(1, n):
        v = vals[i]
        if v != prev:
            d = v ^ prev
            for bit, nm in enumerate(names):
                if (d >> bit) & 1:
                    changes[nm].append((i / rate, (v >> bit) & 1))
            prev = v
    for bit, nm in enumerate(names):
        cap.add(nm, (vals[0] >> bit) & 1, changes[nm])
    return cap


# ------------------------------------------------------------------------------------------------ .sr
def load_sr(path):
    with zipfile.ZipFile(path) as z:
        meta = configparser.ConfigParser(interpolation=None)
        meta.read_string(z.read("metadata").decode())
        dev = next((s for s in meta.sections() if s.startswith("device")), None)
        if dev is None:
            raise CaptureError(".sr metadata has no [device] section")
        d = meta[dev]
        rate = parse_rate(d.get("samplerate", ""))
        total = int(d.get("total probes", "0"))
        unitsize = int(d.get("unitsize", "1"))
        names = [d.get(f"probe{i + 1}", f"D{i}") for i in range(total)]
        base = d.get("capturefile", "logic-1")
        chunks = sorted((n for n in z.namelist() if n == base or n.startswith(base + "-")),
                        key=lambda n: int(n.rsplit("-", 1)[1]) if n != base else 0)
        if not chunks:
            raise CaptureError(f".sr has no {base} data")
        data = b"".join(z.read(n) for n in chunks)
    return _from_samples(data, unitsize, names, rate)


def write_sr(path, rate, names, samples, chunk=1 << 20):
    """samples: bytes, one byte per sample (<= 8 channels)."""
    meta = ["[global]", "sigrok version=0.5.2", "", "[device 1]", "capturefile=logic-1",
            f"total probes={len(names)}", f"samplerate={_rate_str(rate)}", "total analog=0"]
    meta += [f"probe{i + 1}={n}" for i, n in enumerate(names)] + ["unitsize=1", ""]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("version", "2")
        z.writestr("metadata", "\n".join(meta))
        for k in range(0, max(1, len(samples)), chunk):
            z.writestr(f"logic-1-{k // chunk + 1}", bytes(samples[k:k + chunk]))


def _rate_str(rate):
    for div, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if rate >= div and abs(rate / div - round(rate / div)) < 1e-9:
            return f"{int(round(rate / div))} {unit}"
    return f"{int(rate)} Hz"


# ------------------------------------------------------------------------------------------------ VCD
_TS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}


def load_vcd(path):
    text = open(path, encoding="ascii", errors="replace").read()
    m = re.search(r"\$timescale\s+(\d+)\s*([munpf]?s)\s+\$end", text)
    scale = int(m.group(1)) * _TS[m.group(2)] if m else 1e-9
    ids = {}
    for vm in re.finditer(r"\$var\s+\S+\s+(\d+)\s+(\S+)\s+(.+?)\s+\$end", text):
        if vm.group(1) == "1":
            ids[vm.group(2)] = vm.group(3).split()[0]
    if not ids:
        raise CaptureError("VCD declares no 1-bit signals")
    body = text[text.find("$enddefinitions"):]
    body = body[body.find("$end") + 4:]
    init, changes, t, t_first = {}, {n: [] for n in ids.values()}, 0, None
    for tok in body.split():
        if tok.startswith("#"):
            t = int(tok[1:]) * scale
            if t_first is None:
                t_first = t
        elif tok[0] in "01xXzZ" and tok[1:] in ids:
            v = 1 if tok[0] == "1" else 0
            nm = ids[tok[1:]]
            if nm not in init and (t_first is None or t == t_first):
                init[nm] = v
            else:
                changes[nm].append((t, v))
        elif tok.startswith("$"):
            continue
    t_end = t
    cap = Capture(t_first or 0.0, t_end)
    for nm in ids.values():
        ch = [(tt, v) for tt, v in changes[nm]]
        cap.add(nm, init.get(nm, 0), ch)
    return cap


def write_vcd(path, t_start, t_end, init, changes, timescale_ns=1):
    """init: {name: level}; changes: {name: [(t_s, level)]}."""
    names = list(init)
    ids = {n: chr(33 + i) for i, n in enumerate(names)}
    out = io.StringIO()
    out.write(f"$timescale {timescale_ns} ns $end\n$scope module pico $end\n")
    for n in names:
        out.write(f"$var wire 1 {ids[n]} {n} $end\n")
    out.write("$upscope $end\n$enddefinitions $end\n")
    q = lambda t: int(round((t - t_start) / (timescale_ns * 1e-9)))  # noqa: E731
    out.write("#0\n" + "".join(f"{init[n]}{ids[n]}\n" for n in names))
    ev = sorted((q(t), n, v) for n in names for t, v in changes[n])
    last = None
    for tq, n, v in ev:
        if tq != last:
            out.write(f"#{tq}\n")
            last = tq
        out.write(f"{v}{ids[n]}\n")
    out.write(f"#{q(t_end)}\n")
    open(path, "w").write(out.getvalue())


# ------------------------------------------------------------------------------------------------ CSV
_TUNIT = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9}


def load_csv(path, samplerate=None):
    rate = samplerate
    rows, header = [], None
    for ln in open(path, encoding="utf-8", errors="replace"):
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith(";"):
            m = re.search(r"[Ss]amplerate:\s*(.+)$", ln)
            if m and rate is None:
                rate = parse_rate(m.group(1))
            continue
        f = [x.strip().strip('"') for x in ln.split(",")]
        if header is None and not _numeric(f[0]):
            header = f
            continue
        rows.append(f)
    if not rows:
        raise CaptureError("CSV has no data rows")
    ncol = len(rows[0])
    if header is None:
        header = [f"D{i}" for i in range(ncol)]
    tcol = 0 if re.match(r"\s*time", header[0], re.I) else None
    names = header[1:] if tcol == 0 else header
    if tcol == 0:
        m = re.search(r"\[(\w+)\]", header[0])
        unit = _TUNIT.get(m.group(1), 1.0) if m else 1.0
        times = [float(r[0]) * unit for r in rows]
        vals = [[int(float(x)) for x in r[1:]] for r in rows]
        cap = Capture(times[0], times[-1], rate)
        for j, nm in enumerate(names):
            ch, prev = [], vals[0][j]
            for t, v in zip(times[1:], vals[1:]):
                if v[j] != prev:
                    ch.append((t, v[j]))
                    prev = v[j]
            cap.add(nm, vals[0][j], ch)
        if rate is not None:
            cap.t_end = times[-1] + 1.0 / rate
        else:
            # one row per change (Saleae Logic 2): the file does not say when the capture ended
            cap.t_end = float("inf")
            cap.end_known = False
        return cap
    if rate is None:
        raise CaptureError("CSV without a time column needs the samplerate (--samplerate)")
    data = bytes(sum((int(float(x)) & 1) << j for j, x in enumerate(r)) for r in rows)
    if len(names) > 8:
        raise CaptureError("CSV without a time column: at most 8 channels supported")
    return _from_samples(data, 1, names, rate)


def _numeric(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def write_csv_sigrok(path, rate, names, samples):
    """sigrok-style CSV: comment lines, header row, one row per sample, no time column."""
    with open(path, "w") as f:
        f.write(f"; CSV, generated by pico_check synthetic writer\n; Samplerate: {_rate_str(rate)}\n")
        f.write(",".join(names) + "\n")
        for s in samples:
            f.write(",".join(str((s >> j) & 1) for j in range(len(names))) + "\n")


def write_csv_saleae(path, t_start, init, changes):
    """Saleae Logic 2 style digital CSV: one row per change, time in seconds."""
    names = list(init)
    ev = sorted({t for n in names for t, _ in changes[n]})
    cur = dict(init)
    idx = {n: 0 for n in names}
    with open(path, "w") as f:
        f.write("Time [s]," + ",".join(names) + "\n")
        f.write(f"{t_start:.9f}," + ",".join(str(cur[n]) for n in names) + "\n")
        for t in ev:
            for n in names:
                ch = changes[n]
                while idx[n] < len(ch) and ch[idx[n]][0] <= t:
                    cur[n] = ch[idx[n]][1]
                    idx[n] += 1
            f.write(f"{t:.9f}," + ",".join(str(cur[n]) for n in names) + "\n")


def load_capture(path, samplerate=None):
    p = path.lower()
    if p.endswith(".sr"):
        return load_sr(path)
    if p.endswith(".vcd"):
        return load_vcd(path)
    if p.endswith(".csv") or p.endswith(".txt"):
        return load_csv(path, samplerate)
    raise CaptureError(f"unknown capture format: {path} (use .sr, .vcd or .csv)")


def render_samples(init, changes, names, rate, t_start, t_end):
    """Sample change lists at `rate` -> bytes (bit j = names[j])."""
    n = int((t_end - t_start) * rate)
    out = bytearray(n)
    for j, nm in enumerate(names):
        lv, k = init[nm], 0
        ch = changes[nm]
        for i in range(n):
            t = t_start + i / rate
            while k < len(ch) and ch[k][0] <= t:
                lv = ch[k][1]
                k += 1
            if lv:
                out[i] |= 1 << j
    return bytes(out)
