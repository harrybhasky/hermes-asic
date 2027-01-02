"""Host side of the pico-check wire format (firmware side: firmware/case_format.[ch]; keep them in step).

Frames (both directions): 4-byte magic, u32 payload length, payload, u32 CRC-32 (zlib) of the payload.
Host -> firmware: "PCKH" alone (hello), or "PCK1" + case payload, then a single b"G" after the READY reply.
Firmware -> host: "PCR1" frames whose payload starts with a type byte (INFO, READY, RESULT, ERROR).
All integers little-endian. Pure Python, no dependencies (the Mac side needs only this and pyserial).
"""
import struct
import zlib

FORMAT_VERSION = 1
HEADER = struct.Struct("<HBbBBBBBBBBBBBBBBBBBBBBHBxIIIIIIII")   # 60 bytes
assert HEADER.size == 60
MAX_PROG = 30
MAX_CYCLES = 20000
MAX_WORDS = 24000
MAX_RX = 16384
MAX_PAYLOAD = 112 * 1024

F_SIDE_OPT, F_SIDE_PINDIRS, F_OUT_RIGHT, F_AUTOPULL, F_IN_RIGHT, F_AUTOPUSH = 1, 2, 4, 8, 16, 32
R_INFO, R_READY, R_RESULT, R_ERROR = 1, 2, 3, 0xEE
RESULT_FIELDS = ("sys_clk_hz", "rx_count", "tx_left", "stim_left", "fdebug", "sm0_pc", "irq_flags", "run_us",
                 "prefill_tx0", "prefill_tx1")
RESULT_FIXED = 4 + 4 * len(RESULT_FIELDS)
FW_STATUS = {0: "ok", 10: "program load failed", 11: "no slot for the stimulus player",
             12: "FIFO prefill timed out", 13: "FIFO prefill after OSR prime timed out",
             14: "run timed out before the stimulus was consumed"}

_FIELDS = ("version", "prog_len", "origin", "wrap_target", "wrap", "entry", "sideset_bits", "flags", "pull_thresh",
           "push_thresh", "fifo_join", "status_sel", "status_n", "out_base", "out_count", "set_base", "set_count",
           "in_base", "sideset_base", "jmp_pin", "stim_base", "stim_count", "trigger_pin", "clkdiv_int",
           "clkdiv_frac", "sm0_pin_mask", "init_dir_mask", "init_val_mask", "stim_init", "n_cycles", "n_tx",
           "n_stim", "rx_max")


class FormatError(ValueError):
    pass


def encode_case(c):
    """c: dict with the header fields (see _FIELDS; version/prog_len/n_tx/n_stim are derived) plus
    'instr' (list of u16), 'tx' (list of u32), 'stim' (list of u32). Returns the payload bytes."""
    h = dict(c)
    h["version"] = FORMAT_VERSION
    h["prog_len"] = len(c["instr"])
    h["n_tx"] = len(c["tx"])
    h["n_stim"] = len(c["stim"])
    h.setdefault("clkdiv_frac", 0)
    _validate(h)
    head = HEADER.pack(*[h[k] for k in _FIELDS])
    ins = struct.pack(f"<{len(c['instr'])}H", *c["instr"])
    ins += b"\0" * (-len(ins) % 4)
    body = struct.pack(f"<{len(c['tx'])}I", *c["tx"]) + struct.pack(f"<{len(c['stim'])}I", *c["stim"])
    out = head + ins + body
    if len(out) > MAX_PAYLOAD:
        raise FormatError(f"payload {len(out)} bytes > firmware buffer {MAX_PAYLOAD}")
    return out


def decode_case(payload):
    if len(payload) < HEADER.size:
        raise FormatError("short payload")
    h = dict(zip(_FIELDS, HEADER.unpack_from(payload)))
    _validate(h)
    ins_bytes = (h["prog_len"] * 2 + 3) & ~3
    need = HEADER.size + ins_bytes + 4 * (h["n_tx"] + h["n_stim"])
    if len(payload) != need:
        raise FormatError(f"payload length {len(payload)} != {need}")
    o = HEADER.size
    h["instr"] = list(struct.unpack_from(f"<{h['prog_len']}H", payload, o))
    o += ins_bytes
    h["tx"] = list(struct.unpack_from(f"<{h['n_tx']}I", payload, o))
    o += 4 * h["n_tx"]
    h["stim"] = list(struct.unpack_from(f"<{h['n_stim']}I", payload, o))
    return h


def stim_mask(h):
    return ((1 << h["stim_count"]) - 1) << h["stim_base"] if h["stim_count"] else 0


