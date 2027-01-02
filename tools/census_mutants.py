#!/usr/bin/env python3
"""Does the census harness catch translator bugs? Plant one bug at a time in a copy of tools/pio2kairos.py,
re-run the census on a fixed sample, and count how many programs it breaks and how many of those the
co-simulation flags.

    python tools/census_mutants.py [--limit 600] [-j 8] [--out census/mutants.json]

The sample is the first --limit unique files in sha256 order (pio_census.py evaluate --limit). For each
mutant, over programs that matched (exact or one-time offset) with the unmodified translator:
  affected   the mutant translator produced different Kairos code (kasm hash differs) or refused it
  detected   affected, and the program no longer matches
  missed     affected, and it still matches: the stimulus never exposed the difference
A mutant is caught if it has at least one detected program. Nothing in tools/pio2kairos.py is changed.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "pio2kairos.py")
MATCH = ("exact", "match with a one-time offset")

MUTANTS = [  # (name, description, old text, new text): each old text must occur exactly once
    ("jmp_xdec_as_notx", "JMP X-- translated as JMP !X",
     '"x--": "x--"', '"x--": "!x"'),
    ("jmp_noty_as_ydec", "JMP !Y translated as JMP Y--",
     '"!y": "!y"', '"!y": "y--"'),
    ("wait_polarity", "WAIT polarity inverted",
     'lvl = "high" if pol else "low"', 'lvl = "low" if pol else "high"'),
    ("delay_plus_one", "every written delay one cycle longer",
     "d = ctx.ev(ins.delay) if ins.delay else 0", "d = ctx.ev(ins.delay) + 1 if ins.delay else 0"),
    ("sideset_bit0", "side-set value bit 0 flipped",
     's += f" side {side}"', 's += f" side {side ^ 1}"'),
    ("inout_count_minus1", "IN/OUT bit count one short (when > 1)",
     'return kind, [f"{op} {what}, {n}" + sfx], note', 'return kind, [f"{op} {what}, {n - 1 if n > 1 else n}" + sfx], note'),
    ("mov_invert_dropped", "MOV ~src translated without the inversion",
     'pre, src = "~", src[1:]', 'pre, src = "", src[1:]'),
    ("set_value_bit0", "SET immediate bit 0 flipped",
     'return "exact", [f"set {dst}, {v}" + sfx], note', 'return "exact", [f"set {dst}, {v ^ 1}" + sfx], note'),
    ("irq_clear_as_set", "IRQ CLEAR translated as IRQ SET",
     '"clear": "clear"}[mode]', '"clear": "set"}[mode]'),
    ("push_iffull_dropped", "PUSH IFFULL translated as unconditional PUSH",
     'cond = ("iffull" if op == "push" else "ifempty") in f',
     'cond = ("iffull" if op == "push" else "ifempty") in f and op == "pull"'),
    ("out_shift_inverted", "OUT shift direction inverted",
     "out.append(f\".shift out {'right' if s.out_shift_right else 'left'}",
     "out.append(f\".shift out {'left' if s.out_shift_right else 'right'}"),
]


def run_eval(tdir, out, limit, jobs):
    env = dict(os.environ)
    if tdir:
        env["PIO2KAIROS_DIR"] = tdir
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "pio_census.py"), "evaluate", "--limit",
                        str(limit), "-j", str(jobs), "--out", out], env=env, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stdout[-2000:] + p.stderr[-2000:])
    return {q["key"]: q for q in json.load(open(out))["programs"]}


def outcome(q):
    a, b = q.get("tier_a", {}), q.get("tier_b")
    return a.get("kasm_sha") if a.get("ok") else None, bool(b) and b["class"].startswith(MATCH)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=600)
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("--out", default=os.path.join(ROOT, "census", "mutants.json"))
    ap.add_argument("--only", help="comma-separated mutant names")
    a = ap.parse_args(argv)
    src = open(SRC).read()
    work = tempfile.mkdtemp(prefix="census_mut_")
    base = run_eval(None, os.path.join(work, "base.json"), a.limit, a.jobs)
    base_match = {k for k, q in base.items() if q.get("valid") and outcome(q)[1]}
    rows = []
    for name, desc, old, new in MUTANTS:
        if a.only and name not in a.only.split(","):
            continue
        assert src.count(old) == 1, f"{name}: anchor occurs {src.count(old)} times"
        d = os.path.join(work, name)
        os.makedirs(d)
        with open(os.path.join(d, "pio2kairos.py"), "w") as f:
            f.write(src.replace(old, new))
        mut = run_eval(d, os.path.join(work, name + ".json"), a.limit, a.jobs)
        affected = [k for k in base_match if outcome(mut[k])[0] != outcome(base[k])[0]]
        refused = [k for k in affected if outcome(mut[k])[0] is None]
        detected = [k for k in affected if not outcome(mut[k])[1]]
        missed = [k for k in affected if outcome(mut[k])[1]]
        rows.append({"name": name, "bug": desc, "affected": len(affected), "refused": len(refused),
                     "detected": len(detected), "missed": len(missed), "caught": bool(detected),
                     "missed_examples": [[base[k]["rep"]["repo"], base[k]["rep"]["path"], base[k]["name"]]
                                         for k in sorted(missed)[:5]]})
        print(f"{name:22} affected {len(affected):4d}  detected {len(detected):4d}  missed {len(missed):4d}"
              f"  (refused {len(refused)})", flush=True)
    res = {"sample_files": a.limit, "sample_programs": len(base), "baseline_match": len(base_match),
           "mutants": rows, "caught": sum(r["caught"] for r in rows), "total": len(rows),
           "affected": sum(r["affected"] for r in rows), "detected": sum(r["detected"] for r in rows)}
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1)
    print(f"caught {res['caught']}/{res['total']} mutants; {res['detected']}/{res['affected']} affected matching "
          f"programs detected (sample: {a.limit} files, {len(base)} programs, {len(base_match)} matching)")
    shutil.rmtree(work)


if __name__ == "__main__":
    main()
