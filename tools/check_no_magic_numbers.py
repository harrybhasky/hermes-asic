#!/usr/bin/env python3
"""Fail if RTL hard-codes an ISA encoding instead of using the constants generated into src/kairos_isa.vh.

    python tools/check_no_magic_numbers.py                 # scans src/*.v, exit 1 on findings
    python tools/check_no_magic_numbers.py a.v b.v         # scan given files

isa/isa.yaml is the only place an opcode number, enum value or field position may be written down.
RTL must decode with KOP_*, KE_* and KF_*/KC_* (and the encoding-permutation test, tests/test_isa_shuffle.py,
re-encodes the ISA to prove it). This lint catches the common ways a literal slips in anyway.

Heuristic
---------
1. Instruction words are identifiers that the RTL slices with a KF_* constant somewhere (`ins[KF_..]`);
   configuration words are identifiers sliced with a KC_* constant.
2. Encoded signals are identifiers assigned (wire/reg declaration, `assign`, `=`, `<=`) from an expression
   that slices an instruction word with the KF_ constant of the opcode or of an enum-typed operand field
   (field list read from the generated tools/kairos/isa_tables.py). Plain copies (`a = b;`, `a <= b;`,
   a part-select keeps only the "encoded" property) and named port connections (`.port(sig)`) propagate them,
   with names treated globally across all scanned files.
3. Reported:
   - COMPARE  an encoded signal or a direct enum/opcode slice compared (== != === !== < > >=) with a
              numeric literal, either side;
   - CASE     a numeric literal used as a case item of `case/casez/casex (<encoded signal or slice>)`;
   - SLICE    an instruction or configuration word sliced with numeric bit positions (`ins[31:27]`,
              `cfg0[4]`): a hard-coded field position;
   - WORD     an instruction word compared with a numeric literal (a whole hard-coded encoding).
   A line containing `isa-ok` (in a comment, with a reason) is exempt.

Limits (what it does NOT catch)
-------------------------------
- Taint does not flow through arithmetic, concatenation, functions, tasks, generate loops, arrays, or
  hierarchical references; only through plain copies and `.port(sig)` connections. Port connections by
  position are not followed. Names are global, so an unrelated signal with the same name as a tainted
  one is also checked (false positives are possible, false negatives more likely).
- Non-enum operand fields (counts, immediates, idx, the 1-bit alu `dst`, wait `pol`/`to`, push/pull
  flags) are not checked against literals: their meanings (`0 encodes 32`, `0 = X, 1 = Y`) live only in
  isa.yaml doc strings, so there is no constant to use instead. Those encodings are also not permuted.
- Field *widths* are not checked (`wire [4:0] op` is accepted); the permutation test keeps widths.
- Encodings that are not instruction fields (the MOV STATUS bit order, the CFG LINE value split into
  12-bit parts) are outside the ISA file today and are not checked.
- Literals hidden behind a local `localparam FOO = 5'd3` and then compared via FOO are not caught.
- Regex based, no preprocessor: `define macros and `ifdef branches are scanned as plain text.
The behavioural backstop is tests/test_isa_shuffle.py, which recompiles the RTL against permuted headers.
"""
import argparse
import importlib.util
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

LIT = r"(?:\d+\s*'\s*[sS]?[bodhBODH]\s*[0-9a-fA-F_xXzZ?]+|'\s*[sS]?[bodhBODH]\s*[0-9a-fA-F_xXzZ?]+|\b\d+\b)"
ID = r"[A-Za-z_][A-Za-z0-9_$]*"
CMP = r"(?:===|!==|==|!=|>=|<(?!=)|>)"
SEL = r"(?:\s*\[[^\[\]]*\])?"          # optional part-select


