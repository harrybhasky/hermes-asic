#!/usr/bin/env python3
"""census_realtime: can each translated census program meet its intended real-time rate on Kairos at 45 MHz?

    python tools/census_realtime.py            # classify from cached downloads -> census/realtime.json + table
    python tools/census_realtime.py --fetch    # first download (resumable) the host code the analysis needs
    python tools/census_realtime.py --check    # print the 30-program hand-check sample (seed 20270102)

Method and rules: docs/census-realtime.md. Third-party host files are cached under
~/hermes-exp/census-data/host/<owner>/<repo>/<commit>/ and are only ever read as text (never executed, built or
imported). Network access is read-only: `gh api` (git trees, git commits) and raw.githubusercontent.com at the
commit recorded in the census manifest.
"""
import argparse
import collections
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

DATA = os.path.expanduser("~/hermes-exp/census-data")
HOST = os.path.join(DATA, "host")
RESULTS = os.path.join(ROOT, "census", "results.json")
OUT = os.path.join(ROOT, "census", "realtime.json")

F_K = 45_000_000                 # Kairos clock (one instruction per clock)
KDIV_MAX = 0xFFFF                # docs/isa.md cfg2[15:0]: engine ticks every clkdiv clocks, 0 and 1 = every clock
TOLS = (0.005, 0.01, 0.02)       # rate-error thresholds, reported side by side
FSYS_RP2040 = 125_000_000        # pico-sdk 2.3.1 src/rp2040/hardware_regs/include/hardware/platform_defs.h:89
FSYS_RP2350 = 150_000_000        # pico-sdk 2.3.1 src/rp2350/hardware_regs/include/hardware/platform_defs.h:123
RP2350_RELEASE = "2024-08-08"    # pico-sdk 2.0.0 (first public RP2350 support); earlier commits target RP2040

# ---- fetch bounds (per repo)
MAX_FILES = 40
MAX_BYTES = 2_000_000
MAX_FILE = 400_000               # a single file larger than this is skipped (generated tables, vendored blobs)
SRC_EXT = (".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".ino", ".py", ".rs", ".zig", ".go", ".ts")
BUILD_FILES = ("CMakeLists.txt", "platformio.ini")
UA = "census-fetch/1.0"
SELECT_VERSION = 2               # bump when select_files() changes: --fetch then re-selects (cached bytes are reused)


def is_src(path):
    b = os.path.basename(path)
    return path.endswith(SRC_EXT) or b in BUILD_FILES


# ============================================================================================= inputs
def load_results():
    """census/results.json, or HEAD's copy if the working file is mid-write or lacks `coverage`."""
    src = "working tree census/results.json"
    try:
        with open(RESULTS) as f:
            d = json.load(f)
        if "coverage" not in d.get("summary", {}) and "coverage" not in d:
            raise ValueError("no coverage")
    except Exception:  # noqa: BLE001 - fall back to the committed copy
        txt = subprocess.run(["git", "-C", ROOT, "show", "HEAD:census/results.json"], capture_output=True,
                             text=True, check=True).stdout
        d = json.loads(txt)
        head = subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        src = f"git show HEAD:census/results.json (HEAD {head})"
    return d, src


def repo_dir(repo, commit):
    owner, name = repo.split("/", 1)
    return os.path.join(HOST, owner, name, commit)


def safe_rel(path):
    p = os.path.normpath(path)
    if p.startswith("..") or os.path.isabs(p) or "\x00" in p:
        return None
    return p


# ============================================================================================= fetch
_lock = threading.Lock()


def _wait_rate_limit():
    with _lock:
        r = subprocess.run(["gh", "api", "rate_limit", "--jq", ".resources.core.reset"], capture_output=True, text=True)
        try:
            wait = max(30, int(r.stdout.strip()) - time.time() + 5)
        except ValueError:
            wait = 120
        print(f"  rate limited: sleeping {int(wait)} s", flush=True)
        time.sleep(min(wait, 3700))


def gh_api(endpoint):
    """Read-only GitHub API call through the authenticated gh CLI. Returns (json or None, error)."""
    for k in range(4):
        r = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github+json", endpoint],
                           capture_output=True, text=True)
        if r.returncode == 0:
            try:
                return json.loads(r.stdout), None
            except ValueError as e:
                return None, f"bad json: {e}"
        err = (r.stderr or r.stdout).strip()[:300]
        if "rate limit" in err.lower() or "secondary" in err.lower():
            _wait_rate_limit()
            continue
        if "HTTP 404" in err or "HTTP 409" in err or "HTTP 422" in err or "HTTP 451" in err or "HTTP 403" in err:
            return None, err
        time.sleep(3 * (k + 1))
    return None, err


RAW_HOST = "raw.githubusercontent.com"
_tls = threading.local()
_bad_ip = collections.Counter()


def _raw_conn(fresh=False):
    """Thread-local keep-alive HTTPS connection to one raw.githubusercontent.com address (some addresses of
    the CDN do not complete the TLS handshake from this machine; a failing address is avoided afterwards)."""
    import http.client
    import socket
    import ssl
    c = getattr(_tls, "conn", None)
    if c is not None and not fresh:
        return c
    if c is not None:
        c.close()
    ips = sorted({a[4][0] for a in socket.getaddrinfo(RAW_HOST, 443, socket.AF_INET, socket.SOCK_STREAM)})
    ip = min(ips, key=lambda x: (_bad_ip[x], random.random()))
    ctx = ssl.create_default_context()

    class Conn(http.client.HTTPSConnection):
        def connect(self):
            s = socket.create_connection((ip, 443), timeout=10)
            self.sock = ctx.wrap_socket(s, server_hostname=RAW_HOST)
    c = Conn(RAW_HOST, timeout=20)
    c.ip = ip
    _tls.conn = c
    return c


def raw_get(repo, commit, path):
    url = "/%s/%s/%s" % (repo, commit, urllib.parse.quote(path))
    err = None
    for k in range(6):
        c = _raw_conn(fresh=k > 0)
        try:
            c.request("GET", url, headers={"User-Agent": UA})
            r = c.getresponse()
            body = r.read()
            if r.status == 200:
                return body, None
            err = f"HTTP {r.status}"
            if r.status in (404, 451, 400):
                return None, err
            time.sleep(2 * (k + 1))
        except Exception as e:  # noqa: BLE001 - network hiccups: retry on another address
            err = str(e)[:200]
            _bad_ip[c.ip] += 1
    return None, err


def select_files(tree, pio_paths, names):
    """Priority list of host files for one repo (see docs/census-realtime.md 'Which files are fetched')."""
    blobs = {e["path"]: e.get("size", 0) for e in tree if e.get("type") == "blob" and is_src(e["path"])}
    order, seen = [], set()

    def add(paths, why):
        for p in sorted(paths):
            if p not in seen:
                seen.add(p)
                order.append((p, why))
    dirs = [os.path.dirname(p) for p in pio_paths]
    add([p for p in blobs if os.path.dirname(p) in dirs], "same-dir")
    add([p for p in blobs if os.path.basename(p) in BUILD_FILES and os.path.dirname(p) == ""], "root-build")
    add([p for p in blobs if any(d == "" and p.count("/") <= 2 or d and p.startswith(d + "/") and
                                 p[len(d) + 1:].count("/") <= 2 for d in dirs)], "sub-dir")
    parents = {os.path.dirname(d) for d in dirs if d}
    add([p for p in blobs if os.path.dirname(p) in parents], "parent-dir")
    stems = {os.path.basename(p)[:-4].lower() for p in pio_paths} | {n.lower() for n in names}
    stems = {s for s in stems if len(s) >= 3}
    add([p for p in blobs if any(s in os.path.basename(p).lower() for s in stems)], "name-match")

    def common(a, b):
        n = 0
        for x, y in zip(a, b):
            if x != y:
                break
            n += 1
        return n

    def prox(p):
        a = p.split("/")[:-1]
        return -max(common(a, d.split("/") if d else []) for d in dirs), p
    add(sorted([p for p in blobs if p not in seen], key=prox), "proximity")
    return [(p, why, blobs[p]) for p, why in order]


