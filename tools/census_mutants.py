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
  refused    (reported separately) the mutant translator refused the program: caught by Tier A, not by
             co-simulation, so not counted as detected
A mutant is caught if it has at least one detected program.

Every missed program is then re-run with the mutant and the original translation side by side on the Kairos
model (no reference), under EXT_SEEDS fresh seeds of EXT_CYCLES clocks each (same stimulus generator):
  exposed    the two translations behave differently under the heavier stimulus: the census stimulus was too
             weak to expose a real bug (a gap)
  unexposed  no difference found: probably an equivalent change for that program (e.g. shift direction of an
             `out x, 32`), or code the stimulus never reaches; not proven either way
Nothing in tools/pio2kairos.py is changed.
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
EXT_SEEDS = 16
EXT_CYCLES = 20000

MUTANTS = [  # (name, description, old text, new text): each old text must occur exactly once
    ("jmp_xdec_as_notx", "JMP X-- translated as JMP !X",
     '"x--": "x--"', '"x--": "!x"'),
    ("jmp_noty_as_ydec", "JMP !Y translated as JMP Y--",
     '"!y": "!y"', '"!y": "y--"'),
    ("wait_polarity", "WAIT polarity inverted",
     'lvl = "high" if pol else "low"', 'lvl = "low" if pol else "high"'),
    ("delay_plus_one", "every written delay one cycle longer",
     "d = ctx.ev(ins.delay) if ins.delay else 0\n    return d | 0x10",
     "d = ctx.ev(ins.delay) + 1 if ins.delay else 0\n    return d | 0x10"),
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


def translate_keys(tdir, base, keys, data, out):
    """Translate the given programs with the translator in tdir (None = tools/) in a child process."""
    env = dict(os.environ)
    if tdir:
        env["PIO2KAIROS_DIR"] = tdir
    spec = [{"key": k, "name": base[k]["name"], "sha": base[k]["rep_sha256"]} for k in keys]
    sp = out + ".keys.json"
    json.dump(spec, open(sp, "w"))
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "_translate", sp, out, data], env=env,
                       capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stdout[-2000:] + p.stderr[-2000:])
    return json.load(open(out))


def _translate_child(spec_path, out, data):
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    if os.environ.get("PIO2KAIROS_DIR"):
        sys.path.insert(0, os.environ["PIO2KAIROS_DIR"])
    import pio_census as PC
    res = {}
    for s in json.load(open(spec_path)):
        path = PC.blob_path(data, s["sha"])
        src = open(path, encoding="utf-8", errors="replace").read()
        _, _, pj = PC.run_pioasm(os.environ.get("PIOASM", PC.DEFAULT_PIOASM), path)
        pjp = {x["name"]: x for x in pj["programs"]}[s["name"]]
        csdk = next(c for nm, k, c in PC.split_programs(src) if k == s["key"])
        a, tr, setup = PC.tier_a(src, s["name"], csdk, pjp)
        u = a.get("setup_info", {}).get("usage", {})
        res[s["key"]] = None if tr is None else {
            "kasm": tr.kasm, "inputs": a["setup_info"]["inputs"],
            "wait": sorted(u.get("irq_wait_flags", [])), "waitset": sorted(u.get("irq_waitset_flags", []))}
    json.dump(res, open(out, "w"))


def _ext_job(args):
    key, m, o = args
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import types
    import pio_census as PC
    from kairos.asm import assemble
    tm = types.SimpleNamespace(program=assemble(m["kasm"], "mutant"))
    to = types.SimpleNamespace(program=assemble(o["kasm"], "original"))
    for i in range(EXT_SEEDS):
        st = lambda: PC._Stim(i % len(PC.SEEDS), f"{key}:ext{i}", o["inputs"], set(o["wait"]), set(o["waitset"]),
                              EXT_CYCLES)
        rm, ro = PC.run_kairos_census(tm, st(), EXT_CYCLES), PC.run_kairos_census(to, st(), EXT_CYCLES)
        if rm.trace != ro.trace or rm.irqs != ro.irqs or rm.pops != ro.pops:
            return key, True
    return key, False


