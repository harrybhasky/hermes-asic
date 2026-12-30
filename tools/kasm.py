#!/usr/bin/env python3
"""Kairos assembler command line.

    python tools/kasm.py examples/uart_tx.kasm               # print the listing
    python tools/kasm.py prog.kasm -o prog.hex               # one 32-bit word per line ($readmemh)
    python tools/kasm.py prog.kasm --json prog.json          # words + config words + labels
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from kairos.asm import AsmError, assemble  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source")
    ap.add_argument("-o", "--hex", help="write words as hex, one per line")
    ap.add_argument("--json", help="write words, config words and labels as JSON")
    args = ap.parse_args()
    path = pathlib.Path(args.source)
    try:
        prog = assemble(path.read_text(), path.stem)
    except AsmError as e:
        sys.exit(f"{path}: {e}")
    if args.hex:
        pathlib.Path(args.hex).write_text(prog.to_hex())
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(prog.to_dict(), indent=2) + "\n")
    if not (args.hex or args.json):
        print(prog.format_listing())
        for k, v in prog.config_words().items():
            print(f"; {k} = 0x{v:08x}")
    print(f"; {prog.name}: {len(prog.words)} words", file=sys.stderr)


if __name__ == "__main__":
    main()
