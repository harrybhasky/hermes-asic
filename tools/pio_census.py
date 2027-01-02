#!/usr/bin/env python3
"""PIO census: how many public pioasm programs run on Kairos, unmodified.

    python tools/pio_census.py collect  [--data DIR]          # GitHub code search -> raw files (network)
    python tools/pio_census.py fetch    [--data DIR]          # re-download the files listed in the manifest
    python tools/pio_census.py evaluate [--data DIR] [-j N]   # Tier A (translate) + Tier B (co-simulate)
    python tools/pio_census.py report                         # census/results.json -> text summary
    python tools/pio_census.py refasm                         # pio_ref's assembler vs pioasm, all valid

`collect` enumerates every file GitHub code search returns for `extension:pio` (split into size ranges so each
query stays under the 1000-result cap), downloads each file's raw text at the commit the search indexed, keeps
the files that contain a `.program` directive (pioasm source), looks up each repository's license, and writes
census/manifest.jsonl. Third-party sources are stored only in the data directory (default
~/hermes-exp/census-data), never in the repo. `fetch` rebuilds the data directory from the manifest alone
(raw.githubusercontent.com at the recorded commit, checked against the recorded sha256).

`evaluate` works only from census/manifest.jsonl plus the data directory. The collected files are parsed as
text; nothing from them is executed. Per unique program:
  Tier A  pio2kairos maps every instruction and the result fits in Kairos program memory (64 words; also
          reported for 128). Each failure gets one root-cause category.
  Tier B  differential co-simulation with no protocol knowledge: a default SM setup derived from the
          program's directives and `% c-sdk` block, random input pins and random TX FIFO words under several
          seeds, Kairos model vs tools/pio_ref.py compared clock by clock (pins, pin directions, IRQ flags,
          RX FIFO words), like tools/pio_cosim.py.
See docs/pio-census.md for the method and its limits.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
if os.environ.get("PIO2KAIROS_DIR"):    # evaluate an older translator (e.g. `git show REV:tools/pio2kairos.py`)
    sys.path.insert(0, os.environ["PIO2KAIROS_DIR"])

DEFAULT_DATA = os.path.expanduser("~/hermes-exp/census-data")
MANIFEST = os.path.join(ROOT, "census", "manifest.jsonl")
RESULTS = os.path.join(ROOT, "census", "results.json")
UA = "pio-census-script"
SEARCH_Q = "extension:pio"
MAX_SIZE = 400_000          # GitHub code search does not index files above 384 KB
SPLIT_AT = 800              # total_count is an estimate: split well below the 1000-result cap


# ============================================================================================= collect
def _gh_search(q, page, log):
    """One read-only code-search request through the gh CLI (authenticated). Retries on rate limits."""
    for attempt in range(12):
        p = subprocess.run(["gh", "api", "-X", "GET", "search/code", "-f", f"q={q}", "-f", "per_page=100",
                            "-f", f"page={page}"], capture_output=True, text=True)
        time.sleep(6.5)                     # code search: 10 requests / minute
        if p.returncode == 0:
            return json.loads(p.stdout)
        msg = (p.stdout + p.stderr)[:300]
        log(f"  search error ({q!r} page {page}): {msg.strip()} -- retry {attempt + 1}")
        if "422" in msg and "Cannot access beyond" in msg:
            return {"total_count": 0, "items": [], "incomplete_results": True}
        time.sleep(30 * (attempt + 1) if "rate limit" in msg.lower() or "403" in msg else 10)
    raise RuntimeError(f"code search failed for {q!r} page {page}")


def _item_record(it):
    ref = urllib.parse.parse_qs(urllib.parse.urlparse(it["url"]).query).get("ref", [""])[0]
    return {"repo": it["repository"]["full_name"], "path": it["path"], "blob_sha": it["sha"], "commit": ref,
            "fork": it["repository"].get("fork", False)}


def enumerate_search(data, log):
    """Adaptive size bisection so each query returns <= 1000 results. Appends to data/search.jsonl; resumable."""
    out_path = os.path.join(data, "search.jsonl")
    done_path = os.path.join(data, "search_done.json")
    done = json.load(open(done_path)) if os.path.exists(done_path) else {"ranges": [], "truncated": []}
    done_set = {tuple(r) for r in done["ranges"]}
    stack = [(0, MAX_SIZE)]
    with open(out_path, "a") as out:
        while stack:
            lo, hi = stack.pop()
            if (lo, hi) in done_set:
                continue
            q = f"{SEARCH_Q} size:{lo}..{hi}"
            first = _gh_search(q, 1, log)
            n = first["total_count"]
            if n > SPLIT_AT and hi > lo:
                mid = (lo + hi) // 2
                log(f"size {lo}..{hi}: {n} results -> split")
                stack += [(mid + 1, hi), (lo, mid)]
                continue
            items = list(first["items"])
            pg, last = 1, len(first["items"])
            while last == 100 and pg < 10:       # total_count is an estimate: page until a short page
                pg += 1
                more = _gh_search(q, pg, log)["items"]
                items += more
                last = len(more)
            for it in items:
                out.write(json.dumps({**_item_record(it), "query": q}) + "\n")
            out.flush()
            log(f"size {lo}..{hi}: total {n}, got {len(items)}"
                + (" (incomplete_results)" if first.get("incomplete_results") else ""))
            done["ranges"].append([lo, hi])
            if len(items) >= 1000:
                done["truncated"].append({"range": [lo, hi], "total": n, "got": len(items)})
            json.dump(done, open(done_path, "w"))
    return out_path


def _raw_url(repo, commit, path):
    return "https://raw.githubusercontent.com/%s/%s/%s" % (repo, commit, urllib.parse.quote(path))


def _fetch(url, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 * (k + 1))
        except Exception:  # noqa: BLE001 - network hiccups: retry
            time.sleep(2 * (k + 1))
    return None


def blob_path(data, sha256):
    return os.path.join(data, "blobs", sha256[:2], sha256 + ".pio")


def _store(data, content):
    h = hashlib.sha256(content).hexdigest()
    p = blob_path(data, h)
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(content)
    return h


def is_pioasm(text):
    return re.search(r"^\s*\.program\s+\S+", text, re.M) is not None


def fetch_items(data, items, log, jobs=24):
    """Download raw contents for search items (deduplicated by repo/path/commit). Returns records."""
    uniq = {}
    for it in items:
        uniq.setdefault((it["repo"], it["path"], it["commit"]), it)
    todo = list(uniq.values())
    cache_path = os.path.join(data, "fetched.jsonl")
    cache = {}
    if os.path.exists(cache_path):
        for ln in open(cache_path):
            r = json.loads(ln)
            cache[(r["repo"], r["path"], r["commit"])] = r
    todo = [it for it in todo if (it["repo"], it["path"], it["commit"]) not in cache]
    log(f"fetch: {len(uniq)} unique repo/path/commit, {len(todo)} to download")

    def one(it):
        c = _fetch(_raw_url(it["repo"], it["commit"], it["path"]))
        rec = {"repo": it["repo"], "path": it["path"], "commit": it["commit"], "blob_sha": it.get("blob_sha"),
               "fork": it.get("fork", False)}
        if c is None:
            rec["error"] = "download failed"
            return rec
        rec["sha256"] = _store(data, c)
        rec["size"] = len(c)
        rec["pioasm"] = is_pioasm(c.decode("utf-8", "replace"))
        return rec

    with open(cache_path, "a") as f, ThreadPoolExecutor(jobs) as ex:
        for i, rec in enumerate(ex.map(one, todo)):
            f.write(json.dumps(rec) + "\n")
            cache[(rec["repo"], rec["path"], rec["commit"])] = rec
            if i % 500 == 0:
                f.flush()
                log(f"  fetched {i}/{len(todo)}")
    return [cache[k] for k in uniq]


def fetch_licenses(data, repos, log):
    """SPDX license id per repository via the GraphQL API (read-only queries, 50 repos per request)."""
    path = os.path.join(data, "licenses.json")
    lic = json.load(open(path)) if os.path.exists(path) else {}
    todo = sorted(r for r in repos if r not in lic)
    for i in range(0, len(todo), 50):
        chunk = todo[i:i + 50]
        parts = []
        for k, r in enumerate(chunk):
            owner, name = r.split("/", 1)
            parts.append(f'r{k}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) '
                         '{ licenseInfo { spdxId } }')
        q = "query { " + " ".join(parts) + " }"
        p = subprocess.run(["gh", "api", "graphql", "-f", f"query={q}"], capture_output=True, text=True)
        try:
            d = json.loads(p.stdout).get("data") or {}
        except json.JSONDecodeError:
            d = {}
        for k, r in enumerate(chunk):
            v = d.get(f"r{k}")
            lic[r] = ((v or {}).get("licenseInfo") or {}).get("spdxId") if v else None
        json.dump(lic, open(path, "w"))
        log(f"  licenses {i + len(chunk)}/{len(todo)}")
    return lic


def write_manifest(recs, lic, path=MANIFEST):
    rows = []
    for r in recs:
        if r.get("error") or not r.get("pioasm"):
            continue
        rows.append({"repo": r["repo"], "commit": r["commit"], "path": r["path"], "license": lic.get(r["repo"]),
                     "sha256": r["sha256"], "size": r["size"], "fork": r.get("fork", False)})
    rows.sort(key=lambda x: (x["repo"].lower(), x["path"], x["commit"]))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for x in rows:
            f.write(json.dumps(x, sort_keys=True) + "\n")
    return rows


def cmd_collect(args):
    data = args.data
    os.makedirs(data, exist_ok=True)
    logf = open(os.path.join(data, "collect.log"), "a")

    def log(m):
        s = time.strftime("%H:%M:%S ") + m
        print(s, flush=True)
        logf.write(s + "\n")
        logf.flush()

    if not args.skip_search:
        enumerate_search(data, log)
    items = [json.loads(ln) for ln in open(os.path.join(data, "search.jsonl"))]
    log(f"search items: {len(items)}")
    recs = fetch_items(data, items, log)
    ok = [r for r in recs if not r.get("error")]
    pio = [r for r in ok if r.get("pioasm")]
    log(f"downloaded {len(ok)}/{len(recs)}; with .program: {len(pio)}")
    lic = fetch_licenses(data, {r["repo"] for r in pio}, log)
    rows = write_manifest(recs, lic)
    stats = {"search_items": len(items), "unique_repo_path_commit": len(recs), "downloaded": len(ok),
             "download_failed": len(recs) - len(ok), "not_pioasm": len(ok) - len(pio), "manifest_rows": len(rows),
             "collected_at": time.strftime("%Y-%m-%d"), "query": SEARCH_Q,
             "truncated_ranges": json.load(open(os.path.join(data, "search_done.json")))["truncated"]
             if os.path.exists(os.path.join(data, "search_done.json")) else []}
    json.dump(stats, open(os.path.join(ROOT, "census", "collect_stats.json"), "w"), indent=1)
    log(json.dumps(stats)[:500])


def cmd_fetch(args):
    rows = [json.loads(ln) for ln in open(MANIFEST)]
    todo = [r for r in rows if not os.path.exists(blob_path(args.data, r["sha256"]))]
    print(f"{len(rows)} manifest rows, {len(todo)} missing in {args.data}")

    def one(r):
        c = _fetch(_raw_url(r["repo"], r["commit"], r["path"]))
        if c is None or hashlib.sha256(c).hexdigest() != r["sha256"]:
            return r, False
        _store(args.data, c)
        return r, True

    bad = 0
    with ThreadPoolExecutor(24) as ex:
        for r, ok in ex.map(one, todo):
            if not ok:
                bad += 1
                print(f"  could not restore {r['repo']}/{r['path']}@{r['commit'][:10]}")
    print(f"restored {len(todo) - bad}, failed {bad}")


# ============================================================================================= split + dedup
_PCT_BLOCK = re.compile(r"^[ \t]*%[ \t]*([\w-]+)[ \t]*\{(.*?)^[ \t]*%\}", re.M | re.S)


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    out = []
    for ln in text.splitlines():
        ln = ln.split("//", 1)[0].split(";", 1)[0]
        out.append(re.sub(r"\s+", " ", ln).strip())
    return out


def split_programs(text):
    """Split a pioasm file into programs. Returns [(name, key, csdk_text)], key = sha256 of the normalized
    program text: comments, %-blocks, blank lines and the `.program NAME` line removed, whitespace collapsed,
    global lines (before the first .program: defines) prepended."""
    blocks = []

    def keep(m):
        blocks.append((m.start(), m.group(1), m.group(2)))
        return "\n" * m.group(0).count("\n")

    body = _PCT_BLOCK.sub(keep, text)
    lines = _strip_comments(body)
    offsets, pos = [], 0
    for ln in body.splitlines(True):
        offsets.append(pos)
        pos += len(ln)
    glob, progs, cur = [], [], None
    for i, ln in enumerate(lines):
        if not ln:
            continue
        m = re.match(r"^\.program\s+(\S+)", ln, re.I)
        if m:
            cur = [m.group(1), [], offsets[i] if i < len(offsets) else pos]
            progs.append(cur)
        elif cur is None:
            glob.append(ln)
        else:
            cur[1].append(ln)
    out = []
    for k, (name, plines, start) in enumerate(progs):
        end = progs[k + 1][2] if k + 1 < len(progs) else len(text) + 1
        own = "\n".join(b for s, lang, b in blocks if start <= s < end and lang.lower() == "c-sdk")
        rest = "\n".join(b for s, lang, b in blocks if not start <= s < end and lang.lower() == "c-sdk")
        csdk = own + ("\x00" + rest if rest else "")   # own blocks, then the file's other c-sdk blocks
        norm = "\n".join(glob + plines)
        out.append((name, hashlib.sha256(norm.encode()).hexdigest()[:20], csdk))
    return out


# ============================================================================================= pioasm
DEFAULT_PIOASM = os.path.expanduser("~/hermes-exp/toolsrc/pico-sdk/tools/pioasm/build/pioasm")


def run_pioasm(pioasm, path):
    """Official pioasm (pico-sdk) on one file, JSON output. Returns (ok, version_used, json_or_error)."""
    res = None
    for ver in ("0", "1"):
        try:
            p = subprocess.run([pioasm, "-v", ver, "-o", "json", path], capture_output=True, text=True, timeout=30,
                               errors="replace")
        except subprocess.TimeoutExpired:
            return False, None, "pioasm timeout"
        if p.returncode == 0:
            try:
                return True, int(ver), json.loads(p.stdout)
            except json.JSONDecodeError as e:
                return False, None, f"pioasm json: {e}"
        if res is None:
            res = (p.stderr or p.stdout).strip().splitlines()
    return False, None, " | ".join(res[:3])[:400]


def _pioasm_error_class(msg):
    m = msg.lower()
    if "pio version" in m or "requires pio version" in m or "pio_version" in m:
        return "pioasm: needs PIO version 1 features pioasm rejects here"
    if "unknown directive" in m:
        return "pioasm: unknown directive (another assembler's dialect)"
    if "syntax error" in m:
        return "pioasm: syntax error"
    if "undefined" in m or "not defined" in m:
        return "pioasm: undefined symbol"
    if "timeout" in m:
        return "pioasm: timeout"
    return "pioasm: semantic/range error (e.g. side-set missing, value out of range)"


# ============================================================================================= default setup
# Usable Kairos pins for a census program (Kairos pin indices, docs/isa.md): uio0-7 (0-7) bidirectional,
# uo0-7 (8-15) output-only without uo4 (12, loader TX), ui0-7 (16-23) input-only without ui3 (19, loader RX).
PINS_OUT = [8, 9, 10, 11, 13, 14, 15] + list(range(8))
PINS_IN = [20, 21, 22, 23, 16, 17, 18] + list(range(8))
PINS_BIDIR = list(range(8))
ALLOWED = {"out": set(range(12)) | {13, 14, 15}, "in": set(range(8)) | {16, 17, 18, 20, 21, 22, 23},
           "bidir": set(range(8))}
COMPARE_PINS = [p for p in range(16) if p != 12]


def _lit_bool(s):
    s = (s or "").strip().lower()
    return True if s in ("true", "1") else False if s in ("false", "0") else None


def _lit_int(s):
    s = (s or "").strip().strip("()").strip()
    if re.fullmatch(r"[0-9+\-*() ]+|0x[0-9a-fA-F]+", s):
        try:
            return int(eval(s, {"__builtins__": {}}, {})) if not s.startswith("0x") else int(s, 16)  # noqa: S307 - digits/operators only
        except Exception:  # noqa: BLE001
            return None
    return None


def _pin_sym(s, tag):
    s = (s or "").strip()
    while s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    s = re.sub(r"^\((?:uint|int|uint8_t|uint32_t|unsigned)\)\s*", "", s)
    m = re.fullmatch(r"([A-Za-z_][\w.>-]*)\s*(?:([+-])\s*(\d+))?", s)
    if m:
        off = int(m.group(3) or 0) * (-1 if m.group(2) == "-" else 1)
        return (m.group(1), off)
    v = _lit_int(s)
    if v is not None:
        return ("__gpio", v)
    return ("__" + tag, 0)


def csdk_for(c, name):
    """The part of a `% c-sdk {}` block that configures program `name`: the C functions whose body names
    `<name>_program...` (a block at the end of a file often holds the init functions of every program in it).
    If no function names any `*_program_get_default_config`, the whole block is used."""
    funcs, i = [], 0
    for m in re.finditer(r"\)\s*\{", c):
        if m.start() < i:
            continue
        depth, j = 0, m.end() - 1
        while j < len(c):
            depth += {"{": 1, "}": -1}.get(c[j], 0)
            if depth == 0:
                break
            j += 1
        start = c.rfind("\n", 0, c.rfind("(", 0, m.start() + 1)) + 1
        funcs.append(c[start:j + 1])
        i = j + 1
    if not any("_program_get_default_config" in f for f in funcs):
        return None
    mine = [f for f in funcs if re.search(r"\b%s_program" % re.escape(name), f)]
    return "\n".join(mine)


def csdk_select(csdk, name):
    """Own blocks first; if they have no function for this program, look in the file's other c-sdk blocks."""
    own, _, rest = (csdk or "").partition("\x00")
    got = csdk_for(own, name)
    if got is None:
        return own if not rest or not csdk_for(rest, name) else csdk_for(rest, name)
    if not got and rest:
        return csdk_for(rest, name) or ""
    return got


