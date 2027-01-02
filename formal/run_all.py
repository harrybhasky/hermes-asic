#!/usr/bin/env python3
"""Run every SymbiYosys proof under formal/ and write formal/results.json from the sby status files.

    python3 formal/run_all.py            # run everything (all .sby files in parallel, all tasks in parallel)
    python3 formal/run_all.py --collect  # only re-read the existing work directories

A "property" is one sby task (one check, usually several assert statements that must all hold). Tasks in
cover mode are reachability checks (vacuity guards); they are reported under "covers" and never counted as
proofs. "proved" counts PASS in prove mode (k-induction, unbounded); "bmc_passed" counts PASS in bmc mode
(bounded to the stated depth only).
"""
import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SBY_FILES = ["imem/imem.sby", "imem/imem_latch.sby", "engine/engine.sby", "loader/loader.sby", "line/line.sby"]


def sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.fullmatch(r"\[(\w+)\]", s)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
        elif cur:
            out[cur].append(s)
    return out


def scoped(lines, task):
    """Lines that apply to `task`: unprefixed lines, and 'a b: line' where a, b name tasks including it."""
    res = []
    for s in lines:
        m = re.match(r"^([\w ]+):\s*(.*)$", s)
        if m:
            names = m.group(1).split()
            if names and all(n in TASKS_CTX for n in names):
                if task in names:
                    res.append(m.group(2))
                continue
        res.append(s)
    return res


TASKS_CTX = set()


def task_info(sby):
    sec = sections(sby.read_text())
    tasks = sec.get("tasks", [])
    TASKS_CTX.clear()
    TASKS_CTX.update(tasks)
    info = {}
    for t in tasks:
        mode, depth = None, 20   # sby default depth is 20
        for s in scoped(sec.get("options", []), t):
            k, _, v = s.partition(" ")
            if k == "mode":
                mode = v.strip()
            elif k == "depth":
                depth = int(v)
        engines = [s.split()[1] for s in scoped(sec.get("engines", []), t) if s.startswith("smtbmc")]
        info[t] = {"mode": mode, "depth": depth, "solvers": engines}
    return info


def run_file(sby):
    n = len(task_info(sby))
    t0 = time.time()
    log = sby.with_suffix(".run.log")
    with open(log, "w") as f:
        subprocess.run(["sby", "-f", "-j", str(n), sby.name], cwd=sby.parent, stdout=f, stderr=subprocess.STDOUT)
    return sby, time.time() - t0


def read_status(workdir):
    """(status, wall seconds, cpu seconds) from an sby work directory: status file + logfile summary."""
    st = workdir / "status"
    if not st.exists():
        return "UNKNOWN", None, None
    parts = st.read_text().split()
    status = parts[0] if parts and parts[0] in ("PASS", "FAIL") else "UNKNOWN"
    wall = cpu = None
    log = workdir / "logfile.txt"
    if log.exists():
        txt = log.read_text()
        m = re.search(r"Elapsed clock time \[H:MM:SS \(secs\)\]: \S+ \((\d+)\)", txt)
        wall = float(m.group(1)) if m else None
        m = re.search(r"Elapsed process time \[H:MM:SS \(secs\)\]: \S+ \((\d+)\)", txt)
        cpu = float(m.group(1)) if m else None
    return status, wall, cpu


def git(*args):
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--collect", action="store_true", help="do not run sby, only parse existing results")
    args = ap.parse_args()

    files = [HERE / f for f in SBY_FILES]
    wall = None
    if not args.collect:
        t0 = time.time()
        with ThreadPoolExecutor(len(files)) as ex:
            for sby, secs in ex.map(run_file, files):
                print(f"{sby.relative_to(REPO)}: {secs:.0f} s", flush=True)
        wall = time.time() - t0

    props, covers, solvers = [], [], set()
    for sby in files:
        for t, inf in task_info(sby).items():
            status, secs, cpu = read_status(sby.parent / f"{sby.stem}_{t}")
            solvers.update(inf["solvers"])
            rec = {"name": f"{sby.stem}/{t}", "file": str(sby.relative_to(REPO)), "mode": inf["mode"],
                   "depth": inf["depth"], "status": status, "seconds": secs, "cpu_seconds": cpu}
            (covers if inf["mode"] == "cover" else props).append(rec)

    base = git("merge-base", "HEAD", "origin/main")
    rtl_clean = (subprocess.run(["git", "diff", "--quiet", base, "--", "src", "isa"], cwd=REPO).returncode == 0)
    version = subprocess.run(["sby", "--version"], capture_output=True, text=True).stdout.strip().replace("SBY ", "")
    res = {
        "proved": sum(p["mode"] == "prove" and p["status"] == "PASS" for p in props),
        "total": len(props),
        "tool": f"SymbiYosys {version} / {', '.join(sorted(solvers))}",
        "commit": base,
        "rtl_unmodified_vs_commit": rtl_clean,
        "properties": props,
        "bmc_passed": sum(p["mode"] == "bmc" and p["status"] == "PASS" for p in props),
        "covers": covers,
        "covers_reached": sum(c["status"] == "PASS" for c in covers),
    }
    if wall is not None:
        res["wall_seconds"] = round(wall, 1)
    (HERE / "results.json").write_text(json.dumps(res, indent=1) + "\n")
    bad = [p["name"] for p in props if p["status"] != "PASS"]
    print(f"proved {res['proved']} (prove), bmc_passed {res['bmc_passed']}, total {res['total']}, "
          f"covers {res['covers_reached']}/{len(covers)}; not passing: {bad or 'none'}")
    return 0 if not bad and res["covers_reached"] == len(covers) else 1


if __name__ == "__main__":
    sys.exit(main())
