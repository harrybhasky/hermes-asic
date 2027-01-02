"""Build pico-check test cases from census programs: setup, stimulus and the pio_ref expected trace.

Runs where the census runs (needs tools/pio_census.py, tools/pio_ref.py, the census blobs and pioasm). Only
`sample` and `prepare` use this module; `run` and `compare` do not, so they work on a Mac with only
pico_check.py, case_format.py, capture.py and a prepared case directory.

What is reused from the census, unchanged:
  * pio_census.run_pioasm (official pioasm on the unmodified third-party file), split_programs (c-sdk text),
    pio2kairos.parse (operand usage), pio_census.derive_setup (default SM setup), ref_asm_check/ref_program
    (pio_ref program from pioasm's machine code), pio_cosim._ref_cfg (SmSetup -> pio_ref SmConfig),
    pio_census._Stim with the "fast-inputs" seed (input levels, TX words), pio_ref.PioBlock (the reference).
What differs, and why (docs/pico-check.md "Differences from the census run"):
  * derive_setup runs with the board pin pool replaced by the 7 analyser GPIOs (5-11), so every pin the
    program uses can be recorded; the derivation logic is the census's own.
  * The harness loop (run_ref_pico) models the Pico harness instead of the census host: TX FIFO prefilled
    before the enable (DMA), RX drained every cycle, input synchronizer transparent at cycle granularity
    (the SMs run at clkdiv 125, the 2-flop synchronizer runs at the system clock), outputs of
    non-pindirs pin groups start as outputs (C init), no uo-pin forcing (no Kairos pads).
"""
import contextlib
import dataclasses
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

import pio_census as PC  # noqa: E402

TRIGGER_GPIO = 4
DATA_GPIOS = list(range(5, 12))           # analyser channels 1..7; channel 0 = trigger
CLKDIV = 125                              # 1 us per PIO cycle at the 125 MHz default system clock
SEED = 0                                  # pio_census.SEEDS[0] = "fast-inputs"
N_CYCLES = 2500                           # compared cycles (the census _Stim is generated for CYCLES=3000)
STIM_MARGIN = 64                          # stimulus bytes beyond the window (firmware stop margin)
TX_MARGIN = 256                           # TX words beyond what the reference consumed


@contextlib.contextmanager
def pico_pool():
    """Run derive_setup with the Pico analyser window as the board pin pool."""
    saved = PC.PINS_OUT, PC.PINS_IN, PC.PINS_BIDIR, PC.ALLOWED
    PC.PINS_OUT = [8, 9, 10, 11, 7, 6, 5]
    PC.PINS_IN = [5, 6, 7, 8, 9, 10, 11]
    PC.PINS_BIDIR = list(DATA_GPIOS)
    PC.ALLOWED = {k: set(DATA_GPIOS) for k in ("out", "in", "bidir")}
    try:
        yield
    finally:
        PC.PINS_OUT, PC.PINS_IN, PC.PINS_BIDIR, PC.ALLOWED = saved


class Excluded(Exception):
    pass


def origin_blocks_player(origin, n):
    off = max(0, origin)
    return not any(s + 2 <= off or s >= off + n for s in range(0, 31))


def load_source(rec, data):
    path = PC.blob_path(data, rec["rep_sha256"])
    if not os.path.exists(path):
        raise Excluded(f"census blob missing: {path}")
    return path, open(path, encoding="utf-8", errors="replace").read()


def _groups(setup, ps, usage):
    """SM0 output pin groups: name -> (pins, is_bidir)."""
    g = {}
    if setup.out_base is not None and setup.out_count:
        g["out"] = ({(setup.out_base + i) % 32 for i in range(setup.out_count)}, bool(usage["out_dirs"]))
    if setup.set_base is not None and setup.set_count:
        g["set"] = ({(setup.set_base + i) % 32 for i in range(setup.set_count)}, bool(usage["set_dirs"]))
    if setup.sideset_base is not None and ps.side_bits:
        g["side"] = ({(setup.sideset_base + i) % 32 for i in range(ps.side_bits)}, bool(ps.side_pindirs))
    return g


