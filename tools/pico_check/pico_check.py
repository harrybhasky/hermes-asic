#!/usr/bin/env python3
"""pico-check: compare tools/pio_ref.py against a real RP2040 on a deterministic sample of census programs.

Subcommands (docs/pico-check.md has the full procedure):
  sample    pick the deterministic stratified sample (writes tools/pico_check/sample.json)      [census host]
  prepare   build test cases (.bin for the firmware, .json with the pio_ref expected trace)     [census host]
  run       send one case to the Pico over USB serial, collect the RX FIFO words               [Mac, Pico]
  compare   read a logic-analyser capture, compare it (and the RX words) with the expectation  [anywhere]
  report    compare every case in a directory that has a capture next to it                   [anywhere]
  selftest  synthetic-capture round trip through every capture format for one case           [anywhere]
  boardsim  re-simulate each prepared .bin as the whole board (both SMs, clkdiv, 2-flop sync)
            in pio_ref at system-clock granularity; must reproduce the .json expectation      [census host]

`run`, `compare`, `report` and `selftest` need only this directory (and pyserial for `run`).
"""
import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import capture as CAP  # noqa: E402
import case_format as F  # noqa: E402

SAMPLE_JSON = os.path.join(HERE, "sample.json")
SAMPLE_SEED = "kairos-pico-check-2027"
STRATA = [   # (name, quota, description)
    ("in-rx", 10, "reads stimulus inputs and pushes RX words"),
    ("in-pins", 10, "reads stimulus inputs, drives pins, no RX words"),
    ("out-tx", 10, "no inputs, drives pins, consumes TX words beyond the prefill"),
    ("out-other", 10, "no inputs, drives pins, no TX consumption beyond the prefill"),
]
DEFAULT_SYS_CLK = 125_000_000


# ================================================================================================ sample
def _stratum(exp):
    a = exp["activity"]
    tx_depth = 8 if exp["setup"].get("fifo_join") == "tx" else 0 if exp["setup"].get("fifo_join") == "rx" else 4
    if exp["stim_pins"]:
        if a["rx_words"]:
            return "in-rx"
        return "in-pins" if a["pins"] else None
    if not a["pins"]:
        return None
    return "out-tx" if a["tx_words_pushed"] > tx_depth else "out-other"


def _prefilter(p):
    """Cheap exclusions from census/results.json alone (the full checks run in refmodel.build)."""
    if "tier_b" not in p or not p.get("valid"):
        return "not translated / not run in Tier B"
    if p.get("pio_version", 0) != 0:
        return "pio_version 1 (RP2350 features)"
    if p.get("pioasm_words", 99) > 30:
        return "more than 30 instructions"
    u = p["tier_a"].get("setup_info", {}).get("usage", {})
    if u.get("irq_wait_flags") or u.get("irq_waitset_flags"):
        return "waits on an IRQ flag (needs the harness IRQ events)"
    if u.get("gpio"):
        return "`wait gpio`"
    if u.get("mov_pins_src"):
        return "32-bit pin read"
    return None


