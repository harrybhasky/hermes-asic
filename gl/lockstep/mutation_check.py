"""Sensitivity check: the bench must FAIL on a deliberately broken netlist (otherwise a PASS means nothing).

    python mutation_check.py          (after make build; about 2-3 minutes, the mutants run in parallel)

Two single-cell mutants of build/netlist.v, each run on the first 120 000 clocks of seed 1000 (reset, STATUS,
the first WRITE packets of engine 0):
  A  imem latch core.g_eng[0].u_eng.u_imem.mem[0][0]: D input inverted. Not visible on any pin in this window
     (engine 0 is not running yet); must be caught by the internal probes when word 0 is written.
  B  loader flop loader.cmd[4] (bit 0 of the packet op): D input inverted. Must be caught on the pins (the
     loader's TX responses). (A first choice, loader.len[1], was caught only by the probes: its inverted
     enable-feedback toggles every clock and reads back correctly at every byte strobe in this window.)
Writes runs/mutants/summary.json and exits 0 only if both mutants are detected.
"""
import json
import pathlib
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_case  # noqa: E402

REPO = HERE.parents[1]
CELLS = pathlib.Path.home() / "ttsetup/pdk/ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/verilog"
MUTANTS = {
    # name: (regex on the netlist text; group 2 = the D net, which gets inverted, what must catch it)
    "A_imem_latch_mem0_0": (r"(sg13cmos5l_dlhq_1 \S+ \(\.D\()(\S+?)(\),\s*\.GATE\([^)]*\),\s*"
                            r"\.Q\(\\core\.g_eng\[0\]\.u_eng\.u_imem\.mem\[0\]\[0\] \)\);)", "probes"),
    "B_loader_cmd4": (r"(sg13cmos5l_dfrbpq_1 \S+ \(\.RESET_B\(\S+\),\s*\.D\()(\S+?)(\),\s*"
                      r"\.Q\(\\loader\.cmd\[4\] \),)", "pins"),
}


def run(name, pat, nl, stim, out):
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    text, n = re.subn(pat, lambda m: m.group(1) + "~" + m.group(2) + m.group(3), nl, count=1)
    assert n == 1, f"{name}: mutation site not found"
    (d / "netlist.v").write_text(text)
    rtl = [HERE / "build/rtl_project.v"] + [REPO / "src" / f for f in
                                             ("kairos_loader.v", "kairos_core.v", "kairos_engine.v",
                                              "kairos_imem.v", "kairos_line.v")]
    subprocess.run(["iverilog", "-g2012", "-DGL_TEST", "-DFUNCTIONAL", "-DSIM", "-DPROBES", f"-I{REPO}/src",
                    f"-I{HERE}/build", "-s", "tb", "-o", str(d / "sim.vvp"), *map(str, rtl),
                    str(CELLS / "sg13cmos5l_udp.v"), str(CELLS / "sg13cmos5l_stdcell.v"), str(d / "netlist.v"),
                    str(HERE / "tb_gl_lockstep.v")], check=True)
    p = subprocess.run(["vvp", "-n", str(d / "sim.vvp"), f"+stim={stim}", "+maxerr=3"], capture_output=True,
                       text=True, cwd=d)
    (d / "sim.out").write_text(p.stdout)
    (d / "netlist.v").unlink()
    res = re.search(r"RESULT (\w+) .*mismatches=(\d+) .*first_mismatch=(-?\d+)", p.stdout)
    pr = re.search(r"PROBES .*mismatching_clocks=(\d+) .*first=(-?\d+)", p.stdout)
    # the bench's "mismatches" = pin-mismatch clocks, plus 1 if any probe mismatched (it then reports FAIL)
    probe_clks = int(pr.group(1))
    return {"mutant": name, "result": res.group(1),
            "pin_mismatch_clocks": int(res.group(2)) - (1 if probe_clks else 0),
            "first_pin_mismatch": int(res.group(3)), "probe_mismatch_clocks": probe_clks,
            "first_probe_mismatch": int(pr.group(2))}


def main():
    nl = (HERE / "build/netlist.v").read_text()
    out = HERE / "runs" / "mutants"
    out.mkdir(parents=True, exist_ok=True)
    case = gen_case.build(1000)
    segs, tot = [], 0
    for s in case["segments"]:
        segs.append(s)
        tot += s[0]
        if tot >= 120000:
            break
    case["segments"] = segs
    stim = out / "stim120k.txt"
    gen_case.write_stim(case, stim)
    with ThreadPoolExecutor(len(MUTANTS)) as ex:
        results = list(ex.map(lambda kv: run(kv[0], kv[1][0], nl, stim, out), MUTANTS.items()))
    ok = True
    for r, (name, (_, by)) in zip(results, MUTANTS.items()):
        caught = r["result"] == "FAIL" and (r["probe_mismatch_clocks"] if by == "probes" else r["pin_mismatch_clocks"]) > 0
        r["expected_detection"] = by
        r["detected"] = bool(caught)
        ok &= caught
        print(r)
    (out / "summary.json").write_text(json.dumps({"clocks": tot, "seed": 1000, "mutants": results}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