def build(rec, data, pioasm, cycles=N_CYCLES):
    """Returns (case_dict_for_encoder, expected_json). Raises Excluded with the reason."""
    import pio2kairos
    path, src = load_source(rec, data)
    name = rec["name"]
    ok, ver, pj_all = PC.run_pioasm(pioasm, path)
    if not ok:
        raise Excluded(f"pioasm failed: {pj_all}")
    pj = next((q for q in pj_all["programs"] if q["name"] == name), None)
    if pj is None:
        raise Excluded("program not in pioasm output")
    if pj.get("pioVersion", 0) != 0:
        raise Excluded("pio_version 1 (RP2350 features)")
    words = [int(i["hex"], 16) for i in pj["instructions"]]
    if any(w >> 16 for w in words):
        raise Excluded("instruction with a GPIO >= 32 (RP2350B)")
    if any(w >> 13 == 5 and (w & 7) == 5 for w in words):
        raise Excluded("MOV ... STATUS (FIFO level differs between the DMA harness and the reference host)")
    if len(words) > 30:
        raise Excluded("more than 30 instructions: no room for the 2-instruction stimulus player")
    csdk = next((c for n, k, c in PC.split_programs(src) if n == name), "")
    ps = pio2kairos.parse(src, name)
    if ps.clock_div not in (None, 1, 1.0):
        raise Excluded(f".clock_div {ps.clock_div}")
    try:
        with pico_pool():
            setup, info = PC.derive_setup(ps, csdk, pj)
    except PC.PinLimit as e:
        raise Excluded(f"does not fit the 7 analyser pins: {e}") from None
    u = info["usage"]
    if origin_blocks_player(pj["origin"], len(words)):
        raise Excluded(".origin leaves no 2 free slots for the stimulus player")
    if u["irq_wait_flags"] or u["irq_waitset_flags"]:
        raise Excluded("waits on an IRQ flag (needs the harness IRQ events)")
    if u["gpio"]:
        raise Excluded("`wait gpio` (absolute GPIO; relabelling would edit the machine code)")
    if u["mov_pins_src"]:
        raise Excluded("32-bit pin read (MOV x, PINS reads unwired GPIOs)")
    groups = _groups(setup, ps, u)
    sm0_pins = set().union(*[p for p, _ in groups.values()]) if groups else set()
    inputs = sorted(info["inputs"])
    if set(inputs) & sm0_pins:
        raise Excluded("an input pin is also an output of the program (open-drain / bidirectional bus)")
    if not (sm0_pins | set(inputs)) <= set(DATA_GPIOS):
        raise Excluded("pins outside the analyser window")
    stim_base = min(inputs) if inputs else DATA_GPIOS[0]
    stim_count = (max(inputs) - stim_base + 1) if inputs else 0
    span = set(range(stim_base, stim_base + stim_count))
    if span & sm0_pins:
        raise Excluded("an output pin lies between two input pins (the stimulus OUT group would drive it)")
    if inputs and stim_count > 8:
        raise Excluded("stimulus span > 8 pins")
    bidir_pins = set().union(*[p for p, b in groups.values() if b]) if groups else set()
    init_dirs = {p: (0 if p in bidir_pins else 1) for p in sm0_pins}

    agrees, err, rp = PC.ref_asm_check(src, name, pj)
    labels = rp.labels if rp is not None else ps.labels
    prog = PC.ref_program(pj, labels, setup.gpio_map)
    setup = dataclasses.replace(setup, clkdiv=1)
    e = setup.entry
    entry_idx = labels[e] if isinstance(e, str) and e in labels else 0
    stim = PC._Stim(SEED, rec["key"], inputs, set(), set(), PC.CYCLES)
    if cycles + STIM_MARGIN + 1 > len(stim.levels[inputs[0]] if inputs else stim.words):
        raise Excluded("window longer than the census stimulus")
    levels = {p: stim.levels[p] for p in inputs}
    trace, pops, consumed, left, fifo = run_ref_pico(prog, setup, entry_idx, levels, stim.words, init_dirs, cycles,
                                               sorted(sm0_pins))
    if fifo["tx_min"] == 0 and fifo["tx_depth"]:
        raise Excluded("reference TX FIFO ran empty (the DMA harness keeps it full)")
    if left is not None:
        raise Excluded(f"reference PC left the program at cycle {left} (OUT/MOV PC with random data)")

    # stimulus stream for the player: byte k = S[k] for k >= 1 (S[0] is set before the enable)
    nbytes = cycles + STIM_MARGIN
    nbytes += -nbytes % 4
    sbytes = [sum(levels[p][k] << (p - stim_base) for p in inputs) for k in range(1, nbytes + 1)]
    stim_words = [sbytes[i] | sbytes[i + 1] << 8 | sbytes[i + 2] << 16 | sbytes[i + 3] << 24
                  for i in range(0, nbytes, 4)]
    tx_depth = 8 if setup.fifo_join == "tx" else 0 if setup.fifo_join == "rx" else 4
    tx_words = stim.words[:min(len(stim.words), consumed + TX_MARGIN)] if tx_depth else []
    sb = pj["sideset"] or {}
    flags = ((1 if sb.get("optional") else 0) | (2 if sb.get("pindirs") else 0) |
             (4 if setup.out_shift_right else 0) | (8 if setup.autopull else 0) |
             (16 if setup.in_shift_right else 0) | (32 if setup.autopush else 0))
    mask = lambda ps_: sum(1 << p for p in ps_)  # noqa: E731
    case = {
        "origin": pj["origin"], "wrap_target": pj["wrapTarget"], "wrap": pj["wrap"], "entry": entry_idx,
        "sideset_bits": int(sb.get("size") or 0), "flags": flags,
        "pull_thresh": setup.pull_thresh or 32, "push_thresh": setup.push_thresh or 32,
        "fifo_join": {"": 0, "tx": 1, "rx": 2}[setup.fifo_join or ""],
        "status_sel": 1 if setup.status_sel == "rx" else 0, "status_n": setup.status_n or 0,
        "out_base": setup.out_base or 0, "out_count": setup.out_count, "set_base": setup.set_base or 0,
        "set_count": setup.set_count, "in_base": setup.in_base or 0, "sideset_base": setup.sideset_base or 0,
        "jmp_pin": setup.jmp_pin or 0, "stim_base": stim_base, "stim_count": stim_count,
        "trigger_pin": TRIGGER_GPIO, "clkdiv_int": CLKDIV, "clkdiv_frac": 0,
        "sm0_pin_mask": mask(sm0_pins), "init_dir_mask": mask(p for p, d in init_dirs.items() if d),
        "init_val_mask": 0, "stim_init": sum(levels[p][0] << p for p in inputs),
        "n_cycles": cycles, "rx_max": min(16384, cycles + 512) if setup.fifo_join != "tx" else 0,
        "instr": words, "tx": tx_words, "stim": stim_words,
    }
    watch = sorted(sm0_pins)
    exp = {
        "format": "pico-check-case/1",
        "program": {"key": rec["key"], "mc_key": rec.get("mc_key"), "name": name, "repo": rec["rep"]["repo"],
                    "path": rec["rep"]["path"], "commit": rec["rep"]["commit"], "sha256": rec["rep_sha256"],
                    "census_class": rec.get("tier_b", {}).get("class"), "pioasm_version_flag": ver,
                    "ref_asm_agrees": agrees},
        "setup": {k: (sorted(v) if isinstance(v, set) else v) for k, v in dataclasses.asdict(setup).items()},
        "cycles": cycles, "clkdiv": CLKDIV, "seed": PC.SEEDS[SEED][0], "trigger_gpio": TRIGGER_GPIO,
        "channel_gpio": {str(i): TRIGGER_GPIO + i for i in range(8)},
        "sm0_pins": watch, "stim_pins": inputs, "init_dirs": {str(p): d for p, d in init_dirs.items()},
        # expected pad state of each SM0 pin after PIO cycle t (t = 0..cycles-1): '0', '1' or 'Z' (undriven)
        "expected": {str(p): "".join("Z" if not trace[t][i][0] else str(trace[t][i][1]) for t in range(cycles))
                     for i, p in enumerate(watch)},
        "expected_init": {str(p): ("Z" if not init_dirs[p] else "0") for p in watch},
        # stimulus level seen by SM0 at cycle t, t = 0..cycles (the pad shows S[t+1] after cycle t)
        "stimulus": {str(p): "".join(str(levels[p][t]) for t in range(cycles + 1)) for p in inputs},
        "rx_expected": [v for _, v in pops],
        "tx_consumed": consumed,
        "ref_fifo_levels": fifo,
        "activity": {"pins": sum(1 for p in watch if len(set(trace[t][watch.index(p)] for t in range(cycles))) > 1),
                     "rx_words": len(pops), "tx_words_pushed": consumed},
    }
    return case, exp