def cmd_sample(a):
    import refmodel as M
    d = json.load(open(a.results))
    order = sorted(d["programs"], key=lambda p: hashlib.sha256(f"{SAMPLE_SEED}:{p['key']}".encode()).hexdigest())
    quota = {s: q for s, q, _ in STRATA}
    chosen, seen_mc, excl, scanned = [], set(), {}, 0
    for p in order:
        if all(sum(1 for c in chosen if c["stratum"] == s) >= q for s, q in quota.items()):
            break
        why = _prefilter(p)
        if why is None and p.get("mc_key") in seen_mc:
            why = "same machine code as an earlier pick"
        if why is None:
            scanned += 1
            try:
                _, exp = M.build(p, a.data, a.pioasm)
            except M.Excluded as e:
                why = str(e).split(":")[0]
            else:
                s = _stratum(exp)
                if s is None:
                    why = "no observable activity on the recorded pins or RX"
                elif sum(1 for c in chosen if c["stratum"] == s) >= quota[s]:
                    why = f"stratum {s} full"
                else:
                    seen_mc.add(p.get("mc_key"))
                    chosen.append({"key": p["key"], "name": p["name"], "mc_key": p.get("mc_key"),
                                   "repo": p["rep"]["repo"], "path": p["rep"]["path"], "commit": p["rep"]["commit"],
                                   "sha256": p["rep_sha256"], "stratum": s, "sm0_pins": exp["sm0_pins"],
                                   "stim_pins": exp["stim_pins"], "activity": exp["activity"],
                                   "census_class": exp["program"]["census_class"]})
                    continue
        excl[why] = excl.get(why, 0) + 1
    out = {"format": "pico-check-sample/1", "seed": SAMPLE_SEED, "results_generated": d.get("generated"),
           "rule": ("census programs in hash order sha256(seed:key); keep those that pass the exclusions "
                    "(refmodel.build + _prefilter), one per machine code, until every stratum quota is full"),
           "strata": [{"name": s, "quota": q, "description": t} for s, q, t in STRATA],
           "programs": chosen, "built": scanned, "exclusions_seen": dict(sorted(excl.items(), key=lambda kv: -kv[1]))}
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
        f.write("\n")
    per = ", ".join("%s=%d" % (s, sum(1 for c in chosen if c["stratum"] == s)) for s, _, _ in STRATA)
    print(f"sample: {len(chosen)} programs ({per}); built {scanned} candidates; written {a.out}")


# ================================================================================================ prepare
def cmd_prepare(a):
    import refmodel as M
    smp = json.load(open(a.sample))
    d = json.load(open(a.results))
    by_key = {(p["key"], p["name"]): p for p in d["programs"]}
    os.makedirs(a.out, exist_ok=True)
    index = []
    for i, s in enumerate(smp["programs"]):
        rec = by_key[(s["key"], s["name"])]
        case, exp = M.build(rec, a.data, a.pioasm, cycles=a.cycles)
        payload = F.encode_case(case)
        back = F.decode_case(payload)
        assert back["instr"] == case["instr"] and back["tx"] == case["tx"] and back["stim"] == case["stim"]
        stem = f"{i:02d}_{''.join(c if c.isalnum() or c in '-_' else '_' for c in s['name'])[:40]}"
        exp["case_file"] = stem + ".bin"
        exp["stratum"] = s["stratum"]
        exp["payload_sha256"] = hashlib.sha256(payload).hexdigest()
        with open(os.path.join(a.out, stem + ".bin"), "wb") as f:
            f.write(payload)
        with open(os.path.join(a.out, stem + ".json"), "w") as f:
            json.dump(exp, f, indent=0)
        index.append({"case": stem, "name": s["name"], "repo": s["repo"], "stratum": s["stratum"],
                      "sm0_pins": exp["sm0_pins"], "stim_pins": exp["stim_pins"], "bytes": len(payload)})
        print(f"{stem}: {s['repo']} {s['path']} [{s['stratum']}] SM0 pins {exp['sm0_pins']} "
              f"stimulus {exp['stim_pins']} ({len(payload)} bytes)")
    with open(os.path.join(a.out, "index.json"), "w") as f:
        json.dump({"cycles": a.cycles, "clkdiv": index and json.load(open(os.path.join(a.out, index[0]["case"] + ".json")))["clkdiv"],
                   "cases": index}, f, indent=1)
    print(f"prepared {len(index)} cases in {a.out}")


# ================================================================================================ run
def _serial(port, timeout):
    try:
        import serial
    except ImportError:
        sys.exit("pyserial is needed for `run`: python3 -m pip install pyserial")
    s = serial.Serial(port, 115200, timeout=timeout)
    s.dtr = True
    time.sleep(0.2)
    s.reset_input_buffer()
    return s


