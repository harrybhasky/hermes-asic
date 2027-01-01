"""cocotb tests for kairos_loader against a behavioural core stand-in (tb_loader.v).

The host side uses the sans-IO protocol functions of tools/host/kairos_host.py through a bit-level UART
driver (rx) and monitor (tx), so the RTL and the host library are checked against each other.
"""
import pathlib
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "host"))
import kairos_host as kh  # noqa: E402

CLK_PS = 20_000                  # 50 MHz
BIT_PS = 50 * CLK_PS             # CLKS_PER_BIT = 50 -> 1 Mbaud
TIMEOUT_CLKS = 1 << 12           # TO_BITS = 12 in the harness


class Uart:
    def __init__(self, dut, bit_ps=BIT_PS):
        self.dut = dut
        self.bit_ps = bit_ps          # host bit time (both directions), may be skewed for tolerance tests
        self.rxbuf = bytearray()      # bytes received from the chip
        self.ferr = 0
        cocotb.start_soon(self._monitor())

    async def send(self, data, gap_bits=0):
        for b in bytes(data):
            bits = [0] + [(b >> i) & 1 for i in range(8)] + [1]
            for v in bits:
                self.dut.rx.value = v
                await Timer(self.bit_ps, unit="ps")
            if gap_bits:
                await Timer(self.bit_ps * gap_bits, unit="ps")

    async def send_raw_bits(self, bits):
        for v in bits:
            self.dut.rx.value = v
            await Timer(self.bit_ps, unit="ps")
        self.dut.rx.value = 1

    async def _monitor(self):
        while True:
            await FallingEdge(self.dut.tx)
            await Timer(self.bit_ps // 2, unit="ps")
            if int(self.dut.tx.value) != 0:
                continue
            b = 0
            for i in range(8):
                await Timer(self.bit_ps, unit="ps")
                b |= int(self.dut.tx.value) << i
            await Timer(self.bit_ps, unit="ps")
            if int(self.dut.tx.value) != 1:
                self.ferr += 1
            self.rxbuf.append(b)

    async def response(self, timeout_us=400):
        """Wait for one complete response frame; returns Response or None on timeout."""
        for _ in range(timeout_us):
            buf = self.rxbuf
            if len(buf) >= 3 and len(buf) >= buf[2] + 5:
                frame = bytes(buf[:buf[2] + 5])
                del buf[:buf[2] + 5]
                return kh.parse_response(frame)
            await Timer(1, unit="us")
        return None

    async def transact(self, pkt, timeout_us=400):
        self.rxbuf.clear()
        await self.send(pkt)
        return await self.response(timeout_us)


async def setup(dut, bit_ps=BIT_PS):
    cocotb.start_soon(Clock(dut.clk, CLK_PS, unit="ps").start())
    dut.rx.value = 1
    dut.halted.value = 0
    dut.drain.value = 0
    dut.fill.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 5)
    return Uart(dut, bit_ps)


async def mem(dut, eng, addr):
    dut.dbg_eng.value = eng
    dut.dbg_addr.value = addr
    await Timer(1, unit="ps")
    return int(dut.dbg_mem.value)


async def fill(dut, eng, words):
    dut.dbg_eng.value = eng
    for w in words:
        await FallingEdge(dut.clk)
        dut.fill_data.value = w
        dut.fill.value = 1
    await FallingEdge(dut.clk)
    dut.fill.value = 0


async def drain(dut, eng, n=1):
    out = []
    dut.dbg_eng.value = eng
    for _ in range(n):
        await FallingEdge(dut.clk)
        out.append(int(dut.dbg_txf_head.value))
        dut.drain.value = 1
        await FallingEdge(dut.clk)
        dut.drain.value = 0
    return out


def check_no_errors(dut, u):
    assert int(dut.dbg_errors.value) == 0, "core stand-in saw a bus protocol violation"
    assert u.ferr == 0, "framing error on loader TX"


# ----------------------------------------------------------------------------------------------- tests
LOADER_FLOPS = ["rx_sync", "r_st", "r_cnt", "r_bit", "r_sh", "rx_stb", "rx_ferr", "t_busy", "t_cnt", "t_bit", "t_sh",
                "t_out", "p_st", "cmd", "last_cmd", "len", "pidx", "arg", "buf_q", "crc", "k", "rcode", "rlen",
                "nak_crc", "rcnt", "tidx", "tmo"]


