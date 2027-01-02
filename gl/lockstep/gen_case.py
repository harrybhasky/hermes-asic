"""Top-level stimulus for one gate-level lockstep case (see tb_gl_lockstep.v for the file format).

A case drives only the chip's real ports (rst_n, ui_in, uio_in; ena = 1), like the demo board does:

  1. reset: rst_n low for a few clocks, then high;
  2. load, through the loader UART on ui_in[3] at 90 clocks per bit (src/project.v), per engine:
     all 64 imem words (the random program from tools/kairos/fuzz.py gen_program, zero-filled to 64 words so
     no latch is left uninitialised), then cfg0..cfg3 with the enable bit cleared, then CTRL soft_reset;
     then cfg1 with its real enable bit, engine by engine (the same order as test/test.py);
  3. run: RUN_CYCLES clocks of random host traffic over the same UART (PUSH 1-4 words, POP 1-4, STATUS,
     and now and then a packet with a corrupted CRC), each packet followed by enough idle time for the
     loader's whole response (stop-and-wait, docs/loader-protocol.md).
Throughout, ui_in[7:4,2:0] and uio_in toggle randomly (ui_in[3] is the loader RX line, idle high).
Inputs change just after a rising edge (the bench applies them IN_DLY after the edge).

The list of packets sent and the response each must get is returned, so the runner can check from the
decoded TX bytes that the loads were accepted (the comparison alone would also pass if both were dead).
"""
import pathlib
import random
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "tools" / "host"))
from kairos.asm import assemble  # noqa: E402
from kairos.fuzz import gen_program  # noqa: E402
import kairos_host as kh  # noqa: E402

BIT = 90                 # loader UART clocks per bit (src/project.v CLKS_PER_BIT)
DEPTH = kh.IMEM_DEPTH
ENABLE = 1 << kh.CFG1_ENABLE_BIT


def resp_len(op, n_words=0):
    """Maximum response length in bytes (5 framing bytes + payload)."""
    if op == kh.OP_STATUS:
        return 9
    if op == kh.OP_PUSH:
        return 6
    if op == kh.OP_POP:
        return 6 + 4 * n_words
    return 5


class Timeline:
    def __init__(self, rng, p_pad=0.03):
        self.r = rng
        self.p_pad = p_pad
        self.rst, self.ui, self.uio = bytearray(), bytearray(), bytearray()
        self.pad_ui = rng.randrange(256) & ~0x08
        self.pad_uio = rng.randrange(256)

    @property
    def now(self):
        return len(self.rst)

    def hold(self, n, rx=1, rst=1):
        r = self.r
        for _ in range(n):
            if r.random() < self.p_pad:
                x = r.random()
                if x < 0.45:
                    self.pad_ui ^= 1 << r.choice((0, 1, 2, 4, 5, 6, 7))
                elif x < 0.9:
                    self.pad_uio ^= 1 << r.randrange(8)
                else:
                    self.pad_ui, self.pad_uio = r.randrange(256) & ~0x08, r.randrange(256)
            self.rst.append(rst)
            self.ui.append(self.pad_ui | (rx << 3))
            self.uio.append(self.pad_uio)

    def send(self, data):
        for b in data:
            for bit in [0] + [(b >> i) & 1 for i in range(8)] + [1]:
                self.hold(BIT, rx=bit)

    def packet(self, pkt, op, expect, n_words=0, log=None, desc=""):
        start = self.now
        self.send(pkt)
        self.hold((resp_len(op, n_words) * 10 + 3) * BIT + 64)
        if log is not None:
            log.append({"clock": start, "op": op, "expect": expect, "desc": desc})

    def segments(self):
        out = []
        prev, n = None, 0
        for v in zip(self.rst, self.ui, self.uio):
            if v == prev:
                n += 1
            else:
                if prev is not None:
                    out.append((n,) + prev)
                prev, n = v, 1
        if prev is not None:
            out.append((n,) + prev)
        return out


def build(seed, n_engines=2, run_cycles=60000):
    r = random.Random(f"gl-lockstep-{seed}")
    fuzz_rng = random.Random(seed)       # the programs are fuzz.gen_case(seed)'s programs
    sources = [gen_program(fuzz_rng, i, n_engines) for i in range(n_engines)]
    programs = [assemble(s, f"fuzz{seed}_{i}") for i, s in enumerate(sources)]
    t = Timeline(r)
    log = []
    ok = {kh.RC_OK}
    t.hold(r.randrange(4, 12), rst=0)
    t.hold(r.randrange(8, 64))
    t.packet(kh.pkt_status(0), kh.OP_STATUS, ok, log=log, desc="status")
    cfgs = []
    for e, p in enumerate(programs):
        words = list(p.words) + [0] * (DEPTH - len(p.words))
        for a in range(0, DEPTH, 4):
            t.packet(kh.pkt_write(e, a, words[a:a + 4]), kh.OP_WRITE, ok, log=log, desc=f"write e{e} @{a}")
        c = p.config_words()
        cfg = [c["cfg0"], c["cfg1"], c["cfg2"], c["cfg3"]]
        cfgs.append(cfg)
        t.packet(kh.pkt_write(e, kh.CFG_BASE, [cfg[0], cfg[1] & ~ENABLE, cfg[2], cfg[3]]), kh.OP_WRITE, ok,
                 log=log, desc=f"cfg e{e}")
        t.packet(kh.pkt_ctrl(e, True), kh.OP_CTRL, ok, log=log, desc=f"soft_reset e{e}")
    for e, cfg in enumerate(cfgs):
        t.packet(kh.pkt_write(e, kh.CFG_BASE + 1, [cfg[1]]), kh.OP_WRITE, ok, log=log, desc=f"enable e{e}")
    load_end = t.now
    end = t.now + run_cycles
    while t.now < end:
        t.hold(r.choice([r.randrange(0, 64), r.randrange(0, 2000)]))
        if t.now >= end:
            break
        e = r.randrange(n_engines)
        x = r.random()
        if x < 0.4:
            words = [r.choice([r.randrange(1 << 32), r.randrange(64), 0, 0xFFFFFFFF])
                     for _ in range(r.randrange(1, 5))]
            t.packet(kh.pkt_push(e, words), kh.OP_PUSH, {kh.RC_OK, kh.RC_FULL}, log=log,
                     desc=f"push e{e} {len(words)}")
        elif x < 0.8:
            n = r.randrange(1, 5)
            t.packet(kh.pkt_pop(e, n), kh.OP_POP, {kh.RC_OK, kh.RC_EMPTY}, n_words=n, log=log,
                     desc=f"pop e{e} {n}")
        elif x < 0.95:
            t.packet(kh.pkt_status(e), kh.OP_STATUS, ok, log=log, desc=f"status e{e}")
        else:
            bad = bytearray(kh.pkt_pop(e, 1))
            bad[-1] ^= 1 << r.randrange(8)
            t.packet(bytes(bad), kh.OP_POP, {kh.RC_BADCRC}, log=log, desc=f"bad-crc pop e{e}")
    t.hold(8)
    return {"seed": seed, "sources": sources, "segments": t.segments(), "clocks": t.now,
            "load_end": load_end, "packets": log}


def write_stim(case, path):
    with open(path, "w") as f:
        for n, rst, ui, uio in case["segments"]:
            f.write(f"{n} {rst:x} {ui:02x} {uio:02x}\n")


if __name__ == "__main__":
    c = build(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
    print(c["clocks"], c["load_end"], len(c["segments"]), len(c["packets"]))