def parse_csdk(c, name=None):
    """C-side settings that can be read from a `% c-sdk {}` block without executing anything. If the block
    assigns `<name>_program_get_default_config()` to a variable, only calls on that variable are read."""
    d = {}
    c = re.sub(r"/\*.*?\*/", " ", c or "", flags=re.S)
    c = re.sub(r"//[^\n]*", "", c)
    c = re.sub(r"^\s*#\s*if\s+0\b.*?^\s*#\s*endif", "", c, flags=re.S | re.M)
    arg = r"\s*&?\s*[\w.>-]+\s*,"
    if name:
        vs = re.findall(r"(\w+)\s*=\s*%s_program_get_default_config\s*\(" % re.escape(name), c)
        if vs:
            arg = r"\s*&?\s*(?:%s)\s*," % "|".join(map(re.escape, sorted(set(vs))))

    def first(rx):
        m = re.search(rx, c)
        return m
    m = first(r"sm_config_set_out_pins\s*\(" + arg + r"\s*([^,]+?)\s*,\s*([^)]+?)\s*\)")
    if m:
        d["out"] = (m.group(1), _lit_int(m.group(2)))
    m = first(r"sm_config_set_set_pins\s*\(" + arg + r"\s*([^,]+?)\s*,\s*([^)]+?)\s*\)")
    if m:
        d["set"] = (m.group(1), _lit_int(m.group(2)))
    m = first(r"sm_config_set_sideset_pins\s*\(" + arg + r"\s*([^)]+?)\s*\)")
    if m:
        d["side"] = (m.group(1), None)
    m = first(r"sm_config_set_in_pins\s*\(" + arg + r"\s*([^,)]+?)\s*(?:,\s*([^)]+?))?\s*\)")
    if m:
        d["in"] = (m.group(1), _lit_int(m.group(2)) if m.group(2) else None)
    m = first(r"sm_config_set_jmp_pin\s*\(" + arg + r"\s*([^)]+?)\s*\)")
    if m:
        d["jmp"] = (m.group(1), None)
    for k in ("out", "in"):
        m = first(r"sm_config_set_%s_shift\s*\(" % k + arg + r"\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*([^)]+?)\s*\)")
        if m:
            d[k + "_shift"] = (_lit_bool(m.group(1)), _lit_bool(m.group(2)), _lit_int(m.group(3)))
    m = first(r"sm_config_set_fifo_join\s*\(" + arg + r"\s*PIO_FIFO_JOIN_(TX|RX)\b")
    if m:
        d["join"] = m.group(1).lower()
    m = first(r"pio_sm_init\s*\([^;]*?\+\s*%s_offset_(\w+)" % (re.escape(name) if name else r"\w+?"))
    if m:
        d["entry"] = m.group(1)
    m = first(r"sm_config_set_mov_status\s*\(" + arg + r"\s*(STATUS_TX_LESSTHAN|STATUS_RX_LESSTHAN)\s*,\s*([^)]+?)\s*\)")
    if m:
        d["status"] = ("tx" if "TX" in m.group(1) else "rx", _lit_int(m.group(2)))
    d["sync_bypass"] = "input_sync_bypass" in c
    return d