def run_ref_pico(prog, setup, entry_idx, levels, words, init_dirs, cycles, watch):
    """pio_ref under the Pico harness. Returns (trace, pops, tx_words_pushed, first_clock_pc_left, fifo).
    trace[t] = [(dir, val) for p in watch] after clock t; fifo = min TX / max RX FIFO level seen by the SM."""
    import pio_ref as R
    import pio_cosim as C
    blk = R.PioBlock(sync_bypass_mask=0xFFFFFFFF)   # see module docstring: synchronizer latency << 1 cycle
    sm = blk.add(prog, C._ref_cfg(setup, prog, entry_idx))
    off = prog.origin if prog.has_origin else 0
    for p, d in init_dirs.items():
        blk.out_dir[p] = d
    wi = min(sm.tx_depth, len(words))
    sm.txf.extend(words[:wi])                        # DMA prefill before the enable
    trace, pops, left = [], [], None
    tx_min, rx_max = len(sm.txf), 0
    for t in range(cycles):
        drive = {p: (blk.out_dir[p], blk.out_val[p]) for p in range(32)}
        lv = C._resolve({p: levels[p][t] for p in levels}, drive)
        for p in range(32):
            blk.pad_in[p] = lv[p]
        if wi < len(words) and blk.host_push(0, words[wi]):
            wi += 1
        v = blk.host_pop(0)
        if v is not None:
            pops.append((t, v))
        tx_min, rx_max = min(tx_min, len(sm.txf)), max(rx_max, len(sm.rxf))
        blk.clock()
        trace.append([(blk.out_dir[p], blk.out_val[p]) for p in watch])
        if left is None and not off <= sm.pc < off + len(prog.words):
            left = t
    return trace, pops, wi, left, {"tx_min": tx_min, "rx_max": rx_max, "tx_depth": sm.tx_depth,
                                   "rx_depth": sm.rx_depth}


