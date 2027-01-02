"""Internal-state probes: every named net the netlist kept from the RTL (flop outputs such as pc, x_q, FIFO
words, loader state, and every imem latch bit mem[r][b]), paired with the same hierarchical path in the RTL.

    python gen_probes.py build/netlist.v build/probes.vh build/probes.txt

Writes a Verilog include with the task probe_check (probe i = line i of probes.txt) that tb_gl_lockstep.v
calls every clock. Clock-tree nets (clknet_*) and the gated latch enables row_en
(clock pulses inside the clock) are left out. Names listed in EXCLUDE_PREFIXES are left out because they
have no one-to-one RTL counterpart (see the comment next to each).
"""
import re
import sys

EXCLUDE_PREFIXES = (
    "clknet_",                      # clock tree buffers (CTS), no RTL net
    "core.g_eng[0].u_eng.u_imem.g_latches.row_en",   # clk-gated latch enables (high only in the clock's
    "core.g_eng[1].u_eng.u_imem.g_latches.row_en",   # high phase after a write); covered by mem[][] itself
    "loader.r_st[", "loader.p_st[",  # FSM state registers re-encoded by synthesis (yosys fsm: one-hot,
                                     # r_st[3:1] / p_st[5:1] kept the RTL name but not its binary encoding)
)

WIRE = re.compile(r"^\s*wire\s+\\(\S+)\s*;")


def main(netlist, vh, txt, extra_exclude=()):
    names = []
    with open(netlist) as f:
        for line in f:
            m = WIRE.match(line)
            if not m:
                continue
            n = m.group(1)
            if n.startswith(EXCLUDE_PREFIXES) or any(n.startswith(p) for p in extra_exclude):
                continue
            names.append(n)
    names.sort()
    # Compared procedurally, bit by bit, once per clock. (A continuous concatenation of thousands of
    # hierarchical nets is re-evaluated on every toggle, and bit writes into one wide vector cost O(width)
    # each in vvp; both made the simulation many times slower.)
    with open(vh, "w") as f:
        f.write(f"localparam integer NPROBE = {len(names)};\n")
        f.write("// probe_check: calls probe_fail(i, rtl, gl) for each probe whose two sides are known and differ\n")
        f.write("task probe_check;\n  begin\n")
        for i, n in enumerate(names):
            f.write(f"    if ((rtl.{n} ^ gl.\\{n} ) === 1'b1) probe_fail({i}, rtl.{n}, gl.\\{n} );\n")
        f.write("  end\nendtask\n")
        f.write("// probe_count_x: number of probes that are X/Z on the RTL side and on the netlist side\n")
        f.write("task probe_count_x;\n  output integer xr, xg;\n  begin\n    xr = 0; xg = 0;\n")
        for n in names:
            f.write(f"    if ((^rtl.{n}) === 1'bx) xr = xr + 1; if ((^gl.\\{n} ) === 1'bx) xg = xg + 1;\n")
        f.write("  end\nendtask\n")
    with open(txt, "w") as f:
        f.write("\n".join(names) + "\n")
    print(f"{len(names)} probes")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
