"""Kairos disassembler: 32-bit words back to assembler text that reassembles to the same words.

    python -m kairos.disasm prog.hex        (from tools/), or use disassemble(words) from Python.
"""
import sys

from .asm import ENUMS, decode

INV = {k: {v: n for n, v in vals.items()} for k, vals in ENUMS.items()}
JMP_TEXT = {"x_zero": "!x", "x_dec": "x--", "y_zero": "!y", "y_dec": "y--", "x_ne_y": "x!=y",
            "osr_not_empty": "!osre"}
PIN_NAMES = ["uio%d" % i for i in range(8)] + ["uo%d" % i for i in range(8)] + \
            ["ui%d" % i for i in range(8)] + ["v%d" % i for i in range(8)]


def _count(n):
    return 32 if n == 0 else n


def disassemble_word(word, labels=None):
    """Return assembler text for one word. `labels` maps addresses to names (optional)."""
    name, f, side, delay = decode(word)

    def addr(a):
        return labels.get(a, str(a)) if labels else str(a)

    if name == "jmp":
        cond = INV["jmp_cond"][f["cond"]]
        if cond == "always":
            text = "jmp %s" % addr(f["addr"])
        elif cond in ("pin", "npin"):
            text = "jmp %spin %s, %s" % ("!" if cond == "npin" else "", PIN_NAMES[f["idx"]], addr(f["addr"]))
        else:
            text = "jmp %s, %s" % (JMP_TEXT.get(cond, cond), addr(f["addr"]))
    elif name == "call":
        text = "call %s" % addr(f["addr"])
    elif name in ("ret", "waitt", "brk"):
        text = name
    elif name == "wait":
        src = INV["wait_src"][f["src"]]
        if src == "irq":
            text = "wait irq %d, %d" % (f["idx"] & 7, f["pol"])
        elif src == "level":
            text = "wait %s %s" % ("high" if f["pol"] else "low", PIN_NAMES[f["idx"]])
        else:
            text = "wait %s %s" % (src, PIN_NAMES[f["idx"]])
        if f["to"]:
            text += " timeout"
    elif name == "in":
        text = "in %s, %d" % (INV["in_src"][f["src"]], _count(f["count"]))
    elif name == "out":
        text = "out %s, %d" % (INV["out_dst"][f["dst"]], _count(f["count"]))
    elif name in ("push", "pull"):
        cond = "iffull" if name == "push" else "ifempty"
        opts = ([cond] if f[cond] else []) + (["block"] if f["block"] else ["noblock"])
        text = " ".join([name] + opts)
    elif name == "mov":
        dst, src, op = INV["mov_dst"][f["dst"]], INV["mov_src"][f["src"]], INV["mov_op"][f["op"]]
        if dst == "y" and src == "y" and op == "none":
            text = "nop"
        else:
            text = "mov %s, %s%s" % (dst, {"none": "", "invert": "~", "reverse": "::"}[op], src)
    elif name == "set":
        text = "set %s, %d" % (INV["set_dst"][f["dst"]], f["imm"])
    elif name in ("alu", "alui"):
        op = INV["alu_op"][f["aop"]]
        dst = "y" if f["dst"] else "x"
        src = INV["alu_reg"][f["src"]] if name == "alu" else str(f["imm"])
        text = "%s %s, %s" % (op, dst, src)
    elif name == "irq":
        text = "irq %s %d" % (INV["irq_mode"][f["mode"]], f["idx"])
    elif name == "cfg":
        field = INV["line_field"][f["field"]]
        if field == "enc_mode" and f["value"] in INV["enc_mode"]:
            text = "cfg enc_mode, %s" % INV["enc_mode"][f["value"]]     # by name: the number is an encoding
        else:
            text = "cfg %s, %d" % (field, f["value"])
    else:  # pragma: no cover - decode() already rejects unknown opcodes
        raise ValueError(name)
    if side is not None:
        text += " side %d" % side
    if delay:
        text += " [%d]" % delay
    return text


def disassemble(words, labels=None):
    return ["%02x: %08x    %s" % (i, w, disassemble_word(w, labels)) for i, w in enumerate(words)]


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 1:
        sys.exit("usage: python -m kairos.disasm prog.hex")
    words = [int(line, 16) for line in open(argv[0]) if line.strip()]
    print("\n".join(disassemble(words)))


if __name__ == "__main__":
    main()