def simulate_board(h, cycles, clkdiv=None):
    """Independent check of the harness timing model, inside pio_ref: simulate what the firmware sets up
    from a decoded case payload `h` (case_format.decode_case) at SYSTEM-clock granularity: the program on
    SM0 and the stimulus player (firmware/stim_player.pio, assembled by pio_ref's own assembler) on SM1,
    both at clkdiv `h['clkdiv_int']` (or `clkdiv`), default 2-flop input synchronizer, pads driven only by
    the block, TX FIFOs prefilled, OSR of the player primed with an exec'd PULL, DMA modelled as a host that
    pushes/pops every system clock. Returns per PIO cycle n the pad levels after SM0's n-th tick:
    {gpio: [level, ...]}, the trigger levels before tick 0, and the RX words."""
    import pio_ref as R
    import pio_cosim as C
    D = clkdiv or h["clkdiv_int"]
    blk = R.PioBlock()
    opt = bool(h["flags"] & 1)
    prog = R.PioProgram("dut", list(h["instr"]), origin=max(0, h["origin"]), wrap_target=h["wrap_target"],
                        wrap=h["wrap"], side_bits=h["sideset_bits"] - (1 if opt else 0), side_opt=opt,
                        side_pindirs=bool(h["flags"] & 2), has_origin=h["origin"] >= 0, labels={})
    join = {0: "", 1: "tx", 2: "rx"}[h["fifo_join"]]
    sm0 = blk.add(prog, R.SmConfig(
        clkdiv=D, in_base=h["in_base"], out_base=h["out_base"], out_count=h["out_count"], set_base=h["set_base"],
        set_count=h["set_count"], sideset_base=h["sideset_base"], jmp_pin=h["jmp_pin"],
        in_shift_right=bool(h["flags"] & 16), out_shift_right=bool(h["flags"] & 4), autopush=bool(h["flags"] & 32),
        autopull=bool(h["flags"] & 8), push_thresh=h["push_thresh"], pull_thresh=h["pull_thresh"],
        status_sel="rx" if h["status_sel"] else "tx", status_n=h["status_n"], fifo_join=join, sm=0,
        entry=h["entry"]))
    off = max(0, h["origin"])
    slot = next(s for s in range(30, -1, -1) if s + 2 <= off or s >= off + len(h["instr"]))
    psrc = open(os.path.join(HERE, "firmware", "stim_player.pio")).read()
    pl = R.assemble(psrc, "stim_player")
    pl.origin, pl.has_origin = slot, True
    sm1 = blk.add(pl, R.SmConfig(clkdiv=D, out_base=h["stim_base"], out_count=h["stim_count"],
                                 sideset_base=h["trigger_pin"], out_shift_right=True, autopull=True,
                                 pull_thresh=32, fifo_join="tx", sm=1))
    stim_mask = ((1 << h["stim_count"]) - 1) << h["stim_base"] if h["stim_count"] else 0
    for p in range(32):
        if (h["sm0_pin_mask"] >> p) & 1:
            blk.out_dir[p], blk.out_val[p] = (h["init_dir_mask"] >> p) & 1, (h["init_val_mask"] >> p) & 1
        if (stim_mask >> p) & 1:
            blk.out_dir[p], blk.out_val[p] = 1, (h["stim_init"] >> p) & 1
    blk.out_dir[h["trigger_pin"]], blk.out_val[h["trigger_pin"]] = 1, 0
    tx, st = list(h["tx"]), list(h["stim"])
    ti = min(sm0.tx_depth, len(tx))
    sm0.txf.extend(tx[:ti])
    si = min(sm1.tx_depth, len(st))
    sm1.txf.extend(st[:si])
    assert sm1.exec_now(0x80A0), "player PULL did not complete"      # pull block (side 0)
    sm1.txf.append(st[si])
    si += 1
    drive = lambda: {p: (blk.out_dir[p], blk.out_val[p]) for p in range(32)}  # noqa: E731
    pads = C._resolve({}, drive())
    blk._sync = [[pads[p] for p in range(32)] for _ in blk._sync]
    watch = [p for p in range(32) if ((h["sm0_pin_mask"] | stim_mask) >> p) & 1] + [h["trigger_pin"]]
    levels = {p: [] for p in watch}
    rx = []
    for c in range(cycles * D):
        lv = C._resolve({}, drive())
        for p in range(32):
            blk.pad_in[p] = lv[p]
        if ti < len(tx) and blk.host_push(0, tx[ti]):
            ti += 1
        if si < len(st) and blk.host_push(1, st[si]):
            si += 1
        v = blk.host_pop(0)
        if v is not None:
            rx.append(v)
        blk.clock()
        if c % D == D - 1:                      # pio_ref's divider convention: SM ticks at clock D-1, 2D-1, ...
            d = drive()
            for p in watch:
                levels[p].append(d[p][1] if d[p][0] else 0)   # undriven: pull-down
    return levels, rx
