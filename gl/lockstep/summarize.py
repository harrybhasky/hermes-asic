"""Rebuild gl/results.json from the run artifacts only (nothing typed in by hand).

    python summarize.py

Reads
  runs/zd/cases.json            zero-delay cases (run_gl_lockstep.py)        -> passed/total/... (the counted cases)
  runs/sdf_<corner>/cases.json  SDF-annotated cases per corner               -> sdf_corner_results
  runs/mutants/summary.json     mutation_check.py                            -> mutation_check
  ../tt_gl_test/results.xml     TT's test/test.py on the same netlist        -> tt_gl_test
  ../netlist/*.gz, commit_id    netlist sha256 (of the uncompressed file) and commit
"""
import gzip
import hashlib
import json
import pathlib
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
GL = HERE.parent
RUN_ID = "53238902089"


def cases(mode):
    p = HERE / "runs" / mode / "cases.json"
    return json.loads(p.read_text()) if p.exists() else None


def seeds_str(rs):
    s = sorted(r["seed"] for r in rs)
    if s == list(range(s[0], s[-1] + 1)):
        return f"{s[0]}-{s[-1]}"
    return ",".join(map(str, s))


def wall_s(mode):
    x = HERE / "runs" / mode / "results.xml"
    return round(float(ET.parse(x).getroot().get("time"))) if x.exists() else None


def block(rs, mode):
    return {
        "wall_s": wall_s(mode),
        "passed": sum(r["ok"] for r in rs), "total": len(rs), "seeds": seeds_str(rs),
        "total_clocks_compared": sum(r.get("compared", 0) for r in rs),
        "clocks_per_case_min": min(r["clocks"] for r in rs), "clocks_per_case_max": max(r["clocks"] for r in rs),
        "case_wall_s_max": max(r["time_s"] for r in rs),
        "internal_probes": rs[0].get("probes"),
        "probes_known_at_end_min": min(r.get("probes_known_at_end", 0) for r in rs),
        "host_packets_total": sum(r["packets"] for r in rs),
        "failures": [{"seed": r["seed"], "why": r["why"]} for r in rs if not r["ok"]],
    }


def tt_gl_test():
    x = GL / "tt_gl_test" / "results.xml"
    if not x.exists():
        return {"passed": 0, "total": 0, "note": "not run (cd gl/tt_gl_test && make)"}
    total = passed = 0
    for tc in ET.parse(x).getroot().iter("testcase"):
        total += 1
        passed += not any(c.tag in ("failure", "error", "skipped") for c in tc)
    return {"passed": passed, "total": total,
            "source": "gl/tt_gl_test/results.xml: test/test.py rerun locally on this netlist, zero-delay"}


def main():
    zd = cases("zd")
    assert zd, "runs/zd/cases.json missing: make run first"
    sha = hashlib.sha256(gzip.decompress((GL / "netlist" / "tt_um_harrybhasky_kairos.v.gz").read_bytes())).hexdigest()
    commit = json.loads((GL / "netlist" / "commit_id.json").read_text())["commit"]
    b = block(zd, "zd")
    out = {
        "passed": b["passed"], "total": b["total"], "run": RUN_ID, "sdf": False, "commit": commit,
        "netlist_sha256": sha,
        "mode": "rtl-vs-gl every clock, zero-delay: uo_out/uio_out/uio_oe strict (!==, no X on GL) plus "
                f"{b['internal_probes']} named internal nets (known-and-different), loader responses checked",
        "engines": 2,
        "cycles_per_case": round(sum(r["clocks"] for r in zd) / len(zd)),
        "run_cycles_per_case": round(sum(r["clocks"] - r["load_clocks"] for r in zd) / len(zd)),
        "load_clocks_per_case": round(sum(r["load_clocks"] for r in zd) / len(zd)),
        "zero_delay": b,
        "tt_gl_test": tt_gl_test(),
        "sdf_corner_results": {},
    }
    for corner in ("typ", "slow", "fast"):
        rs = cases(f"sdf_{corner}")
        if rs:
            e = block(rs, f"sdf_{corner}")
            e["note"] = ("Icarus 13 $sdf_annotate: IOPATH and INTERCONNECT delays applied; TIMINGCHECK entries "
                         "(setup/hold/recovery/removal/width) are not supported by Icarus and were ignored. "
                         "Clock 22.222 ns; inputs 5 ns after the rising edge; compared 21.5 ns after it.")
            out["sdf_corner_results"][corner] = e
    m = HERE / "runs" / "mutants" / "summary.json"
    if m.exists():
        ms = json.loads(m.read_text())
        out["mutation_check"] = {"detected": sum(x["detected"] for x in ms["mutants"]), "total": len(ms["mutants"]),
                                 "mutants": ms["mutants"]}
    (GL / "results.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k: out[k] for k in ("passed", "total", "sdf", "netlist_sha256", "tt_gl_test")}))


if __name__ == "__main__":
    main()