def load_spec(root):
    path = pathlib.Path(root) / "tools" / "kairos" / "isa_tables.py"
    spec = importlib.util.spec_from_file_location("_isa_tables", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SPEC


def encoded_field_prefixes(spec):
    """KF_ prefixes whose slices carry an opcode or an enum value."""
    out = {"KF_OPCODE"}
    for iname, ins in spec["instructions"].items():
        for fname, f in ins["fields"].items():
            if "enum" in f:
                out.add(f"KF_{iname.upper()}_{fname.upper()}")
    return out


def strip_comments(text):
    """Blank out comments and string contents, keeping line structure."""
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', blank, text, flags=re.S)


def scan(files, spec):
    enc_prefixes = encoded_field_prefixes(spec)
    enc_slice = r"%s\s*\[\s*(?:%s)_(?:MSB|LSB)\b[^\]]*\]" % (ID, "|".join(sorted(enc_prefixes)))
    sources = {}
    for f in files:
        raw = pathlib.Path(f).read_text()
        sources[f] = (raw.splitlines(), strip_comments(raw))

    words, cfgwords, encoded = set(), set(), set()
    for _, code in sources.values():
        words |= set(re.findall(r"(%s)\s*\[\s*KF_" % ID, code))
        cfgwords |= set(re.findall(r"(%s)\s*\[\s*KC_" % ID, code))

    assign_re = re.compile(r"(?:\bassign\s+|\b(?:wire|reg|logic)\b(?:\s+signed)?\s*(?:\[[^\]]*\]\s*)?)?"
                           r"\b(%s)\s*(?:\[[^\]]*\]\s*)?(?:<=|=)(?!=)\s*([^;]*);" % ID)
    copies = []    # (dst, src) plain copies / port connections
    for _, code in sources.values():
        for m in assign_re.finditer(code):
            dst, rhs = m.group(1), m.group(2)
            if re.search(enc_slice, rhs):
                encoded.add(dst)
            c = re.fullmatch(r"\s*(%s)(%s)\s*" % (ID, SEL), rhs)
            if c:
                copies.append((dst, c.group(1), bool(c.group(2).strip())))
        for m in re.finditer(r"\.(%s)\s*\(\s*(%s)(%s)\s*\)" % (ID, ID, SEL), code):
            copies.append((m.group(1), m.group(2), bool(m.group(3).strip())))
    changed = True
    while changed:
        changed = False
        for dst, src, sliced in copies:
            # a part-select of an encoded field is still encoded; a part-select of a word is a field, not a word
            for s in ((encoded,) if sliced else (encoded, words, cfgwords)):
                if src in s and dst not in s:
                    s.add(dst)
                    changed = True

    findings = []

    def add(f, code, pos, kind, why):
        ln = code.count("\n", 0, pos) + 1
        raw = sources[f][0][ln - 1]
        if "isa-ok" in raw:
            return
        findings.append((f, ln, kind, why, raw.strip()))

    enc_expr = r"(?:%s|\b(?:%s)\b%s)" % (enc_slice, "|".join(sorted(encoded)) or "(?!x)x", SEL)
    word_expr = r"\b(?:%s)\b" % ("|".join(sorted(words)) or "(?!x)x")
    any_word = r"\b(?:%s)\b" % ("|".join(sorted(words | cfgwords)) or "(?!x)x")
    for f, (_, code) in sources.items():
        for m in re.finditer(r"(%s)\s*%s\s*(%s)" % (enc_expr, CMP, LIT), code):
            add(f, code, m.start(), "COMPARE", f"encoded field {m.group(1).strip()} compared with literal {m.group(2)}")
        for m in re.finditer(r"(%s)\s*%s\s*(%s)" % (LIT, CMP, enc_expr), code):
            add(f, code, m.start(), "COMPARE", f"literal {m.group(1)} compared with encoded field {m.group(2).strip()}")
        for m in re.finditer(r"(%s)(?!\s*\[)\s*%s\s*(%s)" % (word_expr, CMP, LIT), code):
            add(f, code, m.start(), "WORD", f"instruction word {m.group(1)} compared with literal {m.group(2)}")
        for m in re.finditer(r"(%s)\s*\[\s*(\d+)\s*(?::\s*(\d+)\s*)?\]" % any_word, code):
            add(f, code, m.start(), "SLICE",
                f"{m.group(1)} sliced at fixed bit position(s) {m.group(0)[len(m.group(1)):].strip()}")
        for m in re.finditer(r"\bcase[zx]?\s*\(\s*(%s)\s*\)" % enc_expr, code):
            body_start, depth, pos = m.end(), 1, m.end()
            tok = re.compile(r"\bcase[zx]?\b|\bendcase\b")
            while depth:
                t = tok.search(code, pos)
                if not t:
                    break
                depth += -1 if t.group(0) == "endcase" else 1
                pos = t.end()
            body = code[body_start:pos]
            # case items at the start of a statement: literal [, literal]* :
            for it in re.finditer(r"(?:^|;|\bend\b|\bbegin\b)\s*((?:%s)(?:\s*,\s*(?:%s|%s))*)\s*:(?!:)" % (LIT, LIT, ID),
                                  body, flags=re.M):
                add(f, code, body_start + it.start(1), "CASE",
                    f"literal case item {it.group(1).strip()} for encoded field {m.group(1).strip()}")
    return sorted(set(findings))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    root = pathlib.Path(a.root)
    files = a.files or sorted(str(p) for p in (root / "src").glob("*.v"))
    findings = scan(files, load_spec(root))
    for f, ln, kind, why, raw in findings:
        print(f"{f}:{ln}: {kind}: {why}\n    {raw}")
    print(f"check_no_magic_numbers: {len(files)} file(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
