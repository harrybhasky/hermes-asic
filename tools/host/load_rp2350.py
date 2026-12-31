# Kairos program loader for the Tiny Tapeout demo board (RP2350, MicroPython).
#
# The chip loses its program every time the project is (re)selected, so loading is one call:
#
#   1. On the PC:  python tools/host/kairos_host.py gen-rp2350 prog.kasm[@eng] ... -o kairos_prog.py
#   2. Copy both:  mpremote fs cp tools/host/load_rp2350.py kairos_prog.py :
#   3. On board:   import load_rp2350; load_rp2350.run()        (or: mpremote exec "import load_rp2350; load_rp2350.run()")
#
# run() optionally selects the project and starts its clock through the TT SDK, then opens UART1
# (TX = GPIO20 = ui_in[3], RX = GPIO37 = uo_out[4]) at clock_hz / 50 baud and loads every program in
# kairos_prog.PROGRAMS with CRC-checked, ACKed packets (docs/loader-protocol.md).
# Set the project clock BEFORE opening the UART: changing the clock may change the RP system clock.
#
# MicroPython-compatible on purpose: no f-strings, typing, dataclasses or struct; % formatting only.

import time
from machine import UART, Pin

PROTO_VERSION = 1
SYNC_REQ = 0xA5
SYNC_RSP = 0x5A
BURST = 4
# Chip address map / cfg1.enable position. These defaults match isa/isa.yaml at the time of writing;
# run() replaces them with the CFG_BASE / CFG1_ENABLE_BIT that gen-rp2350 writes into the data module.
CFG_BASE = 128
ENABLE_BIT = 1 << 28
OP_STATUS = 0
OP_WRITE = 1
OP_READ = 2
OP_CTRL = 3
OP_PUSH = 4
OP_POP = 5
RC_OK = 0
RC_BADCRC = 1
RC_FULL = 3
RC_EMPTY = 4
RC_UNSUP = 5
RC_NAMES = ("OK", "BAD_CRC", "BAD_ARG", "FULL", "EMPTY", "UNSUPPORTED")

_uart = None
_seq = 0
stats = {"packets": 0, "retries": 0}


class LoaderError(Exception):
    pass


def crc16(data, crc=0xFFFF):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _le(words):
    out = bytearray()
    for w in words:
        out.append(w & 0xFF)
        out.append((w >> 8) & 0xFF)
        out.append((w >> 16) & 0xFF)
        out.append((w >> 24) & 0xFF)
    return out


def _word(b, i):
    return b[i] | (b[i + 1] << 8) | (b[i + 2] << 16) | (b[i + 3] << 24)


def packet(op, eng, payload, seq=0):
    body = bytearray([(op << 4) | (seq << 2) | eng, len(payload)])
    body.extend(payload)
    c = crc16(body)
    pkt = bytearray([SYNC_REQ])
    pkt.extend(body)
    pkt.append(c >> 8)
    pkt.append(c & 0xFF)
    return pkt


def open_uart(baud=500000):
    global _uart
    _uart = UART(1, baudrate=baud, bits=8, parity=None, stop=1, tx=Pin(20), rx=Pin(37),
                 timeout=50, timeout_char=5, rxbuf=256)
    return _uart


def _read(n):
    got = bytearray()
    t0 = time.ticks_ms()
    while len(got) < n:
        d = _uart.read(n - len(got))
        if d:
            got.extend(d)
        elif time.ticks_diff(time.ticks_ms(), t0) > 50:
            break
    return got


def _drain():
    while _uart.any():
        _uart.read()


def _response():
    h = _read(1)
    while h and h[0] != SYNC_RSP:      # skip noise before the sync byte
        h = _read(1)
    if not h:
        raise LoaderError("timeout")
    h.extend(_read(2))
    if len(h) < 3 or h[2] > 17:
        raise LoaderError("bad header")
    rest = _read(h[2] + 2)
    if len(rest) != h[2] + 2:
        raise LoaderError("short response")
    frame = h[1:] + rest
    if crc16(frame) != 0:
        raise LoaderError("response CRC")
    return frame[0] >> 4, frame[0] & 0xF, bytes(rest[:h[2]])


def transact(op, eng, payload, retries=4):
    """Stop-and-wait with retry. PUSH/POP use a rotating sequence number so a retry is never executed twice."""
    global _seq
    seq = 0
    if op == OP_PUSH or op == OP_POP:
        _seq = _seq % 3 + 1
        seq = _seq
    pkt = packet(op, eng, payload, seq)
    err = None
    for attempt in range(retries + 1):
        if attempt:
            stats["retries"] += 1
            time.sleep_ms(6)               # > loader inter-byte timeout: flushes a partial packet
            _drain()
        _uart.write(pkt)
        stats["packets"] += 1
        try:
            code, rop, pay = _response()
        except LoaderError as e:
            err = e
            continue
        if rop != op or code == RC_BADCRC:
            err = LoaderError("NAK " + RC_NAMES[code] if code < len(RC_NAMES) else "NAK")
            continue
        return code, pay
    raise LoaderError("op %d failed: %s" % (op, err))


