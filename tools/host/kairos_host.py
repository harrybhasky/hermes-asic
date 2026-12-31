#!/usr/bin/env python3
"""Kairos loader host library and command line (protocol: docs/loader-protocol.md).

Library layers:
  * sans-IO protocol: crc16(), build_packet(), parse_response(), ResponseParser — pure functions, no I/O.
    The cocotb test drives the RTL with these through its own async UART driver.
  * transports: SerialTransport (pyserial, imported lazily) and SimTransport (a pure-Python model of the
    loader + a stand-in core, LoaderModel), both with write(bytes) / read(n, timeout) -> bytes.
  * Client: stop-and-wait transactions with retry, load/verify/push/pop/status/reset.

CLI examples:
    python tools/host/kairos_host.py --port /dev/ttyUSB0 status
    python tools/host/kairos_host.py --port /dev/ttyUSB0 load examples/uart_tx.kasm --eng 0
    python tools/host/kairos_host.py --port /dev/ttyUSB0 push 0 0x41 0x42
    python tools/host/kairos_host.py --port /dev/ttyUSB0 pop 0 4
    python tools/host/kairos_host.py --sim load prog.kasm            # pure-Python model, no hardware
    python tools/host/kairos_host.py gen-rp2350 prog.kasm --eng 0 -o kairos_prog.py   # data for load_rp2350.py
"""
import argparse
import importlib.util
import pathlib
import struct
import sys
import time

PROTO_VERSION = 1
SYNC_REQ = 0xA5
SYNC_RSP = 0x5A
BURST = 4                  # max words per WRITE/PUSH/POP packet


