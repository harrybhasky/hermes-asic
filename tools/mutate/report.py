#!/usr/bin/env python3
"""Summarize mutation runs into mutation/results.json (and print the tables used in docs/mutation.md).

Score = (killed + timeout + crash) / (mutants - compile_error - proven_equivalent).
Timeouts and crashes count as killed but are reported separately; compile errors and proven-equivalent
mutants are excluded from the denominator. `bounded` (no counterexample within N clocks, no proof) and `cex`
survivors stay in the denominator.

  python tools/mutate/report.py --before baseline --after final
"""
import argparse
import collections
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
RUNS = REPO / "mutation" / "runs"
KILL = ("killed", "timeout", "crash")


def load(name):
    recs = {}
    for line in (RUNS / f"{name}.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            recs[r["id"]] = r          # a later line (re-run) wins
    return recs


def load_equiv(name):
    p = RUNS / f"{name}.equiv.jsonl"
    out = {}
    if p.exists():
        for line in p.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["id"]] = r
    return out


X_TESTS = {"reset_defines_every_flop", "test_reset_defines_every_flop"}


def x_only(r):
    """Killed only by the rst_n-defines-every-flop rule check (no model comparison failed)."""
    if r.get("status") != "killed":
        return False
    failed = r.get("suites", {}).get(r.get("killed_by"), {}).get("failed", [])
    return bool(failed) and set(failed) <= X_TESTS


def tally(recs, equiv, mutants):
    per = collections.defaultdict(collections.Counter)
    for i, m in mutants.items():
        r = recs.get(i)
        st = r["status"] if r else "not_run"
        # proven-equivalent mutants are excluded whatever a later run says (a reset-rule check can "kill" a
        # mutant whose dropped reset is provably unobservable; that must not raise the score)
        if st in ("survived", "killed") and equiv.get(i, {}).get("verdict") == "proven":
            st = "equivalent"
        elif r and x_only(r):
            per[m["file"]]["x_rule"] += 1
            per["total"]["x_rule"] += 1
        per[m["file"]][st] += 1
        per["total"][st] += 1
    table = {}
    for f, c in per.items():
        killed = sum(c[k] for k in KILL)
        n = sum(v for k, v in c.items() if k != "x_rule")
        denom = n - c["compile_error"] - c["equivalent"]
        table[f] = {"mutants": n, "compile_error": c["compile_error"], "killed": c["killed"],
                    "timeout": c["timeout"], "crash": c["crash"], "equivalent": c["equivalent"],
                    "survived": c["survived"], "not_run": c["not_run"],
                    "killed_only_by_reset_rule": c["x_rule"],
                    "score": round(100.0 * killed / denom, 2) if denom else None,
                    "score_without_reset_rule": round(100.0 * (killed - c["x_rule"]) / denom, 2) if denom else None}
    return table


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", default="baseline")
    ap.add_argument("--after", default="final")
    ap.add_argument("--analysis", default=str(REPO / "mutation" / "analysis.json"))
    args = ap.parse_args()
    data = json.loads((REPO / "mutation" / "mutants.json").read_text())
    mutants = {m["id"]: m for m in data["mutants"]}
    before, after = load(args.before), load(args.after)
    # The after-run only re-runs the survivors of the before-run; killed mutants stay killed (tests were only
    # added, never removed or weakened).
    merged = dict(before)
    merged.update(after)
    eq_b, eq_a = load_equiv(args.before), load_equiv(args.after)
    eq_m = dict(eq_b)
    eq_m.update(eq_a)
    analysis = json.loads(pathlib.Path(args.analysis).read_text()) if pathlib.Path(args.analysis).exists() else {}
    t_before = tally(before, eq_b, mutants)
    t_after = tally(merged, eq_m, mutants)
    survivors = []
    for i, m in sorted(mutants.items()):
        r = merged.get(i)
        if not r or r["status"] != "survived":
            continue
        v = eq_m.get(i, {}).get("verdict", "unchecked")
        if v == "proven":
            continue
        a = analysis.get(str(i), {})
        survivors.append({"id": i, "file": m["file"], "line": m["line"], "class": m["class"], "orig": m["orig"],
                          "repl": m["repl"], "equiv": v, "reason": a.get("reason", ""),
                          "category": a.get("category", "")})
    equivalent = [{"id": i, "file": mutants[i]["file"], "line": mutants[i]["line"], "class": mutants[i]["class"],
                   "orig": mutants[i]["orig"], "repl": mutants[i]["repl"]}
                  for i, r in sorted(eq_m.items()) if r.get("verdict") == "proven"
                  and before.get(i, {}).get("status") == "survived"]
    newly_killed = [{"id": i, "file": mutants[i]["file"], "line": mutants[i]["line"], "class": mutants[i]["class"],
                     "suite": r.get("killed_by"),
                     "tests": r.get("suites", {}).get(r.get("killed_by"), {}).get("failed", []),
                     "reset_rule_only": x_only(r)}
                    for i, r in sorted(after.items()) if r["status"] in KILL
                    and eq_m.get(i, {}).get("verdict") != "proven"]
    out = {
        "mutants_file": "mutation/mutants.json",
        "source_sha256": data["files"],
        "score_definition": "(killed + timeout + crash) / (mutants - compile_error - proven_equivalent)",
        "suites": "CI job rtl: test/unit/{engine,line,loader,core}, test/lockstep LOCKSTEP_SEEDS=0-199, test/",
        "before": {"run": args.before, "table": t_before},
        "after": {"run": args.after, "table": t_after, "newly_killed": newly_killed},
        "equivalence": {"checked": len(eq_m),
                        "verdicts": dict(collections.Counter(r["verdict"] for r in eq_m.values()))},
        "equivalent_mutants": equivalent,
        "survivors": survivors,
    }
    (REPO / "mutation" / "results.json").write_text(json.dumps(out, indent=1) + "\n")
    for name, t in (("before", t_before), ("after", t_after)):
        print(f"\n{name}:")
        print("| module | mutants | compile err | killed | timeout | equivalent | survived | score | (reset-rule-only kills) |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for f in sorted(t, key=lambda k: (k == "total", k)):
            r = t[f]
            print(f"| {f} | {r['mutants']} | {r['compile_error']} | {r['killed']} | {r['timeout']} |"
                  f" {r['equivalent']} | {r['survived']} | {r['score']} % | {r['killed_only_by_reset_rule']} |")


if __name__ == "__main__":
    main()