@cocotb.test()
async def test_reset_defines_every_flop(dut):
    """Design rule (async-reset flops only; silicon powers up random): after rst_n every loader flop holds 0/1,
    never X. Must stay the FIRST test in this file (the only one that sees power-up X values). Added by the
    mutation campaign (docs/mutation.md)."""
    await setup(dut)
    bad = [n for n in LOADER_FLOPS if not getattr(dut.dut, n).value.is_resolvable]
    assert not bad, f"not defined by rst_n: {bad}"


@cocotb.test()
async def test_burst_write_readback(dut):
    """64-word imem load in 4-word bursts, readback through the stand-in; READ reports UNSUPPORTED."""
    u = await setup(dut)
    rng = random.Random(1)
    eng = 2
    words = [rng.getrandbits(32) for _ in range(64)]
    t0 = cocotb.utils.get_sim_time("us")
    for a in range(0, 64, 4):
        r = await u.transact(kh.pkt_write(eng, a, words[a:a + 4]))
        assert r is not None and r.ok and r.op == kh.OP_WRITE and r.payload == b"", r
    t1 = cocotb.utils.get_sim_time("us")
    dut._log.info("64-word imem burst load (stop-and-wait, zero host turnaround): %.0f us", t1 - t0)
    for a in range(64):
        assert await mem(dut, eng, a) == words[a], f"imem[{a}]"
    for e in (0, 1, 3):
        assert await mem(dut, e, 5) == 0, "write leaked into another engine"
    assert int(dut.dbg_writes.value) == 64
    r = await u.transact(kh.pkt_read(eng, 0))
    assert r.code == kh.RC_UNSUP and r.op == kh.OP_READ
    check_no_errors(dut, u)


@cocotb.test()
async def test_cfg_write_ctrl_status(dut):
    u = await setup(dut)
    cfg = [0x14000500, 0x0430100A, 0x00000036, 0xDEADBEEF]
    r = await u.transact(kh.pkt_write(1, 64, cfg))
    assert r.ok
    for i, c in enumerate(cfg):
        assert await mem(dut, 1, 64 + i) == c
    r = await u.transact(kh.pkt_write(1, 67, [0x12345678]))
    assert r.ok and await mem(dut, 1, 67) == 0x12345678
    # out of range: 66..68 -> BAD_ARG, nothing written
    w0 = int(dut.dbg_writes.value)
    r = await u.transact(kh.pkt_write(1, 66, [1, 2, 3]))
    assert r.code == kh.RC_BADARG
    r = await u.transact(kh.pkt_write(1, 0x80, [1]))
    assert r.code == kh.RC_BADARG
    r = await u.transact(kh.pkt_write(1, 0xFF, [1, 2]))      # 8-bit address wrap must not pass the check
    assert r.code == kh.RC_BADARG
    assert int(dut.dbg_writes.value) == w0
    # soft reset pulse (one clock), and CTRL with reserved bits -> BAD_ARG
    r = await u.transact(kh.pkt_ctrl(1))
    assert r.ok and int(dut.dbg_resets.value) == 1
    r = await u.transact(kh.build_packet(kh.OP_CTRL, 1, b"\x03"))
    assert r.code == kh.RC_BADARG and int(dut.dbg_resets.value) == 1
    r = await u.transact(kh.pkt_ctrl(1, soft_reset=False))
    assert r.ok and int(dut.dbg_resets.value) == 1
    # status
    dut.halted.value = 0b1010
    r = await u.transact(kh.pkt_status(0))
    st = r.status()
    assert st == {"proto": 1, "halted": 0b1010, "rxf_empty": 1, "txf_full": 0, "readback": 0, "burst": 4, "isa": 0}
    check_no_errors(dut, u)


@cocotb.test()
async def test_push_backpressure(dut):
    u = await setup(dut)
    r = await u.transact(kh.pkt_push(0, [0xA0, 0xA1, 0xA2], seq=1))
    assert r.ok and r.count_and_words() == (3, [])
    r = await u.transact(kh.pkt_push(0, [0xA3, 0xA4], seq=2))
    assert r.code == kh.RC_FULL and r.payload == b"\x01"           # one fit, then full
    r = await u.transact(kh.pkt_push(0, [0xA4], seq=3))
    assert r.code == kh.RC_FULL and r.payload == b"\x00"
    st = (await u.transact(kh.pkt_status(0))).status()
    assert st["txf_full"] == 1
    assert await drain(dut, 0, 2) == [0xA0, 0xA1]
    r = await u.transact(kh.pkt_push(0, [0xA4, 0xA5, 0xA6], seq=1))
    assert r.code == kh.RC_FULL and r.payload == b"\x02"
    assert await drain(dut, 0, 4) == [0xA2, 0xA3, 0xA4, 0xA5]
    # other engine unaffected
    dut.dbg_eng.value = 1
    await Timer(1, unit="ps")
    assert int(dut.dbg_txf_count.value) == 0
    # soft reset empties the FIFO
    r = await u.transact(kh.pkt_push(3, [1, 2], seq=2))
    assert r.ok
    r = await u.transact(kh.pkt_ctrl(3))
    dut.dbg_eng.value = 3
    await Timer(1, unit="ps")
    assert int(dut.dbg_txf_count.value) == 0
    check_no_errors(dut, u)