def program_usage(ps):
    """Which pin groups the instructions use, and how wide (from the instruction operands)."""
    from pio2kairos import _expr
    u = {"in": 0, "in_offs": set(), "out": 0, "set": 0, "jmp": False, "out_dirs": False, "set_dirs": False, "mov_pins_src": False,
         "gpio": set(), "irq_wait_flags": set(), "irq_waitset_flags": set()}

    def ev(e):
        try:
            return _expr(e, ps._sym)
        except Exception:  # noqa: BLE001
            return None
    for ins in ps.instrs:
        a = [x.strip() for x in ins.args.split(",")] if ins.args else []
        lo = [x.lower() for x in a]
        if ins.op in ("in", "out") and len(a) == 2:
            n = ev(a[1]) or 32
            if ins.op == "in" and lo[0] == "pins":
                u["in"] = max(u["in"], n)
                u["in_offs"] |= set(range(n))
            if ins.op == "out" and lo[0] in ("pins", "pindirs"):
                u["out"] = max(u["out"], n)
                u["out_dirs"] |= lo[0] == "pindirs"
        elif ins.op == "mov" and len(a) == 2:
            if lo[0] in ("pins", "pindirs"):
                u["out"] = max(u["out"], 1)
                u["out_dirs"] |= lo[0] == "pindirs"
            if lo[1].lstrip("!~:") == "pins":
                u["mov_pins_src"] = True
                u["in"] = max(u["in"], 1)
                u["in_offs"].add(0)
        elif ins.op == "set" and len(a) == 2 and lo[0] in ("pins", "pindirs"):
            v = ev(a[1]) or 1
            u["set"] = max(u["set"], min(5, max(1, int(v).bit_length())))
            u["set_dirs"] |= lo[0] == "pindirs"
        elif ins.op == "jmp" and ins.args.replace(",", " ").split()[0].lower() == "pin":
            u["jmp"] = True
        elif ins.op == "wait":
            w = ins.args.replace(",", " ").split()
            if w and w[0].lower() not in ("gpio", "pin", "irq", "jmppin"):
                pol, w = (ev(w[0]) or 0) & 1, w[1:]
            else:
                pol = 1
            if len(w) >= 2 and w[0].lower() == "pin":
                idx = ev(" ".join(w[1:]))
                u["in"] = max(u["in"], (idx or 0) + 1)
                u["in_offs"].add((idx or 0) % 32)
            elif w and w[0].lower() == "jmppin":
                u["jmp"] = True
            elif len(w) >= 2 and w[0].lower() == "gpio":
                g = ev(" ".join(w[1:]))
                if g is not None:
                    u["gpio"].add(g)
            elif len(w) >= 2 and w[0].lower() == "irq":
                rest = [x for x in w[1:] if x.lower() not in ("rel", "prev", "next")]
                i = ev(" ".join(rest))
                if i is not None and pol:
                    u["irq_wait_flags"].add(i & 7)
        elif ins.op == "irq":
            w = ins.args.split()
            if w and w[0].lower() == "wait":
                rest = [x for x in w[1:] if x.lower() not in ("rel", "prev", "next")]
                i = ev(" ".join(rest))
                if i is not None:
                    u["irq_waitset_flags"].add(i & 7)
    return u


class PinLimit(Exception):
    pass


def _allocate(blocks):
    """blocks: [(name, offsets, kind)]. Place each block so that base + offset (mod 32) is a free pin of the
    right kind for every offset. Largest blocks first; preferred bases first."""
    used, where = set(), {}
    for name, offs, kind in sorted(blocks, key=lambda b: (-(max(b[1]) + 1), b[0])):
        prefs = {"out": PINS_OUT, "in": PINS_IN, "bidir": PINS_BIDIR}[kind]
        ok = None
        for s in prefs + [x for x in range(32) if x not in prefs]:
            pins = {(s + o) % 32 for o in offs}
            if all(p in ALLOWED[kind] and p not in used for p in pins):
                ok = s
                break
        if ok is None:
            raise PinLimit(f"{kind} pin block with offsets {sorted(offs)[:12]}")
        used |= {(ok + o) % 32 for o in offs}
        where[name] = ok
    return where


