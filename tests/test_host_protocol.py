"""Unit tests for the Kairos loader host library (tools/host/kairos_host.py) and the MicroPython loader."""
import importlib
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "host"))

import kairos_host as kh  # noqa: E402


# --------------------------------------------------------------------------- CRC
@pytest.mark.parametrize("data,crc", [
    (b"123456789", 0x29B1),   # CRC-16/CCITT-FALSE check value
    (b"", 0xFFFF),
    (b"A", 0xB915),
    (bytes([0x01, 0x00]), None),
])
def test_crc_known_vectors(data, crc):
    if crc is None:                                    # independent bitwise reference
        r = 0xFFFF
        for b in data:
            r ^= b << 8
            for _ in range(8):
                r = ((r << 1) ^ 0x1021) & 0xFFFF if r & 0x8000 else (r << 1) & 0xFFFF
        crc = r
    assert kh.crc16(data) == crc


def test_crc_residue_zero():
    body = b"\x10\x05\x00\x01\x02\x03\x04"
    c = kh.crc16(body)
    assert kh.crc16(body + bytes([c >> 8, c & 0xFF])) == 0


# --------------------------------------------------------------------------- packet encode
def test_status_packet_bytes():
    p = kh.pkt_status(eng=1)
    assert p[:3] == bytes([0xA5, 0x01, 0x00])
    assert len(p) == 5
    assert kh.crc16(p[1:]) == 0


def test_write_packet_layout():
    p = kh.pkt_write(2, 64, [0x11223344, 0xAABBCCDD])
    assert p[0] == 0xA5 and p[1] == 0x12 and p[2] == 9
    assert p[3] == 64
    assert p[4:12] == bytes([0x44, 0x33, 0x22, 0x11, 0xDD, 0xCC, 0xBB, 0xAA])
    assert kh.crc16(p[1:]) == 0


def test_seq_field():
    p = kh.pkt_push(3, [1], seq=2)
    assert p[1] == (kh.OP_PUSH << 4) | (2 << 2) | 3


@pytest.mark.parametrize("op,n", [(kh.OP_STATUS, 1), (kh.OP_WRITE, 4), (kh.OP_WRITE, 21), (kh.OP_PUSH, 5),
                                  (kh.OP_PUSH, 0), (kh.OP_POP, 2), (9, 0)])
def test_bad_lengths_rejected(op, n):
    with pytest.raises(ValueError):
        kh.build_packet(op, 0, bytes(n))


def test_burst_limits():
    with pytest.raises(ValueError):
        kh.pkt_write(0, 0, [0] * 5)
    with pytest.raises(ValueError):
        kh.pkt_push(0, [])
    with pytest.raises(ValueError):
        kh.cmd_byte(0, 4)


# --------------------------------------------------------------------------- response decode / framing errors
def test_response_roundtrip():
    r = kh.Response(kh.RC_EMPTY, kh.OP_POP, bytes([1, 4, 3, 2, 1]))
    f = r.encode()
    assert f[0] == 0x5A and f[1] == 0x45 and f[2] == 5
    assert kh.parse_response(f) == r
    assert r.count_and_words() == (1, [0x01020304])


def test_status_decode():
    r = kh.Response(kh.RC_OK, kh.OP_STATUS, bytes([1, 0x05, 0x41, 0]))
    st = r.status()
    assert st == {"proto": 1, "halted": 5, "rxf_empty": 1, "txf_full": 0, "readback": 0, "burst": 4, "isa": 0}


@pytest.mark.parametrize("mutate,msg", [
    (lambda f: f[:4], "short"),
    (lambda f: b"\x00" + f[1:], "sync"),
    (lambda f: f[:-1] + bytes([f[-1] ^ 1]), "CRC"),
    (lambda f: f[:2] + b"\x12" + f[3:], "length"),
    (lambda f: f + b"\x00", "mismatch"),
])
def test_framing_errors(mutate, msg):
    f = kh.Response(kh.RC_OK, kh.OP_STATUS, bytes([1, 0, 0x41, 0])).encode()
    with pytest.raises(kh.ProtocolError, match=msg):
        kh.parse_response(mutate(f))


def test_stream_parser_resync():
    a = kh.Response(kh.RC_OK, kh.OP_WRITE).encode()
    b = kh.Response(kh.RC_FULL, kh.OP_PUSH, b"\x02").encode()
    bad = bytearray(a)
    bad[3] ^= 0xFF                                     # corrupt CRC
    p = kh.ResponseParser()
    out = []
    stream = b"\x00\xff\x13" + bytes(bad) + b"\x5a\x99" + a + b
    for i in range(0, len(stream), 3):                 # arbitrary chunking
        out += p.feed(stream[i:i + 3])
    assert out[-2:] == [kh.parse_response(a), kh.parse_response(b)]
    assert p.errors >= 1


