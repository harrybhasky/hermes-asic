#!/usr/bin/env python3
"""Write a randomly re-encoded copy of isa/isa.yaml (encoding-permutation test of the single-source claim).

Every encoding choice that isa.yaml makes is redrawn from a seeded RNG while every *meaning* is kept:

  opcodes     new distinct opcode numbers, drawn from 0-15 or from the whole opcode field (--opcodes full)
  enums       every enum gets new distinct values that still fit the narrowest field that carries it
              (enums carried by no field, e.g. enc_mode, keep their natural width)
  status      MOV STATUS bits get new distinct positions below the ALU immediate width
  fields      operand fields of each instruction move to new non-overlapping positions inside the operand
              area, each keeping its width (--fields)
  header      opcode/side_en/side/delay are reordered inside the header area, keeping widths (--header)
  config      engine configuration fields move inside their 32-bit word, keeping widths (--config)

If the generated RTL, assembler, model and tests still pass on the result, nothing in them depends on the
original numbering. The result is checked with tools/gen_isa.py's own validate().

    python tools/isa_shuffle.py --seed 3 -o /tmp/isa.yaml                 # opcodes + enums only
    python tools/isa_shuffle.py --seed 3 --all -o /tmp/isa.yaml           # everything
    python tools/isa_shuffle.py --seed 3 --all --in-place --root /tmp/copy  # rewrite a copy of the repo
"""
import argparse
import copy
import importlib.util
import pathlib
import random
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent


def _load_gen(tools_dir=HERE):
    spec = importlib.util.spec_from_file_location("_kairos_gen_isa", pathlib.Path(tools_dir) / "gen_isa.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _width(f):
    return f["msb"] - f["lsb"] + 1


def _derange(rng, pool, n, old):
    """Pick n distinct values from pool, preferring a draw that differs from `old` (a list) somewhere."""
    for _ in range(100):
        new = rng.sample(pool, n)
        if new != old:
            return new
    return new        # only possible when there is a single legal assignment


def _place(rng, fields, lo, hi, old):
    """Return {name: (msb, lsb)} placing fields (name -> width) without overlap inside bits [hi:lo]."""
    names = list(fields)
    total = sum(fields.values())
    span = hi - lo + 1
    assert total <= span, "fields do not fit"
    for _ in range(100):
        order = names[:]
        rng.shuffle(order)
        slack = span - total
        # random split of the slack into len(order)+1 gaps
        cuts = sorted(rng.randint(0, slack) for _ in order)
        gaps = [b - a for a, b in zip([0] + cuts, cuts + [slack])]
        pos, out = lo, {}
        for name, gap in zip(order, gaps):
            pos += gap
            out[name] = (pos + fields[name] - 1, pos)
            pos += fields[name]
        if out != old or len(names) == 0:
            return out
    return out


def shuffle(spec, seed, opcodes="nibble", fields=False, header=False, config=False):
    """Return a re-encoded deep copy of `spec` (a parsed isa.yaml)."""
    rng = random.Random(seed)
    s = copy.deepcopy(spec)
    hdr = s["header"]
    ins = s["instructions"]

    # --- header layout (done first: the opcode width decides the opcode pool)
    if header:
        widths = {k: _width(f) for k, f in hdr.items()}
        old = {k: (f["msb"], f["lsb"]) for k, f in hdr.items()}
        # the header must stay contiguous (validate() requires it to cover [31:operand_bits])
        for _ in range(100):
            order = list(widths)
            rng.shuffle(order)
            pos, new = s["operand_bits"], {}
            for k in order:
                new[k] = (pos + widths[k] - 1, pos)
                pos += widths[k]
            if new != old:
                break
        for k, (msb, lsb) in new.items():
            hdr[k]["msb"], hdr[k]["lsb"] = msb, lsb

    # --- opcodes
    opw = _width(hdr["opcode"])
    pool = list(range(1 << opw)) if opcodes == "full" else list(range(min(16, 1 << opw)))
    names = list(ins)
    new_ops = _derange(rng, pool, len(names), [ins[n]["opcode"] for n in names])
    for n, op in zip(names, new_ops):
        ins[n]["opcode"] = op

    # --- enums: values must fit the narrowest field that carries the enum
    carriers = {}
    for i in ins.values():
        for f in i["fields"].values():
            if "enum" in f:
                carriers.setdefault(f["enum"], []).append(_width(f))
    for ename, e in s["enums"].items():
        vals = e["values"]
        if ename in carriers:
            w = min(carriers[ename])
        else:
            w = max(max(vals.values()).bit_length(), 1)
        keys = list(vals)
        new = _derange(rng, list(range(1 << w)), len(keys), [vals[k] for k in keys])
        e["values"] = dict(zip(keys, new))

    # --- MOV STATUS bit positions: distinct, below the ALU immediate width (gen_isa.validate's rule)
    sb = s["status_bits"]
    imm_w = _width(ins["alui"]["fields"]["imm"])
    keys = list(sb)
    for k, b in zip(keys, _derange(rng, list(range(imm_w)), len(keys), [sb[k]["bit"] for k in keys])):
        sb[k]["bit"] = b

    # --- operand fields
    if fields:
        top = s["operand_bits"] - 1
        for i in ins.values():
            fw = {k: _width(f) for k, f in i["fields"].items()}
            old = {k: (f["msb"], f["lsb"]) for k, f in i["fields"].items()}
            for k, (msb, lsb) in _place(rng, fw, 0, top, old).items():
                i["fields"][k]["msb"], i["fields"][k]["lsb"] = msb, lsb

    # --- engine configuration words
    if config:
        for cw in s["engine_config"].values():
            fw = {k: _width(f) for k, f in cw.items()}
            old = {k: (f["msb"], f["lsb"]) for k, f in cw.items()}
            for k, (msb, lsb) in _place(rng, fw, 0, s["word_bits"] - 1, old).items():
                cw[k]["msb"], cw[k]["lsb"] = msb, lsb

    return s


HEADER_TEXT = ("# SHUFFLED copy of isa/isa.yaml written by tools/isa_shuffle.py "
               "(seed {seed}, opcodes={opcodes}, fields={fields}, header={header}, config={config}).\n"
               "# For the encoding-permutation test only; never commit this as isa/isa.yaml.\n")


def dump(spec, **meta):
    return HEADER_TEXT.format(**meta) + yaml.safe_dump(spec, sort_keys=False, width=110, allow_unicode=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--root", default=str(HERE.parent), help="repository root to read isa/isa.yaml from")
    ap.add_argument("--opcodes", choices=("nibble", "full"), default="nibble",
                    help="nibble: opcodes stay in 0-15; full: the whole opcode field")
    ap.add_argument("--fields", action="store_true", help="move operand fields")
    ap.add_argument("--header", action="store_true", help="reorder header fields")
    ap.add_argument("--config", action="store_true", help="move engine configuration fields")
    ap.add_argument("--all", action="store_true", help="--opcodes full --fields --header --config")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("-o", "--output")
    out.add_argument("--in-place", action="store_true", help="overwrite <root>/isa/isa.yaml (refused in a .git checkout)")
    a = ap.parse_args(argv)
    if a.all:
        a.opcodes, a.fields, a.header, a.config = "full", True, True, True
    root = pathlib.Path(a.root)
    src = root / "isa" / "isa.yaml"
    if a.in_place and (root / ".git").exists():
        sys.exit(f"refusing to shuffle {src} in place: {root} is a git checkout; use --root on a copy")
    spec = yaml.safe_load(src.read_text())
    new = shuffle(spec, a.seed, a.opcodes, a.fields, a.header, a.config)
    _load_gen(root / "tools").validate(new)
    text = dump(new, seed=a.seed, opcodes=a.opcodes, fields=a.fields, header=a.header, config=a.config)
    dst = src if a.in_place else pathlib.Path(a.output)
    dst.write_text(text)
    print(f"wrote {dst}")


if __name__ == "__main__":
    main()