def _validate(h):
    """The same checks as pck_parse_case in firmware/case_format.c."""
    def bad(msg):
        raise FormatError(msg)
    if h["version"] != FORMAT_VERSION:
        bad("version")
    if not 1 <= h["prog_len"] <= MAX_PROG:
        bad("program length not 1..30")
    if h["origin"] < -1 or (h["origin"] >= 0 and h["origin"] + h["prog_len"] > 32):
        bad("origin")
    if max(h["wrap_target"], h["wrap"], h["entry"]) >= h["prog_len"]:
        bad("wrap/entry outside the program")
    if h["sideset_bits"] > 5 or (h["flags"] & F_SIDE_OPT and h["sideset_bits"] < 1):
        bad("side-set bits")
    if not (1 <= h["pull_thresh"] <= 32 and 1 <= h["push_thresh"] <= 32):
        bad("threshold")
    if h["fifo_join"] > 2 or h["status_sel"] > 1:
        bad("fifo_join/status_sel")
    if any(h[k] >= 30 for k in ("out_base", "set_base", "in_base", "sideset_base", "jmp_pin", "trigger_pin")) \
            or h["out_count"] > 32 or h["set_count"] > 5:
        bad("pin out of range")
    if h["stim_count"] > 8 or (h["stim_count"] and h["stim_base"] + h["stim_count"] > 30):
        bad("stimulus pins")
    sm, trig = stim_mask(h), 1 << h["trigger_pin"]
    if sm & h["sm0_pin_mask"] or sm & trig or h["sm0_pin_mask"] & trig or h["stim_init"] & ~sm:
        bad("stimulus pins overlap SM0/trigger pins")
    if h["clkdiv_int"] < 1 or h["clkdiv_frac"] != 0:
        bad("clock divider")
    if h["sm0_pin_mask"] >> 30 or h["init_dir_mask"] & ~h["sm0_pin_mask"] or h["init_val_mask"] & ~h["sm0_pin_mask"]:
        bad("pin masks")
    if not (1 <= h["n_cycles"] <= MAX_CYCLES and h["n_tx"] <= MAX_WORDS and 1 <= h["n_stim"] <= MAX_WORDS
            and h["rx_max"] <= MAX_RX and h["n_stim"] * 4 >= h["n_cycles"]):
        bad("counts")


# ------------------------------------------------------------------------------------------------ frames
def frame(payload, magic=b"PCK1"):
    return magic + struct.pack("<I", len(payload)) + payload + struct.pack("<I", zlib.crc32(payload))


def read_frame(read, magic=b"PCR1"):
    """read(n) -> bytes (may return fewer on timeout). Scans for the magic, returns the payload."""
    win = b""
    while win != magic:
        b = read(1)
        if not b:
            raise TimeoutError("no frame from the firmware")
        win = (win + b)[-4:]
    n = struct.unpack("<I", _exact(read, 4))[0]
    if n > MAX_PAYLOAD + 16:
        raise FormatError(f"frame length {n} too large")
    payload = _exact(read, n)
    crc = struct.unpack("<I", _exact(read, 4))[0]
    if zlib.crc32(payload) != crc:
        raise FormatError("response CRC mismatch")
    return payload


def _exact(read, n):
    out = b""
    while len(out) < n:
        b = read(n - len(out))
        if not b:
            raise TimeoutError("timeout inside a frame")
        out += b
    return out


def decode_response(p):
    t = p[0]
    if t in (R_INFO, R_READY):
        ver, clk = struct.unpack_from("<HI", p, 2)
        return {"type": "info" if t == R_INFO else "ready", "format_version": ver, "sys_clk_hz": clk,
                "firmware": p[8:].decode("ascii", "replace")}
    if t == R_ERROR:
        code = struct.unpack_from("<h", p, 2)[0]
        return {"type": "error", "code": code, "message": p[4:].decode("ascii", "replace")}
    if t == R_RESULT:
        status = struct.unpack_from("<H", p, 2)[0]
        vals = struct.unpack_from(f"<{len(RESULT_FIELDS)}I", p, 4)
        r = {"type": "result", "status": status, "status_text": FW_STATUS.get(status, "?"),
             **dict(zip(RESULT_FIELDS, vals))}
        if len(p) != RESULT_FIXED + 4 * r["rx_count"]:
            raise FormatError("result length does not match rx_count")
        r["rx"] = list(struct.unpack_from(f"<{r['rx_count']}I", p, RESULT_FIXED))
        return r
    raise FormatError(f"unknown response type {t:#x}")


def encode_result(r, rx):
    """Python twin of pck_encode_result (used by tests and by --fake runs)."""
    return bytes([R_RESULT, 0]) + struct.pack("<H", r.get("status", 0)) + struct.pack(
        f"<{len(RESULT_FIELDS)}I", *[len(rx) if k == "rx_count" else r.get(k, 0) for k in RESULT_FIELDS]) + \
        struct.pack(f"<{len(rx)}I", *rx)
