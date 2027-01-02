#!/usr/bin/env python3
"""Run every mutant in mutation/mutants.json against the RTL suites of CI job `rtl` (.github/workflows/rtl.yaml).

Per mutant:
  1. copy a clean snapshot of src/ test/ tools/ tests/ examples/ isa/ into its own sandbox (own build dirs);
  2. apply the one edit to the sandbox copy of the file;
  3. compile the whole chip (test/tb.v + every src file) with iverilog -> compile error => `compile_error`;
  4. run the suites that compile the mutated file, cheapest first, stopping at the first failing suite:
        kairos_engine.v / kairos_imem.v : chip, engine (unit, flop imem), lockstep (seeds 0-199, latch imem)
        kairos_line.v                   : chip, line, lockstep
        kairos_core.v                   : core, chip, lockstep
        kairos_loader.v                 : chip, loader
        project.v                       : chip
     (the engine unit bench uses a line stub and the core unit bench an engine stub, so those benches do not
     compile the file and cannot see the mutant); results.xml decides pass/fail, exactly as CI's check_results;
  5. status: killed (a test failed) / timeout (a suite exceeded its budget; counts as killed, reported apart) /
     crash (the simulator died without results; counts as killed, reported apart) /
     compile_error (excluded from the score) / survived.

Results are appended to mutation/runs/<run>.jsonl (one line per mutant), so an interrupted run resumes.
Only processes started here are ever killed (by their own process group on a timeout).

  python tools/mutate/run_mutants.py --run baseline -j 64 --tests-rev e514536   # suite before the campaign
  python tools/mutate/run_mutants.py --run final -j 64 --ids <baseline survivors>  # suite with the new tests
  python tools/mutate/run_mutants.py --run baseline --ids 17,42      # re-run single mutants
  python tools/mutate/run_mutants.py --run pristine --pristine       # no mutation: every suite must pass
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from gen_mutants import apply  # noqa: E402

COPY_DIRS = ["src", "test", "tools", "tests", "examples", "isa"]
IGNORE = shutil.ignore_patterns("sim_build", "results.xml", "*.fst", "*.vcd", "__pycache__", "gate_level_netlist.v",
                                "mutate")
CHIP_SOURCES = ["project.v", "kairos_loader.v", "kairos_core.v", "kairos_engine.v", "kairos_imem.v",
                "kairos_line.v"]

# name: (directory, extra make args, timeout in seconds). Timeouts are ~5-10x the unloaded run time.
SUITES = {
    "core":     ("test/unit/core",   [], 180),
    "chip":     ("test",             [], 300),
    "line":     ("test/unit/line",   [], 300),
    "engine":   ("test/unit/engine", [], 400),
    "loader":   ("test/unit/loader", [], 500),
    "lockstep": ("test/lockstep",    ["LOCKSTEP_SEEDS=0-199"], 1500),
}
FILE_SUITES = {
    "src/kairos_engine.v": ["chip", "engine", "lockstep"],
    "src/kairos_imem.v":   ["chip", "engine", "lockstep"],
    "src/kairos_line.v":   ["chip", "line", "lockstep"],
    "src/kairos_core.v":   ["core", "chip", "lockstep"],
    "src/kairos_loader.v": ["chip", "loader"],
    "src/project.v":       ["chip"],
}
COMPILE_ERR_RE = re.compile(r"\.v:\d+: .*error|I give up|Unknown module type|Elaboration failed|Unable to bind")


def run_cmd(cmd, cwd, env, timeout, log):
    """Run in a new process group; on timeout kill that group only. Returns (rc or None, seconds)."""
    t0 = time.time()
    with open(log, "w") as fh:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            rc = None
    return rc, time.time() - t0


def parse_results(path):
    """-> (n_tests, failed test names, first failure message) or None if missing/unreadable."""
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    n, failed, msg = 0, [], ""
    for tc in root.iter("testcase"):
        n += 1
        for f in list(tc.findall("failure")) + list(tc.findall("error")):
            failed.append(tc.get("name"))
            if not msg:
                msg = (f.get("message") or f.text or "").strip().split("\n")[0][:300]
            break
    return n, failed, msg


def make_env():
    env = dict(os.environ)
    env["COCOTB_ANSI_OUTPUT"] = "0"
    env.pop("MAKEFLAGS", None)
    return env


def snapshot(dst, tests_rev=None):
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for d in COPY_DIRS:
        shutil.copytree(REPO / d, dst / d, ignore=IGNORE)
    if tests_rev:   # test benches from another commit (e.g. the pre-campaign suite), everything else as is
        shutil.rmtree(dst / "test")
        arch = subprocess.run(["git", "-C", str(REPO), "archive", tests_rev, "test"], check=True,
                              capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(dst)], input=arch, check=True)


def run_one(m, base, work, env, keep=False, suites_override=None):
    mid = m["id"] if m else "pristine"
    box = work / f"m{mid}"
    if box.exists():
        shutil.rmtree(box)
    shutil.copytree(base, box, symlinks=True)
    rec = {"id": mid, "suites": {}}
    t0 = time.time()
    try:
        if m:
            f = box / m["file"]
            f.write_text(apply(f.read_text(), m))
        # whole-chip compile
        src = box / "src"
        cmd = ["iverilog", "-g2012", "-I", str(src), "-s", "tb", "-o", str(box / "chip.vvp")] + \
              [str(src / s) for s in CHIP_SOURCES] + [str(box / "test" / "tb.v")]
        rc, _ = run_cmd(cmd, box, env, 120, box / "compile.log")
        if rc != 0:
            rec["status"] = "compile_error"
            rec["detail"] = (box / "compile.log").read_text()[-400:]
            return rec
        order = suites_override or (FILE_SUITES[m["file"]] if m else list(SUITES))
        status = "survived"
        for s in order:
            d, args, tmo = SUITES[s]
            log = box / f"{s}.log"
            rc, secs = run_cmd(["make", "-C", str(box / d), "-B"] + args, box, env, tmo, log)
            res = parse_results(box / d / "results.xml")
            entry = {"secs": round(secs, 1)}
            rec["suites"][s] = entry
            if rc is None:
                entry["result"] = "timeout"
                status = "timeout"
                rec["killed_by"] = s
                break
            if res is None or res[0] == 0:
                txt = log.read_text(errors="replace")
                if COMPILE_ERR_RE.search(txt) and "TESTS=" not in txt:
                    entry["result"] = "compile_error"
                    status = "compile_error"
                    rec["detail"] = "\n".join(l for l in txt.splitlines() if COMPILE_ERR_RE.search(l))[:400]
                else:
                    entry["result"] = "crash"
                    status = "crash"
                    rec["detail"] = txt[-400:]
                rec["killed_by"] = s
                break
            n, failed, msg = res
            entry["tests"] = n
            if failed:
                entry["result"] = "fail"
                entry["failed"] = failed
                rec["detail"] = msg
                status = "killed"
                rec["killed_by"] = s
                break
            entry["result"] = "pass"
        rec["status"] = status
        return rec
    finally:
        rec["secs"] = round(time.time() - t0, 1)
        if not keep:
            shutil.rmtree(box, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mutants", default=str(REPO / "mutation" / "mutants.json"))
    ap.add_argument("--run", default="baseline", help="name of the result file mutation/runs/<run>.jsonl")
    ap.add_argument("--work", default=str(REPO / "mutation" / "work"))
    ap.add_argument("-j", type=int, default=64)
    ap.add_argument("--ids", default="", help="comma list / ranges a-b of mutant ids (default: all)")
    ap.add_argument("--rerun", action="store_true", help="ignore earlier results for the selected ids")
    ap.add_argument("--keep", action="store_true", help="keep sandboxes")
    ap.add_argument("--pristine", action="store_true", help="run all suites once on the unmutated sources")
    ap.add_argument("--tests-rev", default=None,
                    help="take test/ from this git revision (the baseline run used e514536, before the new tests)")
    args = ap.parse_args()

    data = json.loads(pathlib.Path(args.mutants).read_text())
    for f, h in data["files"].items():
        cur = hashlib.sha256((REPO / f).read_bytes()).hexdigest()
        if cur != h:
            sys.exit(f"{f} changed since mutants.json was generated: regenerate (gen_mutants.py)")
    mutants = data["mutants"]
    if args.ids:
        sel = set()
        for part in args.ids.split(","):
            if "-" in part:
                a, b = part.split("-")
                sel.update(range(int(a), int(b) + 1))
            else:
                sel.add(int(part))
        mutants = [m for m in mutants if m["id"] in sel]

    work = pathlib.Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    base = work / "base"
    snapshot(base, args.tests_rev)
    env = make_env()

    if args.pristine:
        rec = run_one(None, base, work, env, keep=args.keep)
        print(json.dumps(rec, indent=1))
        sys.exit(0 if rec["status"] == "survived" else 1)

    out = REPO / "mutation" / "runs" / f"{args.run}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {}
    if out.exists() and not args.rerun:
        for line in out.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                done[r["id"]] = r
    todo = [m for m in mutants if m["id"] not in done]
    print(f"{len(mutants)} selected, {len(todo)} to run, -j {args.j}", file=sys.stderr)
    lock = threading.Lock()
    counts = {}
    t0 = time.time()
    with open(out, "a") as fh, cf.ThreadPoolExecutor(max_workers=args.j) as ex:
        futs = {ex.submit(run_one, m, base, work, env, args.keep): m for m in todo}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            m = futs[fut]
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001  (a runner bug must not lose the other results)
                rec = {"id": m["id"], "status": "runner_error", "detail": repr(e)}
            rec["file"], rec["class"], rec["line"] = m["file"], m["class"], m["line"]
            with lock:
                fh.write(json.dumps(rec) + "\n")
                fh.flush()
                counts[rec["status"]] = counts.get(rec["status"], 0) + 1
            if i % 25 == 0 or i == len(todo):
                el = time.time() - t0
                print(f"[{i}/{len(todo)} {el/60:.1f} min] {counts}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