def talk(s, payload, before_go, log=print):
    """Protocol exchange on an open serial-like object s (read(n), write(b), timeout attribute):
    hello, case, READY, before_go(header, info), GO, result. Returns (info, result)."""
    hdr = F.decode_case(payload)
    s.write(b"PCKH")
    info = F.decode_response(F.read_frame(s.read))
    log(f"firmware: {info['firmware']} (format {info['format_version']}), sys clk {info['sys_clk_hz']} Hz")
    if info["format_version"] != F.FORMAT_VERSION:
        raise RuntimeError("firmware wire-format version differs from this script")
    s.write(F.frame(payload))
    r = F.decode_response(F.read_frame(s.read))
    if r["type"] != "ready":
        raise RuntimeError(f"firmware refused the case: {r}")
    before_go(hdr, info)
    run_s = hdr["n_cycles"] * hdr["clkdiv_int"] / info["sys_clk_hz"]
    s.timeout = 5.0 + run_s
    s.write(b"G")
    res = F.decode_response(F.read_frame(s.read))
    if res["type"] != "result":
        raise RuntimeError(f"firmware error: {res}")
    return info, res


def cmd_run(a):
    case_bin = a.case if a.case.endswith(".bin") else os.path.splitext(a.case)[0] + ".bin"
    case_json = os.path.splitext(case_bin)[0] + ".json"
    payload = open(case_bin, "rb").read()
    exp = json.load(open(case_json)) if os.path.exists(case_json) else {}
    s = _serial(a.port, 2.0)
    sig = []

    def before_go(hdr, info):
        run_ms = hdr["n_cycles"] * hdr["clkdiv_int"] / info["sys_clk_hz"] * 1e3
        if a.sigrok_out:
            ms = int(run_ms * 1.5 + 20)
            cmd = [a.sigrok_cli, "-d", a.sigrok_driver, "--config", f"samplerate={a.samplerate}", "--time", str(ms),
                   "--channels", "D0,D1,D2,D3,D4,D5,D6,D7", "--triggers", "D0=r", "--wait-trigger",
                   "-o", a.sigrok_out]
            print("starting:", " ".join(cmd))
            sig.append(subprocess.Popen(cmd))
            time.sleep(a.arm_delay)
        elif a.go_delay is None:
            input(f"case loaded ({hdr['n_cycles']} cycles, {run_ms:.1f} ms). Arm the analyser "
                  f"(trigger: channel 0 rising edge), then press Enter... ")
        else:
            time.sleep(a.go_delay)
    try:
        info, res = talk(s, payload, before_go)
    except (RuntimeError, TimeoutError, F.FormatError) as e:
        sys.exit(str(e))
    finally:
        s.close()
    for p in sig:
        p.wait(timeout=60)
    res["case"] = os.path.basename(case_bin)
    res["firmware"] = info["firmware"]
    res["payload_sha256"] = hashlib.sha256(payload).hexdigest()
    if exp.get("payload_sha256") and exp["payload_sha256"] != res["payload_sha256"]:
        print("warning: case .bin does not match the .json it was prepared with")
    out = a.out or os.path.splitext(case_bin)[0] + ".run.json"
    with open(out, "w") as f:
        json.dump(res, f, indent=0)
    print(f"status {res['status']} ({res['status_text']}), {res['rx_count']} RX words, run {res['run_us']} us, "
          f"TX prefill {res['prefill_tx0']}/{res['prefill_tx1']}; written {out}")


# ================================================================================================ compare
def _gpio_map(cap, exp, channel_map):
    gpio_of = {}
    for nm in cap.names:
        if channel_map and nm in channel_map:
            gpio_of[nm] = channel_map[nm]
            continue
        i = CAP.channel_index(nm)
        if i is not None and str(i) in exp["channel_gpio"] and not channel_map:
            gpio_of[nm] = exp["channel_gpio"][str(i)]
    return {g: n for n, g in gpio_of.items()}


