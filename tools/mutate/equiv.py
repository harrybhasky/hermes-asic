#!/usr/bin/env python3
"""Equivalence check for surviving mutants: original module vs mutant module in a sequential miter
(Yosys builds the miter as AIGER, ABC `dprove` decides it).

For a mutant of file F the miter top is the module that F defines (with the parameters the chip uses where that
does not need latches, see CONFIGS). Both copies get the same inputs; the first clock is a reset (rst_n = 0);
after it, every output port must be equal in every clock. Comparing only the ports of the mutated module is
strictly harder than comparing chip pins (the chip can hide a port difference), so "proven" here implies the
mutant is also equivalent inside the chip.

Verdicts (mutation/runs/<run>.equiv.jsonl):
  proven       unbounded proof (ABC dprove: CEC, signal correspondence, induction, interpolation, PDR): the mutant is equivalent at the module ports. Excluded
               from the score denominator.
  cex          counterexample found (dprove or BMC): the mutant is NOT equivalent at the module ports. It stays a
               survivor; docs/mutation.md says whether the difference is visible at the chip pins.
  bounded      no counterexample within --depth clocks and no proof in the time budget. NOT excluded.
  skipped      no formal config for this file (latch memory without reset: the two copies would start with
               different contents), analysed by hand.

  python tools/mutate/equiv.py --run baseline -j 24            # every survivor of runs/baseline.jsonl
  python tools/mutate/equiv.py --run baseline --ids 17,42 --keep
"""
import argparse
import concurrent.futures as cf
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from gen_mutants import apply  # noqa: E402

OSS = pathlib.Path(os.environ.get("OSS_CAD_SUITE", pathlib.Path.home() / "opt" / "oss-cad-suite"))
MODS = ["kairos_core", "kairos_engine", "kairos_imem", "kairos_line", "kairos_loader", "tt_um_harrybhasky_kairos"]
MOD_RE = re.compile(r"\b(" + "|".join(MODS) + r")\b")

# file -> list of (top, params, files). Every config must be proven for a `proven` verdict.
CONFIGS = {
    "src/kairos_line.v":   [("kairos_line", {}, ["kairos_line.v"])],
    "src/kairos_loader.v": [("kairos_loader", {"CLKS_PER_BIT": 50}, ["kairos_loader.v"])],
    "src/kairos_engine.v": [("kairos_engine", {"IMEM_LATCH": 0}, ["kairos_engine.v", "kairos_imem.v",
                                                                  "kairos_line.v"])],
    "src/kairos_core.v":   [("kairos_core", {"NENG": 2, "IMEM_LATCH": 0},
                             ["kairos_core.v", "kairos_engine.v", "kairos_imem.v", "kairos_line.v"])],
    "src/kairos_imem.v":   [("kairos_imem", {"LATCH": 0}, ["kairos_imem.v"])],   # + latch branch: by hand
}


def run(cmd, cwd, timeout, log):
    with open(log, "w") as fh:
        p = subprocess.Popen(cmd, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True,
                             env=dict(os.environ, PATH=f"{OSS / 'bin'}:{os.environ['PATH']}"))
        try:
            return p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            return None


def ports(box, top, params, files):
    js = box / f"{top}.ports.json"
    script = f"read_verilog -nosynthesis -sv -I {box}/gold " + " ".join(f"{box}/gold/{f}" for f in files) + "; "
    if params:
        script += "chparam " + " ".join(f"-set {k} {v}" for k, v in params.items()) + f" {top}; "
    script += f"hierarchy -top {top}; proc; write_json {js}"
    rc = run([str(OSS / "bin" / "yosys"), "-q", "-p", script], box, 120, box / "ports.log")
    if rc != 0:
        raise RuntimeError("port extraction failed: " + (box / "ports.log").read_text()[-300:])
    mods = json.loads(js.read_text())["modules"]
    mod = next(m for n, m in mods.items() if str(m.get("attributes", {}).get("top", "0")).strip("0") != "")
    return [(n, p["direction"], len(p["bits"])) for n, p in mod["ports"].items()]


