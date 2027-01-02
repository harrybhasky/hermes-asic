"""Make the netlist + SDF pair digestible for Icarus 13's $sdf_annotate.

    python fix_sdf.py build/netlist.v in.sdf build/sdf_<corner>/netlist_sdf.v build/sdf_<corner>/design_icarus.sdf

Icarus aborts (vpi_scan assertion, "NULL handle passed to vpi_scan") on SDF INSTANCE / INTERCONNECT names that
are escaped identifiers, e.g. core\\.g_eng\\[0\\]\\.u_eng\\.u_imem\\.g_latches\\.g_row\\[48\\]\\.u_row_gate. The netlist
has 1280 such instances: the 128 explicit latch row-enable AND cells of kairos_imem.v and the CTS clock
buffers on their outputs (clkbuf_*_core.g_eng[..]...row_en[..]). This script renames exactly those
instances to plain identifiers (esc_inst_<k>) in a copy of the netlist and in the SDF, consistently. Nothing
else changes: no cell, net, pin or delay value is touched. The SDF header VOLTAGE/PROCESS/TEMPERATURE
triples (which Icarus warns about) are left alone.
"""
import re
import sys


def main(netlist_in, sdf_in, netlist_out, sdf_out):
    inst_re = re.compile(r"^(\s*sg13cmos5l_\S+\s+)\\(\S+)(\s)", re.M)
    mapping = {}

    def sub_inst(m):
        name = m.group(2)
        new = mapping.setdefault(name, f"esc_inst_{len(mapping)}")
        return m.group(1) + new + m.group(3)

    nl = inst_re.sub(sub_inst, open(netlist_in).read())
    open(netlist_out, "w").write(nl)

    def sdf_escape(name):
        return re.sub(r"([.\[\]])", r"\\\1", name)

    esc = {sdf_escape(k): v for k, v in mapping.items()}
    # an escaped SDF name is a run of [A-Za-z0-9_$] and backslash-escaped characters
    tok = re.compile(r"((?:[A-Za-z0-9_$]|\\.)+)")
    n_sub = 0

    def sub_tok(m):
        nonlocal n_sub
        t = m.group(1)
        if "\\" not in t:
            return t
        if t in esc:
            n_sub += 1
            return esc[t]
        # a pin reference: <escaped instance>.<pin>
        head, _, pin = t.rpartition(".")
        if head in esc and not head.endswith("\\"):
            n_sub += 1
            return esc[head] + "." + pin
        return t

    out = []
    left = 0
    with open(sdf_in) as f:
        for line in f:
            if "\\" in line:
                line = tok.sub(sub_tok, line)
                if "\\" in line:
                    left += 1
            out.append(line)
    open(sdf_out, "w").write("".join(out))
    print(f"renamed {len(mapping)} escaped instances; {n_sub} SDF references rewritten; "
          f"{left} SDF lines still contain escapes")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:5]))