@cocotb.test()
async def test_pop_empty(dut):
    u = await setup(dut)
    r = await u.transact(kh.pkt_pop(1, 1, seq=1))
    assert r.code == kh.RC_EMPTY and r.count_and_words() == (0, [])
    await fill(dut, 1, [0x11111111, 0x22222222])
    r = await u.transact(kh.pkt_pop(1, 4, seq=2))
    assert r.code == kh.RC_EMPTY and r.count_and_words() == (2, [0x11111111, 0x22222222])
    await fill(dut, 1, [3, 4, 5])
    r = await u.transact(kh.pkt_pop(1, 2, seq=3))
    assert r.ok and r.count_and_words() == (2, [3, 4])
    r = await u.transact(kh.pkt_pop(1, 1, seq=1))
    assert r.ok and r.count_and_words() == (1, [5])
    for bad in (0, 5):
        r = await u.transact(kh.build_packet(kh.OP_POP, 1, bytes([bad])))
        assert r.code == kh.RC_BADARG
    check_no_errors(dut, u)


@cocotb.test()
async def test_bad_crc_nak_no_write(dut):
    u = await setup(dut)
    pkt = bytearray(kh.pkt_write(0, 10, [0xCAFEF00D, 1, 2, 3]))
    for pos in (3, 8, len(pkt) - 1):                   # corrupt addr, data, CRC
        bad = bytearray(pkt)
        bad[pos] ^= 0x10
        r = await u.transact(bad)
        assert r is not None and r.code == kh.RC_BADCRC and r.op == kh.OP_WRITE
    assert int(dut.dbg_writes.value) == 0 and await mem(dut, 0, 10) == 0
    bad = bytearray(kh.pkt_push(0, [9], seq=1))
    bad[4] ^= 1
    r = await u.transact(bad)
    assert r.code == kh.RC_BADCRC
    dut.dbg_eng.value = 0
    await Timer(1, unit="ps")
    assert int(dut.dbg_txf_count.value) == 0
    r = await u.transact(pkt)
    assert r.ok and await mem(dut, 0, 10) == 0xCAFEF00D
    check_no_errors(dut, u)


@cocotb.test()
async def test_garbage_resync(dut):
    u = await setup(dut)
    rng = random.Random(7)
    good = kh.pkt_write(1, 3, [0x5555AAAA])
    # 1) garbage without sync bytes: next packet is accepted immediately
    junk = bytes(rng.choice([b for b in range(256) if b != 0xA5]) for _ in range(40))
    await u.send(junk)
    r = await u.transact(good)
    assert r is not None and r.ok
    # 2) garbage with false syncs (A5 + valid-looking header that swallows bytes): host waits for the
    #    inter-byte timeout, then retries -> accepted
    for trial in range(5):
        junk = bytearray(rng.getrandbits(8) for _ in range(30))
        junk[rng.randrange(25)] = 0xA5
        junk[-3:] = bytes([0xA5, 0x10, 0x11])          # false sync + WRITE header (LEN 17) at the end
        u.rxbuf.clear()
        await u.send(junk)
        await ClockCycles(dut.clk, TIMEOUT_CLKS + 100)
        r = await u.transact(kh.pkt_write(1, 4 + trial, [trial]))
        assert r is not None and r.ok, f"trial {trial}: {r}"
        assert await mem(dut, 1, 4 + trial) == trial
    # 3) truncated packet followed (after timeout) by a full one
    await u.send(good[:6])
    await ClockCycles(dut.clk, TIMEOUT_CLKS + 100)
    r = await u.transact(good)
    assert r.ok
    # 4) framing error (stop bit low) mid packet aborts it; the next packet works
    await u.send(good[:4])
    await u.send_raw_bits([0] + [1, 0, 1, 0, 1, 0, 1, 0] + [0])
    await Timer(5 * BIT_PS, unit="ps")
    u.rxbuf.clear()
    await Timer(30 * BIT_PS, unit="ps")
    assert len(u.rxbuf) == 0, "aborted packet must not produce a response"
    r = await u.transact(kh.pkt_write(1, 20, [0x77]))
    assert r.ok and await mem(dut, 1, 20) == 0x77
    # 5) invalid header (unknown op) is dropped silently
    await u.send(bytes([0xA5, 0x90, 0x00, 0x00, 0x00]))
    r = await u.response(timeout_us=100)
    assert r is None
    check_no_errors(dut, u)