def fetch_repo(repo, commit, pio_paths, names):
    d = repo_dir(repo, commit)
    meta_p = os.path.join(d, "fetch.json")
    if os.path.exists(meta_p):
        with open(meta_p) as f:
            meta = json.load(f)
        if meta.get("done") and meta.get("select_version") == SELECT_VERSION:
            return meta
    os.makedirs(d, exist_ok=True)
    meta = {"repo": repo, "commit": commit, "api_calls": 0, "files": [], "done": False,
            "select_version": SELECT_VERSION}
    tree_p = os.path.join(d, "tree.json")
    if os.path.exists(tree_p):
        with open(tree_p) as f:
            tr = json.load(f)
    else:
        tr, err = gh_api(f"repos/{repo}/git/trees/{commit}?recursive=1")
        meta["api_calls"] += 1
        if tr is None:
            meta.update(tree_error=err, done=True)
            with open(meta_p, "w") as f:
                json.dump(meta, f, indent=1)
            return meta
        with open(tree_p, "w") as f:
            json.dump(tr, f)
    meta["tree_truncated"] = bool(tr.get("truncated"))
    cm_p = os.path.join(d, "commit.json")
    if not os.path.exists(cm_p):
        cm, err = gh_api(f"repos/{repo}/git/commits/{commit}")
        meta["api_calls"] += 1
        with open(cm_p, "w") as f:
            json.dump({"date": (cm or {}).get("committer", {}).get("date"), "error": err}, f)
    cands = select_files(tr.get("tree", []), pio_paths, names)
    meta["candidates"] = len(cands)
    nbytes = 0
    for p, why, size in cands:
        if len(meta["files"]) >= MAX_FILES or nbytes + min(size, MAX_FILE) > MAX_BYTES:
            meta["bound_hit"] = "files" if len(meta["files"]) >= MAX_FILES else "bytes"
            break
        rel = safe_rel(p)
        if rel is None:
            continue
        if size > MAX_FILE:
            meta["files"].append({"path": p, "why": why, "size": size, "status": "skipped: larger than MAX_FILE"})
            continue
        fp = os.path.join(d, "f", rel)
        if os.path.exists(fp):
            st = "ok"
        else:
            data, err = raw_get(repo, commit, p)
            if data is None:
                st = "error: " + str(err)
            else:
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                with open(fp + ".part", "wb") as f:
                    f.write(data)
                os.replace(fp + ".part", fp)
                st = "ok"
        if st == "ok":
            nbytes += size
        meta["files"].append({"path": p, "why": why, "size": size, "status": st})
    meta["bytes"] = nbytes
    meta["done"] = True
    with open(meta_p, "w") as f:
        json.dump(meta, f, indent=1)
    return meta


def do_fetch(progs, jobs):
    by = collections.defaultdict(lambda: (set(), set()))
    for p in progs:
        r = p["rep"]
        by[(r["repo"], r["commit"])][0].add(r["path"])
        by[(r["repo"], r["commit"])][1].add(p["name"])
    todo = sorted(by)
    print(f"fetch: {len(todo)} repo@commit", flush=True)
    done = [0]

    def one(k):
        try:
            m = fetch_repo(k[0], k[1], sorted(by[k][0]), sorted(by[k][1]))
        except Exception as e:  # noqa: BLE001 - record and continue; rerun resumes
            m = {"error": repr(e)}
        with _lock:
            done[0] += 1
            if done[0] % 50 == 0:
                print(f"  {done[0]}/{len(todo)}", flush=True)
        return m
    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(one, todo))