def compare(exp, cap, run=None, sys_clk=None, channel_map=None):
    """Returns a dict: verdict ('match' | 'mismatch' | 'unusable'), details. Pure function (tests call it)."""
    res = {"case": exp.get("case_file"), "program": exp["program"]["name"], "verdict": None}
    name_of = _gpio_map(cap, exp, channel_map)
    trig = exp["trigger_gpio"]
    sm0 = list(exp["sm0_pins"])
    stim = list(exp["stim_pins"])
    missing = [g for g in [trig] + sm0 + stim if g not in name_of]

    def unusable(why, **kw):
        res.update(verdict="unusable", reason=why, **kw)
        return res
    if missing:
        return unusable(f"capture has no channel for GPIO {missing}")
    clk = sys_clk or (run or {}).get("sys_clk_hz") or DEFAULT_SYS_CLK
    P0 = exp["clkdiv"] / clk
    N = exp["cycles"]
    tn = name_of[trig]
    # The trigger pin is a cycle clock: low before the enable, then high after even PIO cycles and low after
    # odd ones. Its first rising edge is the end of SM0's cycle 0 (A); every later edge is one PIO clock.
    tedges = cap.edges(tn)
    rises = [t for t, v in tedges if v == 1]
    if not rises:
        return unusable("no rising edge on the trigger channel" +
                        (" (it is high from the capture start: arm the analyser before sending GO)"
                         if cap.init[tn] else ""))
    E = rises[0]
    if E - cap.t_start < P0:
        res["warning"] = "capture starts less than one PIO cycle before the trigger (pre-enable state not checked)"
    clk_edges = [t for t, _ in cap.edges(tn, E, E + (N + 0.5) * P0 * 1.01)]
    if len(clk_edges) < N:
        k_end = int((cap.t_end - E) / P0)
        if k_end < N:
            return unusable(f"capture ends at PIO cycle {k_end} of {N}: capture longer")
        return unusable(f"trigger/cycle-clock channel has {len(clk_edges)} edges in the first {N} cycles, expected "
                        f"{N} (samplerate setting wrong, or the Pico reset?)")
    pts = list(enumerate(clk_edges[:N]))
    n = len(pts)
    mk = sum(k for k, _ in pts) / n
    mt = sum(t for _, t in pts) / n
    P = sum((k - mk) * (t - mt) for k, t in pts) / sum((k - mk) ** 2 for k, _ in pts)
    A = mt - P * mk
    res["period_s"], res["period_error_ppm"] = P, (P / P0 - 1) * 1e6
    if abs(P / P0 - 1) > 0.005:
        return unusable(f"PIO cycle period {P * 1e9:.1f} ns differs from the expected {P0 * 1e9:.1f} ns by "
                        f"{(P / P0 - 1) * 100:.2f} % (wrong samplerate setting or system clock?)")
    # every edge of a recorded pin lies on a PIO clock edge (same output path as the cycle clock)
    for g in sm0 + stim:
        for t, _ in cap.edges(name_of[g], A - 0.5 * P, A + (N - 0.5) * P):
            pts.append((round((t - A) / P), t))
    resid = max(abs(t - (A + k * P)) for k, t in pts)
    res["grid_residual_cycles"] = resid / P
    if resid > 0.3 * P:
        return unusable(f"edges are off the PIO cycle grid by up to {resid / P:.2f} cycles (samplerate too low, "
                        "glitches or wrong divider?)")
    if not cap.end_known:
        res["warning"] = (res.get("warning", "") + "; " if res.get("warning") else "") + \
            "capture end unknown (change-list CSV): make sure the capture covered the whole run"
    if cap.t_end < A + N * P:
        return unusable(f"capture ends at PIO cycle {int((cap.t_end - A) / P)} of {N}: capture longer")
    if cap.samplerate and cap.samplerate * P < 4:
        return unusable(f"samplerate {cap.samplerate:.0f} Hz gives < 4 samples per PIO cycle")

    def lvl(ch):
        return 0 if ch == "Z" else int(ch)
    stim_bad, sm0_bad, soft, n_bad_cycles = None, None, 0, 0
    if cap.t_start <= A - P:
        ts = A - 0.5 * P
        for g in stim:
            if cap.level(name_of[g], ts) != int(exp["stimulus"][str(g)][0]):
                stim_bad = stim_bad or (-1, g)
        bad = [g for g in sm0 if cap.level(name_of[g], ts) != lvl(exp["expected_init"][str(g)])]
        if bad:
            sm0_bad, n_bad_cycles = (-1, bad), 1
        res["pre_trigger_checked"] = True
    else:
        res["pre_trigger_checked"] = False
    for t in range(N):
        ts = A + (t + 0.5) * P
        if cap.level(tn, ts) != 1 - (t & 1):
            return unusable(f"trigger/cycle-clock pattern broken at PIO cycle {t} (Pico reset, glitch or wrong "
                            "samplerate?)")
        for g in stim:
            if stim_bad is None and cap.level(name_of[g], ts) != int(exp["stimulus"][str(g)][t + 1]):
                stim_bad = (t, g)
        bad = []
        for g in sm0:
            e = exp["expected"][str(g)]
            obs = cap.level(name_of[g], ts)
            if obs == lvl(e[t]):
                continue
            recent = e[max(0, t - 2):t] + ("" if t >= 2 else exp["expected_init"][str(g)])
            if e[t] == "Z" and "1" in recent:
                soft += 1        # undriven pin still decaying through the pull-down: not judged
                continue
            bad.append(g)
        if bad:
            n_bad_cycles += 1
            if sm0_bad is None:
                sm0_bad = (t, bad)
    res["soft_z_samples"] = soft
    if sm0_bad is not None:
        t, pins = sm0_bad
        res["first_mismatch"] = {
            "cycle": t, "gpios": pins, "channels": [name_of[g] for g in pins],
            "expected": {str(g): (exp["expected_init"][str(g)] if t < 0 else exp["expected"][str(g)][t]) for g in pins},
            "observed": {str(g): cap.level(name_of[g], A + (t + 0.5) * P) for g in pins},
            "expected_window": {str(g): exp["expected"][str(g)][max(0, t - 8):t + 8] for g in pins},
            "observed_window": {str(g): "".join(str(cap.level(name_of[g], A + (k + 0.5) * P))
                                                for k in range(max(0, t - 8), min(N, t + 8))) for g in pins}}
        res["mismatching_cycles"] = n_bad_cycles
    if stim_bad is not None:
        t, g = stim_bad
        extra = {}
        if sm0_bad is not None and sm0_bad[0] < t:
            extra["note"] = "SM0 mismatch at cycle %d precedes the stimulus problem" % sm0_bad[0]
        return unusable(f"stimulus on GPIO {g} ({name_of[g]}) differs from the case at PIO cycle {t} "
                        "(wiring, channel map or stimulus player problem; SM0 not judged)", **extra)
    res["verdict"] = "mismatch" if sm0_bad is not None else "match"
    if run is None:
        if not sm0:
            return unusable("program drives no recorded pin: only its RX words can be judged, and no run "
                            "result (.run.json) was given")
        if exp["rx_expected"]:
            res["note"] = "RX words not checked (no run result given)"
    if run is not None:
        res["rx"] = compare_rx(exp, run)
        if res["rx"]["verdict"] == "mismatch" and res["verdict"] == "match":
            res["verdict"] = "mismatch"
        if res["rx"]["verdict"] == "unusable" and res["verdict"] == "match":
            res["verdict"] = "unusable"
            res["reason"] = res["rx"]["reason"]
    return res