@cocotb.test()
async def test_back_to_back(dut):
    """Each packet starts the instant the previous response has been received (zero turnaround)."""
    u = await setup(dut)
    rng = random.Random(3)
    exp = {}
    for i in range(24):
        a = rng.randrange(64)
        w = rng.getrandbits(32)
        exp[a] = w
        u.rxbuf.clear()
        await u.send(kh.pkt_write(0, a, [w]))
        r = await u.response()
        assert r is not None and r.ok, f"packet {i}"
        st = await u.transact(kh.pkt_status(0))
        assert st is not None and st.ok
    for a, w in exp.items():
        assert await mem(dut, 0, a) == w
    # no idle time between bytes within a packet is the normal case (send() has none); also check with gaps
    await u.send(kh.pkt_write(0, 1, [0xABCD]), gap_bits=3)
    r = await u.response()
    assert r.ok and await mem(dut, 0, 1) == 0xABCD
    check_no_errors(dut, u)


@cocotb.test()
async def test_duplicate_suppression(dut):
    """A retried PUSH/POP (same CMD byte incl. seq != 0) is answered from the saved response, not re-executed."""
    u = await setup(dut)
    pkt = kh.pkt_push(2, [0x1234], seq=1)
    r1 = await u.transact(pkt)
    r2 = await u.transact(pkt)                         # e.g. the first ACK was lost
    assert r1 == r2 and r1.ok
    dut.dbg_eng.value = 2
    await Timer(1, unit="ps")
    assert int(dut.dbg_txf_count.value) == 1
    await fill(dut, 2, [0xAA, 0xBB])
    p = kh.pkt_pop(2, 1, seq=2)
    r1 = await u.transact(p)
    bad = bytearray(p)
    bad[-1] ^= 1
    assert (await u.transact(bad)).code == kh.RC_BADCRC  # a corrupted retry in between does not break dedup
    r2 = await u.transact(p)
    assert r1 == r2 and r1.count_and_words() == (1, [0xAA])
    r3 = await u.transact(kh.pkt_pop(2, 1, seq=3))
    assert r3.count_and_words() == (1, [0xBB])
    # seq 0 always executes
    r = await u.transact(kh.pkt_push(2, [5]))
    r = await u.transact(kh.pkt_push(2, [5]))
    assert int(dut.dbg_txf_count.value) == 3
    check_no_errors(dut, u)


async def _tolerance(dut, ppm):
    u = await setup(dut, bit_ps=int(BIT_PS * (1 + ppm / 1e6)))
    rng = random.Random(ppm)
    for a in range(0, 16, 4):
        ws = [rng.getrandbits(32) for _ in range(4)]
        r = await u.transact(kh.pkt_write(3, a, ws))
        assert r is not None and r.ok, f"{ppm} ppm: {r}"
        for i, w in enumerate(ws):
            assert await mem(dut, 3, a + i) == w
    await fill(dut, 3, [0xF00DFACE])
    r = await u.transact(kh.pkt_pop(3, 1, seq=1))
    assert r.ok and r.count_and_words() == (1, [0xF00DFACE])
    check_no_errors(dut, u)


@cocotb.test()
async def test_baud_slow_2pct(dut):
    await _tolerance(dut, +20000)


@cocotb.test()
async def test_baud_fast_2pct(dut):
    await _tolerance(dut, -20000)


@cocotb.test()
async def test_baud_slow_4pct(dut):
    await _tolerance(dut, +40000)


@cocotb.test()
async def test_baud_fast_4pct(dut):
    await _tolerance(dut, -40000)


