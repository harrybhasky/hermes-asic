#!/usr/bin/env python3
"""Mutation sanity check: plant one obvious bug in a COPY of the RTL and confirm the proofs catch it.

src/ is never modified. For each mutant the affected source file is copied to formal/mutants/work/<name>/,
one exact text substitution is applied (it must match exactly once), and the listed sby tasks are rerun
against the copy. A mutant is "killed" when at least one task reports FAIL (a real counterexample trace).
Writes formal/mutants/results.json.   Run: python3 formal/mutants/run_mutants.py
"""
import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
FORMAL = HERE.parent
REPO = FORMAL.parent
WORK = HERE / "work"

# name, source file, old text, new text, sby file, tasks, what the bug is [, base-case depth override]
# (a deeper base case only helps the solver find the counterexample trace; it does not change the property)
MUTANTS = [
    ("alu_sub_adds", "kairos_engine.v",
     "wire        add_mode = (aop == KE_ALU_OP_ADD[2:0]);",
     "wire        add_mode = (aop != KE_ALU_OP_SUB[2:0]);",
     "engine/engine.sby", ["op_alu", "op_alui"], "ALU: everything except SUB adds (CMP computes LT wrongly)"),
    ("jmp_xdec_inverted", "kairos_engine.v",
     "KE_JMP_COND_X_DEC[4:0]:         jtake = !opa_zero;",
     "KE_JMP_COND_X_DEC[4:0]:         jtake = opa_zero;",
     "engine/engine.sby", ["op_jmp"], "JMP X--: condition inverted"),
    ("delay_plus_one", "kairos_engine.v",
     "if (retire) delay_q <= f_delay;",
     "if (retire) delay_q <= f_delay + 5'd1;",
     "engine/engine.sby", ["timing", "op_set"], "delay field loads one extra idle tick"),
    ("no_write_interlock", "kairos_engine.v",
     ".wlock(c_enable)",
     ".wlock(1'b0)",
     "engine/engine.sby", ["fetch"], "write interlock removed: imem writable while the engine runs"),
    ("waitt_late", "kairos_engine.v",
     "wire        waitt_go = !dl_diff[31];",
     "wire        waitt_go = !dl_diff[31] && (dl_diff != 32'd0);",
     "engine/engine.sby", ["timing", "op_waitt"], "WAITT releases one clock after its deadline"),
    ("peer_push_when_full", "kairos_engine.v",
     "wire       peer_acc = peer_in_push && (({1'b0, txf_cnt} + {3'd0, host_acc}) < 4'd4);",
     "wire       peer_acc = peer_in_push && (({1'b0, txf_cnt} + {3'd0, host_acc}) <= 4'd4);",
     "engine/engine.sby", ["idle", "op_out", "inv"], "TX FIFO accepts a peer word when already full"),
    ("autopush_threshold", "kairos_engine.v",
     "wire       in_ap      = c_autopush && (in_room[6] || ({1'b0, n6} >= in_room));",
     "wire       in_ap      = c_autopush && (in_room[6] || ({1'b0, n6} > in_room));",
     "engine/engine.sby", ["op_in"], "IN autopush fires one bit late"),
    ("imem_row_alias", "kairos_imem.v",
     "mem[waddr] <= wdata;",
     "mem[{waddr[5:1], 1'b0}] <= wdata;",
     "imem/imem.sby", ["row"], "imem write decoder ignores address bit 0"),
    ("latch_no_interlock", "kairos_imem.v",
     "we_n    <= we & ~wlock;",
     "we_n    <= we;",
     "imem/imem_latch.sby", ["latch"], "latch imem: row select ignores the write interlock"),
    ("loader_crc_lsb", "kairos_loader.v",
     "            if (crc_rx_next != 16'h0000) begin",
     "            if (crc_rx_next[15:1] != 15'h0000) begin",
     "loader/loader.sby", ["commit"], "loader accepts a packet whose CRC residue is 1"),
    ("nrzi_toggle_on_one", "kairos_line.v",
     "wire tx_lvl_n = tx_lvl ^ (tx_start & is_nrzi & ~tx_nb);",
     "wire tx_lvl_n = tx_lvl ^ (tx_start & is_nrzi & tx_nb);",
     "line/line.sby", ["encode"], "NRZI toggles on 1 bits instead of 0 bits"),
    ("stuff_late", "kairos_line.v",
     "wire tx_due = ~tx_sn & sl_nz & (tx_run_u >= stuff_len);",
     "wire tx_due = ~tx_sn & sl_nz & (tx_run_u > stuff_len);",
     "line/line.sby", ["stuff"], "TX stuff bit inserted one bit late", 12),
]


def make(m):
    name, src, old, new, sby, tasks = m[:6]
    depth = m[7] if len(m) > 7 else None
    d = WORK / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    text = (REPO / "src" / src).read_text()
    assert text.count(old) == 1, f"{name}: pattern found {text.count(old)} times"
    (d / src).write_text(text.replace(old, new))
    # copy of the .sby with absolute paths; the mutated file replaces its src/ original
    sby_path = FORMAL / sby
    out, in_files = [], False
    for line in sby_path.read_text().splitlines():
        s = line.strip()
        if re.fullmatch(r"\[\w+\]", s):
            in_files = (s == "[files]")
        elif depth and re.fullmatch(r"depth \d+", s):
            line = f"depth {depth}"
        elif in_files and s:
            p = (sby_path.parent / s).resolve()
            line = str(d / src) if p.name == src else str(p)
        out.append(line)
    (d / "mut.sby").write_text("\n".join(out) + "\n")
    return d


def run(m):
    d = make(m)
    tasks = m[5]
    subprocess.run(["sby", "-f", "-j", str(len(tasks)), "mut.sby", *tasks], cwd=d,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    res = {}
    for t in tasks:
        st = d / f"mut_{t}" / "status"
        res[t] = st.read_text().split()[0] if st.exists() else "UNKNOWN"
        traces = sorted((d / f"mut_{t}").glob("engine_*/trace*.vcd"))
        if traces:
            res[t + "_trace"] = str(traces[0].relative_to(REPO))
    return m, res


def main():
    out = []
    with ThreadPoolExecutor(len(MUTANTS)) as ex:
        for m, res in ex.map(run, MUTANTS):
            statuses = [res[t] for t in m[5]]
            killed = "FAIL" in statuses
            out.append({"name": m[0], "file": "src/" + m[1], "bug": m[6], "sby": "formal/" + m[4],
                        "tasks": {t: res[t] for t in m[5]},
                        "traces": {t: res[t + "_trace"] for t in m[5] if t + "_trace" in res},
                        "killed": killed})
            print(f"{m[0]:22s} {'KILLED' if killed else 'SURVIVED'}  {statuses}", flush=True)
    summary = {"mutants": len(out), "killed": sum(o["killed"] for o in out), "results": out}
    (HERE / "results.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(f"killed {summary['killed']}/{summary['mutants']}")
    return 0 if summary["killed"] == summary["mutants"] else 1


if __name__ == "__main__":
    sys.exit(main())