def compare_rx(exp, run):
    if run.get("status"):
        return {"verdict": "unusable", "reason": f"firmware status {run['status']} ({run.get('status_text')})"}
    if exp.get("payload_sha256") and run.get("payload_sha256") and exp["payload_sha256"] != run["payload_sha256"]:
        return {"verdict": "unusable", "reason": "run result belongs to a different case payload"}
    ref, hw = exp["rx_expected"], run["rx"]
    for i, v in enumerate(ref):
        if i >= len(hw):
            return {"verdict": "mismatch", "index": i, "reason": f"Pico returned {len(hw)} words, reference "
                    f"pushed {len(ref)} within the window"}
        if hw[i] != v:
            return {"verdict": "mismatch", "index": i, "expected": f"{v:#010x}", "observed": f"{hw[i]:#010x}"}
    return {"verdict": "match", "words": len(ref), "extra_words_after_window": len(hw) - len(ref)}


def _load_map(s):
    if not s:
        return None
    m = {}
    for part in s.split(","):
        k, v = part.split("=")
        m[k.strip()] = int(v.strip().upper().replace("GPIO", "").replace("GP", ""))
    return m


def _fmt(r):
    if r["verdict"] == "unusable":
        s = f"UNUSABLE: {r['reason']}"
    elif r["verdict"] == "match":
        s = "MATCH"
    else:
        s = "MISMATCH"
    if "first_mismatch" in r:
        fm = r["first_mismatch"]
        s += (f"; pins first differ at PIO cycle {fm['cycle']} on GPIO {fm['gpios']} ({', '.join(fm['channels'])}): "
              f"expected {fm['expected']} observed {fm['observed']}; {r['mismatching_cycles']} cycles differ")
    if "rx" in r:
        x = r["rx"]
        s += f"; RX {x['verdict']}" + (f" ({x.get('words')} words)" if x["verdict"] == "match" else
                                        f" ({x.get('reason') or ('word %d: expected %s observed %s' % (x['index'], x['expected'], x['observed']))})")
    if "period_error_ppm" in r:
        s += f"; cycle period error {r['period_error_ppm']:+.0f} ppm"
    if r.get("note"):
        s += f"; {r['note']}"
    if r.get("warning"):
        s += f"; warning: {r['warning']}"
    if r.get("soft_z_samples"):
        s += f"; {r['soft_z_samples']} undriven-pin samples not judged"
    return s