@cocotb.test()
async def test_random_vs_python_model(dut):
    """Random packet mix (incl. corrupt ones) to the RTL and to kairos_host.LoaderModel: responses and memory match."""
    u = await setup(dut)
    model = kh.LoaderModel()
    rng = random.Random(42)
    for i in range(60):
        eng = rng.randrange(4)
        k = rng.randrange(7)
        seq = rng.randrange(4)
        if k == 0:
            pkt = kh.pkt_status(eng)
        elif k == 1:
            n = rng.randrange(1, 5)
            pkt = kh.pkt_write(eng, rng.choice([0, 7, 60, 63, 64, 65, 66, 67]), [rng.getrandbits(32) for _ in range(n)])
        elif k == 2:
            pkt = kh.pkt_push(eng, [rng.getrandbits(32) for _ in range(rng.randrange(1, 5))], seq)
        elif k == 3:
            pkt = kh.build_packet(kh.OP_POP, eng, bytes([rng.randrange(6)]), seq)
        elif k == 4:
            pkt = kh.build_packet(kh.OP_CTRL, eng, bytes([rng.choice([0, 1, 1, 2])]))
        elif k == 5:
            pkt = kh.pkt_read(eng, rng.randrange(68))
        else:
            pkt = bytearray(kh.pkt_write(eng, rng.randrange(64), [rng.getrandbits(32)]))
            pkt[rng.randrange(3, len(pkt))] ^= 1 << rng.randrange(8)
        if rng.random() < 0.3:                          # engine side activity, mirrored into the model
            w = rng.getrandbits(32)
            if len(model.rxf[eng]) < 4:
                model.rxf[eng].append(w)
            await fill(dut, eng, [w])
        exp = kh.parse_response(model.feed(pkt))
        got = await u.transact(pkt)
        assert got == exp, f"packet {i} {bytes(pkt).hex()}: RTL {got} model {exp}"
    for e in range(4):
        for a in range(68):
            assert await mem(dut, e, a) == model.mem[e][a], f"mem[{e}][{a}]"
    check_no_errors(dut, u)


@cocotb.test()
async def test_baud_fast_4p5pct(dut):
    """Edges of the measured tolerance window (-4.5 % .. +5 %; -5 % and +5.5 % fail): they pin the receiver's
    mid-bit sampling point, which the 2 % / 4 % tests leave 2 clocks of slack on. Added by the mutation campaign
    (docs/mutation.md): a mutant sampling 2 clocks late (HALF_END + 2) passed every other loader test."""
    await _tolerance(dut, -45000)


@cocotb.test()
async def test_baud_slow_5pct(dut):
    """See test_baud_fast_4p5pct."""
    await _tolerance(dut, +50000)


@cocotb.test()
async def test_abort_in_every_state(dut):
    """A framing error and an inter-byte timeout abort a partial packet in each header state (after the sync
    byte, after CMD, after LEN), so the very next packet is accepted. test_garbage_resync covers the body
    state only. Added by the mutation campaign (docs/mutation.md)."""
    u = await setup(dut)
    good = kh.pkt_write(1, 3, [0x1234ABCD])
    for n in (1, 2, 3):
        for how in ("framing", "timeout"):
            await u.send(good[:n])
            if how == "framing":
                await u.send_raw_bits([0] + [1, 0, 1, 0, 1, 0, 1, 0] + [0])
                await Timer(5 * BIT_PS, unit="ps")
            else:
                await ClockCycles(dut.clk, TIMEOUT_CLKS + 100)
            u.rxbuf.clear()
            r = await u.transact(good)
            assert r is not None and r.ok, f"{how} after {n} header byte(s): {r}"


@cocotb.test()
async def test_response_bytes_back_to_back(dut):
    """The response is sent 8N1 with no idle time between bytes: consecutive start bits are exactly 10 bit
    times apart (+1 clock for the hand-over). Added by the mutation campaign (docs/mutation.md): a mutant that
    sent two stop bits passed every other test, because the host side does not check timing."""
    from cocotb.triggers import RisingEdge
    u = await setup(dut)
    starts = []

    async def watch():
        clk = 0
        while True:
            await RisingEdge(dut.clk)
            clk += 1
            if int(dut.dut.t_go.value) and not int(dut.dut.t_busy.value):
                starts.append(clk)
    task = cocotb.start_soon(watch())
    r = await u.transact(kh.pkt_status(0))
    task.cancel()
    assert r is not None and r.ok
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(gaps) >= 8 and set(gaps) == {10 * 50 + 1}, gaps


@cocotb.test()
async def test_dedup_forgets_on_new_command(dut):
    """Duplicate suppression only covers an immediate retry: once a different command has arrived (even one
    that then fails its CRC), the earlier command is executed again. Added by the mutation campaign
    (docs/mutation.md): a mutant that never forgot the last command passed test_duplicate_suppression."""
    u = await setup(dut)
    a = kh.pkt_push(2, [0xA], seq=1)
    b = bytearray(kh.pkt_push(2, [0xB], seq=2))
    b[-1] ^= 1                                          # B fails its CRC (after its header was accepted)
    assert (await u.transact(a)).ok
    assert (await u.transact(bytes(b))).code == kh.RC_BADCRC
    assert (await u.transact(a)).ok                     # a new A, not a retry: executed again
    dut.dbg_eng.value = 2
    await Timer(1, unit="ps")
    assert int(dut.dbg_txf_count.value) == 2
    check_no_errors(dut, u)
