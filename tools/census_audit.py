#!/usr/bin/env python3
"""Census audit: every headline census figure, regenerated from census/results.json, the manifest and the
data directory, at each deduplication level, with its denominator.

    python tools/census_audit.py [--data DIR] [--results census/results.json] [--json census/audit.json]

Deduplication levels (each is a partition of the level above it):
  rows        manifest rows: one (repo, path, commit) each
  files       exact file copies merged (sha256 of the file bytes)
  text        programs with the same text once comments, %-blocks, whitespace and the `.program` name are
              removed (the key pio_census.py evaluates; one result per key)
  labels      as `text`, and label names also replaced by L0, L1, ... in order of definition
  machine     programs that pioasm assembles to the same machine code, wrap, wrap target, origin and side-set
              (valid programs only)

A group at the `labels` or `machine` level holds one or more `text` keys. It counts as passing a stage only
if every key in it passes (conservative); groups whose keys disagree are counted and listed.

Stages, for the programs that pioasm accepts ("valid"):
  translated  Tier A: pio2kairos maps every instruction and the result fits in 64 words
  observable  Kairos changed a pin, an IRQ flag or produced an RX word in at least one seed
  pins        Kairos changed a pin in at least one seed
  exact       Tier B: model and reference agree on every clock in every seed
  match       exact, or agree after a single flagged 1-2 clock offset (autopull stall) in every seed
  match+obs   match and observable
  match+obs+all  match+obs, and every instruction of the program retired in the reference at least once
Nothing is estimated: every number printed is a count over the files named above.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import pio_census as PC  # noqa: E402

MATCH_PREFIXES = ("exact", "match with a one-time offset")
BIG_REPOS_OVER = 100
_LABEL_DEF = re.compile(r"^(?:public\s+)?([A-Za-z_][\w.]*)\s*:")


def label_key(plines, glob):
    """Normalized program text with label names replaced in order of definition."""
    names = []
    for ln in plines:
        m = _LABEL_DEF.match(ln)
        if m and m.group(1) not in names:
            names.append(m.group(1))
    ren = {n: f"L{i}" for i, n in enumerate(names)}
    out = []
    for ln in plines:
        if ren:
            ln = re.sub(r"(?<![\w.])(" + "|".join(re.escape(n) for n in sorted(ren, key=len, reverse=True))
                        + r")(?![\w.])", lambda m: ren[m.group(1)], ln)
        out.append(ln)
    return hashlib.sha256("\n".join(glob + out).encode()).hexdigest()[:20]


def program_keys(text):
    """[(text_key, label_key)] for each program in a file; text_key matches pio_census.split_programs."""
    blocks = []
    body = PC._PCT_BLOCK.sub(lambda m: (blocks.append(1), "\n" * m.group(0).count("\n"))[1], text)
    lines = PC._strip_comments(body)
    glob, progs, cur = [], [], None
    for ln in lines:
        if not ln:
            continue
        m = re.match(r"^\.program\s+(\S+)", ln, re.I)
        if m:
            cur = []
            progs.append(cur)
        elif cur is None:
            glob.append(ln)
        else:
            cur.append(ln)
    return [(hashlib.sha256("\n".join(glob + p).encode()).hexdigest()[:20], label_key(p, glob)) for p in progs]


def stages(p):
    """Stage flags for one evaluated text-level program."""
    a, b = p.get("tier_a", {}), p.get("tier_b")
    seeds = b["seeds"].values() if b else ()
    cls = b["class"] if b else ""
    match = bool(b) and cls.startswith(MATCH_PREFIXES)
    obs = any(s.get("activity") for s in seeds)
    return {"valid": bool(p.get("valid")), "translated": bool(p.get("valid") and a.get("ok")),
            "observable": bool(p.get("valid") and a.get("ok") and obs),
            "pins": bool(p.get("valid") and a.get("ok") and any(s.get("pin_activity") for s in seeds)),
            "exact": bool(b) and cls == "exact", "match": match, "match+obs": match and obs,
            "match+obs+all": match and obs and bool(b.get("coverage")) and
            b["coverage"]["retired"] == b["coverage"]["words"]}


STAGES = ["valid", "translated", "observable", "pins", "exact", "match", "match+obs", "match+obs+all"]


def funnel(groups, by_key):
    """groups: list of lists of text keys. Returns counts per stage (all members must pass) + disagreements."""
    cnt = collections.Counter()
    disagree = collections.Counter()
    for g in groups:
        fl = [stages(by_key[k]) for k in g]
        for s in STAGES:
            vals = {f[s] for f in fl}
            if vals == {True}:
                cnt[s] += 1
            if len(vals) > 1:
                disagree[s] += 1
    return {"units": len(groups), **{s: cnt[s] for s in STAGES}, "groups_disagreeing": dict(disagree)}


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=PC.DEFAULT_DATA)
    ap.add_argument("--results", default=os.path.join(ROOT, "census", "results.json"))
    ap.add_argument("--manifest", default=PC.MANIFEST)
    ap.add_argument("--json", default=os.path.join(ROOT, "census", "audit.json"))
    a = ap.parse_args(argv)

    res = json.load(open(a.results))
    rows = [json.loads(ln) for ln in open(a.manifest)]
    progs = res["programs"]
    by_key = {p["key"]: p for p in progs}
    collect = json.load(open(os.path.join(ROOT, "census", "collect_stats.json")))

    # text key -> label key, from the data files themselves
    t2l = {}
    file_keys = {}
    for sha in sorted({r["sha256"] for r in rows}):
        text = open(PC.blob_path(a.data, sha), encoding="utf-8", errors="replace").read()
        ks = program_keys(text)
        file_keys[sha] = [k for k, _ in ks]
        for tk, lk in ks:
            t2l.setdefault(tk, lk)
    missing = [k for k in by_key if k not in t2l]
    if missing:
        sys.exit(f"{len(missing)} evaluated keys not reproduced from the data files, e.g. {missing[:3]}")

    out = {"inputs": {"results": os.path.relpath(a.results, ROOT), "results_generated": res.get("generated"),
                      "pioasm": res.get("pioasm"), "cycles_per_seed": res.get("cycles_per_seed"),
                      "seeds": [s[0] for s in res.get("seeds", [])]}}

    # ---- collection
    out["collection"] = {
        "search_items": collect["search_items"], "unique_repo_path_commit": collect["unique_repo_path_commit"],
        "download_failed": collect["download_failed"], "not_pioasm": collect["not_pioasm"],
        "manifest_rows": len(rows), "unique_files": len({r["sha256"] for r in rows}),
        "repos": len({r["repo"] for r in rows}),
        "program_occurrences": sum(len(file_keys[r["sha256"]]) for r in rows)}

    # ---- levels
    text_groups = [[k] for k in sorted(by_key)]
    lab = collections.defaultdict(list)
    for k in by_key:
        lab[t2l[k]].append(k)
    valid_keys = [k for k, p in by_key.items() if p.get("valid")]
    mc = collections.defaultdict(list)
    for k in valid_keys:
        mc[by_key[k]["mc_key"]].append(k)
    levels = {"text": text_groups, "labels": list(lab.values()), "machine": list(mc.values())}
    out["levels"] = {}
    for name, groups in levels.items():
        f = funnel(groups, by_key)
        vg = [g for g in groups if all(by_key[k].get("valid") for k in g)]
        f["valid_units"] = len(vg)
        f["pct_of_valid"] = {s: pct(f[s], len(vg)) for s in STAGES[1:]}
        out["levels"][name] = f

    # ---- failure causes (text level and machine level, over valid programs)
    def fail_causes(groups):
        c = collections.Counter()
        for g in groups:
            p = by_key[g[0]]
            if p.get("valid") and not p.get("tier_a", {}).get("ok"):
                c[p.get("tier_a", {}).get("category", "evaluation error/timeout")] += 1
        return c.most_common()
    out["tier_a_fail_causes"] = {"text": fail_causes(text_groups), "machine": fail_causes(levels["machine"])}
    out["invalid_causes_text"] = collections.Counter(by_key[k].get("pioasm_class") for k in by_key
                                                     if not by_key[k].get("valid")).most_common()
    tb = [by_key[k] for k in valid_keys if "tier_b" in by_key[k]]
    out["tier_b_classes_text"] = collections.Counter(p["tier_b"]["class"] for p in tb).most_common()

    # ---- concentration
    rep = collections.Counter(by_key[k]["rep"]["repo"] for k in valid_keys)
    big = sorted(r for r, n in rep.items() if n > BIG_REPOS_OVER)
    rest = [[k] for k in valid_keys if by_key[k]["rep"]["repo"] not in big]
    fr = funnel(rest, by_key)
    out["excluding_big_repos"] = {"repos": {r: rep[r] for r in big}, **fr,
                                  "pct_of_valid": {s: pct(fr[s], fr["units"]) for s in STAGES[1:]}}

    # ---- coverage (Tier B programs, reference side)
    cov = [p["tier_b"].get("coverage") for p in tb if p["tier_b"].get("coverage")]
    if cov:
        w = sum(c["words"] for c in cov)
        out["coverage"] = {
            "programs": len(cov), "instructions": w,
            "instructions_reached": sum(c["reached"] for c in cov),
            "instructions_retired": sum(c["retired"] for c in cov),
            "programs_all_retired": sum(1 for c in cov if c["retired"] == c["words"]),
            "cond_jmps": sum(c["cond_jmps"] for c in cov),
            "cond_jmps_both_ways": sum(c["cond_jmps_both"] for c in cov),
            "cond_jmps_one_way": sum(c["cond_jmps_one"] for c in cov),
            "cond_jmps_never_retired": sum(c["cond_jmps"] - c["cond_jmps_both"] - c["cond_jmps_one"] for c in cov)}
        inp = [p for p in tb if p["tier_b"].get("coverage") and any(
            s.get("input_dependent") for s in p["tier_b"]["seeds"].values())]
        ci = [p["tier_b"]["coverage"] for p in inp]
        out["coverage"]["input_programs"] = {
            "programs": len(inp), "instructions": sum(c["words"] for c in ci),
            "instructions_retired": sum(c["retired"] for c in ci),
            "programs_all_retired": sum(1 for c in ci if c["retired"] == c["words"]),
            "cond_jmps": sum(c["cond_jmps"] for c in ci),
            "cond_jmps_both_ways": sum(c["cond_jmps_both"] for c in ci),
            "match": sum(1 for p in inp if p["tier_b"]["class"].startswith(MATCH_PREFIXES)),
            "match_all_retired": sum(1 for p in inp if p["tier_b"]["class"].startswith(MATCH_PREFIXES)
                                     and p["tier_b"]["coverage"]["retired"] == p["tier_b"]["coverage"]["words"])}
    else:
        out["coverage"] = None

    with open(a.json, "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    print(report(out))


def report(o):
    L = []
    c = o["collection"]
    L.append(f"inputs: {o['inputs']}")
    L.append(f"collected: {c['search_items']} search hits -> {c['unique_repo_path_commit']} unique repo/path/commit "
             f"-> {c['download_failed']} download failures, {c['not_pioasm']} not pioasm -> {c['manifest_rows']} files "
             f"({c['unique_files']} unique by content) from {c['repos']} repos; {c['program_occurrences']} program "
             "occurrences")
    L.append("")
    L.append(f"{'level':8} {'units':>6} {'valid':>6} " + " ".join(f"{s:>11}" for s in STAGES[1:]))
    for name, f in o["levels"].items():
        L.append(f"{name:8} {f['units']:6d} {f['valid_units']:6d} " + " ".join(
            f"{f[s]:5d} {f['pct_of_valid'][s]:4.1f}%" for s in STAGES[1:]))
        if f["groups_disagreeing"]:
            L.append(f"{'':8} groups whose members disagree: {f['groups_disagreeing']}")
    x = o["excluding_big_repos"]
    L.append(f"text level without {x['repos']}: valid {x['units']}, " + ", ".join(
        f"{s} {x[s]} ({x['pct_of_valid'][s]}%)" for s in STAGES[1:]))
    L.append("(percentages: of valid units at that level)")
    L.append("")
    L.append("Tier A failure causes (valid programs), text level / machine level:")
    mach = dict(o["tier_a_fail_causes"]["machine"])
    for cat, n in o["tier_a_fail_causes"]["text"]:
        L.append(f"  {n:6d} / {mach.get(cat, 0):6d}  {cat}")
    L.append(f"invalid (pioasm rejects), text level: {o['invalid_causes_text']}")
    L.append("Tier B classes, text level:")
    for cat, n in o["tier_b_classes_text"]:
        L.append(f"  {n:6d}  {cat}")
    cv = o.get("coverage")
    if cv:
        L.append("")
        L.append(f"coverage over {cv['programs']} Tier B programs (reference PIO side, all seeds): "
                 f"{cv['instructions_retired']}/{cv['instructions']} instructions retired "
                 f"({pct(cv['instructions_retired'], cv['instructions'])}%), {cv['programs_all_retired']} programs with "
                 f"every instruction retired; conditional JMPs: {cv['cond_jmps_both_ways']} both ways, "
                 f"{cv['cond_jmps_one_way']} one way, {cv['cond_jmps_never_retired']} never retired "
                 f"(of {cv['cond_jmps']})")
        ip = cv["input_programs"]
        L.append(f"programs that read inputs: {ip['programs']}; instructions retired {ip['instructions_retired']}/"
                 f"{ip['instructions']}; every instruction retired in {ip['programs_all_retired']}; cond JMPs both ways "
                 f"{ip['cond_jmps_both_ways']}/{ip['cond_jmps']}; match {ip['match']}, of which every instruction "
                 f"retired {ip['match_all_retired']}")
    return "\n".join(L)


if __name__ == "__main__":
    main()