def wrapper(top, params, plist):
    """Both copies on the same inputs; output `bad` = some output port differs."""
    ins = [(n, w) for n, d, w in plist if d == "input"]
    outs = [(n, w) for n, d, w in plist if d == "output"]
    rng = lambda w: f"[{w - 1}:0] " if w > 1 else ""  # noqa: E731
    par = ("#(" + ", ".join(f".{k}({v})" for k, v in params.items()) + ") ") if params else ""
    L = ["module miter(" + ", ".join(f"input wire {rng(w)}{n}" for n, w in ins) + ", output wire bad);"]
    for n, w in outs:
        L.append(f"  wire {rng(w)}g_{n}, m_{n};")
    conn = lambda pre: ", ".join([f".{n}({n})" for n, _ in ins] + [f".{n}({pre}{n})" for n, _ in outs])  # noqa
    L.append(f"  {top} {par}gold_i ({conn('g_')});")
    L.append(f"  {top}__mut {par}gate_i ({conn('m_')});")
    L.append("  assign bad = !(" + " && ".join(f"(g_{n} == m_{n})" for n, _ in outs) + ");")
    L.append("endmodule")
    return "\n".join(L) + "\n"


def build_aig(box, files):
    """Flattened miter as AIGER. Initial state = state after one reset clock (yosys sim -w), so both copies
    start from the reset state; afterwards rst_n is a free input like every other input. A flop that the reset
    does not initialize (e.g. a mutant that dropped its reset assignment) keeps no init value, and
    write_aiger -zinit gives it a free initial value of its own, as in silicon."""
    rd = " ".join(f"gold/{f}" for f in files) + " " + " ".join(f"gate/{f}" for f in files)
    script = f"""
read_verilog -nosynthesis -sv -I gold {" ".join(f"gold/{f}" for f in files)}
read_verilog -nosynthesis -sv -I gate {" ".join(f"gate/{f}" for f in files)}
read_verilog -sv miter.sv
hierarchy -check -top miter
proc
flatten
opt_clean
memory -nomap
memory_map
opt -fast
async2sync
sim -clock clk -resetn rst_n -rstlen 1 -n 1 -w
techmap
opt -fast
dffunmap
abc -g AND
opt_clean
setundef -undriven -anyseq
opt_clean
write_aiger -zinit -map miter.map miter.aig
stat
"""
    del rd
    (box / "build.ys").write_text(script)
    rc = run([str(OSS / "bin" / "yosys"), "-q", "-l", "build.log", "build.ys"], box, 600, box / "build.out")
    if rc != 0:
        raise RuntimeError("aig build failed: " + (box / "build.out").read_text()[-400:])


def abc(box, cmd, timeout, name):
    rc = run([str(OSS / "bin" / "yosys-abc"), "-c", f"read_aiger miter.aig; {cmd}"], box, timeout, box / name)
    return rc, (box / name).read_text(errors="replace")


def check_config(box, m, cfg, args):
    top, params, files = cfg
    plist = ports(box, top, params, files)
    (box / "miter.sv").write_text(wrapper(top, params, plist))
    build_aig(box, files)
    res = {"top": top}
    # 1. sequential equivalence: CEC, BMC, signal correspondence / induction, interpolation, PDR
    rc, txt = abc(box, f"dprove -v -T {args.prove_timeout}", args.prove_timeout + 120, "dprove.out")
    if rc is not None and re.search(r"Networks are equivalent|Property proved", txt) and \
            not re.search(r"not equivalent|was asserted", txt, re.I):
        res["verdict"] = "proven"
        return res
    if rc is not None and re.search(r"not equivalent|was asserted", txt, re.I):
        res["verdict"] = "cex"
        res["how"] = "dprove"
        fr = re.search(r"in frame (\d+)", txt)
        res["frame"] = int(fr.group(1)) if fr else None
        return res
    # 2. deeper BMC for a counterexample
    rc, txt = abc(box, f"bmc3 -F {args.depth} -T {args.bmc_timeout}", args.bmc_timeout + 60, "bmc.out")
    if rc is not None and re.search(r"was asserted in frame (\d+)", txt):
        res["verdict"] = "cex"
        res["how"] = "bmc3"
        res["frame"] = int(re.search(r"was asserted in frame (\d+)", txt).group(1))
        return res
    res["verdict"] = "bounded"
    fr = re.search(r"No output asserted in (\d+) frames", txt)
    res["depth"] = int(fr.group(1)) if fr else None
    res["dprove_tail"] = "\n".join(l for l in txt.splitlines()[-3:])
    return res