def derive_setup(ps, csdk, pj):
    """Default SmSetup for a program (see docs/pio-census.md 'Default SM setup'). Returns (setup, info)."""
    from pio2kairos import SmSetup
    u = program_usage(ps)
    c = parse_csdk(csdk_select(csdk, ps.name), ps.name)
    info = {"csdk": bool(csdk_select(csdk, ps.name)), "csdk_fields": sorted(k for k in c if k != "sync_bypass" and c[k] is not None)}
    groups = {}          # name -> (sym, off, offsets, kind)

    def grp(name, used, offs, kind, tag):
        if not used:
            return
        sym, off = _pin_sym(c[tag][0], name) if tag in c else ("__" + name, 0)
        groups[name] = (sym, off, set(offs) or {0}, kind)
    out_cnt = c.get("out", (None, None))[1]
    set_cnt = c.get("set", (None, None))[1]
    v1 = pj or {}
    if isinstance(v1.get("out"), dict) and v1["out"].get("pinCount"):
        out_cnt = v1["out"]["pinCount"]
    if v1.get("setCount"):
        set_cnt = v1["setCount"]
    out_w = out_cnt if out_cnt and u["out"] else u["out"]
    set_w = min(5, set_cnt if set_cnt and u["set"] else u["set"])
    grp("out", u["out"] > 0, range(out_w), "bidir" if u["out_dirs"] else "out", "out")
    grp("set", u["set"] > 0, range(set_w), "bidir" if u["set_dirs"] else "out", "set")
    grp("side", ps.side_bits > 0, range(ps.side_bits), "bidir" if ps.side_pindirs else "out", "side")
    grp("in", u["in"] > 0, u["in_offs"], "in", "in")
    grp("jmp", u["jmp"], {0}, "in", "jmp")
    for g in sorted(u["gpio"]):
        groups[f"gpio{g}"] = ("__gpio", g, {0}, "in")
    if out_w > 12:
        raise PinLimit(f"OUT group of {out_w} pins: at most 12 contiguous Kairos pins can be driven (uio0-7, uo0-3)")
    contiguous_in = max([0] + [n for n in range(33) if set(range(n)) <= u["in_offs"]])
    if contiguous_in > 8:
        raise PinLimit(f"IN group of {contiguous_in} pins (`in pins, n`): at most 8 contiguous Kairos pins can be "
                       "read as inputs (uio0-7)")

    def blocks_for(related):
        bl = {}
        for name, (sym, off, offs, kind) in groups.items():
            key = sym if (related and not sym.startswith("__")) or (related and sym == "__gpio") else "__" + name
            bl.setdefault(key, []).append((name, off, offs, kind))
        out = []
        for key, mem in bl.items():
            lo = min(m[1] for m in mem)
            offs = set()
            for m in mem:
                offs |= {m[1] - lo + o for o in m[2]}
            kinds = {m[3] for m in mem}
            kind = "bidir" if "bidir" in kinds or len(kinds) > 1 else kinds.pop()
            out.append((key, offs, kind, lo, mem))
        return out
    place = None
    for related in (True, False):
        bl = blocks_for(related)
        try:
            where = _allocate([(b[0], b[1], b[2]) for b in bl])
            place = {}
            for key, offs, kind, lo, mem in bl:
                for name, off, goffs, gk in mem:
                    place[name] = (where[key] + off - lo) % 32
            info["related_pins"] = related
            break
        except PinLimit as e:
            err = e
    if place is None:
        raise PinLimit(f"pin groups do not fit the 22 usable Kairos pins ({err}): " +
                       ", ".join(f"{n}={len(g[2])}({g[3]})" for n, g in sorted(groups.items())))
    o_sh = c.get("out_shift", (None, None, None))
    i_sh = c.get("in_shift", (None, None, None))
    if isinstance(v1.get("out"), dict):        # pio_version 1 `.out n dir [auto] [thresh]` (pioasm JSON)
        o_sh = (v1["out"].get("right", o_sh[0]), v1["out"].get("autopull", o_sh[1]),
                v1["out"].get("threshold", o_sh[2]))
    if isinstance(v1.get("in"), dict):
        i_sh = (v1["in"].get("right", i_sh[0]), v1["in"].get("autopush", i_sh[1]),
                v1["in"].get("threshold", i_sh[2]))
    entry = c.get("entry") if c.get("entry") in ps.labels else None
    st = SmSetup(
        in_base=place.get("in"), out_base=place.get("out"), out_count=out_w if "out" in place else 0,
        set_base=place.get("set"), set_count=set_w if "set" in place else 0,
        sideset_base=place.get("side"), jmp_pin=place.get("jmp"),
        out_shift_right=True if o_sh[0] is None else bool(o_sh[0]), autopull=bool(o_sh[1]),
        pull_thresh=(o_sh[2] or 32) if o_sh[2] is not None else 32,
        in_shift_right=True if i_sh[0] is None else bool(i_sh[0]), autopush=bool(i_sh[1]),
        push_thresh=(i_sh[2] or 32) if i_sh[2] is not None else 32,
        fifo_join=c.get("join", ""), entry=entry,
        gpio_map={g: place[f"gpio{g}"] for g in u["gpio"]})
    if "status" in c and c["status"][1] is not None:
        st.status_sel, st.status_n = c["status"]
    if isinstance(v1.get("movStatus"), dict):
        st.status_sel = "rx" if "RX" in str(v1["movStatus"].get("type")) else "tx"
        st.status_n = int(v1["movStatus"].get("n") or 0)
    if isinstance(v1.get("fifoConfig"), str) and v1["fifoConfig"] in ("PIO_FIFO_JOIN_TX", "PIO_FIFO_JOIN_RX"):
        st.fifo_join = v1["fifoConfig"][-2:].lower()
    if st.in_base is None and u["mov_pins_src"]:
        st.in_base = 20
    inputs = set()
    for name, (sym, off, offs, kind) in groups.items():
        if name in ("in", "jmp") or name.startswith("gpio"):
            inputs |= {(place[name] + i) % 32 for i in offs}
    info["inputs"] = sorted(inputs)
    # 32-bit pin reads (MOV x, PINS) and IN groups that run into uo pins read values that differ by design:
    # Kairos returns the driven uo level unsynchronized and pin 12 (loader TX) idles high
    rd = set(range(32)) if u["mov_pins_src"] else {(st.in_base + o) % 32 for o in u["in_offs"]} \
        if st.in_base is not None else set()
    info["reads_uo"] = bool(rd & set(range(8, 16)))
    info["fifo_join"] = st.fifo_join
    info["sync_bypass_in_csdk"] = c.get("sync_bypass", False)
    info["usage"] = {k: (sorted(v) if isinstance(v, set) else v) for k, v in u.items()}
    info["place"] = place
    return st, info


# ============================================================================================= tier A
TIER_A_RULES = [
    (r"OUT EXEC", "OUT EXEC (execute data as an instruction)"),
    (r"MOV EXEC", "MOV EXEC (execute a register as an instruction)"),
    (r"STATUS", "MOV ... STATUS (FIFO-level compare)"),
    (r"raw \.word", ".word (raw machine code)"),
    (r"cross-PIO-block|rxfifo|prev/next", "RP2350-only feature (irq prev/next, mov rxfifo[])"),
    (r"\.side_set \d+: Kairos side-set drives at most", "side-set wider than 4 pins"),
    (r"computed jump.*expanded", "computed jump (OUT/MOV PC) + an expanded instruction"),
    (r"computed jump.*starts at PC 0|computed jump.*start address|computed jump.*init instructions",
     "computed jump (OUT/MOV PC) + start address/init not at 0"),
    (r"5-bit PC truncation", "computed jump relies on 5-bit PC truncation"),
    (r"OUT pin count > 16", "pin limit"),
    (r"input-inverted|output-inverted", "GPIO inversion"),
    (r"program has \d+ words; the engine holds", "too big for Kairos program memory"),
    (r"longer than 64 words", "too big for Kairos program memory"),
    (r"wait jmppin without|jmp pin used but no|wait pin without|side-set used but no", "setup: missing pin group"),
    (r"unknown instruction|unknown jmp condition|unknown wait source|in source|mov syntax|mov \w+, \w+",
     "translator: unrecognised operand/instruction"),
    (r"the Kairos divider is 16 bits", "clock divider > 65535"),
    (r"Kairos assembler rejected", "Kairos assembler rejected the translation"),
]


def categorize_unsupported(msgs):
    for rx, cat in TIER_A_RULES:
        for m in msgs:
            if re.search(rx, m):
                return cat
    return "other: " + (msgs[0][:80] if msgs else "?")


def tier_a(src, name, csdk, pj):
    """Translate one program with its default setup. Returns a result dict."""
    import pio2kairos
    r = {"ok": False}
    try:
        ps = pio2kairos.parse(src, name)
    except Exception as e:  # noqa: BLE001
        r["category"] = "translator: parse error"
        r["detail"] = f"{type(e).__name__}: {e}"[:300]
        return r, None, None
    try:
        setup, info = derive_setup(ps, csdk, pj)
    except PinLimit as e:
        r["category"] = "pin limit"
        r["detail"] = str(e)[:300]
        return r, None, None
    except Exception as e:  # noqa: BLE001
        r["category"] = "census: setup derivation error"
        r["detail"] = f"{type(e).__name__}: {e}"[:300]
        return r, None, None
    r["setup_info"] = info
    try:
        tr = pio2kairos.translate(src, name, setup)
    except Exception as e:  # noqa: BLE001
        r["category"] = "translator: exception"
        r["detail"] = f"{type(e).__name__}: {e}"[:300]
        return r, None, setup
    r["pio_words"] = tr.pio_words
    r["kasm_sha"] = hashlib.sha256((tr.kasm or "").encode()).hexdigest()[:16] if tr.ok else None
    r["unsupported"] = [u[:300] for u in tr.unsupported]
    r["timing_notes"] = [t[:200] for t in tr.timing_notes]
    kinds = collections.Counter(m.kind for m in tr.mappings)
    r["mapping_kinds"] = dict(kinds)
    size = tr.kairos_words if tr.program is not None else None
    if size is None:
        for u in tr.unsupported:
            m = re.search(r"program has (\d+) words", u)
            if m:
                size = int(m.group(1))
    r["kairos_words"] = size
    only_size = tr.unsupported and all(re.search(r"program has \d+ words|longer than 64", u) for u in tr.unsupported)
    r["fits128"] = bool(tr.ok or (only_size and size is not None and size <= 128))
    if tr.ok:
        r["ok"] = True
        r["timing_preserved"] = tr.timing_preserved
        return r, tr, setup
    r["category"] = categorize_unsupported(tr.unsupported)
    return r, None, setup


# ============================================================================================= tier B
SEEDS = [  # (name, input toggle prob., TX push prob., RX pop prob., IRQ event prob., TX word kind)
    ("fast-inputs", 0.5, 1.0, 1.0, 0.02, "full"),
    ("slow-inputs", 0.05, 1.0, 1.0, 0.01, "small"),
    ("starved", 0.01, 0.02, 0.02, 0.005, "full"),
    ("mixed", 0.2, 0.2, 0.3, 0.02, "mixed"),
]
STEADY = ("fast-inputs", "slow-inputs")
CYCLES = 3000