def _isa_spec():
    # The generated ISA tables (isa/isa.yaml), loaded by path so tools/ need not be on sys.path.
    path = pathlib.Path(__file__).resolve().parent.parent / "kairos" / "isa_tables.py"
    spec = importlib.util.spec_from_file_location("_kairos_isa_tables", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SPEC


_ISA = _isa_spec()
IMEM_DEPTH = _ISA["imem_depth"]                     # 128: imem words live at addresses 0..IMEM_DEPTH-1
CFG_BASE = IMEM_DEPTH                               # cfg0..cfg3 live at addresses 128..131
ADDR_MAX = CFG_BASE + len(_ISA["engine_config"]) - 1
CFG1_ENABLE_BIT = _ISA["engine_config"]["cfg1"]["enable"]["lsb"]
assert ADDR_MAX <= 0xFF, "the write map must fit the 8-bit WRITE address byte"
LOADER_TIMEOUT_S = 0.006   # loader inter-byte timeout is 2^17 clocks = 5.2 ms at 25 MHz

OP_STATUS, OP_WRITE, OP_READ, OP_CTRL, OP_PUSH, OP_POP = range(6)
OP_NAMES = {OP_STATUS: "STATUS", OP_WRITE: "WRITE", OP_READ: "READ", OP_CTRL: "CTRL",
            OP_PUSH: "PUSH", OP_POP: "POP"}

RC_OK, RC_BADCRC, RC_BADARG, RC_FULL, RC_EMPTY, RC_UNSUP = range(6)
RC_NAMES = {RC_OK: "OK", RC_BADCRC: "BAD_CRC", RC_BADARG: "BAD_ARG", RC_FULL: "FULL",
            RC_EMPTY: "EMPTY", RC_UNSUP: "UNSUPPORTED"}


class ProtocolError(Exception):
    pass


class NakError(ProtocolError):
    def __init__(self, resp):
        super().__init__(f"{OP_NAMES.get(resp.op, resp.op)} -> {RC_NAMES.get(resp.code, resp.code)}")
        self.resp = resp


# --------------------------------------------------------------------------- CRC
def _crc_table():
    t = []
    for i in range(256):
        r = i << 8
        for _ in range(8):
            r = ((r << 1) ^ 0x1021) if r & 0x8000 else (r << 1)
        t.append(r & 0xFFFF)
    return t


_CRC_TABLE = _crc_table()


def crc16(data, crc=0xFFFF):
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no final XOR. crc16(b"123456789") == 0x29B1."""
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ _CRC_TABLE[((crc >> 8) ^ b) & 0xFF]
    return crc


# --------------------------------------------------------------------------- packets
def valid_len(op, n):
    if op == OP_STATUS:
        return n == 0
    if op == OP_WRITE:
        return n in (5, 9, 13, 17)
    if op in (OP_READ, OP_CTRL, OP_POP):
        return n == 1
    if op == OP_PUSH:
        return n in (4, 8, 12, 16)
    return False


def cmd_byte(op, eng, seq=0):
    if not (0 <= op <= 15 and 0 <= eng <= 3 and 0 <= seq <= 3):
        raise ValueError("bad op/eng/seq")
    return (op << 4) | (seq << 2) | eng


def build_packet(op, eng, payload=b"", seq=0):
    """A5 CMD LEN payload CRC_hi CRC_lo; CRC over CMD, LEN, payload."""
    payload = bytes(payload)
    if not valid_len(op, len(payload)):
        raise ValueError(f"payload length {len(payload)} not valid for {OP_NAMES.get(op, op)}")
    body = bytes([cmd_byte(op, eng, seq), len(payload)]) + payload
    c = crc16(body)
    return bytes([SYNC_REQ]) + body + bytes([c >> 8, c & 0xFF])


def words_le(words):
    return b"".join(struct.pack("<I", w & 0xFFFFFFFF) for w in words)


def pkt_status(eng=0, seq=0):
    return build_packet(OP_STATUS, eng, b"", seq)


def pkt_write(eng, addr, words, seq=0):
    if not 1 <= len(words) <= BURST:
        raise ValueError("WRITE carries 1-4 words")
    return build_packet(OP_WRITE, eng, bytes([addr]) + words_le(words), seq)


def pkt_read(eng, addr, seq=0):
    return build_packet(OP_READ, eng, bytes([addr]), seq)


def pkt_ctrl(eng, soft_reset=True, seq=0):
    return build_packet(OP_CTRL, eng, bytes([1 if soft_reset else 0]), seq)


def pkt_push(eng, words, seq=0):
    if not 1 <= len(words) <= BURST:
        raise ValueError("PUSH carries 1-4 words")
    return build_packet(OP_PUSH, eng, words_le(words), seq)


def pkt_pop(eng, n=1, seq=0):
    return build_packet(OP_POP, eng, bytes([n]), seq)


class Response:
    __slots__ = ("code", "op", "payload")

    def __init__(self, code, op, payload=b""):
        self.code, self.op, self.payload = code, op, bytes(payload)

    @property
    def ok(self):
        return self.code == RC_OK

    def encode(self):
        body = bytes([(self.code << 4) | self.op, len(self.payload)]) + self.payload
        c = crc16(body)
        return bytes([SYNC_RSP]) + body + bytes([c >> 8, c & 0xFF])

    def count_and_words(self):
        """PUSH/POP payload: (count, [words])."""
        if not self.payload:
            return 0, []
        n = self.payload[0]
        data = self.payload[1:]
        if len(data) % 4 or len(data) // 4 not in (0, n):
            raise ProtocolError("POP payload length does not match its count")
        return n, [struct.unpack_from("<I", data, 4 * i)[0] for i in range(len(data) // 4)]

    def status(self):
        p = self.payload
        if len(p) != 4:
            raise ProtocolError("STATUS payload must be 4 bytes")
        return {"proto": p[0], "halted": p[1] & 0xF, "rxf_empty": p[2] & 1, "txf_full": (p[2] >> 1) & 1,
                "readback": (p[2] >> 3) & 1, "burst": p[2] >> 4, "isa": p[3]}

    def __repr__(self):
        return f"Response({RC_NAMES.get(self.code, self.code)}, {OP_NAMES.get(self.op, self.op)}, {self.payload.hex()})"

    def __eq__(self, other):
        return isinstance(other, Response) and (self.code, self.op, self.payload) == (other.code, other.op, other.payload)


def parse_response(frame):
    """Parse one complete response frame (bytes). Raises ProtocolError on any framing problem."""
    frame = bytes(frame)
    if len(frame) < 5:
        raise ProtocolError("response too short")
    if frame[0] != SYNC_RSP:
        raise ProtocolError(f"bad response sync 0x{frame[0]:02x}")
    n = frame[2]
    if n > 17:
        raise ProtocolError(f"bad response length {n}")
    if len(frame) != n + 5:
        raise ProtocolError(f"response length mismatch: {len(frame)} bytes for RLEN {n}")
    if crc16(frame[1:]) != 0:
        raise ProtocolError("response CRC error")
    return Response(frame[1] >> 4, frame[1] & 0xF, frame[3:3 + n])


class ResponseParser:
    """Incremental parser: feed() arbitrary byte chunks, get complete Responses. Garbage before a sync byte is
    skipped; a frame with a bad CRC or length is counted in .errors and scanning resumes after its sync byte."""

    def __init__(self):
        self.buf = bytearray()
        self.errors = 0
        self.skipped = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(bytes([SYNC_RSP]))
            if i < 0:
                self.skipped += len(self.buf)
                self.buf.clear()
                return out
            if i:
                self.skipped += i
                del self.buf[:i]
            if len(self.buf) < 3:
                return out
            n = self.buf[2]
            if n > 17:
                self.errors += 1
                del self.buf[:1]
                continue
            if len(self.buf) < n + 5:
                return out
            frame = bytes(self.buf[:n + 5])
            try:
                out.append(parse_response(frame))
                del self.buf[:n + 5]
            except ProtocolError:
                self.errors += 1
                del self.buf[:1]


# --------------------------------------------------------------------------- transports
class SerialTransport:
    """pyserial transport (USB-UART adapter on the Pmods: ui_in[3] = INPUT pin 4, uo_out[4] = OUTPUT pin 7)."""

    def __init__(self, port, baud=500_000):
        import serial  # lazy: only needed for real hardware
        self.s = serial.Serial(port, baud, timeout=0.05)

    def write(self, data):
        self.s.write(data)
        self.s.flush()

    def read(self, n, timeout):
        self.s.timeout = timeout
        return self.s.read(n)

    def flush_input(self):
        self.s.reset_input_buffer()


class LoaderModel:
    """Byte-level Python reference model of kairos_loader + a stand-in core (memory, 4-deep FIFOs per engine).
    Mirrors the RTL decisions: header check, CRC, duplicate suppression, partial push/pop, codes."""

    def __init__(self, neng=4, fifo_depth=4):
        self.mem = [[0] * (ADDR_MAX + 1) for _ in range(neng)]
        self.txf = [[] for _ in range(neng)]   # host -> engine
        self.rxf = [[] for _ in range(neng)]   # engine -> host
        self.halted = 0
        self.depth = fifo_depth
        self.resets = [0] * neng
        self.writes = 0
        self.last_cmd = 0
        self.saved = None
        self.st = "HUNT"
        self.drop_next_response = 0           # test hook: lose N responses
        self.corrupt_next_request = 0         # test hook: flip a bit in N requests

    def feed(self, data):
        """Feed request bytes, return response bytes."""
        out = b""
        for b in bytes(data):
            out += self._byte(b)
        return out

    def _byte(self, b):
        if self.st == "HUNT":
            if b == SYNC_REQ:
                self.st, self.hdr = "CMD", []
            return b""
        if self.st == "CMD":
            self.cmd, self.st = b, "LEN"
            return b""
        if self.st == "LEN":
            if not valid_len(self.cmd >> 4, b):
                self.st = "HUNT"
                return b""
            if self.cmd != self.last_cmd:
                self.last_cmd = 0
            self.len, self.body, self.st = b, bytearray(), "BODY"
            return b""
        self.body.append(b)
        if len(self.body) < self.len + 2:
            return b""
        self.st = "HUNT"
        if self.corrupt_next_request:
            self.corrupt_next_request -= 1
            self.body[0] ^= 0x01
        resp = self._execute()
        if self.drop_next_response:
            self.drop_next_response -= 1
            return b""
        return resp.encode()

    def _execute(self):
        op, eng, seq = self.cmd >> 4, self.cmd & 3, (self.cmd >> 2) & 3
        if crc16(bytes([self.cmd, self.len]) + bytes(self.body)) != 0:
            return Response(RC_BADCRC, op)
        dup = seq != 0 and self.cmd == self.last_cmd
        self.last_cmd = self.cmd
        if dup and self.saved is not None:
            return self.saved
        p = bytes(self.body[:self.len])
        r = self._run(op, eng, p)
        self.saved = r
        return r

    def _run(self, op, eng, p):
        if op == OP_STATUS:
            flags = (BURST << 4) | (int(len(self.txf[eng]) >= self.depth) << 1) | int(not self.rxf[eng])
            return Response(RC_OK, op, bytes([PROTO_VERSION, self.halted & 0xF, flags, 0]))
        if op == OP_READ:
            return Response(RC_UNSUP, op)
        if op == OP_CTRL:
            if p[0] & 0xFE:
                return Response(RC_BADARG, op)
            if p[0] & 1:
                self.resets[eng] += 1
                self.txf[eng].clear()
                self.rxf[eng].clear()
            return Response(RC_OK, op)
        if op == OP_WRITE:
            addr, n = p[0], (len(p) - 1) // 4
            if addr + n - 1 > ADDR_MAX:
                return Response(RC_BADARG, op)
            for i in range(n):
                self.mem[eng][addr + i] = struct.unpack_from("<I", p, 1 + 4 * i)[0]
                self.writes += 1
            return Response(RC_OK, op)
        if op == OP_PUSH:
            n = len(p) // 4
            done = 0
            for i in range(n):
                if len(self.txf[eng]) >= self.depth:
                    return Response(RC_FULL, op, bytes([done]))
                self.txf[eng].append(struct.unpack_from("<I", p, 4 * i)[0])
                done += 1
            return Response(RC_OK, op, bytes([done]))
        if op == OP_POP:
            n = p[0]
            if not 1 <= n <= BURST:
                return Response(RC_BADARG, op)
            got = []
            for _ in range(n):
                if not self.rxf[eng]:
                    return Response(RC_EMPTY, op, bytes([len(got)]) + words_le(got))
                got.append(self.rxf[eng].pop(0))
            return Response(RC_OK, op, bytes([len(got)]) + words_le(got))
        raise AssertionError("header check should have rejected this op")


class SimTransport:
    """Pure-Python transport: requests go to a LoaderModel (or any object with feed(bytes) -> bytes, e.g. a
    cocotb-backed adapter that runs the RTL synchronously)."""

    def __init__(self, model=None):
        self.model = model if model is not None else LoaderModel()
        self.rxq = bytearray()

    def write(self, data):
        self.rxq += self.model.feed(data)

    def read(self, n, timeout):
        d = bytes(self.rxq[:n])
        del self.rxq[:n]
        return d

    def flush_input(self):
        self.rxq.clear()


# --------------------------------------------------------------------------- client
class Client:
    def __init__(self, transport, retries=4, timeout=0.05, log=None):
        self.t = transport
        self.retries = retries
        self.timeout = timeout
        self.log = log
        self.seq = 0
        self.stats = {"tx_packets": 0, "tx_bytes": 0, "rx_bytes": 0, "retries": 0}
        self._cfg = {}   # last cfg words written per engine (for enable())

    def _next_seq(self):
        self.seq = self.seq % 3 + 1   # 1, 2, 3, 1, ...: 0 is reserved for "always execute"
        return self.seq

    def _read_response(self):
        hdr = self.t.read(3, self.timeout)
        while hdr and hdr[0] != SYNC_RSP:      # skip line noise before the sync byte
            hdr = hdr[1:] + self.t.read(1, self.timeout)
        if len(hdr) < 3:
            raise ProtocolError("response timeout")
        rest = self.t.read(hdr[2] + 2, self.timeout) if hdr[2] <= 17 else b""
        self.stats["rx_bytes"] += 3 + len(rest)
        return parse_response(hdr + rest)

    def transact(self, build, op):
        """build(seq) -> packet. Non-idempotent ops (PUSH/POP) use a rotating sequence number so a retry after a
        lost response is answered from the loader's saved response instead of being executed twice."""
        seq = self._next_seq() if op in (OP_PUSH, OP_POP) else 0
        pkt = build(seq)
        last = None
        for attempt in range(self.retries + 1):
            if attempt:
                self.stats["retries"] += 1
                time.sleep(LOADER_TIMEOUT_S * 2)   # let the loader's inter-byte timeout flush a partial packet
                if hasattr(self.t, "flush_input"):
                    self.t.flush_input()
            self.t.write(pkt)
            self.stats["tx_packets"] += 1
            self.stats["tx_bytes"] += len(pkt)
            try:
                r = self._read_response()
            except ProtocolError as e:
                last = e
                continue
            if r.op != op:
                last = ProtocolError(f"response for op {r.op}, expected {op}")
                continue
            if r.code == RC_BADCRC:
                last = NakError(r)
                continue
            return r
        raise ProtocolError(f"{OP_NAMES[op]} failed after {self.retries + 1} attempts: {last}")

    # -- commands
    def status(self, eng=0):
        r = self.transact(lambda s: pkt_status(eng, s), OP_STATUS)
        st = r.status()
        if st["proto"] != PROTO_VERSION:
            raise ProtocolError(f"loader protocol version {st['proto']}, host speaks {PROTO_VERSION}")
        return st

    def write(self, eng, addr, words):
        for i in range(0, len(words), BURST):
            chunk = words[i:i + BURST]
            r = self.transact(lambda s, a=addr + i, c=chunk: pkt_write(eng, a, c, s), OP_WRITE)
            if not r.ok:
                raise NakError(r)
            if addr + i <= ADDR_MAX and addr + i + len(chunk) > CFG_BASE:
                for j, w in enumerate(chunk):
                    if addr + i + j >= CFG_BASE:
                        self._cfg.setdefault(eng, {})[addr + i + j - CFG_BASE] = w

    def read(self, eng, addr):
        """Returns the word, or None when the loader reports UNSUPPORTED (no read port in this silicon)."""
        r = self.transact(lambda s: pkt_read(eng, addr, s), OP_READ)
        if r.code == RC_UNSUP:
            return None
        if not r.ok or len(r.payload) != 4:
            raise NakError(r)
        return struct.unpack("<I", r.payload)[0]

    def soft_reset(self, eng):
        r = self.transact(lambda s: pkt_ctrl(eng, True, s), OP_CTRL)
        if not r.ok:
            raise NakError(r)

    def enable(self, eng, on=True):
        """cfg1.enable lives in the config word; rewrite cfg1 from the last value this client wrote."""
        c1 = self._cfg.get(eng, {}).get(1)
        if c1 is None:
            raise ProtocolError("enable(): cfg1 for this engine was not written by this client")
        c1 = (c1 | (1 << CFG1_ENABLE_BIT)) if on else (c1 & ~(1 << CFG1_ENABLE_BIT))
        self.write(eng, CFG_BASE + 1, [c1])

    def push(self, eng, words):
        """Push words into the engine TX FIFO; waits (polls) while the FIFO is full. Returns words pushed."""
        done = 0
        stalls = 0
        while done < len(words):
            chunk = words[done:done + BURST]
            r = self.transact(lambda s, c=chunk: pkt_push(eng, c, s), OP_PUSH)
            n, _ = r.count_and_words()
            done += n
            if r.code == RC_FULL:
                stalls += 1
                if stalls > 1000:
                    raise ProtocolError("TX FIFO stayed full")
            elif not r.ok:
                raise NakError(r)
        return done

    def pop(self, eng, n=1):
        """Pop up to n words from the engine RX FIFO; returns the list (shorter if the FIFO ran empty)."""
        out = []
        while len(out) < n:
            k = min(BURST, n - len(out))
            r = self.transact(lambda s, k=k: pkt_pop(eng, k, s), OP_POP)
            if r.code not in (RC_OK, RC_EMPTY):
                raise NakError(r)
            _, words = r.count_and_words()
            out += words
            if r.code == RC_EMPTY:
                break
        return out

    def load(self, eng, words, cfg, start=True, verify=True):
        """Load a program: stop the engine, write imem and cfg, soft-reset, then enable (if cfg1 asks for it).
        Every write is CRC-checked and ACKed. Returns a dict with timing and verification results."""
        t0 = time.time()
        cfg = list(cfg)
        if len(words) > IMEM_DEPTH or len(cfg) != 4:
            raise ValueError("program too long or cfg not 4 words")
        st = self.status(eng)          # also checks the protocol version and clears duplicate state
        en = cfg[1] & (1 << CFG1_ENABLE_BIT)
        cfg_off = cfg[:]
        cfg_off[1] &= ~(1 << CFG1_ENABLE_BIT)
        self.write(eng, CFG_BASE + 1, [cfg_off[1]])     # stop the engine first
        self.write(eng, 0, list(words))
        self.write(eng, CFG_BASE, cfg_off)
        self.soft_reset(eng)
        if start and en:
            self.write(eng, CFG_BASE + 1, [cfg[1]])
        self._cfg.setdefault(eng, {})[1] = cfg[1] if (start and en) else cfg_off[1]
        res = {"words": len(words), "status": st, "seconds": time.time() - t0, "verified": "acked"}
        if verify:
            res["verified"] = self.verify(eng, words, cfg)
        return res

    def verify(self, eng, words, cfg):
        """Read back imem/cfg if the loader supports it. Returns 'readback-ok', or 'acked' when READ is
        unsupported (every write was still CRC-checked and acknowledged). Raises on a mismatch."""
        if self.read(eng, 0) is None:
            return "acked"
        for a, w in list(enumerate(words)) + [(CFG_BASE + i, c) for i, c in enumerate(cfg)]:
            got = self.read(eng, a)
            if got != w:
                raise ProtocolError(f"readback mismatch at {a}: got 0x{got:08x}, wrote 0x{w:08x}")
        return "readback-ok"


# --------------------------------------------------------------------------- program helpers
def assemble_file(path):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
    from kairos.asm import assemble
    p = pathlib.Path(path)
    prog = assemble(p.read_text(), p.stem)
    c = prog.config_words()
    return prog, list(prog.words), [c["cfg0"], c["cfg1"], c["cfg2"], c["cfg3"]]


def gen_rp2350_module(programs):
    """programs: list of (name, eng, words, cfg). Returns Python source for load_rp2350.py's data module."""
    lines = ["# Generated by tools/host/kairos_host.py gen-rp2350 - do not edit.",
             "CFG_BASE = %d             # write address of cfg0 (= program memory depth)" % CFG_BASE,
             "CFG1_ENABLE_BIT = %d" % CFG1_ENABLE_BIT,
             "PROGRAMS = ["]
    for name, eng, words, cfg in programs:
        lines.append("    {'name': %r, 'eng': %d," % (name, eng))
        lines.append("     'cfg': [%s]," % ", ".join("0x%08x" % c for c in cfg))
        lines.append("     'words': [")
        for i in range(0, len(words), 4):
            lines.append("        " + ", ".join("0x%08x" % w for w in words[i:i + 4]) + ",")
        lines.append("     ]},")
    lines.append("]")
    return "\n".join(lines) + "\n"


def _int(s):
    return int(s, 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--port", help="serial port (pyserial)")
    g.add_argument("--sim", action="store_true", help="use the pure-Python loader model")
    ap.add_argument("--baud", type=int, default=500_000, help="= f_clk / CLKS_PER_BIT (default 500 kbaud at 25 MHz)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status"); s.add_argument("--eng", type=int, default=0)
    s = sub.add_parser("load"); s.add_argument("kasm"); s.add_argument("--eng", type=int, default=0)
    s.add_argument("--no-start", action="store_true")
    s = sub.add_parser("verify"); s.add_argument("kasm"); s.add_argument("--eng", type=int, default=0)
    s = sub.add_parser("reset"); s.add_argument("eng", type=int)
    s = sub.add_parser("push"); s.add_argument("eng", type=int); s.add_argument("words", type=_int, nargs="+")
    s = sub.add_parser("pop"); s.add_argument("eng", type=int); s.add_argument("n", type=int, nargs="?", default=1)
    s = sub.add_parser("gen-rp2350", help="write a data module for load_rp2350.py")
    s.add_argument("kasm", nargs="+", help="file.kasm[@eng] (default engine = position)")
    s.add_argument("-o", "--out", default="kairos_prog.py")
    args = ap.parse_args(argv)

    if args.cmd == "gen-rp2350":
        progs = []
        for i, spec in enumerate(args.kasm):
            path, _, e = spec.partition("@")
            prog, words, cfg = assemble_file(path)
            progs.append((prog.name, int(e) if e else i, words, cfg))
        pathlib.Path(args.out).write_text(gen_rp2350_module(progs))
        print(f"wrote {args.out}: " + ", ".join(f"{n}@{e} ({len(w)} words)" for n, e, w, _ in progs))
        return 0

    if args.sim:
        t = SimTransport()
    elif args.port:
        t = SerialTransport(args.port, args.baud)
    else:
        ap.error("need --port or --sim")
    cl = Client(t)
    if args.cmd == "status":
        print(cl.status(args.eng))
    elif args.cmd == "load":
        prog, words, cfg = assemble_file(args.kasm)
        r = cl.load(args.eng, words, cfg, start=not args.no_start)
        print(f"loaded {prog.name} ({r['words']} words) into engine {args.eng} in {r['seconds'] * 1e3:.1f} ms, "
              f"verify: {r['verified']}, retries: {cl.stats['retries']}")
    elif args.cmd == "verify":
        prog, words, cfg = assemble_file(args.kasm)
        print(cl.verify(args.eng, words, cfg))
    elif args.cmd == "reset":
        cl.soft_reset(args.eng)
    elif args.cmd == "push":
        print(f"pushed {cl.push(args.eng, args.words)}")
    elif args.cmd == "pop":
        print(" ".join(f"0x{w:08x}" for w in cl.pop(args.eng, args.n)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