def _find_capture(stem):
    for ext in (".sr", ".vcd", ".csv"):
        if os.path.exists(stem + ext):
            return stem + ext
    return None


def cmd_compare(a):
    exp = json.load(open(a.case if a.case.endswith(".json") else os.path.splitext(a.case)[0] + ".json"))
    cap = CAP.load_capture(a.capture, a.samplerate)
    run_path = a.run or os.path.splitext(a.case)[0] + ".run.json"
    run = json.load(open(run_path)) if os.path.exists(run_path) else None
    r = compare(exp, cap, run, a.sys_clk, _load_map(a.channel_map))
    print(f"{exp.get('case_file', a.case)} {exp['program']['name']}: {_fmt(r)}")
    if a.json:
        json.dump(r, open(a.json, "w"), indent=1)
    return 0 if r["verdict"] == "match" else 1


def cmd_report(a):
    rows = []
    for cj in sorted(glob.glob(os.path.join(a.dir, "[0-9][0-9]_*.json"))):
        if cj.endswith(".run.json") or cj.endswith(".cmp.json"):
            continue
        stem = cj[:-5]
        exp = json.load(open(cj))
        capf = _find_capture(stem)
        run = json.load(open(stem + ".run.json")) if os.path.exists(stem + ".run.json") else None
        if capf is None:
            r = {"verdict": "not captured"}
            line = "NOT CAPTURED"
        else:
            r = compare(exp, CAP.load_capture(capf, a.samplerate), run, a.sys_clk, _load_map(a.channel_map))
            line = _fmt(r)
        rows.append((os.path.basename(stem), exp["program"]["name"], r["verdict"]))
        print(f"{os.path.basename(stem)} {exp['program']['name']}: {line}")
    tally = {}
    for _, _, v in rows:
        tally[v] = tally.get(v, 0) + 1
    print("summary:", ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))