class _Stim:
    """Deterministic stimulus shared by both simulators: input levels, host pushes/pops, harness IRQ events."""

    def __init__(self, seed_idx, key, inputs, wait_flags, waitset_flags, cycles, shift=0, shift_from=0):
        import random
        name, p_tog, p_tx, p_pop, p_irq, wkind = SEEDS[seed_idx]
        rng = random.Random(f"{key}:{seed_idx}")
        cycles += 4
        self.shift = shift      # >0: this simulator sees the world `shift` clocks early (Kairos-ahead check)
        self.shift_from = shift_from    # ... from this clock on (a one-time stall in the reference at that point)
        self.inputs = list(inputs)
        self.levels = {}
        for p in self.inputs:
            lv, v = [], rng.randint(0, 1)
            for _ in range(cycles):
                if rng.random() < p_tog:
                    v ^= 1
                lv.append(v)
            self.levels[p] = lv
        self.push = [rng.random() < p_tx for _ in range(cycles)]
        self.pop = [rng.random() < p_pop for _ in range(cycles)]
        # "small" words (1-8 random bits) let count-down loops (`out x, 32` ... `jmp x--`) finish in the run
        self.words = [rng.getrandbits(32) if wkind == "full" or (wkind == "mixed" and rng.random() < 0.5)
                      else rng.getrandbits(rng.choice((1, 4, 8))) for _ in range(cycles)]
        self.irq = {}
        for t in range(cycles):
            for f in sorted(wait_flags):
                if rng.random() < p_irq:
                    self.irq.setdefault(t, []).append((f, 1))
            for f in sorted(waitset_flags):
                if rng.random() < p_irq:
                    self.irq.setdefault(t, []).append((f, 0))

    def _t(self, t):
        return t + (self.shift if t >= self.shift_from else 0)

    def pads(self, t, drive):
        return {p: self.levels[p][self._t(t)] for p in self.inputs if not drive[p][0]}

    def at(self, t):
        t = self._t(t)
        return self.push[t], self.pop[t], self.irq.get(t, ())


def _trace_of(drive):
    return tuple((drive[p][0], drive[p][1]) for p in COMPARE_PINS)


def run_kairos_census(tr, stim, cycles):
    from kairos.model import Chip
    import pio_cosim as C
    chip = Chip(n_engines=2)
    chip.load(0, tr.program)
    ui0, uio0 = C._pads_to_ports(C._resolve(stim.pads(0, C._kairos_drive(chip)), C._kairos_drive(chip)))
    chip._sync = [(ui0, uio0)] * len(chip._sync)
    chip._prev_in = (ui0, uio0, list(chip.out_val))
    res = C.SimResult([], [], [])
    res.left = None                     # first clock the engine PC left the loaded program
    nwords = len(tr.program.words)
    wi = 0
    for t in range(cycles):
        drive = C._kairos_drive(chip)
        chip.ui_in, chip.uio_in = C._pads_to_ports(C._resolve(stim.pads(t, drive), drive))
        push, pop, irqs = stim.at(t)
        if push and chip.host_push(0, stim.words[wi]):
            wi += 1
        if pop:
            v = chip.host_pop(0)
            if v is not None:
                res.pops.append((t, 0, v))
        for f, v in irqs:
            chip.irq[f] = v
        chip.clock()
        res.trace.append(_trace_of(C._kairos_drive(chip)))
        res.irqs.append(tuple(chip.irq))
        if res.left is None and chip.engines[0].pc >= nwords:
            res.left = t
    return res


def ref_program(pj, prog_labels, gpio_map=None):
    """pio_ref program from pioasm's machine code. `wait gpio N` is absolute; the census board wiring puts
    GPIO N on Kairos pin gpio_map[N], so the reference's WAIT GPIO index is relabelled the same way (the
    translator does the same through SmSetup.gpio_map)."""
    import pio_ref as R
    sb = pj["sideset"] or {}
    size, opt = int(sb.get("size") or 0), bool(sb.get("optional"))
    words = []
    for i in pj["instructions"]:
        w = int(i["hex"], 16)
        hi, w = w >> 16, w & 0xFFFF          # pioasm prints GPIO >= 32 (RP2350B) with a 17th bit
        g = (w & 31) | (hi << 5)
        if gpio_map and w >> 13 == 1 and (w >> 5) & 3 == 0 and g in gpio_map:
            w = (w & ~31) | (gpio_map[g] & 31)
        words.append(w)
    p = R.PioProgram(pj["name"], words,
                     origin=max(0, pj["origin"]), wrap_target=pj["wrapTarget"], wrap=pj["wrap"],
                     side_bits=size - (1 if opt else 0), side_opt=opt, side_pindirs=bool(sb.get("pindirs")),
                     has_origin=pj["origin"] >= 0, labels=dict(prog_labels))
    return p


def run_ref_census(prog, setup, entry_idx, stim, cycles, enable_at):
    import pio_ref as R
    import pio_cosim as C
    blk = R.PioBlock()
    cfg = C._ref_cfg(setup, prog, entry_idx)
    sm = blk.add(prog, cfg)
    for p in list(range(8, 16)) + list(range(24, 32)):
        blk.out_dir[p] = 1              # uo pins are always outputs on Kairos; v pins are internal

    def drive_of():
        return {p: (blk.out_dir[p], blk.out_val[p]) for p in range(32)}
    pads0 = C._resolve(stim.pads(0, drive_of()), drive_of())
    blk._sync = [[pads0[p] for p in range(32)] for _ in blk._sync]
    res = C.SimResult([], [], [], start=enable_at)
    res.left = None
    off = prog.origin if prog.has_origin else 0
    # coverage, observed from outside pio_ref: PCs where an instruction issued (reached), PCs where one
    # retired, and for each conditional JMP the outcomes seen (True = jumped to its target)
    res.reached, res.retired, res.branches = set(), set(), {}
    wi = 0
    for t in range(cycles):
        sm.enabled = t >= enable_at
        pc0, ret0, fx0 = sm.pc, sm.retired, sm.exec_pending is not None
        issuing = sm.enabled and sm.delay == 0 and sm.div_cnt + 1 >= sm.c.clkdiv and not fx0
        drive = drive_of()
        lv = C._resolve(stim.pads(t, drive), drive)
        for p in range(32):
            blk.pad_in[p] = lv[p]
        push, pop, irqs = stim.at(t)
        if push and blk.host_push(0, stim.words[wi]):
            wi += 1
        if pop:
            v = blk.host_pop(0)
            if v is not None:
                res.pops.append((t, 0, v))
        for f, v in irqs:
            blk.irq[f] = v
        blk.clock()
        if issuing:
            res.reached.add(pc0)
            if sm.retired > ret0:
                res.retired.add(pc0)
                w = blk.imem[pc0]
                if w >> 13 == 0 and (w >> 5) & 7:            # conditional JMP
                    addr = w & 31
                    nxt = sm.wrap_target if pc0 == sm.wrap else (pc0 + 1) & 31
                    if addr == nxt:                          # both outcomes land on the same PC
                        res.branches.setdefault(pc0, set()).update((True, False))
                    else:
                        res.branches.setdefault(pc0, set()).add(sm.pc == addr)
        res.trace.append(_trace_of(drive_of()))
        res.irqs.append(tuple(blk.irq))
        if res.left is None and not off <= sm.pc < off + len(prog.words):
            res.left = t
    return res


def _events(res, start):
    """Timing-free content: the sequence of distinct pin states and the RX words."""
    seq, last = [], None
    for st in res.trace[start:]:
        if st != last:
            seq.append(st)
            last = st
    return seq, [v for c, e, v in res.pops if c >= start]


def _compare_split(ref, kai, start, t0, d, n):
    """kai[t] == ref[t] before t0 and kai[t] == ref[t + d] from t0 on (pins, IRQ flags, RX words)."""
    for t in range(start, n - d):
        rt = t + (d if t >= t0 else 0)
        if kai.trace[t] != ref.trace[rt] or kai.irqs[t] != ref.irqs[rt]:
            return False
    kp = [(c + (d if c >= t0 else 0), v) for c, e, v in kai.pops if c >= start and c + d < n]
    rp = [(c, v) for c, e, v in ref.pops if c >= start and c < n and (c < t0 or c >= t0 + d)]
    return kp == rp


def ref_asm_check(src, name, pj):
    """Cross-check pio_ref's own assembler against pioasm on one program. Returns (agrees, error, program):
    agrees is None if pio_ref raised. Compared: the 16-bit words (pioasm's JSON prints `wait gpio N` for
    N >= 32 with a 17th bit that the C header and the instruction word do not have, so the JSON value is
    masked to 16 bits and usedGPIORanges is compared instead), wrap, wrap target, origin and side-set config."""
    import pio_ref as R
    try:
        p = R.assemble(src, name)
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"[:200], None
    sb = pj["sideset"] or {}
    size, opt = int(sb.get("size") or 0), bool(sb.get("optional"))
    ok = (p.words == [int(i["hex"], 16) & 0xFFFF for i in pj["instructions"]]
          and p.used_gpio_ranges == pj.get("usedGPIORanges", 0)
          and (p.wrap, p.wrap_target, p.origin if p.has_origin else -1) == (pj["wrap"], pj["wrapTarget"],
                                                                            pj["origin"])
          and (p.side_bits + p.side_opt, p.side_opt, p.side_pindirs) == (size, opt and size > 0,
                                                                         bool(sb.get("pindirs"))))
    return ok, None, p


def _refasm_job(args):
    sha, data, pioasm, names = args
    ok, _, pj = run_pioasm(pioasm, blob_path(data, sha))
    src = open(blob_path(data, sha), encoding="utf-8", errors="replace").read()
    out = {}
    for name in names:
        prog = next((q for q in pj["programs"] if q["name"] == name), None) if ok else None
        out[name] = ref_asm_check(src, name, prog)[:2] if prog else (None, "pioasm: program not in output")
    return sha, out


