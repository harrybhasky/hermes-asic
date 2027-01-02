"""Run gate-level lockstep cases in parallel and summarise them.

    python run_gl_lockstep.py --seeds 0-127 --jobs 120 [--run-cycles 60000] [--neng 2] [--sdf typ]

Each seed: gen_case.build(seed) -> stimulus file -> one vvp run of the prebuilt bench (make build / build-sdf).
A case passes when
  * the bench reports RESULT PASS: {uo_out, uio_out, uio_oe} of the RTL and the netlist identical (and no X
    on the netlist) at every clock, and no internal probe known-and-different at any clock, and
  * the loader responses decoded from the TX pin are exactly one per packet sent, each with the expected
    op and an allowed code (WRITE / CTRL / STATUS: OK; PUSH: OK or FULL; POP: OK or EMPTY; a corrupted
    packet: BAD_CRC). This proves the programs really were loaded and started; without it a bench in which
    both sides were dead would also "match".
Writes runs/<mode>/results.xml (JUnit) and, unless --no-summary, ../results.json (the summary the write-up
reads). Passing cases' stimulus files are deleted unless --keep.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_case  # noqa: E402
from gen_case import kh  # noqa: E402

REPO = HERE.parents[1]
NETLIST_GZ = REPO / "gl" / "netlist" / "tt_um_harrybhasky_kairos.v.gz"
RUN_ID = "53238902089"
RESULT_RE = re.compile(r"RESULT (PASS|FAIL) clocks=(\d+) compared=(\d+) mismatches=(\d+) x_on_gl=(\d+) "
                       r"first_mismatch=(-?\d+)")
PROBE_RE = re.compile(r"PROBES n=(\d+) mismatching_clocks=(\d+) mismatching_bits=(\d+) first=(-?\d+) "
                      r"known_at_end=(\d+)")


def parse_seeds(spec):
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        elif part.strip():
            out.append(int(part))
    return out


def check_responses(log_path, packets):
    data = bytearray()
    if log_path.exists():
        for line in log_path.read_text().split("\n"):
            p = line.split()
            if len(p) == 4 and p[0] == "RX":
                if p[3] != "1":
                    return f"framing error on the TX pin at clock {p[1]}"
                data.append(int(p[2], 16))
    parser = kh.ResponseParser()
    resps = parser.feed(bytes(data))
    if parser.errors or parser.skipped:
        return f"response stream: {parser.errors} bad frames, {parser.skipped} stray bytes"
    if len(resps) != len(packets):
        return f"{len(resps)} responses for {len(packets)} packets"
    for i, (r, p) in enumerate(zip(resps, packets)):
        if r.op != p["op"] or r.code not in p["expect"]:
            return (f"packet {i} ({p['desc']}, sent at clock {p['clock']}): response op {r.op} code "
                    f"{kh.RC_NAMES.get(r.code, r.code)}")
    return None


def run_one(seed, args, vvp, outdir):
    d = outdir / f"seed{seed}"
    d.mkdir(parents=True, exist_ok=True)
    case = gen_case.build(seed, args.neng, args.run_cycles)
    stim, log = d / "stim.txt", d / "rx.log"
    gen_case.write_stim(case, stim)
    (d / "programs.kasm").write_text("\n".join(f"; engine {i}\n{s}" for i, s in enumerate(case["sources"])))
    cmd = ["vvp", "-n", str(vvp), f"+stim={stim}", f"+log={log}"]
    if args.vcd:
        cmd.append(f"+vcd={d / 'wave.vcd'}")
    t0 = time.time()
    p = subprocess.run(cmd, cwd=d, capture_output=True, text=True)
    dt = time.time() - t0
    (d / "sim.out").write_text(p.stdout + p.stderr)
    m = RESULT_RE.search(p.stdout)
    pm = PROBE_RE.search(p.stdout)
    res = {"seed": seed, "time_s": round(dt, 1), "clocks": case["clocks"], "load_clocks": case["load_end"],
           "packets": len(case["packets"])}
    if not m:
        res.update(ok=False, why=f"no RESULT line (exit {p.returncode}): {p.stdout[-500:]} {p.stderr[-500:]}")
        return res
    res.update(compared=int(m.group(3)), mismatches=int(m.group(4)), x_on_gl=int(m.group(5)),
               first_mismatch=int(m.group(6)))
    if pm:
        res.update(probes=int(pm.group(1)), probe_mismatch_clocks=int(pm.group(2)),
                   probe_first=int(pm.group(4)), probes_known_at_end=int(pm.group(5)))
    why = None
    if m.group(1) != "PASS":
        why = "RTL vs GL mismatch: " + " | ".join(
            l for l in p.stdout.split("\n") if l.startswith(("MISMATCH", "PROBE_MISMATCH", "PROBES")))[:2000]
    elif res["compared"] < case["clocks"]:
        why = f"only {res['compared']} of {case['clocks']} clocks compared"
    else:
        why = check_responses(log, case["packets"])
    res.update(ok=why is None, why=why)
    if why is None and not args.keep:
        for f in (stim, log):
            f.unlink(missing_ok=True)
    return res


def tt_gl_test():
    """Pass count of Tiny Tapeout's test/test.py on this netlist, from gl/tt_gl_test/results.xml (make there)."""
    x = REPO / "gl" / "tt_gl_test" / "results.xml"
    if not x.exists():
        return {"passed": 0, "total": 0, "note": "gl/tt_gl_test not run (cd gl/tt_gl_test && make)"}
    cases = ET.parse(x).getroot().iter("testcase")
    total = passed = 0
    for tc in cases:
        total += 1
        passed += not any(c.tag in ("failure", "error", "skipped") for c in tc)
    return {"passed": passed, "total": total, "source": "gl/tt_gl_test/results.xml (local rerun, zero-delay)"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="0-127")
    ap.add_argument("--jobs", type=int, default=120)
    ap.add_argument("--run-cycles", type=int, default=60000)
    ap.add_argument("--neng", type=int, default=2)
    ap.add_argument("--sdf", default=None, help="corner (typ/slow/fast): use build/sdf_<corner>/sim.vvp")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--vcd", action="store_true")
    ap.add_argument("--no-summary", action="store_true", help="do not write ../results.json")
    args = ap.parse_args()
    mode = f"sdf_{args.sdf}" if args.sdf else "zd"
    vvp = HERE / "build" / mode / "sim.vvp"
    if not vvp.exists():
        sys.exit(f"{vvp} missing: run make build{'-sdf CORNER=' + args.sdf if args.sdf else ''}")
    outdir = HERE / "runs" / mode
    seeds = parse_seeds(args.seeds)
    t0 = time.time()
    results = []
    with cf.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(run_one, s, args, vvp, outdir): s for s in seeds}
        for f in cf.as_completed(futs):
            r = f.result()
            results.append(r)
            print(f"seed {r['seed']:5d} {'PASS' if r['ok'] else 'FAIL'} {r['time_s']:7.1f}s "
                  f"{r['clocks']} clocks{'' if r['ok'] else '  ' + str(r['why'])}", flush=True)
    wall = time.time() - t0
    results.sort(key=lambda r: r["seed"])
    passed = sum(r["ok"] for r in results)

    suite = ET.Element("testsuite", name=f"gl_lockstep_{mode}", tests=str(len(results)),
                       failures=str(len(results) - passed), time=f"{wall:.1f}")
    for r in results:
        tc = ET.SubElement(suite, "testcase", classname=f"gl_lockstep.{mode}", name=f"seed{r['seed']}",
                           time=str(r["time_s"]))
        if not r["ok"]:
            ET.SubElement(tc, "failure", message=str(r["why"])[:2000])
    ET.ElementTree(ET.Element("testsuites")).getroot().append(suite)
    outdir.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(outdir / "results.xml")
    (outdir / "cases.json").write_text(json.dumps(results, indent=1))
    print(f"{passed}/{len(results)} passed, wall {wall:.0f}s ({mode})")
    if args.no_summary:
        return 0 if passed == len(results) else 1

    summary_path = REPO / "gl" / "results.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    import gzip
    sha = hashlib.sha256(gzip.decompress(NETLIST_GZ.read_bytes())).hexdigest()
    commit = json.loads((REPO / "gl" / "netlist" / "commit_id.json").read_text())["commit"]
    clocks = [r["clocks"] for r in results]
    corner_entry = {"passed": passed, "total": len(results), "seeds": args.seeds,
                    "total_clocks_compared": sum(r.get("compared", 0) for r in results),
                    "wall_s": round(wall), "jobs": args.jobs}
    corners = summary.get("sdf_corner_results", {})
    if args.sdf:
        corners[args.sdf] = corner_entry
    else:
        summary.update({
            "passed": passed, "total": len(results), "run": RUN_ID, "sdf": False, "commit": commit,
            "netlist_sha256": sha,
            "mode": "rtl-vs-gl every clock (uo_out/uio_out/uio_oe strict incl. X; "
                    f"{results[0].get('probes', 0)} internal named nets, known-and-different) zero-delay",
            "engines": args.neng, "cycles_per_case": round(sum(clocks) / len(clocks)),
            "run_cycles_per_case": args.run_cycles, "load_clocks_per_case": results[0]["load_clocks"],
            "seeds": args.seeds, "total_clocks_compared": corner_entry["total_clocks_compared"],
            "wall_s": round(wall), "jobs": args.jobs,
            "failures": [{"seed": r["seed"], "why": r["why"]} for r in results if not r["ok"]],
        })
        summary["tt_gl_test"] = tt_gl_test()
    summary["sdf_corner_results"] = corners
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