def check(m, args, work):
    box = work / f"eq{m['id']}"
    if box.exists():
        shutil.rmtree(box)
    (box / "gold").mkdir(parents=True)
    (box / "gate").mkdir()
    t0 = time.time()
    rec = {"id": m["id"], "file": m["file"]}
    try:
        cfgs = CONFIGS.get(m["file"])
        if m["file"] == "src/kairos_imem.v":
            latch_line = (REPO / m["file"]).read_text().split("\n").index(
                next(l for l in (REPO / m["file"]).read_text().split("\n") if "g_latches" in l)) + 1
            if m["line"] >= latch_line:
                cfgs = None     # latch branch: not elaborated with LATCH=0; a latch array has no reset to start from
        if not cfgs:
            rec["verdict"] = "skipped"
            return rec
        for f in (REPO / "src").glob("*.v*"):
            txt = f.read_text()
            if "src/" + f.name == m["file"]:
                mut = apply(txt, m)
            else:
                mut = txt
            (box / "gold" / f.name).write_text(txt)
            (box / "gate" / f.name).write_text(MOD_RE.sub(r"\1__mut", mut) if f.suffix == ".v" else mut)
        verdicts = []
        for cfg in cfgs:
            r = check_config(box, m, cfg, args)
            verdicts.append(r)
            if r["verdict"] != "proven":
                break
        rec["configs"] = verdicts
        order = ["error", "cex", "bounded", "proven"]
        rec["verdict"] = min((r["verdict"] for r in verdicts), key=order.index)
        if m["file"] == "src/kairos_imem.v" and rec["verdict"] == "proven":
            rec["note"] = "flop branch proven; latch branch checked by hand"
        return rec
    except Exception as e:  # noqa: BLE001
        rec["verdict"] = "error"
        rec["detail"] = repr(e)[:400]
        return rec
    finally:
        rec["secs"] = round(time.time() - t0, 1)
        if not args.keep:
            shutil.rmtree(box, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="baseline")
    ap.add_argument("--mutants", default=str(REPO / "mutation" / "mutants.json"))
    ap.add_argument("--ids", default="")
    ap.add_argument("-j", type=int, default=24)
    ap.add_argument("--depth", type=int, default=60)
    ap.add_argument("--prove-timeout", type=int, default=300)
    ap.add_argument("--bmc-timeout", type=int, default=300)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--rerun", action="store_true")
    args = ap.parse_args()
    mutants = {m["id"]: m for m in json.loads(pathlib.Path(args.mutants).read_text())["mutants"]}
    runf = REPO / "mutation" / "runs" / f"{args.run}.jsonl"
    if args.ids:
        ids = [int(x) for x in args.ids.split(",")]
    else:
        ids = [json.loads(l)["id"] for l in runf.read_text().splitlines()
               if l.strip() and json.loads(l)["status"] == "survived"]
    out = runf.with_suffix(".equiv.jsonl")
    done = set()
    if out.exists() and not args.rerun:
        done = {json.loads(l)["id"] for l in out.read_text().splitlines() if l.strip()}
    todo = [mutants[i] for i in sorted(ids) if i not in done]
    work = REPO / "mutation" / "work"
    work.mkdir(parents=True, exist_ok=True)
    print(f"{len(todo)} mutants to check, -j {args.j}", file=sys.stderr)
    counts = {}
    with open(out, "a") as fh, cf.ThreadPoolExecutor(max_workers=args.j) as ex:
        futs = {ex.submit(check, m, args, work): m for m in todo}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            rec = fut.result()
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            counts[rec["verdict"]] = counts.get(rec["verdict"], 0) + 1
            print(f"[{i}/{len(todo)}] #{rec['id']} {rec['verdict']} ({rec['secs']}s) {counts}",
                  file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