def cmd_refasm(args):
    """Cross-check tools/pio_ref.py's assembler against pioasm on every valid program and update
    results.json in place (per program `ref_asm_agrees`, summary `ref_asm_agrees` over Tier B programs as
    before, and `ref_asm_agrees_valid` over all valid programs). Tier A/B results are not recomputed."""
    from multiprocessing import Pool
    d = json.load(open(args.results))
    valid = [p for p in d["programs"] if p.get("valid")]
    by_sha = collections.defaultdict(list)
    for p in valid:
        by_sha[p["rep_sha256"]].append(p["name"])
    with Pool(args.jobs) as pool:
        res = dict(pool.map(_refasm_job, [(s, args.data, args.pioasm, n) for s, n in sorted(by_sha.items())],
                            chunksize=8))
    for p in valid:
        agrees, err = res[p["rep_sha256"]][p["name"]]
        for o in [p] + ([p["tier_b"]] if "tier_b" in p else []):
            o["ref_asm_agrees"] = agrees
            o.pop("ref_asm_error", None)
            if agrees is None:
                o["ref_asm_error"] = err
    s = d["summary"]
    s["ref_asm_agrees"] = collections.Counter(str(p["tier_b"].get("ref_asm_agrees")) for p in valid
                                              if "tier_b" in p).most_common()
    s["ref_asm_agrees_valid"] = collections.Counter(str(p["ref_asm_agrees"]) for p in valid).most_common()
    with open(args.results, "w") as f:
        json.dump(d, f, indent=0, sort_keys=True, separators=(",", ":"))
    print(f"pio_ref assembler vs pioasm, Tier B programs: {s['ref_asm_agrees']}; "
          f"all valid programs: {s['ref_asm_agrees_valid']}")
    for p in valid:
        if p["ref_asm_agrees"] is not True:
            print(f"  {p['ref_asm_agrees']}: {p['rep']['repo']} {p['rep']['path']} {p['name']} "
                  f"{p.get('ref_asm_error') or ''}")


def tier_b(key, src, name, tr, setup, info, pj, cycles=CYCLES, a_notes=()):
    import pio_cosim as C
    out = {"seeds": {}}
    out["ref_asm_agrees"], err, rp = ref_asm_check(src, name, pj)
    if rp is not None:
        labels = rp.labels
    else:
        from pio2kairos import parse
        labels = parse(src, name).labels
        out["ref_asm_error"] = err
    prog = ref_program(pj, labels, setup.gpio_map)
    # `.clock_div` (pio_version 1) is read by the translator itself; the reference gets the same integer divider
    import dataclasses
    from pio2kairos import parse as _parse
    setup = dataclasses.replace(setup, clkdiv=int(round(_parse(src, name).clock_div or setup.clkdiv)))
    e = setup.entry
    entry_idx = labels[e] if isinstance(e, str) and e in labels else 0
    enable_at = tr.prologue_cycles
    u = info["usage"]
    cov_reached, cov_retired, cov_br = set(), set(), {}
    off0 = prog.origin if prog.has_origin else 0
    prog_words = {(off0 + i) & 31: w for i, w in enumerate(prog.words)}
    for si, sd in enumerate(SEEDS):
        stim = _Stim(si, key, info["inputs"], u["irq_wait_flags"], u["irq_waitset_flags"], cycles)
        try:
            kai = run_kairos_census(tr, stim, cycles)
        except Exception as ex:  # noqa: BLE001
            out["seeds"][sd[0]] = {"result": "kairos-model-error", "detail": f"{type(ex).__name__}: {ex}"[:200]}
            continue
        try:
            ref = run_ref_census(prog, setup, entry_idx, stim, cycles, enable_at)
        except Exception as ex:  # noqa: BLE001
            out["seeds"][sd[0]] = {"result": "reference-error", "detail": f"{type(ex).__name__}: {ex}"[:200]}
            continue
        ok, first = C._compare(ref, kai, enable_at, 0, cycles)
        r = {"result": "exact", "shift": 0} if ok else None
        for d in (1, 2):
            if r is not None:
                break
            # Kairos d clocks ahead: it must also meet the world d clocks early, so re-run it on the shifted
            # stimulus and compare kairos[t] with ref[t + d]
            kd = run_kairos_census(tr, _Stim(si, key, info["inputs"], u["irq_wait_flags"], u["irq_waitset_flags"],
                                             cycles, shift=d), cycles)
            ok, _ = C._compare(ref, kd, enable_at, d, cycles)
            if ok:
                r = {"result": "offset", "shift": d}
        m = re.search(r"at clock (\d+)", first or "")
        if r is None and m and "autopull" in " ".join(a_notes):
            # the documented autopull start-up/underrun stall: PIO loses one clock at one OUT, so Kairos is d
            # clocks ahead from that point on; look for a single such point just before the first difference
            T = int(m.group(1))
            for t0 in range(max(enable_at, T - 8), T + 1):
                for d in (1, 2):
                    kd = run_kairos_census(tr, _Stim(si, key, info["inputs"], u["irq_wait_flags"],
                                                     u["irq_waitset_flags"], cycles, shift=d, shift_from=t0), cycles)
                    if _compare_split(ref, kd, enable_at, t0, d, cycles):
                        r = {"result": "offset", "shift": d, "from": t0}
                        break
                if r is not None:
                    break
        if r is None:
            ke, re_ = _events(kai, enable_at), _events(ref, enable_at)
            r = {"result": "mismatch", "detail": first[:200], "same_events": ke == re_}
            left = [x for x in (kai.left, ref.left) if x is not None]
            if left:
                r["left_program"] = min(left)
        kact = len(set(kai.trace[enable_at:])) > 1 or any(kai.irqs[t] != kai.irqs[enable_at]
                                                          for t in range(enable_at, cycles)) or bool(kai.pops)
        r["activity"] = bool(kact)
        r["pin_activity"] = len(set(kai.trace[enable_at:])) > 1
        r["ref_pin_activity"] = len(set(ref.trace[enable_at:])) > 1
        r["input_dependent"] = bool(info["inputs"])
        cov_reached |= ref.reached
        cov_retired |= ref.retired
        for pc, oc in ref.branches.items():
            cov_br.setdefault(pc, set()).update(oc)
        out["seeds"][sd[0]] = r
    words = [(off0 + i) & 31 for i in range(len(prog.words))]
    cond = [pc for pc in words if prog_words[pc] >> 13 == 0 and (prog_words[pc] >> 5) & 7]
    out["coverage"] = {"words": len(words), "reached": len(cov_reached & set(words)),
                       "retired": len(cov_retired & set(words)), "cond_jmps": len(cond),
                       "cond_jmps_both": sum(1 for pc in cond if cov_br.get(pc) == {True, False}),
                       "cond_jmps_one": sum(1 for pc in cond if len(cov_br.get(pc, ())) == 1),
                       "unretired_pcs": sorted(set(words) - cov_retired)}
    return out


B_EXACT = "exact"
B_OFFSET = "match with a one-time offset (Kairos 1-2 clocks ahead from one OUT on; autopull stall, flagged)"
B_OFFSET_UNFLAGGED = "match with constant offset, translator claimed exact timing"
B_STARVED = "match on steady-feed seeds; differs only with TX underrun/RX backpressure (documented autopull stall)"
B_FLAGGED = "mismatch, explained by a translator-flagged timing difference"
B_LEFT = "mismatch after random data jumped outside the program (OUT/MOV PC)"
B_WIDE = "mismatch in a program that reads uo/loader pins through a wide pin read (MOV x, PINS; by design)"
B_JOIN = "match on steady-feed seeds; differs under host starvation/backpressure with FIFO join (8 vs 4 deep)"
B_JOIN_ALL = "mismatch in a program with FIFO join (PIO joins the FIFOs; Kairos keeps 4 + 4)"
B_UNEXPLAINED = "mismatch, not explained by any flagged difference"


def classify_b(b, a):
    seeds = b["seeds"]
    rs = {n: v["result"] for n, v in seeds.items()}
    if any(r in ("reference-error", "kairos-model-error") for r in rs.values()):
        return next(r for r in rs.values() if r.endswith("error"))
    if all(r == "exact" for r in rs.values()):
        return B_EXACT
    flagged = not a.get("timing_preserved")
    notes = " ".join(a.get("timing_notes", []))
    if all(r in ("exact", "offset") for r in rs.values()):
        return B_OFFSET if flagged else B_OFFSET_UNFLAGGED
    bad = [n for n, r in rs.items() if r == "mismatch"]
    if all(seeds[n].get("left_program") is not None for n in bad):
        return B_LEFT
    steady_ok = all(rs[n] in ("exact", "offset") for n in STEADY)
    if flagged and "autopull" in notes and steady_ok:
        return B_STARVED
    info = a.get("setup_info", {})
    if info.get("fifo_join") and steady_ok:
        return B_JOIN
    if flagged:
        return B_FLAGGED
    if info.get("fifo_join"):
        return B_JOIN_ALL
    if info.get("reads_uo"):
        return B_WIDE
    return B_UNEXPLAINED


# ============================================================================================= evaluate
def _file_job(args):
    sha, data, pioasm = args
    path = blob_path(data, sha)
    text = open(path, encoding="utf-8", errors="replace").read()
    ok, ver, pj = run_pioasm(pioasm, path)
    progs = split_programs(text)
    rec = {"sha256": sha, "pioasm_ok": ok, "pioasm_version": ver, "programs": []}
    if not ok:
        rec["pioasm_error"] = pj.replace(path, "<file>").replace(data, "<data>")
        rec["pioasm_class"] = _pioasm_error_class(pj)
    pjs = {p["name"]: p for p in pj["programs"]} if ok else {}
    for name, key, csdk in progs:
        rec["programs"].append({"name": name, "key": key, "csdk": csdk, "pj": pjs.get(name)})
    return rec