def _check(code, what):
    if code != RC_OK:
        raise LoaderError("%s: %s" % (what, RC_NAMES[code] if code < len(RC_NAMES) else str(code)))


def status(eng=0):
    code, p = transact(OP_STATUS, eng, b"")
    _check(code, "status")
    if p[0] != PROTO_VERSION:
        raise LoaderError("loader protocol version %d, expected %d" % (p[0], PROTO_VERSION))
    return {"proto": p[0], "halted": p[1] & 15, "rxf_empty": p[2] & 1, "txf_full": (p[2] >> 1) & 1,
            "readback": (p[2] >> 3) & 1, "isa": p[3]}


def write(eng, addr, words):
    i = 0
    while i < len(words):
        chunk = words[i:i + BURST]
        pay = bytearray([addr + i])
        pay.extend(_le(chunk))
        code, _ = transact(OP_WRITE, eng, pay)
        _check(code, "write @%d" % (addr + i))
        i += BURST


def read(eng, addr):
    code, p = transact(OP_READ, eng, bytearray([addr]))
    if code == RC_UNSUP:
        return None
    _check(code, "read @%d" % addr)
    return _word(p, 0)


def soft_reset(eng):
    code, _ = transact(OP_CTRL, eng, b"\x01")
    _check(code, "soft_reset")


def push(eng, words, max_stalls=1000):
    done = 0
    stalls = 0
    while done < len(words):
        code, p = transact(OP_PUSH, eng, _le(words[done:done + BURST]))
        done += p[0]
        if code == RC_FULL:
            stalls += 1
            if stalls > max_stalls:
                raise LoaderError("TX FIFO stayed full")
        else:
            _check(code, "push")
    return done


def pop(eng, n=1):
    out = []
    while len(out) < n:
        k = min(BURST, n - len(out))
        code, p = transact(OP_POP, eng, bytearray([k]))
        if code != RC_OK and code != RC_EMPTY:
            _check(code, "pop")
        for i in range(p[0]):
            out.append(_word(p, 1 + 4 * i))
        if code == RC_EMPTY:
            break
    return out


def load(eng, words, cfg, start=True):
    """Stop engine, write imem + cfg, soft reset, enable. Returns 'readback-ok' or 'acked'."""
    status(eng)                                   # version check; clears the loader's duplicate filter
    cfg_off = list(cfg)
    cfg_off[1] &= ~ENABLE_BIT
    write(eng, CFG_BASE + 1, [cfg_off[1]])        # stop the engine while its imem changes
    write(eng, 0, list(words))
    write(eng, CFG_BASE, cfg_off)
    soft_reset(eng)
    if start and (cfg[1] & ENABLE_BIT):
        write(eng, CFG_BASE + 1, [cfg[1]])
    return verify(eng, words, cfg_off if not start else cfg)


def verify(eng, words, cfg):
    if read(eng, 0) is None:
        return "acked"                            # no read port: every write was CRC-checked and ACKed
    for a in range(len(words)):
        w = read(eng, a)
        if w != words[a]:
            raise LoaderError("readback mismatch at %d: %08x != %08x" % (a, w, words[a]))
    for i in range(4):
        w = read(eng, CFG_BASE + i)
        if w != cfg[i]:
            raise LoaderError("cfg%d readback mismatch: %08x != %08x" % (i, w, cfg[i]))
    return "readback-ok"


def select_project(name="tt_um_harrybhasky_kairos", clock_hz=25000000):
    """Select the project and start its clock with the TT SDK (if present). Inputs left to the RP; DIPs off."""
    from ttboard.demoboard import DemoBoard
    from ttboard.mode import RPMode
    tt = DemoBoard.get()
    getattr(tt.shuttle, name).enable()
    tt.mode = RPMode.ASIC_RP_CONTROL
    tt.ui_in.value = 0x08                          # ui_in[3] = UART idle high until the UART takes the pin
    tt.clock_project_PWM(clock_hz)
    tt.reset_project(True)
    time.sleep_ms(1)
    tt.reset_project(False)
    return tt


def run(module="kairos_prog", clock_hz=25000000, select=True, start=True):
    """One-call load: select project, start clock, open UART at clock_hz/50, load every program."""
    if select:
        select_project(clock_hz=clock_hz)
    open_uart(clock_hz // 50)
    time.sleep_ms(2)
    _drain()
    global CFG_BASE, ENABLE_BIT
    mod = __import__(module)
    if hasattr(mod, "CFG_BASE"):
        CFG_BASE = mod.CFG_BASE
    if hasattr(mod, "CFG1_ENABLE_BIT"):
        ENABLE_BIT = 1 << mod.CFG1_ENABLE_BIT
    progs = mod.PROGRAMS
    t0 = time.ticks_ms()
    for p in progs:
        r = load(p["eng"], p["words"], p["cfg"], start)
        print("kairos: %s -> engine %d, %d words, %s" % (p["name"], p["eng"], len(p["words"]), r))
    print("kairos: loaded %d program(s) in %d ms, %d packets, %d retries" %
          (len(progs), time.ticks_diff(time.ticks_ms(), t0), stats["packets"], stats["retries"]))
    return status(0)
