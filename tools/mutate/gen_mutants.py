#!/usr/bin/env python3
"""Deterministic source-level mutant generator for the Kairos RTL (src/kairos_*.v, src/project.v).

Why source level and not Yosys `mutate`: the cocotb suites read internal registers by hierarchical name
(engine unit, lockstep), run the latch imem in simulation, and compile `ifdef SYNTHESIS` away. A Yosys-written
netlist would change all of that. A source edit keeps every test bench working unchanged and each mutant is a
one-token (or one-statement) diff a reader can check.

Operators (class names used in mutants.json / docs/mutation.md):
  eq_ne      == <-> !=
  rel        < -> <=,  <= -> <,  > -> >=,  >= -> >      (comparison <= only, never non-blocking assignment)
  arith      binary + <-> -
  logic      binary & <-> |,  && <-> ||,  ^ -> |
  shift      << <-> >>
  unary_rm   remove a unary ~ or !
  const      sized literal +1 / -1 (1-bit literals flip)
  cond_neg   if (c)  ->  if (!(c))
  mux_swap   c ? a : b  ->  c ? b : a
  stuck0/1   continuous assignment (assign x = ..., wire x = ...) -> all zeros / all ones
  drop       delete one procedural assignment (x <= e;  x = e;)  -> ;

Never mutated: the async reset test `if (!rst_n)` (inverting it is not synthesizable and kills trivially), comments, port/parameter headers, `parameter` defaults, anything inside [..] (widths, indices,
part selects), for-loop headers, `_unused` sinks, and the `ifdef SYNTHESIS branch (never simulated; the
`else branch is what every simulation runs). src/kairos_isa.vh is generated from isa/isa.yaml and not mutated.

Output is fully determined by the source files: mutants are sorted by (file, offset, class, replacement) and
numbered from 0. The sha256 of every mutated file is stored, so the runner refuses a stale list.

  python tools/mutate/gen_mutants.py                 # writes mutation/mutants.json
  python tools/mutate/gen_mutants.py --stats         # print counts only
"""
import argparse
import hashlib
import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
FILES = ["src/kairos_core.v", "src/kairos_engine.v", "src/kairos_imem.v", "src/kairos_line.v",
         "src/kairos_loader.v", "src/project.v"]

DECL_KW = {"wire", "reg", "input", "output", "inout", "integer", "genvar", "localparam", "parameter"}
KEYWORDS = DECL_KW | {"module", "endmodule", "assign", "always", "begin", "end", "if", "else", "case",
                      "endcase", "default", "for", "function", "endfunction", "generate", "endgenerate",
                      "posedge", "negedge", "or", "signed"}

TOKEN_RE = re.compile(r"""
    (?P<num>\d*'[sS]?[bBdDhHoO][0-9a-fA-FxXzZ_]+ | \d+)
  | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<op><<<|>>>|===|!==|==|!=|<=|>=|&&|\|\||<<|>>|~&|~\||~\^|\^~|\+:|-:|\*\*|[-+*/%&|^~!<>=?:;,.#@(){}\[\]])
  | (?P<ws>\s+)
  | (?P<other>.)
""", re.X)