def _prog_job(args):
    import signal
    key, name, sha, data, csdk, pj, file_ok, file_err, timeout = args
    src = open(blob_path(data, sha), encoding="utf-8", errors="replace").read()
    res = {"key": key, "name": name, "rep_sha256": sha}

    def alarm(*_):
        raise TimeoutError()
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(timeout)
    t0 = time.time()
    try:
        a, tr, setup = tier_a(src, name, csdk, pj)
        res["tier_a"] = a
        if not file_ok:
            res["valid"] = False
            res["pioasm_class"] = file_err
        else:
            res["valid"] = pj is not None
            if pj is None:
                res["pioasm_class"] = "pioasm: program not in pioasm output"
        if res["valid"] and pj is not None:
            res["pio_version"] = pj.get("pioVersion", 0)
            res["pioasm_words"] = len(pj["instructions"])
            mc = [[i["hex"] for i in pj["instructions"]], pj["wrapTarget"], pj["wrap"], pj["origin"], pj["sideset"]]
            res["mc_key"] = hashlib.sha256(json.dumps(mc, sort_keys=True).encode()).hexdigest()[:20]
            res["ref_asm_agrees"], err, _ = ref_asm_check(src, name, pj)
            if err:
                res["ref_asm_error"] = err
        if a["ok"] and res["valid"] and not os.environ.get("CENSUS_TIER_A_ONLY"):
            b = tier_b(key, src, name, tr, setup, a["setup_info"], pj, a_notes=a.get("timing_notes", []))
            b["class"] = classify_b(b, a)
            res["tier_b"] = b
    except TimeoutError:
        res["timeout"] = True
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        signal.alarm(0)
    res["seconds"] = round(time.time() - t0, 2)
    return res


def cmd_evaluate(args):
    from multiprocessing import Pool
    rows = [json.loads(ln) for ln in open(args.manifest)]
    shas = sorted({r["sha256"] for r in rows})
    if args.limit:
        shas = shas[:args.limit]
    print(f"{len(rows)} manifest rows, {len(shas)} unique files")
    t0 = time.time()
    with Pool(args.jobs) as pool:
        files = pool.map(_file_job, [(s, args.data, args.pioasm) for s in shas], chunksize=4)
    fmap = {f["sha256"]: f for f in files}
    print(f"pioasm: {sum(f['pioasm_ok'] for f in files)}/{len(files)} files assemble ({time.time() - t0:.0f}s)")
    # occurrences per program key
    occ = collections.defaultdict(list)
    for r in sorted(rows, key=lambda r: (r["repo"].lower(), r["path"], r["commit"])):
        f = fmap.get(r["sha256"])
        if not f:
            continue
        for p in f["programs"]:
            occ[p["key"]].append((r, f, p))
    jobs = []
    for key, lst in occ.items():
        r, f, p = lst[0]         # representative: first occurrence in (repo, path) order
        jobs.append((key, p["name"], f["sha256"], args.data, p["csdk"], p["pj"], f["pioasm_ok"],
                     f.get("pioasm_class"), args.timeout))
    print(f"{len(jobs)} unique programs; evaluating with {args.jobs} processes")
    progs = []
    with Pool(args.jobs, maxtasksperchild=50) as pool:
        for i, res in enumerate(pool.imap_unordered(_prog_job, jobs, chunksize=1)):
            progs.append(res)
            if i % 200 == 0:
                print(f"  {i}/{len(jobs)} ({time.time() - t0:.0f}s)", flush=True)
    for pr in progs:
        lst = occ[pr["key"]]
        pr["occurrences"] = len(lst)
        pr["repos"] = len({r["repo"] for r, _, _ in lst})
        pr["rep"] = {"repo": lst[0][0]["repo"], "path": lst[0][0]["path"], "commit": lst[0][0]["commit"]}
        pr.pop("csdk", None)
        si = pr.get("tier_a", {}).get("setup_info")
        if si:                                   # keep results.json small: drop empty/default usage fields
            si["usage"] = {k: v for k, v in si["usage"].items() if v}
            si.pop("csdk_fields", None)
        if "tier_a" in pr:
            pr["tier_a"]["timing_notes"] = [t[:100] for t in pr["tier_a"].get("timing_notes", [])]
        for sd in pr.get("tier_b", {}).get("seeds", {}).values():
            if "detail" in sd:
                sd["detail"] = sd["detail"][:100]
    progs.sort(key=lambda p: p["key"])
    files_out = [{"sha256": f["sha256"], "pioasm_ok": f["pioasm_ok"], "pioasm_version": f["pioasm_version"],
                  "pioasm_class": f.get("pioasm_class"), "pioasm_error": (f.get("pioasm_error") or "")[:160] or None,
                  "programs": [(p["name"], p["key"]) for p in f["programs"]]} for f in files]
    summary = summarize(rows, files_out, progs, {k: sorted({r["repo"] for r, _, _ in v}) for k, v in occ.items()})
    out = {"generated": time.strftime("%Y-%m-%d"), "pioasm": subprocess.run([args.pioasm, "--version"],
                                                                             capture_output=True, text=True).stdout.strip(),
           "cycles_per_seed": CYCLES, "seeds": SEEDS, "summary": summary, "files": files_out, "programs": progs}
    with open(args.out, "w") as f:
        json.dump(out, f, indent=0, sort_keys=True, separators=(",", ":"))
    print(report_text(out))


# ============================================================================================= report
def _pct(a, b):
    return f"{100.0 * a / b:.1f}%" if b else "-"


def summarize(rows, files, progs, key_repos=None):
    s = {}
    s["raw_files"] = len(rows)
    s["unique_files"] = len({r["sha256"] for r in rows})
    s["repos"] = len({r["repo"] for r in rows})
    s["files_pioasm_ok"] = sum(f["pioasm_ok"] for f in files)
    s["program_occurrences"] = sum(p["occurrences"] for p in progs)
    s["unique_programs"] = len(progs)
    valid = [p for p in progs if p.get("valid")]
    s["unique_programs_valid"] = len(valid)
    s["unique_programs_machine_code"] = len({p["mc_key"] for p in valid if p.get("mc_key")})
    s["unique_programs_machine_code_tier_a_ok"] = len({p["mc_key"] for p in valid if p.get("mc_key")
                                                       and p.get("tier_a", {}).get("ok")})
    s["manifest_fork_rows"] = sum(1 for r in rows if r.get("fork"))
    ta = [p for p in valid if p.get("tier_a", {}).get("ok")]
    s["tier_a_ok"] = len(ta)
    s["tier_a_fits128"] = sum(1 for p in valid if p.get("tier_a", {}).get("fits128"))
    s["tier_a_ok_weighted"] = sum(p["occurrences"] for p in ta)
    s["valid_weighted"] = sum(p["occurrences"] for p in valid)
    s["tier_a_fail_categories"] = collections.Counter(
        p.get("tier_a", {}).get("category", "evaluation error/timeout") for p in valid
        if not p.get("tier_a", {}).get("ok")).most_common()
    s["tier_a_fail_categories_weighted"] = sorted(collections.Counter({c: sum(
        p["occurrences"] for p in valid if not p.get("tier_a", {}).get("ok") and
        p.get("tier_a", {}).get("category", "evaluation error/timeout") == c)
        for c, _ in s["tier_a_fail_categories"]}).items(), key=lambda x: -x[1])
    s["invalid_categories"] = collections.Counter(p.get("pioasm_class") for p in progs
                                                  if not p.get("valid")).most_common()
    s["tier_a_ok_timing_preserved"] = sum(1 for p in ta if p["tier_a"].get("timing_preserved"))
    tb = [p for p in ta if "tier_b" in p]
    s["tier_b_run"] = len(tb)
    s["tier_b_timeouts"] = sum(1 for p in ta if p.get("timeout"))
    s["tier_b_errors"] = sum(1 for p in ta if p.get("error"))
    s["tier_b_classes"] = collections.Counter(p["tier_b"]["class"] for p in tb).most_common()
    s["tier_b_classes_weighted"] = sorted(collections.Counter({c: sum(
        p["occurrences"] for p in tb if p["tier_b"]["class"] == c) for c, _ in s["tier_b_classes"]}).items(),
        key=lambda x: -x[1])
    s["tier_b_steady_match"] = sum(1 for p in tb if all(
        p["tier_b"]["seeds"].get(n, {}).get("result") in ("exact", "offset") for n in STEADY))
    s["tier_b_exact_with_activity"] = sum(1 for p in tb if p["tier_b"]["class"] == B_EXACT and any(
        v.get("activity") for v in p["tier_b"]["seeds"].values()))
    s["tier_b_no_activity"] = sum(1 for p in tb if not any(v.get("activity") for v in p["tier_b"]["seeds"].values()))
    s["ref_asm_agrees"] = collections.Counter(str(p["tier_b"].get("ref_asm_agrees")) for p in tb).most_common()
    s["ref_asm_agrees_valid"] = collections.Counter(str(p.get("ref_asm_agrees")) for p in valid).most_common()
    per_seed = {}
    for n, *_ in SEEDS:
        per_seed[n] = collections.Counter(p["tier_b"]["seeds"].get(n, {}).get("result", "-") for p in tb).most_common()
    s["tier_b_per_seed"] = per_seed
    # concentration: a few repositories hold many generated variants; report the headline without them too
    by_rep = collections.Counter(p["rep"]["repo"] for p in valid)
    s["top_repos_by_unique_programs"] = by_rep.most_common(10)
    big = {r for r, n in by_rep.items() if n > 100}
    rest = [p for p in valid if p["rep"]["repo"] not in big]
    s["excluding_repos_over_100_programs"] = {"repos": sorted(big), "valid": len(rest),
                                              "tier_a_ok": sum(1 for p in rest if p["tier_a"].get("ok")),
                                              "tier_b_exact_or_offset": sum(1 for p in rest if p.get("tier_b") and
                                                  p["tier_b"]["class"] in (B_EXACT, B_OFFSET))}
    if key_repos:
        per = collections.defaultdict(lambda: [0, 0])
        for p in valid:
            for r in key_repos.get(p["key"], []):
                per[r][0] += 1
                per[r][1] += bool(p["tier_a"].get("ok"))
        fr = [ok / n for n, ok in per.values() if n]
        s["repo_level"] = {"repos_with_valid_programs": len(fr), "mean_tier_a_fraction": round(sum(fr) / len(fr), 4),
                           "repos_all_programs_translate": sum(1 for f in fr if f == 1.0)}
    return s