def outcome(q):
    a, b = q.get("tier_a", {}), q.get("tier_b")
    return a.get("kasm_sha") if a.get("ok") else None, bool(b) and b["class"].startswith(MATCH)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=600)
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("--out", default=os.path.join(ROOT, "census", "mutants.json"))
    ap.add_argument("--only", help="comma-separated mutant names")
    ap.add_argument("--data", default=os.path.expanduser("~/hermes-exp/census-data"))
    a = ap.parse_args(argv)
    src = open(SRC).read()
    for name, _, old, _ in MUTANTS:
        assert src.count(old) == 1, f"{name}: anchor occurs {src.count(old)} times"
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
        detected = [k for k in detected if k not in refused]
        missed = [k for k in affected if outcome(mut[k])[1]]
        exposed, unexposed = [], []
        control = sorted(k for k in detected if outcome(mut[k])[0] is not None)[:20]   # must all show a difference
        control_seen = 0
        chk = missed + control
        if chk:
            tm = translate_keys(d, base, chk, a.data, os.path.join(work, name + ".tm.json"))
            to = translate_keys(None, base, chk, a.data, os.path.join(work, name + ".to.json"))
            from multiprocessing import Pool
            with Pool(a.jobs) as pool:
                for k, diff in pool.imap_unordered(_ext_job, [(k, tm[k], to[k]) for k in chk]):
                    if k in control:
                        control_seen += diff
                    else:
                        (exposed if diff else unexposed).append(k)
        obs = lambda k: any(s.get("activity") for s in base[k]["tier_b"]["seeds"].values())
        allran = lambda k: (lambda c: bool(c) and c["retired"] == c["words"])(base[k]["tier_b"].get("coverage"))
        rows.append({"name": name, "bug": desc, "affected": len(affected), "refused": len(refused),
                     "affected_active": sum(1 for k in affected if obs(k) and k not in refused),
                     "detected_active": sum(1 for k in detected if obs(k)),
                     "detected": len(detected), "missed": len(missed), "caught": bool(detected),
                     "missed_exposed_by_heavier_stimulus": len(exposed),
                     "missed_unexposed": len(unexposed),
                     "control_detected_checked": len(control), "control_detected_differ": control_seen,
                     "missed_no_activity": sum(1 for k in missed if not obs(k)),
                     "missed_exposed_keys": sorted(exposed), "missed_unexposed_keys": sorted(unexposed),
                     "missed_active_unexposed": sum(1 for k in unexposed if obs(k)),
                     "missed_exposed_all_instructions_ran": sum(1 for k in exposed if allran(k)),
                     "exposed_examples": [[base[k]["rep"]["repo"], base[k]["rep"]["path"], base[k]["name"]]
                                          for k in sorted(exposed)[:5]],
                     "missed_examples": [[base[k]["rep"]["repo"], base[k]["rep"]["path"], base[k]["name"]]
                                         for k in sorted(missed)[:5]]})
        print(f"{name:22} affected {len(affected):4d}  detected {len(detected):4d}  refused {len(refused):3d}  "
              f"missed {len(missed):4d} (exposed by heavier stimulus {len(exposed)}, unexposed {len(unexposed)}); "
              f"control: {control_seen}/{len(control)} detected programs differ model-vs-model",
              flush=True)
    res = {"sample_files": a.limit, "sample_programs": len(base), "baseline_match": len(base_match),
           "mutants": rows, "caught": sum(r["caught"] for r in rows), "total": len(rows),
           "affected": sum(r["affected"] for r in rows), "detected": sum(r["detected"] for r in rows),
           "refused": sum(r["refused"] for r in rows),
           "missed_exposed": sum(r["missed_exposed_by_heavier_stimulus"] for r in rows),
           "missed_unexposed": sum(r["missed_unexposed"] for r in rows),
           "missed_no_activity": sum(r["missed_no_activity"] for r in rows),
           "missed_active_unexposed": sum(r["missed_active_unexposed"] for r in rows),
           "affected_active": sum(r["affected_active"] for r in rows),
           "detected_active": sum(r["detected_active"] for r in rows),
           "ext_seeds": EXT_SEEDS, "ext_cycles": EXT_CYCLES}
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1)
    print(f"caught {res['caught']}/{res['total']} mutants; {res['detected']}/{res['affected']} affected matching "
          f"programs detected by co-simulation, {res['refused']} refused by the translator; of the misses, "
          f"{res['missed_exposed']} behave differently under {EXT_SEEDS}x{EXT_CYCLES}-clock stimulus (stimulus gap) and "
          f"{res['missed_unexposed']} do not (sample: {a.limit} files, {len(base)} programs, {len(base_match)} matching)")
    shutil.rmtree(work)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "_translate":
        _translate_child(*sys.argv[2:5])
    else:
        main()