# ================================================================================================ synthetic
def synth(exp, rate=24e6, ppm=0.0, latency_s=20e-9, pre_cycles=20, post_cycles=30, sys_clk=DEFAULT_SYS_CLK,
          corrupt=None):
    """Synthetic capture of what the analyser should see if the Pico behaves like pio_ref.
    Returns (init, changes, t_start, t_end, names) keyed by channel name D0..D7 (channel i = GPIO 4+i).
    corrupt: optional callable(gpio, t, level) -> level applied per PIO cycle t (t = -1: before the enable)."""
    P = exp["clkdiv"] / sys_clk * (1 + ppm * 1e-6)
    N = exp["cycles"]
    E = pre_cycles * P + latency_s
    names = [f"D{i}" for i in range(8)]
    gpio = {f"D{i}": exp["channel_gpio"][str(i)] for i in range(8)}
    sm0, stim = set(exp["sm0_pins"]), set(exp["stim_pins"])

    def level(g, t):       # pad level during (E + t*P, E + (t+1)*P); t = -1: before E
        if g == exp["trigger_gpio"]:
            v = 1 - (t & 1) if t >= 0 else 0
        elif g in sm0:
            c = exp["expected_init"][str(g)] if t < 0 else exp["expected"][str(g)][min(t, N - 1)]
            v = 0 if c == "Z" else int(c)
        elif g in stim:
            v = int(exp["stimulus"][str(g)][min(t + 1, N)])
        else:
            v = 0
        return corrupt(g, t, v) if corrupt else v
    init, changes = {}, {}
    for nm in names:
        g = gpio[nm]
        prev = level(g, -1)
        init[nm] = prev
        ch = []
        for t in range(0, N + post_cycles):
            v = level(g, t)
            if v != prev:
                ch.append((E + t * P, v))
                prev = v
        changes[nm] = ch
    return init, changes, 0.0, E + (N + post_cycles) * P, names


def write_synth(path, exp, rate=24e6, **kw):
    init, changes, t0, t1, names = synth(exp, rate=rate, **kw)
    if path.endswith(".vcd"):
        CAP.write_vcd(path, t0, t1, init, changes)
    elif path.endswith(".saleae.csv"):
        CAP.write_csv_saleae(path, t0, init, changes)
    else:
        samples = CAP.render_samples(init, changes, names, rate, t0, t1)
        if path.endswith(".sr"):
            CAP.write_sr(path, rate, names, samples)
        else:
            CAP.write_csv_sigrok(path, rate, names, samples)


def cmd_selftest(a):
    """Synthetic capture (and a synthetic run result whose RX words equal the reference's) written in every
    format, read back and compared: checks the capture readers and the compare logic, not the Pico."""
    exp = json.load(open(a.case if a.case.endswith(".json") else os.path.splitext(a.case)[0] + ".json"))
    import tempfile
    ok = True
    with tempfile.TemporaryDirectory() as td:
        for ext in (".sr", ".vcd", ".csv", ".saleae.csv"):
            p = os.path.join(td, "synth" + ext)
            write_synth(p, exp, ppm=150)
            r = compare(exp, CAP.load_capture(p), {"status": 0, "rx": list(exp["rx_expected"])})
            print(f"synthetic {ext:12s}: {_fmt(r)}")
            ok &= r["verdict"] == "match"
    print("selftest", "passed" if ok else "FAILED")
    return 0 if ok else 1


# ================================================================================================ boardsim
def boardsim_check(exp, h, cycles=None):
    """Returns a list of problems (empty = the board-level simulation reproduces the expectation)."""
    import refmodel as M
    N = min(cycles or exp["cycles"], exp["cycles"])
    lv, rx = M.simulate_board(h, N)
    bad = []
    for p in exp["sm0_pins"]:
        e = [0 if ch == "Z" else int(ch) for ch in exp["expected"][str(p)][:N]]
        if lv[p] != e:
            bad.append(f"SM0 GPIO {p} differs at cycle {next(i for i in range(N) if lv[p][i] != e[i])}")
    for p in exp["stim_pins"]:
        e = [int(ch) for ch in exp["stimulus"][str(p)][1:N + 1]]
        if lv[p] != e:
            bad.append(f"stimulus GPIO {p} differs at cycle {next(i for i in range(N) if lv[p][i] != e[i])}")
    if lv[exp["trigger_gpio"]] != [1 - (n & 1) for n in range(N)]:
        bad.append("trigger/cycle-clock not 1,0,1,0,... from cycle 0")
    ref = exp["rx_expected"] if N == exp["cycles"] else None
    k = min(len(rx), len(ref)) if ref is not None else len(rx)
    if ref is not None and (rx[:k] != ref[:k] or abs(len(rx) - len(ref)) > 1):
        bad.append(f"RX words differ ({len(rx)} vs {len(ref)})")
    elif ref is None and rx != exp["rx_expected"][:len(rx)]:
        bad.append("RX words differ")
    return bad