# --------------------------------------------------------------------------- client against the Python model
def test_client_load_and_fifos():
    m = kh.LoaderModel()
    c = kh.Client(kh.SimTransport(m))
    words = list(range(0x1000, 0x1000 + kh.IMEM_DEPTH))           # a full program memory
    cfg = [0xA, 0xB | (1 << kh.CFG1_ENABLE_BIT), 0xC, 0xD]
    r = c.load(1, words, cfg)
    assert r["verified"] == "acked"
    assert m.mem[1][:kh.IMEM_DEPTH] == words and m.mem[1][kh.CFG_BASE:kh.CFG_BASE + 4] == cfg
    assert m.resets[1] == 1
    assert c.push(0, [1, 2, 3]) == 3
    assert m.txf[0] == [1, 2, 3]
    m.rxf[0] = [7, 8]
    assert c.pop(0, 4) == [7, 8]
    assert c.pop(0, 1) == []


def test_client_push_backpressure():
    m = kh.LoaderModel()
    c = kh.Client(kh.SimTransport(m))
    r = c.transact(lambda s: kh.pkt_push(0, [1, 2, 3, 4], s), kh.OP_PUSH)
    assert r.ok
    r = c.transact(lambda s: kh.pkt_push(0, [5, 6], s), kh.OP_PUSH)
    assert r.code == kh.RC_FULL and r.count_and_words()[0] == 0


def test_client_retry_on_bad_crc_and_dedup(monkeypatch):
    m = kh.LoaderModel()
    c = kh.Client(kh.SimTransport(m))
    monkeypatch.setattr(kh.time, "sleep", lambda s: None)  # speed: no real back-off in unit tests
    m.corrupt_next_request = 1
    c.write(0, 5, [0xDEAD])
    assert m.mem[0][5] == 0xDEAD and c.stats["retries"] == 1
    m.drop_next_response = 1                           # PUSH executed but its ACK lost -> retry must not re-push
    assert c.push(0, [9]) == 1
    assert m.txf[0] == [9]


def test_client_badarg():
    c = kh.Client(kh.SimTransport())
    with pytest.raises(kh.NakError):
        c.write(0, kh.CFG_BASE + 2, [1, 2, 3])         # cfg2..cfg3 and one past cfg3


# --------------------------------------------------------------------------- MicroPython script under CPython
def test_rp2350_script_with_fake_uart(monkeypatch):
    model = kh.LoaderModel()

    class FakeUART:
        def __init__(self, *a, **k):
            self.q = bytearray()

        def write(self, b):
            self.q += model.feed(bytes(b))

        def read(self, n=None):
            n = len(self.q) if n is None else n
            d = bytes(self.q[:n])
            del self.q[:n]
            return d or None

        def any(self):
            return len(self.q)

    machine = types.ModuleType("machine")
    machine.UART = FakeUART
    machine.Pin = lambda n: n
    monkeypatch.setitem(sys.modules, "machine", machine)
    t = importlib.import_module("time")
    monkeypatch.setattr(t, "ticks_ms", lambda: 0, raising=False)
    monkeypatch.setattr(t, "ticks_diff", lambda a, b: a - b, raising=False)
    monkeypatch.setattr(t, "sleep_ms", lambda ms: None, raising=False)
    prog = types.ModuleType("kairos_prog_test")
    prog.CFG_BASE, prog.CFG1_ENABLE_BIT = kh.CFG_BASE, kh.CFG1_ENABLE_BIT   # as gen-rp2350 writes them
    prog.PROGRAMS = [{"name": "p", "eng": 1, "cfg": [1, 2 | (1 << kh.CFG1_ENABLE_BIT), 3, 4],
                      "words": [10, 11, 12, 13, 14]}]
    monkeypatch.setitem(sys.modules, "kairos_prog_test", prog)
    lr = importlib.import_module("load_rp2350")
    st = lr.run("kairos_prog_test", select=False)
    assert st["proto"] == 1
    assert model.mem[1][:5] == [10, 11, 12, 13, 14]
    assert model.mem[1][kh.CFG_BASE:kh.CFG_BASE + 4] == [1, 2 | (1 << kh.CFG1_ENABLE_BIT), 3, 4]
    model.rxf[1] = [0xCAFE]
    assert lr.pop(1, 2) == [0xCAFE]
    with pytest.raises(lr.LoaderError, match="full"):  # 4 words fit; the 5th stalls until max_stalls
        lr.push(1, [1, 2, 3, 4, 5], max_stalls=3)
    assert model.txf[1] == [1, 2, 3, 4]