# ============================================================================================= source model
C_LIKE = (".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".ino", ".rs", ".zig", ".go", ".ts", ".pio")
PCT_BLOCK = re.compile(r"^[ \t]*%[ \t]*([\w-]+)[ \t]*\{(.*?)^[ \t]*%\}", re.S | re.M)


def lang_of(path):
    b = os.path.basename(path)
    if b in BUILD_FILES:
        return "build"
    if path.endswith(".py"):
        return "py"
    if path.endswith(".rs"):
        return "rs"
    return "c"


def _blank(s):
    return re.sub(r"[^\n]", " ", s)


def strip_c(text, keep_strings=True):
    """Comments (and, with keep_strings=False, string/char literal contents) replaced by blanks; offsets kept."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c == "/" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blank(text[i:j]))
            i = j
        elif c == '"' or (c == "'" and re.match(r"'(\\.|[^\\'\n])'", text[i:i + 5])):
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(text[i:j] if keep_strings else c + " " * max(0, j - i - 2) + c)
            i = j
        else:
            out.append(c)
            i += 1
    s = "".join(out)
    # `#if 0 ... #endif` (no nesting) is dead code
    return re.sub(r"^[ \t]*#[ \t]*if[ \t]+0\b.*?^[ \t]*#[ \t]*endif", lambda m: _blank(m.group(0)), s,
                  flags=re.S | re.M)


def strip_py(text):
    out = []
    for ln in text.split("\n"):
        q, res = None, []
        for k, ch in enumerate(ln):
            if q:
                if ch == q:
                    q = None
            elif ch in "'\"":
                q = ch
            elif ch == "#":
                res.append(" " * (len(ln) - k))
                break
            res.append(ch)
        out.append("".join(res))
    return "\n".join(out)


def match_close(s, i, op="(", cl=")"):
    d = 0
    for j in range(i, len(s)):
        if s[j] == op:
            d += 1
        elif s[j] == cl:
            d -= 1
            if d == 0:
                return j
    return -1


def split_args(s):
    out, d, cur = [], 0, []
    for ch in s:
        if ch in "([{":
            d += 1
        elif ch in ")]}":
            d -= 1
        if ch == "," and d == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    return out


CONTROL = {"if", "for", "while", "switch", "return", "sizeof", "catch", "else", "do", "case", "defined", "match",
           "loop", "unsafe", "async"}


class Func:
    __slots__ = ("start", "body", "end", "name", "params", "defaults", "ptypes")


FLOAT_TYPES = {"float", "double", "float_t", "f32", "f64"}


def decl_kind(words):
    """'int' / 'float' / None for the type words of a C declaration (the value is converted on assignment)."""
    ws = set(words)
    if ws & FLOAT_TYPES:
        return "float"
    if ws & {"int", "unsigned", "uint", "uint8_t", "uint16_t", "uint32_t", "uint64_t", "int8_t", "int16_t",
             "int32_t", "int64_t", "long", "short", "size_t", "uint_fast32_t", "u8", "u16", "u32", "u64", "i32",
             "i64", "usize"}:
        return "int"
    return None


def _params(ptxt, lang):
    names, defaults, types = [], {}, {}
    for a in split_args(ptxt):
        a = a.strip()
        if not a or a in ("void", "...") or a.startswith("*"):
            continue
        dflt = None
        if "=" in a:
            a, dflt = a.split("=", 1)
        if lang == "rs" or (lang == "py" and ":" in a):
            a = a.split(":", 1)[0]
        ids = re.findall(r"[A-Za-z_]\w*", re.sub(r"\[[^\]]*\]", "", a))
        if not ids:
            continue
        nm = ids[0] if lang in ("rs", "py") and ids[0] != "mut" else ids[-1]
        if lang == "rs" and ids[0] == "mut" and len(ids) > 1:
            nm = ids[1]
        if nm == "self":
            continue
        names.append(nm)
        if lang == "c":
            types[nm] = decl_kind(ids[:-1])
        if dflt is not None:
            defaults[nm] = dflt.strip()
    return names, defaults, types


def find_funcs_c(code, lang):
    funcs, i, n, hdr = [], 0, len(code), 0
    while i < n:
        c = code[i]
        if c in ";}":
            hdr = i + 1
        elif c == "#" and (i == 0 or code[code.rfind("\n", 0, i) + 1:i].strip() == ""):
            j = i
            while True:
                j = code.find("\n", j)
                if j < 0 or code[j - 1] != "\\":
                    break
                j += 1
            j = n if j < 0 else j
            i = j
            hdr = j
            continue
        elif c == "{":
            h = code[hdr:i]
            hs = h.strip()
            j = match_close(code, i, "{", "}")
            j = n - 1 if j < 0 else j
            if re.search(r"\b(namespace|class|struct|union|impl|mod|trait)\b", hs) and "(" not in hs.split("{")[0] \
                    or re.search(r'extern\s*"C"\s*$', hs):
                hdr = i + 1
                i += 1
                continue
            m = None
            p0 = h.find("(")
            if p0 > 0 and "=" not in h[:p0]:
                m = re.search(r"([A-Za-z_]\w*)\s*(?:<[^()]*>)?\s*$", h[:p0])
            if m and m.group(1) not in CONTROL:
                f = Func()
                f.start, f.body, f.end, f.name = hdr + (len(h) - len(h.lstrip())), i, j, m.group(1)
                pc = match_close(h, p0)
                f.params, f.defaults, f.ptypes = _params(h[p0 + 1:pc] if pc > 0 else "", lang)
                funcs.append(f)
            i = j + 1
            hdr = i
            continue
        i += 1
    return funcs


def find_funcs_py(code):
    funcs = []
    lines = code.split("\n")
    offs, p = [], 0
    for ln in lines:
        offs.append(p)
        p += len(ln) + 1
    for k, ln in enumerate(lines):
        m = re.match(r"^([ \t]*)(?:async\s+)?def\s+(\w+)\s*\(", ln)
        if not m:
            continue
        ind = len(m.group(1))
        start = offs[k] + len(m.group(1))
        pstart = offs[k] + m.end() - 1
        pend = match_close(code, pstart)
        e = k + 1
        while e < len(lines) and (not lines[e].strip() or len(lines[e]) - len(lines[e].lstrip()) > ind
                                  or offs[e] <= pend):
            e += 1
        f = Func()
        f.start, f.body, f.end, f.name = start, pend, (offs[e] - 1 if e < len(lines) else len(code)), m.group(2)
        f.params, f.defaults, f.ptypes = _params(code[pstart + 1:pend] if pend > 0 else "", "py")
        funcs.append(f)
    return funcs


class Src:
    def __init__(self, path, text, pio=False):
        import bisect
        self._bisect = bisect
        self.path, self.raw, self.is_pio = path, text, pio
        self.lang = "c" if pio else lang_of(path)
        if pio:   # only the `% c-sdk { ... %}` blocks of a .pio file are C
            keep = ["\n" if ch == "\n" else " " for ch in text]
            for m in PCT_BLOCK.finditer(text):
                if m.group(1).lower() == "c-sdk":
                    keep[m.start(2):m.end(2)] = list(text[m.start(2):m.end(2)])
            self.code = strip_c("".join(keep))
        elif self.lang == "py":
            self.code = strip_py(text)
        elif self.lang == "build":
            self.code = re.sub(r"#[^\n]*", lambda m: " " * len(m.group(0)), text) if path.endswith("CMakeLists.txt") \
                else re.sub(r"[;#][^\n]*", lambda m: " " * len(m.group(0)), text)
        else:
            self.code = strip_c(text)
        self.scode = strip_c(self.code, keep_strings=False) if self.lang in ("c", "rs") else self.code
        self.nl = [k for k, ch in enumerate(text) if ch == "\n"]
        if self.lang in ("c", "rs"):
            self.funcs = find_funcs_c(self.scode, self.lang)
        elif self.lang == "py":
            self.funcs = find_funcs_py(self.code)
        else:
            self.funcs = []

    def line(self, pos):
        return self._bisect.bisect_left(self.nl, pos) + 1

    def linetext(self, pos):
        a = self.raw.rfind("\n", 0, pos) + 1
        b = self.raw.find("\n", pos)
        return self.raw[a:b if b >= 0 else len(self.raw)].strip()[:200]

    def where(self, pos):
        return f"{self.path}:{self.line(pos)}"

    def func_at(self, pos):
        best = None
        for f in self.funcs:
            if f.start <= pos <= f.end and (best is None or f.start >= best.start):
                best = f
        return best

    def in_body(self, pos):
        f = self.func_at(pos)
        return f is not None and pos > f.body


# ============================================================================================= expressions
class Unresolved(Exception):
    def __init__(self, why, kind="runtime"):
        super().__init__(why)
        self.why, self.kind = why, kind


FSYS_SUBS = [
    (r"clock_get_hz\s*\(\s*clk_sys\s*\)", "__FSYS__"),
    (r"frequency_count_khz\s*\(\s*CLOCKS_FC0_SRC_VALUE_CLK_SYS\s*\)", "(__FSYS__/1000)"),
    (r"\bSYS_CLK_HZ\b", "__FSYS__"),
    (r"\bSYS_CLK_KHZ\b", "(__FSYS__/1000)"),
    (r"\bSYS_CLK_MHZ\b", "(__FSYS__/1000000)"),
    (r"\bF_CPU\b", "__FSYS__"),
    (r"\brp2040\s*\.\s*f_cpu\s*\(\s*\)", "__FSYS__"),
    (r"\bmachine\s*\.\s*freq\s*\(\s*\)", "__FSYS__"),
]
TYPES = {"float", "double", "int", "unsigned", "uint", "uint8_t", "uint16_t", "uint32_t", "uint64_t", "int8_t",
         "int16_t", "int32_t", "int64_t", "long", "short", "size_t", "signed", "const", "float_t", "u8", "u16",
         "u32", "u64", "i32", "i64", "f32", "f64", "usize", "uint_fast32_t", "char"}
INT_TYPES = TYPES - {"float", "double", "float_t", "f32", "f64", "const"}
TOK = re.compile(r"\s*(?:(0[xX][0-9a-fA-F_']+)[uUlL]*|0[bB]([01_]+)[uUlL]*|"
                 r"((?:\d[\d_']*(?:\.[\d_']*)?|\.\d[\d_']*)(?:[eE][+-]?\d+)?)([fFlLuU]*|_?[uif](?:8|16|32|64|size))|"
                 r"([A-Za-z_]\w*(?:\s*(?:\.|->|::)\s*[A-Za-z_]\w*)*)|(\*\*|//|<<|>>|==|!=|<=|>=|&&|\|\||[-+*/%()?:,~<>!&|^]))")


def tokenize(s):
    for pat, rep in FSYS_SUBS:
        s = re.sub(pat, rep, s)
    s = re.sub(r"static_cast\s*<\s*([\w\s]+?)\s*>", r"(\1)", s)
    s = re.sub(r"\b_u\s*\(", "(", s)
    s = re.sub(r"\bU?INT(?:32|64)_C\s*\(", "(", s)
    s = re.sub(r"\.to_fixed\s*\(\s*\)", "", s)
    toks, i = [], 0
    s = s.strip()
    while i < len(s):
        m = TOK.match(s, i)
        if not m or m.end() == i:
            if s[i] in "[.&\"'{":
                raise Unresolved(f"array element / address / string / member `{s[max(0, i - 10):i + 20]}`")
            raise Unresolved(f"cannot parse `{s[i:i + 20]}`", "expr")
        i = m.end()
        if m.group(1):
            toks.append(("num", int(m.group(1).replace("_", "").replace("'", ""), 16)))
        elif m.group(2):
            toks.append(("num", int(m.group(2).replace("_", ""), 2)))
        elif m.group(3):
            t, suf = m.group(3).replace("_", "").replace("'", ""), m.group(4).lower()
            isf = "." in t or "e" in t.lower() or suf in ("f", "f32", "f64", "_f32", "_f64")
            toks.append(("num", float(t) if isf else int(t)))
        elif m.group(5):
            toks.append(("id", re.sub(r"\s+", "", m.group(5))))
        else:
            toks.append(("op", m.group(6)))
    return toks


def _conv(v, kind):
    """C conversion on assignment to a declared type (float -> integer truncates toward zero)."""
    if kind == "int":
        return int(v)
    if kind == "float":
        return float(v)
    return v


def _cdiv(a, b, lang):
    if b == 0:
        raise Unresolved("division by zero", "expr")
    if isinstance(a, int) and isinstance(b, int):
        if lang == "py":
            return a / b
        q = abs(a) // abs(b)
        return q if (a >= 0) == (b >= 0) else -q
    return a / b


class Evaluator:
    """C-like constant expression evaluator. Every identifier goes through `resolve(name) -> [(value, ev)]`,
    so an expression can have several values (e.g. one per call site); each value carries its evidence."""
    CAP = 16

    def __init__(self, resolve, lang="c"):
        self.resolve, self.lang = resolve, lang

    def run(self, s):
        self.t, self.i = tokenize(s), 0
        if not self.t:
            raise Unresolved("empty expression", "expr")
        v = self.expr()
        if self.i != len(self.t):
            raise Unresolved(f"unsupported syntax near `{self.t[self.i][1]}`", "expr")
        return v

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else (None, None)

    def take(self, v=None):
        tok = self.peek()
        if v is not None and tok[1] != v:
            raise Unresolved(f"expected `{v}`", "expr")
        self.i += 1
        return tok

    @staticmethod
    def combine(a, b, fn):
        out = []
        for va, ea in a:
            for vb, eb in b:
                out.append((fn(va, vb), ea + [e for e in eb if e not in ea]))
        uniq = {}
        for v, e in out:
            uniq.setdefault(round(v, 9) if isinstance(v, float) else v, (v, e))
        if len(uniq) > Evaluator.CAP:
            raise Unresolved("too many combinations of values")
        return list(uniq.values())

    def expr(self):
        v = self.shift()
        if self.peek()[1] == "?":
            raise Unresolved("conditional expression (?:)")
        return v

    def shift(self):
        v = self.add()
        while self.peek()[1] in ("<<", ">>"):
            op = self.take()[1]
            r = self.add()
            v = self.combine(v, r, (lambda a, b: int(a) << int(b)) if op == "<<" else (lambda a, b: int(a) >> int(b)))
        return v

    def add(self):
        v = self.mul()
        while self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            r = self.mul()
            v = self.combine(v, r, (lambda a, b: a + b) if op == "+" else (lambda a, b: a - b))
        return v

    def mul(self):
        v = self.unary()
        while self.peek()[1] in ("*", "/", "%", "//", "**"):
            op = self.take()[1]
            r = self.unary()
            if op == "*":
                v = self.combine(v, r, lambda a, b: a * b)
            elif op == "/":
                v = self.combine(v, r, lambda a, b: _cdiv(a, b, self.lang))
            elif op == "//":
                v = self.combine(v, r, lambda a, b: a // b)
            elif op == "**":
                v = self.combine(v, r, lambda a, b: a ** b)
            else:
                v = self.combine(v, r, lambda a, b: a % b)
        return v

    def unary(self):
        k, t = self.peek()
        if t in ("+", "-"):
            self.take()
            v = self.unary()
            return [(-x if t == "-" else x, e) for x, e in v]
        if t == "(":
            j = self.i + 1
            ty = []
            while self.peek(j - self.i)[0] == "id" and self.peek(j - self.i)[1] in TYPES:
                ty.append(self.peek(j - self.i)[1])
                j += 1
            if ty and self.peek(j - self.i)[1] == ")" and self.peek(j - self.i + 1)[0] is not None and \
                    self.peek(j - self.i + 1)[1] not in (")", "*", "/", "+", "-", ",") or \
                    ty and self.peek(j - self.i)[1] == ")" and self.peek(j - self.i + 1)[1] in ("(", "-"):
                self.i = j + 1
                v = self.unary()
                return self.cast(v, ty)
        return self.postfix()

    def cast(self, v, ty):
        if any(x in INT_TYPES for x in ty):
            return [(int(x), e) for x, e in v]
        return [(float(x), e) for x, e in v]

    def postfix(self):
        v = self.primary()
        while self.peek() == ("id", "as"):
            self.take()
            ty = self.take()[1]
            v = self.cast(v, [ty])
        return v

    def primary(self):
        k, t = self.take()
        if k == "num":
            return [(t, [])]
        if t == "(":
            v = self.expr()
            self.take(")")
            return v
        if k == "id":
            if self.peek()[1] == "(":
                self.take("(")
                args = []
                if self.peek()[1] != ")":
                    args.append(self.expr())
                    while self.peek()[1] == ",":
                        self.take()
                        args.append(self.expr())
                self.take(")")
                return self.call(t, args)
            return self.resolve(t)
        raise Unresolved(f"unexpected `{t}`", "expr")

    def call(self, name, args):
        import math
        one = {"round": lambda x: math.floor(abs(x) + 0.5) * (1 if x >= 0 else -1),
               "floor": math.floor, "ceil": math.ceil, "fabs": abs, "abs": abs}
        base = re.sub(r"(f|l|ll)$", "", name) if name not in ("floor", "ceil") else name
        base = {"lround": "round", "llround": "round", "roundf": "round", "floorf": "floor", "ceilf": "ceil",
                "lroundf": "round", "fabsf": "abs"}.get(name, base)
        if base in one and len(args) == 1:
            return [(one[base](x), e) for x, e in args[0]]
        if name in TYPES and len(args) == 1:     # float(x), int(x), uint32_t(x)
            return self.cast(args[0], [name])
        if name in ("MHZ", "KHZ") and not args:
            return [(1_000_000 if name == "MHZ" else 1000, [])]
        raise Unresolved(f"call to `{name}()`")


# ============================================================================================= per-repo corpus
CLKDIV_CALLS = [
    # (regex for the callee, kind, arg index of the divider / (int, frac) indices)
    (r"\bsm_config_set_clkdiv_int_frac8?\s*\(", "int_frac", (1, 2), "cfg"),
    (r"\bsm_config_set_clkdiv\s*\(", "div", (1,), "cfg"),
    (r"\bpio_sm_set_clkdiv_int_frac8?\s*\(", "int_frac", (2, 3), "sm"),
    (r"\bpio_sm_set_clkdiv\s*\(", "div", (2,), "sm"),
    (r"\.clock_divisor_fixed_point\s*\(", "int_frac", (0, 1), "rs"),
    (r"\.clock_divisor\s*\(", "div", (0,), "rs"),
]
PY_SM = re.compile(r"\b(rp2|rp2pio)\s*\.\s*StateMachine\s*\(|(?<![\w.])StateMachine\s*\(")
ANY_CLKDIV = re.compile(r"clkdiv|clock_divisor|\bfreq\s*=|\bfrequency\s*=")


class Corpus:
    """All text available for one program: its .pio file plus the fetched host files of its repo."""

    def __init__(self, pio_src, host_srcs):
        self.pio = pio_src
        self.srcs = [pio_src] + host_srcs
        self._calls = {}

    def mentions(self, src, a, b, name, stem):
        t = src.code[a:b]
        if re.search(r"\b%s_program" % re.escape(name), t):
            return True
        if src.lang != "c" or src.path.endswith(".rs"):
            return bool(re.search(r"""select_program\s*\(\s*["']%s["']""" % re.escape(name), t) or
                        re.search(r"""[/"']%s\.pio["']""" % re.escape(stem), t))
        return False

    # ---- sites
    def sites(self):
        out = []
        for s in self.srcs:
            if s.lang == "build":
                continue
            if s.lang == "py":
                for m in PY_SM.finditer(s.code):
                    p = m.end() - 1
                    e = match_close(s.code, p)
                    if e < 0:
                        continue
                    args = split_args(s.code[p + 1:e])
                    kw = {a.split("=", 1)[0].strip(): a.split("=", 1)[1] for a in args if re.match(r"\w+\s*=[^=]", a)}
                    pos = [a for a in args if not re.match(r"\w+\s*=[^=]", a)]
                    if "freq" in kw:
                        out.append(dict(src=s, pos=m.start(), kind="freq", args=[kw["freq"]]))
                    elif "frequency" in kw:
                        out.append(dict(src=s, pos=m.start(), kind="freq", args=[kw["frequency"]]))
                    elif m.group(1) == "rp2pio" and len(pos) >= 2:
                        out.append(dict(src=s, pos=m.start(), kind="freq", args=[pos[1]]))
                    elif m.group(1) == "rp2" and len(pos) >= 3:
                        out.append(dict(src=s, pos=m.start(), kind="freq", args=[pos[2]]))
                    else:
                        out.append(dict(src=s, pos=m.start(), kind="freq-default", args=[]))
                continue
            for rx, kind, idx, tgt in CLKDIV_CALLS:
                if tgt == "rs" and not s.path.endswith(".rs"):
                    continue
                for m in re.finditer(rx, s.code):
                    if rx.endswith(r"clkdiv\s*\(") and re.match(r"_int_frac", s.code[m.end() - 1:]):
                        continue
                    p = m.end() - 1
                    e = match_close(s.code, p)
                    if e < 0:
                        continue
                    if s.lang == "c" and not s.path.endswith(".rs") and not s.in_body(m.start()):
                        continue      # prototype / macro definition, not a call
                    args = split_args(s.code[p + 1:e])
                    if len(args) <= max(idx):
                        continue
                    out.append(dict(src=s, pos=m.start(), kind=kind, args=[args[k] for k in idx],
                                    cfg=args[0] if tgt == "cfg" else None))
        return out

    def associated(self, site, name, stem):
        s = site["src"]
        if s.lang == "py" or s.path.endswith(".rs"):
            return self.mentions(s, 0, len(s.code), name, stem), "file mentions the program"
        f = s.func_at(site["pos"])
        if f is None:
            return False, None
        via = None
        if not self.mentions(s, f.start, f.end, name, stem):
            for cs, cp, _ in self.calls_of(f.name):
                g = cs.func_at(cp)
                if g is not None and self.mentions(cs, g.start, g.end, name, stem):
                    via = f"in {f.name}(), called from {g.name}() ({cs.where(cp)}) which names {name}_program"
                    break
            if via is None:
                return False, None
        cfg = site.get("cfg")
        if cfg:
            var = re.sub(r"^&\s*", "", cfg).strip()
            body = s.code[f.start:f.end]
            srcs = re.findall(r"\b%s\s*=\s*(\w+?)_program_get_default_config" % re.escape(var), body)
            if srcs and name not in srcs:
                return False, None
            if srcs:
                return True, f"config `{var}` = {name}_program_get_default_config() in {f.name}()"
        return True, via or f"in function {f.name}() which names {name}_program"

    # ---- identifier resolution
    def calls_of(self, fname):
        if fname not in self._calls:
            got = []
            for s in self.srcs:
                if s.lang == "build":
                    continue
                for m in re.finditer(r"(?<![\w])%s\s*\(" % re.escape(fname), s.code):
                    f = s.func_at(m.start())
                    if f is not None and f.name == fname and m.start() <= f.body:
                        continue            # the definition itself
                    if s.lang == "c" and not s.path.endswith(".rs") and not s.in_body(m.start()):
                        continue            # a prototype
                    p = m.end() - 1
                    e = match_close(s.code, p)
                    if e < 0:
                        continue
                    got.append((s, m.start(), split_args(s.code[p + 1:e])))
            self._calls[fname] = got
        return self._calls[fname]

    def global_defs(self, name, prefer):
        """#define / const / module-level / build-definition values of `name`: [(src, pos, expr)]."""
        hits = []
        rxs = [r"^[ \t]*#[ \t]*define[ \t]+%s[ \t]+([^\n]+)" % re.escape(name),
               r"(?:\bconst\b|\bconstexpr\b|\bstatic\b)[^;=(){}\n]*\b%s\s*(?:\[\s*\])?\s*=\s*([^;{}]+);" % re.escape(name),
               r"\benum\b[^{;]*\{[^}]*?\b%s\s*=\s*([^,}]+)" % re.escape(name),
               r"(?:const|static)\s+%s\s*:\s*[^=;]+=\s*([^;]+);" % re.escape(name)]
        for s in sorted(self.srcs, key=lambda x: x is not prefer):
            if s.is_pio:       # pioasm `.define public SYM v` -> generated `#define <program>_SYM v` (or SYM if global)
                for m in re.finditer(r"^[ \t]*\.define[ \t]+(?:public[ \t]+)?(\w+)[ \t]+([^\n;]+)", s.raw, re.M | re.I):
                    if name == m.group(1) or name.endswith("_" + m.group(1)):
                        hits.append((s, m.start(), m.group(2).split("//")[0].strip()))
            if s.lang == "py":
                for m in re.finditer(r"^%s\s*=\s*([^\n]+)" % re.escape(name), s.code, re.M):
                    hits.append((s, m.start(), m.group(1).strip()))
                continue
            if s.lang == "build":
                for m in re.finditer(r"(?<![\w])(?:-D)?%s=([\w.]+)" % re.escape(name), s.code):
                    hits.append((s, m.start(), m.group(1)))
                continue
            for rx in rxs:
                for m in re.finditer(rx, s.code, re.M):
                    if "define" not in rx[:20] and "enum" not in rx and s.func_at(m.start()) is not None \
                            and s.in_body(m.start()):
                        continue     # a local in some other function
                    hits.append((s, m.start(), m.group(1).strip().rstrip("\\").strip()))
        return hits

    def evaluate(self, expr, src, pos, fsys, depth=0, seen=()):
        lang = "py" if src.lang == "py" else "c"

        def resolve(nm):
            if nm == "__FSYS__":
                return [(fsys, [])]
            if nm in ("MHZ", "KHZ"):
                return [(1_000_000 if nm == "MHZ" else 1000, [])]
            if nm in ("true", "True"):
                return [(1, [])]
            if nm in ("false", "False"):
                return [(0, [])]
            if "::" in nm and not re.search(r"\.|->", nm):
                nm = nm.rsplit("::", 1)[1]      # C++ namespace / static class constant: resolved by its last name
            if re.search(r"\.|->|::", nm):
                raise Unresolved(f"member/qualified name `{nm}`")
            if (nm, src.path, pos) in seen or depth > 5:
                raise Unresolved(f"recursion resolving `{nm}`")
            sn = seen + ((nm, src.path, pos),)
            f = src.func_at(pos)
            if f is not None:
                body = src.code[f.body:pos]
                if lang == "py":
                    asg = list(re.finditer(r"^[ \t]*%s\s*=(?!=)\s*([^\n]+)" % re.escape(nm), body, re.M))
                else:
                    asg = list(re.finditer(r"(?<![\w.>])%s\s*=(?!=)\s*([^;{}]+?)\s*;" % re.escape(nm), body))
                if asg:
                    if len({a.group(1).strip() for a in asg}) > 1:
                        raise Unresolved(f"`{nm}` assigned more than once in {f.name}()")
                    a = asg[-1]
                    tk = decl_kind(re.findall(r"\w+", re.search(r"[\w\s*]*$", body[:a.start()]).group(0))) \
                        if lang == "c" else None
                    after = body[a.end():]
                    if re.search(r"(?<![\w.>])%s\s*(?:[-+*/%%|&^]|<<|>>)=" % re.escape(nm), after) or \
                            re.search(r"(?<![\w.>])%s\s*(?:\+\+|--)" % re.escape(nm), after):
                        raise Unresolved(f"`{nm}` modified after assignment in {f.name}()")
                    ap = f.body + a.start(1)
                    ev = f"{src.where(ap)}: {src.linetext(ap)}"
                    vals = self.evaluate(a.group(1), src, ap, fsys, depth + 1, sn)
                    return [(_conv(v, tk), [ev] + e) for v, e in vals]
                if nm in f.params:
                    k = f.params.index(nm)
                    calls = self.calls_of(f.name)
                    out = []
                    for cs, cp, cargs in calls:
                        if len(cargs) > k and cargs[k]:
                            arg = cargs[k]
                        elif nm in f.defaults:
                            arg = f.defaults[nm]
                        else:
                            continue
                        if re.match(r"\w+\s*=[^=]", arg) and cs.lang == "py":
                            arg = arg.split("=", 1)[1]
                        ev = f"{cs.where(cp)}: {cs.linetext(cp)}"
                        for v, e in self.evaluate(arg, cs, cp, fsys, depth + 1, sn):
                            out.append((_conv(v, f.ptypes.get(nm)), [ev] + e))
                    if not out and nm in f.defaults and not calls:
                        raise Unresolved(f"parameter `{nm}` of {f.name}(): no call site found (default "
                                         f"{f.defaults[nm]} not assumed)")
                    if not out:
                        raise Unresolved(f"parameter `{nm}` of {f.name}(): no call site found in the fetched files")
                    return out
            hits = self.global_defs(nm, src)
            if not hits:
                raise Unresolved(f"identifier `{nm}` not defined in the fetched files")
            same = [h for h in hits if h[0] is src]
            use = same or hits
            out = []
            for hs, hp, hx in use[:6]:
                ev = f"{hs.where(hp)}: {hs.linetext(hp)}"
                lt = hs.code[hs.code.rfind("\n", 0, hp) + 1:hp + 1] + hs.code[hp:hs.code.find("=", hp)]
                tk = decl_kind(re.findall(r"\w+", lt)) if hs.lang == "c" and "#" not in lt else None
                for v, e in self.evaluate(hx, hs, hp, fsys, depth + 1, sn):
                    out.append((_conv(v, tk), [ev] + e))
            return out
        return Evaluator(resolve, lang).run(expr)


# ============================================================================================= f_sys and chip
def fsys_sites(corpus, scope):
    """set_sys_clock_* / SYS_CLK_* / f_cpu settings in the scope files: [(src, pos, kind, expr)]."""
    out = []
    for s in scope:
        c = s.code
        if s.lang == "build":
            for m in re.finditer(r"(?<![\w])(?:-D)?(SYS_CLK_KHZ|SYS_CLK_HZ|SYS_CLK_MHZ)[= ]\s*([\w.]+)", c):
                mult = {"SYS_CLK_KHZ": "*1000", "SYS_CLK_HZ": "", "SYS_CLK_MHZ": "*1000000"}[m.group(1)]
                out.append((s, m.start(), "build " + m.group(1), m.group(2) + mult))
            for m in re.finditer(r"PICO_USE_FASTEST_SUPPORTED_CLOCK\s*[= ]\s*1", c):
                out.append((s, m.start(), "PICO_USE_FASTEST_SUPPORTED_CLOCK", "FASTEST"))
            for m in re.finditer(r"board_build\.f_cpu\s*=\s*(\d+)", c):
                out.append((s, m.start(), "platformio f_cpu", m.group(1)))
            continue
        for m in re.finditer(r"\bset_sys_clock_khz\s*\(", c):
            a = split_args(c[m.end():match_close(c, m.end() - 1)])
            if a and (s.lang == "py" or s.in_body(m.start())):
                out.append((s, m.start(), "set_sys_clock_khz", f"({a[0]})*1000"))
        for m in re.finditer(r"\bset_sys_clock_hz\s*\(", c):
            a = split_args(c[m.end():match_close(c, m.end() - 1)])
            if a and s.in_body(m.start()):
                out.append((s, m.start(), "set_sys_clock_hz", a[0]))
        for m in re.finditer(r"\bset_sys_clock_pll\s*\(", c):
            a = split_args(c[m.end():match_close(c, m.end() - 1)])
            if len(a) == 3 and s.in_body(m.start()):
                out.append((s, m.start(), "set_sys_clock_pll", f"({a[0]})/(({a[1]})*({a[2]}))"))
        for m in re.finditer(r"\bset_sys_clock_48mhz\s*\(\s*\)", c):
            if s.in_body(m.start()):
                out.append((s, m.start(), "set_sys_clock_48mhz", "48000000"))
        for m in re.finditer(r"\bclock_configure\s*\(\s*clk_sys\b", c):
            if s.in_body(m.start()):
                out.append((s, m.start(), "clock_configure(clk_sys)", None))
        for m in re.finditer(r"^[ \t]*#[ \t]*define[ \t]+(SYS_CLK_KHZ|SYS_CLK_HZ|SYS_CLK_MHZ)[ \t]+([^\n]+)", c, re.M):
            mult = {"SYS_CLK_KHZ": "*1000", "SYS_CLK_HZ": "", "SYS_CLK_MHZ": "*1000000"}[m.group(1)]
            out.append((s, m.start(), "#define " + m.group(1), f"({m.group(2).strip()}){mult}"))
        if s.lang == "py":
            for m in re.finditer(r"\bmachine\s*\.\s*freq\s*\(\s*([^)\s][^)]*)\)", c):
                out.append((s, m.start(), "machine.freq", m.group(1)))
    return out


def chip_of(pio_text, scope_all, commit_date):
    """('rp2040'|'rp2350'|None, how)."""
    ev = []
    if re.search(r"^\s*\.pio_version\s+(1|RP2350)\b", pio_text, re.M | re.I):
        ev.append(("rp2350", ".pio_version 1 in the .pio file"))
    for s in scope_all:
        if s.lang == "build":
            for m in re.finditer(r"PICO_PLATFORM\s*[ =]\s*\"?(rp2350[\w-]*|rp2040)", s.code, re.I):
                ev.append(("rp2350" if "2350" in m.group(1) else "rp2040", f"{s.where(m.start())}: {s.linetext(m.start())}"))
            for m in re.finditer(r"PICO_BOARD\s*[ =]\s*\"?([\w-]+)", s.code):
                b = m.group(1).lower()
                if b.startswith("pico2"):
                    ev.append(("rp2350", f"{s.where(m.start())}: {s.linetext(m.start())}"))
                elif b in ("pico", "pico_w"):
                    ev.append(("rp2040", f"{s.where(m.start())}: {s.linetext(m.start())}"))
            for m in re.finditer(r"^\s*board\s*=\s*([\w-]+)", s.code, re.M):
                b = m.group(1).lower()
                if "pico2" in b or "rp2350" in b:
                    ev.append(("rp2350", f"{s.where(m.start())}: {s.linetext(m.start())}"))
                elif b in ("pico", "rpipico", "rpipicow", "pico_w"):
                    ev.append(("rp2040", f"{s.where(m.start())}: {s.linetext(m.start())}"))
    if commit_date and commit_date[:10] < RP2350_RELEASE:
        ev.append(("rp2040", f"commit date {commit_date[:10]} precedes pico-sdk 2.0.0 ({RP2350_RELEASE}), "
                             "the first public RP2350 support"))
    chips = {c for c, _ in ev}
    if len(chips) == 1:
        return chips.pop(), [h for _, h in ev]
    return None, [h for _, h in ev]


# ============================================================================================= classification
def kairos_fit(f):
    """Nearest Kairos integer divider for PIO rate f (Hz): (D, achieved Hz, relative error) or None if f > F_K."""
    if f > F_K:
        return None
    x = F_K / f
    best = None
    for d in {max(1, min(KDIV_MAX, int(x))), max(1, min(KDIV_MAX, int(x) + 1))}:
        err = abs(F_K / d - f) / f
        if best is None or err < best[2]:
            best = (d, F_K / d, err)
    return best


def tkey(t):
    return f"{t * 100:g}%"


def rate_class(fs, timing_ok):
    """Bucket per threshold for a set of f_pio values (all must agree; otherwise 'conflicting values')."""
    per = {}
    for t in TOLS:
        bs = set()
        for f in fs:
            k = kairos_fit(f)
            if k is None:
                bs.add("fails-too-fast")
            elif k[2] > t:
                bs.add("fails-divider")
            else:
                bs.add("meets" if timing_ok else "meets-rate, timing changed by translation")
        per[tkey(t)] = bs.pop() if len(bs) == 1 else "values disagree"
    return per


# ============================================================================================= per program
_repo_cache = {}


def load_repo(repo, commit):
    """(fetch meta or None, [Src], commit date) for one repo@commit from the cache (no network)."""
    k = (repo, commit)
    if k in _repo_cache:
        return _repo_cache[k]
    d = repo_dir(repo, commit)
    meta, srcs, date = None, [], None
    mp = os.path.join(d, "fetch.json")
    if os.path.exists(mp):
        with open(mp) as f:
            meta = json.load(f)
        for e in meta.get("files", []):
            if e.get("status") != "ok":
                continue
            rel = safe_rel(e["path"])
            fp = os.path.join(d, "f", rel) if rel else None
            if fp and os.path.exists(fp):
                with open(fp, "rb") as f:
                    txt = f.read().decode("utf-8", "replace")
                srcs.append(Src(e["path"], txt))
    cp = os.path.join(d, "commit.json")
    if os.path.exists(cp):
        with open(cp) as f:
            date = json.load(f).get("date")
    _repo_cache.clear() if len(_repo_cache) > 64 else None
    _repo_cache[k] = (meta, srcs, date)
    return _repo_cache[k]


def _prog_section(text, name):
    m = re.search(r"^[ \t]*\.program[ \t]+%s[ \t]*$" % re.escape(name), text, re.M)
    if not m:
        return None, None
    n = re.search(r"^[ \t]*\.program[ \t]+\S+", text[m.end():], re.M)
    return m.start(), (m.end() + n.start()) if n else len(text)


def site_values(corpus, site, fsys):
    """f_pio candidates [(Hz, evidence)] for one site under one f_sys."""
    s, kind = site["src"], site["kind"]
    if kind == "freq-default":
        return [(float(fsys), [])]
    vals = [corpus.evaluate(a, s, site["pos"], fsys) for a in site["args"]]
    if kind == "freq":
        if any(v <= 0 for v, _ in vals[0]):
            raise Unresolved("frequency <= 0 (e.g. -1 = `use the system clock` in MicroPython)", "expr")
        return [(float(v), e) for v, e in vals[0]]
    if kind == "int_frac":
        divs = Evaluator.combine(vals[0], vals[1], lambda i, f: (65536 if int(i) == 0 else int(i)) + int(f) / 256)
    else:
        divs = vals[0]
    out = []
    for dv, e in divs:
        if dv < 1:
            raise Unresolved(f"divider {dv} < 1", "expr")
        out.append((fsys / dv, e))
    return out


def fsys_of(corpus, scope, chip):
    """(status, value, evidence): status known | none | ambiguous."""
    hits = fsys_sites(corpus, scope)
    if not hits:
        return "none", None, []
    vals, ev, bad = set(), [], []
    for s, pos, kind, ex in hits:
        w = f"{s.where(pos)}: {s.linetext(pos)}"
        ev.append(w)
        if ex is None:
            bad.append(f"{w} (clock_configure: not resolved)")
            continue
        if ex == "FASTEST":
            if chip == "rp2040":
                vals.add(200_000_000)   # platform_defs.h (rp2040):87
            elif chip == "rp2350":
                vals.add(FSYS_RP2350)
            else:
                bad.append(f"{w} (PICO_USE_FASTEST_SUPPORTED_CLOCK with chip unknown)")
            continue
        try:
            r0 = corpus.evaluate(ex, s, pos, 0)
            r1 = corpus.evaluate(ex, s, pos, 1)
            if sorted(v for v, _ in r0) != sorted(v for v, _ in r1):
                ev[-1] += " (restates the default SYS_CLK_*: not a setting)"
                continue
            for v, e in r0:
                if v <= 0:
                    raise Unresolved(f"f_sys {v} <= 0", "expr")
                vals.add(int(round(v)))
                ev += e
        except Unresolved as u:
            bad.append(f"{w} ({u.why})")
    if not vals and not bad:
        return "none", None, ev
    if bad or len(vals) != 1:
        return "ambiguous", sorted(vals), ev + bad
    return "known", vals.pop(), ev


def analyse(p):
    rep, name = p["rep"], p["name"]
    stem = os.path.basename(rep["path"])[:-4]
    rec = {"key": p["key"], "mc_key": p.get("mc_key"), "name": name, "occurrences": p.get("occurrences", 1),
           "rep": rep, "timing_preserved": p["tier_a"].get("timing_preserved")}
    from pio_census import blob_path
    with open(blob_path(DATA, p["rep_sha256"]), "rb") as f:
        pio_text = f.read().decode("utf-8", "replace")
    meta, host, date = load_repo(rep["repo"], rep["commit"])
    host = [h for h in host if h.path != rep["path"]]
    pio = Src(rep["path"], pio_text, pio=True)
    corpus = Corpus(pio, host)
    rec["fetch"] = {"status": "not fetched" if meta is None else ("tree failed: " + meta["tree_error"])
                    if meta.get("tree_error") else "ok",
                    "files": len(host), "bound_hit": (meta or {}).get("bound_hit")}
    d0 = os.path.dirname(rep["path"])
    d1 = os.path.dirname(d0) if d0 else None
    mention = [h for h in host if corpus.mentions(h, 0, len(h.code), name, stem)]
    scope = [pio] + [h for h in host if h in mention or os.path.dirname(h.path) in (d0, d1) or
                     (h.lang == "build" and os.path.dirname(h.path) in ("", d0, d1))]
    rec["mentioning_files"] = [h.path for h in mention][:20]
    chip, chip_ev = chip_of(pio_text, scope, date)
    rec["arduino"] = any(h.path.endswith(".ino") or (h.lang == "build" and re.search(r"framework\s*=\s*arduino", h.code))
                         for h in scope)
    rec["chip"], rec["chip_evidence"] = chip, chip_ev

    # ---- divider sites
    sites = []
    a, b = _prog_section(pio_text, name)
    if a is not None:
        for m in re.finditer(r"^[ \t]*\.clock_div[ \t]+([^\s;]+)", pio_text[a:b], re.M):
            sites.append(dict(src=pio, pos=a + m.start(), kind="div", args=[m.group(1)], assoc=".clock_div directive"))
    for s in corpus.sites():
        ok, why = corpus.associated(s, name, stem)
        if ok:
            s["assoc"] = why
            sites.append(s)
    rec["sites"] = []
    unresolved, per_fsys = [], {FSYS_RP2040: [], FSYS_RP2350: []}
    for s in sites:
        ent = {"file": s["src"].path, "line": s["src"].line(s["pos"]), "text": s["src"].linetext(s["pos"]),
               "kind": s["kind"], "assoc": s["assoc"]}
        try:
            for fs in per_fsys:
                v = site_values(corpus, s, fs)
                per_fsys[fs].append(v)
            ent["f_pio_at_125MHz"] = sorted({round(x, 3) for x, _ in per_fsys[FSYS_RP2040][-1]})
            ent["f_pio_at_150MHz"] = sorted({round(x, 3) for x, _ in per_fsys[FSYS_RP2350][-1]})
            ent["resolution"] = sorted({e for _, ev in per_fsys[FSYS_RP2040][-1] for e in ev})[:8]
        except Unresolved as u:
            ent["unresolved"] = u.why
            unresolved.append(u)
        rec["sites"].append(ent)

    def finish(group, **kw):
        rec["group"] = group
        rec.update(kw)
        return rec
    if unresolved:
        kind = "unknown-runtime-parameter" if any(u.kind == "runtime" for u in unresolved) else "unknown-expression"
        return finish(kind, reason="; ".join(sorted({u.why for u in unresolved}))[:400])
    if not sites:
        init = []
        sm_init_funcs = {f.name for s in corpus.srcs for f in s.funcs
                         if re.search(r"\bpio_sm_init\s*\(", s.code[f.body:f.end])}
        for s in corpus.srcs:
            for f in s.funcs:
                t = s.code[f.start:f.end]
                if re.search(r"\b%s_program_get_default_config\s*\(" % re.escape(name), t):
                    if re.search(r"\bpio_sm_init\s*\(", t):
                        init.append(f"{s.where(f.start)}: {f.name}()")
                    else:
                        for g in sm_init_funcs:
                            if g != f.name and re.search(r"(?<![\w])%s\s*\(" % re.escape(g), s.code[f.body:f.end]):
                                init.append(f"{s.where(f.start)}: {f.name}() -> {g}() calls pio_sm_init")
                                break
        other = [f"{h.where(m.start())}: {h.linetext(m.start())}" for h in [pio] + mention
                 for m in ANY_CLKDIV.finditer(h.code)][:5]
        if init and not other:
            sites_default = True
            rec["default_div_evidence"] = {"init_functions": init[:4], "rule": "pio_get_default_sm_config() sets "
                                           "clkdiv 1; no clkdiv call in the .pio or in any fetched file naming the "
                                           "program"}
            for fs in per_fsys:
                per_fsys[fs].append([(float(fs), [])])
        elif rec["fetch"]["status"] != "ok":
            return finish("unknown-fetch-failed", reason=rec["fetch"]["status"])
        else:
            return finish("unknown-no-divider-found",
                          reason=("clkdiv text present but not associated with the program: " + " | ".join(other))
                          if other else "no clkdiv call, freq= or .clock_div associated with the program"
                          + (" (fetch bound hit)" if rec["fetch"]["bound_hit"] else ""))
    else:
        sites_default = False
    va = [x for v in per_fsys[FSYS_RP2040] for x, _ in v]
    vb = [x for v in per_fsys[FSYS_RP2350] for x, _ in v]
    indep = sorted({round(x, 6) for x in va}) == sorted({round(x, 6) for x in vb})
    group_default = "default-div-1 (inferred)" if sites_default else None
    if indep:
        fs_vals = sorted({round(x, 6) for x in va})
        rec["f_sys"] = {"status": "not needed (divider computed from a target rate)"}
        return finish(group_default or "known", f_pio=fs_vals, fully_known=len(fs_vals) == 1,
                      classes=rate_class(fs_vals, rec["timing_preserved"]), fit=_fits(fs_vals))
    st, fv, fev = fsys_of(corpus, scope, chip)
    rec["f_sys"] = {"status": st, "value": fv, "evidence": fev[:8]}
    if st == "ambiguous":
        return finish("unknown-sysclk-ambiguous", reason=f"f_sys candidates {fv}; " + " | ".join(fev)[:300])
    if st == "known":
        vals = sorted({round(x, 6) for s in sites or [None] for x, _ in
                       (site_values(corpus, s, fv) if s else [(float(fv), [])])})
        return finish(group_default or "known", f_pio=vals, fully_known=len(vals) == 1,
                      classes=rate_class(vals, rec["timing_preserved"]), fit=_fits(vals))
    a1 = sorted({round(x, 6) for x in va})
    b1 = sorted({round(x, 6) for x in vb})
    out = {"f_pio_if_125MHz": a1, "f_pio_if_150MHz": b1,
           "classes_if_125MHz": rate_class(a1, rec["timing_preserved"]),
           "classes_if_150MHz": rate_class(b1, rec["timing_preserved"])}
    if chip:
        out["classes_chip_default"] = out["classes_if_125MHz" if chip == "rp2040" else "classes_if_150MHz"]
    rec["f_sys"]["assumption"] = "not set in any scope file: evaluated under both SDK defaults"
    return finish((group_default + " + " if group_default else "") + "assumed-default-sysclk", **out)


def _fits(vals):
    out = []
    for f in vals:
        k = kairos_fit(f)
        out.append({"f_pio": f, "kairos_div": k[0] if k else None, "kairos_hz": round(k[1], 3) if k else None,
                    "rel_err": round(k[2], 6) if k else None})
    return out


# ============================================================================================= tables
KNOWN_ROWS = ["meets", "meets-rate, timing changed by translation", "fails-too-fast", "fails-divider",
              "unknown-runtime-parameter"]


def row_of(r, t):
    g = r["group"]
    if g in ("known", "default-div-1 (inferred)"):
        c = r["classes"][t]
        return ("" if g == "known" else "default-div-1: ") + c
    return g


def build_tables(recs, valid, n_pins, n_other):
    lines = []
    tk = [tkey(t) for t in TOLS]

    def table(title, weight):
        lines.append(f"\n{title}")
        rows = collections.OrderedDict()
        for t in tk:
            for r in recs:
                rows.setdefault(row_of(r, t), {x: 0 for x in tk})
                rows[row_of(r, t)][t] += weight(r)
        wp = sum(weight(p) for p in valid if p.get("tier_a", {}).get("category") == "pin limit" and not p["tier_a"].get("ok"))
        wo = sum(weight(p) for p in valid if not p["tier_a"].get("ok") and p["tier_a"].get("category") != "pin limit")
        order = sorted(rows, key=lambda k: (not k.startswith(("meets", "fails")), k.startswith("default"), k))
        tot = {t: 0 for t in tk}
        lines.append(f"  {'bucket':58s}" + "".join(f"{'T=' + t:>10s}" for t in tk))
        for k in order:
            lines.append(f"  {k:58s}" + "".join(f"{rows[k][t]:10d}" for t in tk))
            for t in tk:
                tot[t] += rows[k][t]
        lines.append(f"  {'fails: pins (Tier A pin limit)':58s}" + "".join(f"{wp:10d}" for t in tk))
        lines.append(f"  {'not translated (other Tier A failure)':58s}" + "".join(f"{wo:10d}" for t in tk))
        lines.append(f"  {'TOTAL (valid programs)':58s}" + "".join(f"{tot[t] + wp + wo:10d}" for t in tk))
        return rows
    table("Programs (unique valid programs; columns = rate-error threshold T)", lambda r: 1)
    table("Weighted by occurrences", lambda r: r.get("occurrences", 1))

    # assumed-sysclk group under each assumption
    asm = [r for r in recs if r["group"].endswith("assumed-default-sysclk")]
    lines.append(f"\nassumed-default-sysclk group ({len(asm)} programs; includes "
                 f"{sum(r['group'].startswith('default') for r in asm)} with the inferred default divider 1), "
                 "classified under each f_sys assumption:")
    for lab, key in (("if f_sys = 125 MHz", "classes_if_125MHz"), ("if f_sys = 150 MHz", "classes_if_150MHz"),
                     ("chip-specific default (chip determined)", "classes_chip_default")):
        sub = [r for r in asm if key in r]
        lines.append(f"  {lab} (n={len(sub)}):")
        for t in tk:
            c = collections.Counter(r[key][t] for r in sub)
            lines.append(f"    T={t:5s} " + ", ".join(f"{k}: {v}" for k, v in sorted(c.items())))
    # mc_key level
    lines.append("\nMachine-code dedup level (groups by mc_key; a group is `meets` only if all members are):")
    groups = collections.defaultdict(list)
    vrec = {r["key"]: r for r in recs}
    for p in valid:
        groups[p.get("mc_key") or p["key"]].append(p)
    for t in tk:
        c = collections.Counter()
        for g, mem in groups.items():
            labs = set()
            for p in mem:
                if p["key"] in vrec:
                    labs.add(row_of(vrec[p["key"]], t))
                elif p["tier_a"].get("category") == "pin limit":
                    labs.add("fails: pins")
                else:
                    labs.add("not translated")
            c[labs.pop() if len(labs) == 1 else "mixed"] += 1
        lines.append(f"  T={t:5s} (n={sum(c.values())} groups) " + ", ".join(f"{k}: {v}" for k, v in sorted(c.items())))
    # too-fast histogram
    bins = [45e6, 50e6, 62.5e6, 100e6, 125e6, 133e6, 150e6, 200e6, 1e12]
    for lab, sel, fk, ck in (
            ("known", lambda r: r["group"] == "known", "f_pio", "classes"),
            ("default-div-1 (inferred), f_sys known", lambda r: r["group"] == "default-div-1 (inferred)", "f_pio", "classes"),
            ("assumed-default-sysclk group if 125 MHz", lambda r: r["group"].endswith("assumed-default-sysclk"),
             "f_pio_if_125MHz", "classes_if_125MHz"),
            ("assumed-default-sysclk group if 150 MHz", lambda r: r["group"].endswith("assumed-default-sysclk"),
             "f_pio_if_150MHz", "classes_if_150MHz")):
        h = collections.Counter()
        for r in recs:
            if sel(r) and r[ck][tk[0]] == "fails-too-fast":
                for f in r[fk]:
                    for lo, hi in zip(bins, bins[1:]):
                        if lo < f <= hi:
                            h[f"({lo / 1e6:g}, {hi / 1e6:g}] MHz" if hi < 1e12 else f"> {lo / 1e6:g} MHz"] += 1
        lines.append(f"\nfails-too-fast: f_pio needed ({lab}): " +
                     ", ".join(f"{k}: {v}" for k, v in sorted(h.items(), key=lambda kv: float(kv[0].strip('(>').split(',')[0].split()[0]))))
    return "\n".join(lines)


def analyse_group(progs):
    out = []
    for p in sorted(progs, key=lambda p: p["key"]):
        try:
            out.append(analyse(p))
        except Exception as e:  # noqa: BLE001 - a parser crash is recorded, never hidden
            out.append({"key": p["key"], "mc_key": p.get("mc_key"), "name": p["name"], "rep": p["rep"],
                        "occurrences": p.get("occurrences", 1), "group": "unknown-expression",
                        "reason": f"analysis error: {e!r}"})
    return out


def valid_ok(d):
    return [p for p in d["programs"] if p.get("valid") and p.get("tier_a", {}).get("ok")]


def fetch_stats(progs):
    st = collections.Counter()
    for k in sorted({(p["rep"]["repo"], p["rep"]["commit"]) for p in progs}):
        mp = os.path.join(repo_dir(*k), "fetch.json")
        if not os.path.exists(mp):
            st["repos not fetched"] += 1
            continue
        with open(mp) as f:
            m = json.load(f)
        st["repos"] += 1
        if m.get("tree_error"):
            st["repos: tree fetch failed"] += 1
            continue
        st["repos: tree truncated"] += bool(m.get("tree_truncated"))
        st["repos: bound hit (files)"] += m.get("bound_hit") == "files"
        st["repos: bound hit (bytes)"] += m.get("bound_hit") == "bytes"
        for e in m.get("files", []):
            st["files ok" if e["status"] == "ok" else "files skipped (too large)" if e["status"].startswith("skipped")
               else "files failed"] += 1
            st["bytes"] += e["size"] if e["status"] == "ok" else 0
    return dict(st)


def check_sample(recs, n=30, seed=20270102):
    rng = random.Random(seed)
    return rng.sample(sorted(recs, key=lambda r: r["key"]), n)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fetch", action="store_true", help="download missing host files first (network)")
    ap.add_argument("-j", type=int, default=8, help="parallel fetch workers")
    ap.add_argument("--check", action="store_true", help="print the 30-program hand-check sample")
    ap.add_argument("--only", help="analyse one program key and print its record")
    ap.add_argument("--workers", type=int, default=min(32, os.cpu_count() or 1), help="analysis processes")
    a = ap.parse_args(argv)
    t0 = time.time()
    d, src = load_results()
    progs = valid_ok(d)
    if a.fetch:
        do_fetch(progs, a.j)
    if a.only:
        print(json.dumps(analyse(next(p for p in progs if p["key"] == a.only)), indent=1, default=str))
        return
    by = collections.defaultdict(list)
    for p in progs:
        by[(p["rep"]["repo"], p["rep"]["commit"])].append(p)
    jobs = sorted((sorted(g, key=lambda p: p["key"])[i:i + 25] for g in by.values() for i in range(0, len(g), 25)),
                  key=lambda g: -len(g))
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(a.workers) as ex:
        recs = [r for grp in ex.map(analyse_group, jobs) for r in grp]
    valid = [p for p in d["programs"] if p.get("valid")]
    npins = sum(1 for p in valid if not p["tier_a"].get("ok") and p["tier_a"].get("category") == "pin limit")
    nother = sum(1 for p in valid if not p["tier_a"].get("ok")) - npins
    table = build_tables(recs, valid, npins, nother)
    fst = fetch_stats(progs)
    summary = {
        "results_source": src, "f_kairos_hz": F_K, "kairos_div_max": KDIV_MAX, "thresholds": [tkey(t) for t in TOLS],
        "valid_programs": len(valid), "translated_programs": len(recs), "fails_pins": npins,
        "not_translated_other": nother,
        "groups": dict(collections.Counter(r["group"] for r in recs)),
        "fully_known_f_pio": sum(1 for r in recs if r["group"] == "known" and r.get("fully_known")),
        "assumed_sysclk_arduino": sum(1 for r in recs if r["group"].endswith("assumed-default-sysclk") and r.get("arduino")),
        "assumed_sysclk_chip": dict(collections.Counter(str(r.get("chip")) for r in recs
                                                        if r["group"].endswith("assumed-default-sysclk"))),
        "fetch": fst, "table": table, "runtime_s": None,
    }
    # structured counts for the write-up renderer: bucket -> count per rate-error threshold (unique programs)
    summary["buckets"] = {tkey(tl): dict(collections.Counter(row_of(r, tkey(tl)) for r in recs)) for tl in TOLS}
    summary["runtime_s"] = round(time.time() - t0, 1)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT + ".part", "w") as f:
        json.dump({"summary": summary, "programs": sorted(recs, key=lambda r: r["key"])}, f, indent=0, default=str)
    os.replace(OUT + ".part", OUT)
    print(f"results: {src}")
    print(f"translated programs: {len(recs)}; groups: {summary['groups']}")
    print(f"fully known f_pio (single value, f_sys known or not needed): {summary['fully_known_f_pio']}")
    print(table)
    print(f"\nfetch: {fst}")
    if a.check:
        print("\nhand-check sample (seed 20270102):")
        for r in check_sample(recs):
            print(json.dumps({k: r.get(k) for k in ("key", "name", "rep", "group", "f_pio", "f_sys", "sites",
                                                    "reason", "default_div_evidence", "f_pio_if_125MHz")},
                             default=str))
    print(f"runtime {summary['runtime_s']} s -> {os.path.relpath(OUT, ROOT)}")


if __name__ == "__main__":
    main()