def cmd_boardsim(a):
    n_bad = 0
    files = sorted(f for f in glob.glob(os.path.join(a.dir, "[0-9][0-9]_*.json"))
                   if not f.endswith((".run.json", ".cmp.json")))
    for cj in files:
        exp = json.load(open(cj))
        h = F.decode_case(open(cj[:-5] + ".bin", "rb").read())
        bad = boardsim_check(exp, h, a.cycles)
        n_bad += bool(bad)
        print(f"{os.path.basename(cj)[:-5]}: {'OK' if not bad else 'PROBLEM: ' + '; '.join(bad)}")
    print(f"boardsim: {len(files) - n_bad} of {len(files)} cases reproduced")
    return 1 if n_bad else 0


# ================================================================================================ main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    root = os.path.dirname(os.path.dirname(HERE))
    census_res = os.path.join(root, "census", "results.json")
    data = os.path.expanduser("~/hermes-exp/census-data")
    pioasm = os.path.expanduser("~/hermes-exp/toolsrc/pico-sdk/tools/pioasm/build/pioasm")

    s = sub.add_parser("sample")
    s.add_argument("--results", default=census_res)
    s.add_argument("--data", default=data)
    s.add_argument("--pioasm", default=pioasm)
    s.add_argument("--out", default=SAMPLE_JSON)
    s.set_defaults(fn=cmd_sample)

    s = sub.add_parser("prepare")
    s.add_argument("--sample", default=SAMPLE_JSON)
    s.add_argument("--results", default=census_res)
    s.add_argument("--data", default=data)
    s.add_argument("--pioasm", default=pioasm)
    s.add_argument("--cycles", type=int, default=2500)
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_prepare)

    s = sub.add_parser("run")
    s.add_argument("case", help="case .bin (or its .json)")
    s.add_argument("--port", required=True, help="e.g. /dev/cu.usbmodem1101 on a Mac")
    s.add_argument("--out")
    s.add_argument("--go-delay", type=float, help="send GO after this many seconds instead of waiting for Enter")
    s.add_argument("--sigrok-out", help="capture with sigrok-cli into this .sr file (untested)")
    s.add_argument("--sigrok-cli", default="sigrok-cli")
    s.add_argument("--sigrok-driver", default="fx2lafw")
    s.add_argument("--samplerate", default="24m")
    s.add_argument("--arm-delay", type=float, default=2.0)
    s.set_defaults(fn=cmd_run)

    for nm, fn in (("compare", cmd_compare), ("report", cmd_report)):
        s = sub.add_parser(nm)
        if nm == "compare":
            s.add_argument("case", help="case .json (or .bin)")
            s.add_argument("capture", help=".sr, .vcd or .csv")
            s.add_argument("--run", help="run result (default: <case>.run.json if present)")
            s.add_argument("--json", help="write the comparison as JSON")
        else:
            s.add_argument("dir")
        s.add_argument("--samplerate", type=float, help="Hz, for CSV exports without a time column or rate")
        s.add_argument("--sys-clk", type=float, help="Pico system clock in Hz (default: from the run, else 125 MHz)")
        s.add_argument("--channel-map", help="e.g. 'D0=4,D1=5,...' (channel name = GPIO); default channel i = GPIO 4+i")
        s.set_defaults(fn=fn)

    s = sub.add_parser("boardsim")
    s.add_argument("dir")
    s.add_argument("--cycles", type=int, help="simulate only the first N cycles (default: all)")
    s.set_defaults(fn=cmd_boardsim)

    s = sub.add_parser("selftest")
    s.add_argument("case")
    s.set_defaults(fn=cmd_selftest)
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
