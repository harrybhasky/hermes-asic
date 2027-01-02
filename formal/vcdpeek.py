#!/usr/bin/env python3
"""Print selected signals of an sby trace.vcd per time step: vcdpeek.py trace.vcd sig1 sig2 ...
A signal name matches if the VCD name (scope.path.name) ends with it. Values are printed in hex."""
import sys


def parse(path):
    ids, scope, vals, times = {}, [], {}, []
    cur = None
    with open(path) as f:
        toks = f.read().split()
    i = 0
    while i < len(toks):
        t = toks[i]
        if t == "$scope":
            scope.append(toks[i + 2]); i += 4; continue
        if t == "$upscope":
            scope.pop(); i += 2; continue
        if t == "$var":
            w, ident, name = int(toks[i + 2]), toks[i + 3], toks[i + 4]
            j = i + 5
            while toks[j] != "$end":
                j += 1
            ids.setdefault(ident, []).append((".".join(scope + [name]), w))
            i = j + 1; continue
        if t.startswith("#"):
            cur = int(t[1:]); times.append(cur); vals[cur] = {}; i += 1; continue
        if cur is not None:
            if t[0] in "bB":
                vals[cur][toks[i + 1]] = t[1:]; i += 2; continue
            if t[0] in "01xXzZ":
                vals[cur][t[1:]] = t[0]; i += 1; continue
        i += 1
    return ids, vals, times


def main():
    path, want = sys.argv[1], sys.argv[2:]
    ids, vals, times = parse(path)
    sel = []
    for w in want:
        for ident, names in ids.items():
            for n, width in names:
                if n == w or n.endswith("." + w):
                    sel.append((w, ident)); break
            else:
                continue
            break
    state = {}
    for t in times:
        state.update(vals[t])
        row = []
        for w, ident in sel:
            v = state.get(ident, "?")
            try:
                v = hex(int(v, 2))
            except ValueError:
                pass
            row.append(f"{w}={v}")
        print(f"#{t}: " + " ".join(row))


if __name__ == "__main__":
    main()