def report_text(out):
    s = out["summary"]
    L = []
    L.append(f"raw files (manifest rows) {s['raw_files']}, unique files {s['unique_files']}, repos {s['repos']}")
    L.append(f"program occurrences {s['program_occurrences']}, unique programs {s['unique_programs']}, "
             f"valid (assemble with pioasm) {s['unique_programs_valid']}")
    v = s["unique_programs_valid"]
    L.append(f"Tier A translatable: {s['tier_a_ok']}/{v} = {_pct(s['tier_a_ok'], v)} of valid unique programs "
             f"(weighted by occurrence {_pct(s['tier_a_ok_weighted'], s['valid_weighted'])}); fits at 128 words: "
             f"{s['tier_a_fits128']}")
    L.append("Tier A failures:")
    for c, n in s["tier_a_fail_categories"]:
        L.append(f"  {n:6d}  {c}")
    L.append(f"Tier B run {s['tier_b_run']}, timeouts {s['tier_b_timeouts']}, errors {s['tier_b_errors']}:")
    for c, n in s["tier_b_classes"]:
        L.append(f"  {n:6d}  {c}")
    L.append(f"  steady-feed seeds match: {s['tier_b_steady_match']}; no activity at all: {s['tier_b_no_activity']}")
    L.append(f"invalid programs: {s['invalid_categories']}")
    x = s.get("excluding_repos_over_100_programs")
    if x:
        L.append(f"without {x['repos']}: Tier A {x['tier_a_ok']}/{x['valid']} = {_pct(x['tier_a_ok'], x['valid'])}, "
                 f"Tier B exact/one-time offset {x['tier_b_exact_or_offset']}/{x['tier_a_ok']}")
    if s.get("repo_level"):
        L.append(f"repo level: {s['repo_level']}")
    return "\n".join(L)


def cmd_report(args):
    print(report_text(json.load(open(args.results))))


# ============================================================================================= RTL sample
def _features(p):
    a = p["tier_a"]
    u = a["setup_info"]["usage"]
    notes = " ".join(a.get("timing_notes", []))
    f = set()
    kinds = a.get("mapping_kinds", {})
    if "expanded" in kinds:
        f.add("expanded")
    if "autopull" in notes:
        f.add("autopull")
    for k in ("in", "out", "set"):
        if u.get(k):
            f.add(k + "_pins")
    for k in ("jmp", "out_dirs", "set_dirs", "mov_pins_src"):
        if u.get(k):
            f.add(k)
    if u.get("irq_wait_flags") or u.get("irq_waitset_flags"):
        f.add("irq")
    if u.get("gpio"):
        f.add("wait_gpio")
    f.add("size>=16" if (a.get("kairos_words") or 0) >= 16 else "size<16")
    return f


def pick_rtl_sample(progs, n=30):
    """Deterministic stratified sample of translatable programs: round-robin over Tier B classes, each pick
    preferring the program that adds the most not-yet-covered features."""
    cand = [p for p in progs if p.get("tier_a", {}).get("ok") and "tier_b" in p]
    by_cls = collections.defaultdict(list)
    for p in sorted(cand, key=lambda p: hashlib.sha256(p["key"].encode()).hexdigest()):
        by_cls[p["tier_b"]["class"]].append(p)
    chosen, covered = [], set()
    while len(chosen) < n and any(by_cls.values()):
        for cls in sorted(by_cls):
            if not by_cls[cls] or len(chosen) >= n:
                continue
            best = max(by_cls[cls][:200], key=lambda p: len(_features(p) - covered))
            by_cls[cls].remove(best)
            chosen.append(best)
            covered |= _features(best)
    return chosen


def cmd_rtl(args):
    import pio2kairos  # noqa: F401
    res = json.load(open(args.results))
    progs = res["programs"]
    sample = pick_rtl_sample(progs, args.n) if not args.all else \
        [p for p in progs if p.get("tier_a", {}).get("ok") and "tier_b" in p]
    outdir = os.path.join(args.data, "rtl")
    os.makedirs(outdir, exist_ok=True)
    files = {f["sha256"]: f for f in res["files"]}
    lst = []
    for p in sample:
        path = blob_path(args.data, p["rep_sha256"])
        src = open(path, encoding="utf-8", errors="replace").read()
        ok, ver, pj = run_pioasm(args.pioasm, path)
        pjp = {x["name"]: x for x in pj["programs"]}[p["name"]]
        csdk = next(c for nm, k, c in split_programs(src) if k == p["key"])
        a, tr, setup = tier_a(src, p["name"], csdk, pjp)
        kp = os.path.join(outdir, f"{p['key']}.kasm")
        with open(kp, "w") as f:
            f.write(tr.kasm)
        lst.append(kp)
    lp = os.path.join(outdir, "list.txt")
    with open(lp, "w") as f:
        f.write("\n".join(lst) + "\n")
    outj = os.path.join(outdir, "rtl_results.json")
    env = dict(os.environ, LOCKSTEP_CENSUS=lp, LOCKSTEP_CENSUS_OUT=outj, COCOTB_TEST_FILTER="census",
               LOCKSTEP_CYCLES=str(args.cycles))
    t0 = time.time()
    p = subprocess.run(["make"], cwd=os.path.join(ROOT, "test", "lockstep"), env=env, capture_output=True, text=True)
    rtl = json.load(open(outj)) if os.path.exists(outj) else {}
    rows = []
    for pr in sample:
        r = rtl.get(f"{pr['key']}.kasm", "not run")
        rows.append({"key": pr["key"], "name": pr["name"], "rep": pr["rep"], "tier_b": pr["tier_b"]["class"],
                     "features": sorted(_features(pr)), "rtl": "pass" if r == "pass" else r[:500]})
    if args.all:                     # every program: keep the file small
        rows = [{"key": r["key"], "rtl": r["rtl"]} for r in rows]
    out = {"cycles": args.cycles, "programs": len(rows), "pass": sum(r["rtl"] == "pass" for r in rows),
           "seconds": round(time.time() - t0), "make_rc": p.returncode, "sample": rows}
    with open(args.out, "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    print(f"RTL lockstep (kairos_core vs model): {out['pass']}/{out['programs']} pass in {out['seconds']} s")
    if p.returncode and not rtl:
        print(p.stdout[-3000:], p.stderr[-2000:])


# ============================================================================================= main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--data", default=DEFAULT_DATA)
    c.add_argument("--skip-search", action="store_true", help="reuse data/search.jsonl")
    f = sub.add_parser("fetch")
    f.add_argument("--data", default=DEFAULT_DATA)
    e = sub.add_parser("evaluate")
    e.add_argument("--data", default=DEFAULT_DATA)
    e.add_argument("--manifest", default=MANIFEST)
    e.add_argument("--out", default=RESULTS)
    e.add_argument("--pioasm", default=os.environ.get("PIOASM", DEFAULT_PIOASM))
    e.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 8))
    e.add_argument("--timeout", type=int, default=600, help="wall-clock seconds per program")
    e.add_argument("--limit", type=int, default=0, help="only the first N unique files (debugging)")
    t = sub.add_parser("rtl", help="run a stratified sample of translated programs through RTL lockstep")
    t.add_argument("--data", default=DEFAULT_DATA)
    t.add_argument("--results", default=RESULTS)
    t.add_argument("--out", default=os.path.join(ROOT, "census", "rtl_sample.json"))
    t.add_argument("--pioasm", default=os.environ.get("PIOASM", DEFAULT_PIOASM))
    t.add_argument("-n", type=int, default=30)
    t.add_argument("--all", action="store_true", help="every translatable program instead of a sample")
    t.add_argument("--cycles", type=int, default=3000)
    x = sub.add_parser("refasm", help="cross-check pio_ref's assembler against pioasm on every valid program")
    x.add_argument("--data", default=DEFAULT_DATA)
    x.add_argument("--results", default=RESULTS)
    x.add_argument("--pioasm", default=os.environ.get("PIOASM", DEFAULT_PIOASM))
    x.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 8))
    r = sub.add_parser("report")
    r.add_argument("--results", default=RESULTS)
    args = ap.parse_args(argv)
    {"collect": cmd_collect, "fetch": cmd_fetch, "evaluate": cmd_evaluate, "report": cmd_report,
     "rtl": cmd_rtl, "refasm": cmd_refasm}[args.cmd](args)


if __name__ == "__main__":
    main()