def blank_comments(text):
    """Comments and strings -> spaces (offsets and newlines preserved)."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif text[i] == '"':
            j = text.find('"', i + 1)
            j = n if j < 0 else j + 1
            for k in range(i, j):
                out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def blank_directives(code):
    """`ifdef SYNTHESIS .. `else (or `endif) -> spaces; every other directive line -> spaces."""
    lines = code.split("\n")
    skip = False
    for li, line in enumerate(lines):
        s = line.strip()
        if s.startswith("`ifdef SYNTHESIS"):
            skip = True
            lines[li] = " " * len(line)
            continue
        if skip and (s.startswith("`else") or s.startswith("`endif")):
            skip = False
            lines[li] = " " * len(line)
            continue
        if skip or s.startswith("`"):
            lines[li] = " " * len(line)
    return "\n".join(lines)


class Tok:
    __slots__ = ("kind", "text", "start", "end", "paren", "brack", "brace", "excl", "rexcl")

    def __init__(self, kind, text, start, end):
        self.kind, self.text, self.start, self.end = kind, text, start, end
        self.paren = self.brack = self.brace = 0
        self.excl = False     # no token-level mutation here
        self.rexcl = False    # excluded region (header, parameter, for header, sink): no mutation at all


def tokenize(code):
    toks = []
    for m in TOKEN_RE.finditer(code):
        kind = m.lastgroup
        if kind == "ws":
            continue
        toks.append(Tok(kind, m.group(), m.start(), m.end()))
    # depths (the depth a token sits at; an opener sits at the outer depth)
    p = b = c = 0
    for t in toks:
        if t.text in (")",):
            p -= 1
        if t.text == "]":
            b -= 1
        if t.text == "}":
            c -= 1
        t.paren, t.brack, t.brace = p, b, c
        if t.text == "(":
            p += 1
        if t.text == "[":
            b += 1
        if t.text == "{":
            c += 1
    return toks


def match_forward(toks, i, open_, close):
    d = 0
    for j in range(i, len(toks)):
        if toks[j].text == open_:
            d += 1
        elif toks[j].text == close:
            d -= 1
            if d == 0:
                return j
    raise ValueError("unbalanced")


def statements(toks):
    """Yield (first, last) token index ranges of ';'-terminated statements at paren depth 0, splitting also at
    begin/end/else/endcase and case labels so that `if (..) x <= y;` gives the statement `x <= y;`."""
    start = 0
    for i, t in enumerate(toks):
        if t.paren == 0 and t.brace == 0 and t.brack == 0:
            if t.text in ("begin", "end", "else", "endcase", "endfunction", "endgenerate", "generate",
                          "endmodule"):
                start = i + 1
            elif t.text == ";":
                yield start, i
                start = i + 1


def mark_exclusions(toks):
    n = len(toks)
    # module header: from `module` to the first ';' at paren depth 0
    i = 0
    while i < n:
        if toks[i].text == "module":
            j = i
            while not (toks[j].text == ";" and toks[j].paren == 0):
                j += 1
            for k in range(i, j + 1):
                toks[k].excl = toks[k].rexcl = True
            i = j
        i += 1
    for i, t in enumerate(toks):
        if t.brack > 0 or t.text in ("[", "]"):
            t.excl = True
        if t.text == "for" and i + 1 < n and toks[i + 1].text == "(":
            j = match_forward(toks, i + 1, "(", ")")
            for k in range(i, j + 1):
                toks[k].excl = toks[k].rexcl = True
    # statements: `parameter`, declarations without '=', `_unused` sinks, function/task headers
    for a, b in statements(toks):
        texts = [toks[k].text for k in range(a, b + 1)]
        has_assign = any(toks[k].text == "=" and toks[k].paren == 0 for k in range(a, b + 1))
        if "parameter" in texts or "_unused" in texts or "function" in texts:
            ex = True
        elif texts and texts[0] in DECL_KW and not has_assign:
            ex = True
        elif texts and texts[0] in ("reg", "wire", "integer") and has_assign and texts[0] == "reg":
            ex = True
        else:
            ex = False
        if ex:
            for k in range(a, b + 1):
                toks[k].excl = toks[k].rexcl = True


def is_operand_end(t):
    return t.kind in ("id", "num") and t.text not in KEYWORDS or t.text in (")", "]", "}")


class Gen:
    def __init__(self, path, text):
        self.path = path
        self.text = text
        code = blank_directives(blank_comments(text))
        self.toks = tokenize(code)
        mark_exclusions(self.toks)
        self.out = []
        self.decl_width = self._decl_widths(code)

    def add(self, cls, start, end, repl, note=""):
        orig = self.text[start:end]
        if orig == repl:
            return
        line = self.text.count("\n", 0, start) + 1
        self.out.append({"file": self.path, "start": start, "end": end, "orig": orig, "repl": repl,
                         "class": cls, "line": line, "note": note})

    def _decl_widths(self, code):
        w = {}
        for m in re.finditer(r"\b(?:output\s+wire|output\s+reg|output|wire|reg)\s*(?:signed\s*)?"
                             r"(\[[^\]]+\])?\s*([A-Za-z_][A-Za-z0-9_]*)", code):
            rng, name = m.group(1), m.group(2)
            if name in KEYWORDS:
                continue
            if rng:
                msb, lsb = rng[1:-1].split(":", 1)
                w[name] = f"(({msb.strip()})-({lsb.strip()})+1)"
            else:
                w[name] = "1"
        return w

    # ------------------------------------------------------------------ assignments
    def assignments(self):
        """(kind, lhs_first, op_idx, rhs_last, lhs_name) for every assignment at depth 0."""
        toks = self.toks
        res = []
        for a, b in statements(toks):
            ops = [k for k in range(a, b + 1)
                   if toks[k].paren == 0 and toks[k].brace == 0 and toks[k].brack == 0
                   and toks[k].text in ("=", "<=")]
            if not ops:
                continue
            k = ops[0]
            # statement may start with a case label `X:` ... find the last ':' at depth 0 before the op
            first = a
            for q in range(a, k):
                if toks[q].text == ":" and toks[q].paren == 0 and toks[q].brack == 0 and toks[q].brace == 0:
                    first = q + 1
            words = [toks[q].text for q in range(first, k)]
            if not words:
                continue
            # `always @(..) if (c) x <= y;` : strip the headers before the lhs
            while first < k and toks[first].text in ("always", "if", "@"):
                q = first + 1
                if q < k and toks[q].text == "@":
                    q += 1
                if q < k and toks[q].text == "(":
                    q = match_forward(toks, q, "(", ")") + 1
                first = q
            words = [toks[q].text for q in range(first, k)]
            if not words:
                continue
            if len(words) > 1 and words[1] in DECL_KW and words[0] not in KEYWORDS:   # `begin : g_label wire ..`
                first += 1
                words = words[1:]
            if "assign" in words:          # `begin : g_label assign ...` inside generate loops
                first += words.index("assign")
                words = words[words.index("assign"):]
            if words and words[0] == "assign":
                kind = "cont"
                lhs = words[1]
            elif words and words[0] in ("wire",):
                kind = "cont"
                lhs = words[-1]
            elif words and words[0] in DECL_KW:
                kind = "decl"
                lhs = words[-1]
            else:
                kind = "proc"
                lhs = words[0] if words else ""
            res.append((kind, first, k, b - 1, lhs, words))
        return res

    def gen(self):
        toks = self.toks
        n = len(toks)
        # ------------------------------------------------------------ token operators
        for i, t in enumerate(toks):
            if t.excl:
                continue
            prev = toks[i - 1] if i else None
            binary = prev is not None and is_operand_end(prev)
            s = t.text
            if s == "==":
                self.add("eq_ne", t.start, t.end, "!=")
            elif s == "!=":
                self.add("eq_ne", t.start, t.end, "==")
            elif s == "<" and binary:
                self.add("rel", t.start, t.end, "<=")
            elif s == ">" and binary:
                self.add("rel", t.start, t.end, ">=")
            elif s == ">=":
                self.add("rel", t.start, t.end, ">")
            elif s == "<=" and self._is_compare(i):
                self.add("rel", t.start, t.end, "<")
            elif s in ("+", "-") and binary:
                self.add("arith", t.start, t.end, "-" if s == "+" else "+")
            elif s == "&" and binary:
                self.add("logic", t.start, t.end, "|")
            elif s == "|" and binary:
                self.add("logic", t.start, t.end, "&")
            elif s == "^" and binary:
                self.add("logic", t.start, t.end, "|")
            elif s == "&&":
                self.add("logic", t.start, t.end, "||")
            elif s == "||":
                self.add("logic", t.start, t.end, "&&")
            elif s == "<<":
                self.add("shift", t.start, t.end, ">>")
            elif s == ">>":
                self.add("shift", t.start, t.end, "<<")
            elif s in ("~", "!") and not binary:
                if i + 1 < n and toks[i + 1].text == "rst_n":
                    continue      # async reset polarity: not synthesizable, trivially killed
                self.add("unary_rm", t.start, t.end, "")
            elif t.kind == "num" and "'" in s:
                self._const(t)
            elif s == "if" and i + 1 < n and toks[i + 1].text == "(":
                j = match_forward(toks, i + 1, "(", ")")
                a, b = toks[i + 1].end, toks[j].start
                if self.text[a:b].strip() == "!rst_n":
                    continue      # async reset polarity (see unary_rm)
                self.add("cond_neg", a, b, "!(" + self.text[a:b] + ")")
            elif s == "?":
                self._mux(i)
        # ------------------------------------------------------------ statement operators
        for kind, first, k, last, lhs, words in self.assignments():
            if any(toks[q].rexcl for q in range(first, last + 2)):
                continue
            rhs_a, rhs_b = toks[k + 1].start, toks[last].end
            if kind == "cont":
                w = self.decl_width.get(lhs, None)
                if words and words[0] == "wire":
                    m = re.match(r"wire\s*(?:signed\s*)?\[([^\]:]+):([^\]]+)\]", self.text[toks[first].start:toks[k].start])
                    w = f"(({m.group(1).strip()})-({m.group(2).strip()})+1)" if m else "1"
                if words[0] == "assign" and "[" in words:      # bit/part select lhs: treat as 1 bit
                    w = "1"
                if w is None:
                    continue
                ones = "1'b1" if w == "1" else "{" + w + "{1'b1}}"
                zero = "1'b0" if w == "1" else "{" + w + "{1'b0}}"
                self.add("stuck0", rhs_a, rhs_b, " " + zero, f"{lhs}")
                self.add("stuck1", rhs_a, rhs_b, " " + ones, f"{lhs}")
            elif kind == "proc":
                self.add("drop", toks[first].start, toks[last + 1].end, ";", f"{lhs}")
        return self.out

    def _is_compare(self, i):
        toks = self.toks
        t = toks[i]
        if t.paren > 0 or t.brace > 0:
            return True
        # depth 0: an NBA unless an '=' / '<=' / '?' already appeared at depth 0 in this statement
        j = i - 1
        while j >= 0:
            u = toks[j]
            if u.paren == 0 and u.brace == 0 and u.brack == 0:
                if u.text in (";", "begin", "end", "else") or (u.text == ")" ) or u.text == ":":
                    # ')' closing an if-header / ':' closing a case label: statement starts here
                    if u.text in (")",) and not self._closes_header(j):
                        j -= 1
                        continue
                    break
                if u.text in ("=", "<=", "?"):
                    return True
            j -= 1
        return False

    def _closes_header(self, j):
        """True if toks[j] == ')' closes `if (`, `case (`, `always @(`."""
        toks = self.toks
        d = 0
        for q in range(j, -1, -1):
            if toks[q].text == ")":
                d += 1
            elif toks[q].text == "(":
                d -= 1
                if d == 0:
                    return q > 0 and toks[q - 1].text in ("if", "case", "@", "for")
        return False

    def _const(self, t):
        m = re.match(r"(\d*)'([sS]?)([bBdDhHoO])([0-9a-fA-F_]+)$", t.text)
        if not m:
            return
        width = int(m.group(1)) if m.group(1) else 32
        base = {"b": 2, "d": 10, "h": 16, "o": 8}[m.group(3).lower()]
        val = int(m.group(4).replace("_", ""), base)
        top = (1 << width) - 1
        cands = []
        if width == 1:
            cands = [1 - val]
        else:
            if val < top:
                cands.append(val + 1)
            if val > 0:
                cands.append(val - 1)
        digits = {2: "b", 8: "o", 10: "d", 16: "X"}[base]
        for v in cands:
            self.add("const", t.start, t.end, f"{m.group(1)}'{m.group(2)}{m.group(3)}{format(v, digits)}")

    def _mux(self, i):
        toks = self.toks
        t = toks[i]
        depth = (t.paren, t.brace, t.brack)

        def same(u):
            return (u.paren, u.brace, u.brack) == depth
        # true arm: up to the matching ':' at the same depth
        nest = 0
        j = i + 1
        while j < len(toks):
            u = toks[j]
            if same(u) and u.text == "?":
                nest += 1
            elif same(u) and u.text == ":":
                if nest == 0:
                    break
                nest -= 1
            j += 1
        colon = j
        # false arm: to the end of the enclosing expression (right associative)
        j = colon + 1
        while j < len(toks):
            u = toks[j]
            if (u.paren, u.brace, u.brack) < depth or (u.paren < depth[0] or u.brace < depth[1]):
                break
            if same(u) and u.text in (";", ","):
                break
            if u.text in (")", "}", "]") and (u.paren, u.brace, u.brack) != depth and (
                    u.paren <= depth[0] and u.brace <= depth[1]):
                break
            j += 1
        end = j - 1
        if any(toks[q].rexcl for q in range(i, end + 1)):
            return
        a_s, a_e = toks[i + 1].start, toks[colon - 1].end
        b_s, b_e = toks[colon + 1].start, toks[end].end
        a, b = self.text[a_s:a_e], self.text[b_s:b_e]
        self.add("mux_swap", a_s, b_e, f"{b} : {a}" if "?" not in b else f"({b}) : {a}")


def generate():
    muts = []
    hashes = {}
    for f in FILES:
        text = (REPO / f).read_text()
        hashes[f] = hashlib.sha256(text.encode()).hexdigest()
        muts.extend(Gen(f, text).gen())
    # dedupe identical edits, deterministic order
    seen = set()
    uniq = []
    for m in sorted(muts, key=lambda m: (FILES.index(m["file"]), m["start"], m["end"], m["class"], m["repl"])):
        key = (m["file"], m["start"], m["end"], m["repl"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(m)
    for i, m in enumerate(uniq):
        m["id"] = i
    return {"generator": "tools/mutate/gen_mutants.py", "files": hashes, "mutants": uniq}


def apply(text, m):
    assert text[m["start"]:m["end"]] == m["orig"], m
    return text[:m["start"]] + m["repl"] + text[m["end"]:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "mutation" / "mutants.json"))
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--show", type=int, nargs="*", help="print these mutants as diffs")
    args = ap.parse_args()
    data = generate()
    from collections import Counter
    byf = Counter(m["file"] for m in data["mutants"])
    byc = Counter(m["class"] for m in data["mutants"])
    print(f"{len(data['mutants'])} mutants", file=sys.stderr)
    for k, v in byf.items():
        print(f"  {k:24s} {v}", file=sys.stderr)
    for k, v in sorted(byc.items()):
        print(f"  {k:10s} {v}", file=sys.stderr)
    if args.show is not None:
        for i in args.show:
            m = data["mutants"][i]
            line = (REPO / m["file"]).read_text().split("\n")[m["line"] - 1]
            print(f"#{i} {m['file']}:{m['line']} {m['class']}: {m['orig']!r} -> {m['repl']!r}\n    {line.strip()}")
        return
    if not args.stats:
        pathlib.Path(args.out).write_text(json.dumps(data, indent=1) + "\n")
        print(f"wrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
