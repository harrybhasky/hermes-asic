# Kairos loader protocol (version 1)

`src/kairos_loader.v` connects the RP2350 on the Tiny Tapeout demo board (or any 3.3 V UART) to the
kairos_core loader-side bus (`docs/rtl-interfaces.md`). It writes engine imem/cfg, pulses soft reset, gives the
host access to every engine's FIFOs and reports status. The chip loses its program every time the project is
selected (`research/demo-board-fpga.md` §1.4), so the protocol is built for a one-call scripted load: no
handshakes beyond request/response, and the host recovers from errors on its own.

## 1. Physical layer

| | |
|---|---|
| Pins | chip RX = `ui_in[3]` (RP2350 GPIO20 = UART1 TX), chip TX = `uo_out[4]` (GPIO37 = UART1 RX) |
| Format | 8N1, LSB first, idle high |
| Baud | `f_clk / CLKS_PER_BIT`. `src/project.v` sets `CLKS_PER_BIT = 90`: **500 kbaud at 45 MHz** (the project clock, `clock_hz` 45000000). The host opens `clock_hz // 90` (`tools/host`). With another project clock the host uses `f_clk // 90`. (Until 2027-01-01 the clock was 25 MHz with `CLKS_PER_BIT = 50`.) |
| Receiver | 2-flop synchronizer, start bit checked at mid-bit (shorter pulses are ignored as glitches), each data bit and the stop bit sampled once at mid-bit; it re-arms at the middle of the stop bit, so a sender up to about 5 % fast still works. Stop bit low = framing error. |
| Tolerance | Tested in simulation with the host bit time off by ±2 % and ±4 %. Theory: about ±5 % total. The RP2350 PL011 at 500 kbaud and the PWM project clock both come from the board crystal, so the real error is well under 0.1 %. |

No autobaud: the host always knows `f_clk` because it sets it (`tt.clock_project_PWM`), and a fixed divider
saves about 25 flops and an extra step in the load. If it is ever needed, a cheap version is §9.4.

## 2. Framing

```
host -> chip   A5 | CMD  | LEN  | payload[LEN]  | CRC_hi CRC_lo
chip -> host   5A | STAT | RLEN | payload[RLEN] | CRC_hi CRC_lo

CMD  = op[7:4]   seq[3:2] eng[1:0]
STAT = code[7:4] op[3:0]
CRC  = CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final XOR), computed over
       CMD/STAT, LEN/RLEN and the payload; sent high byte first. CRC("123456789") = 0x29B1.
```

- The sync byte is outside the CRC. Because the CRC goes high byte first, running the CRC over
  `CMD .. CRC_lo` gives 0, and that is how the receiver checks it.
- Multi-byte words in payloads are **little-endian** 32-bit.
- `LEN` ≤ 17 and each op allows only some lengths (§3). A header with an unknown op or a length the op does not
  allow is dropped **silently**, and the loader goes back to hunting for `A5`. This keeps a false sync in line
  noise from swallowing many following bytes.
- `eng` selects the engine (0-3). Packets for an engine the core does not have are executed against nothing:
  writes vanish, the FIFO flags read whatever the core returns for that index.

## 3. Commands

| op | name | LEN | request payload | response (code OK) |
|---|---|---|---|---|
| 0 | STATUS | 0 | — | RLEN 4: `proto_version`(=1), `{0000, halted[3:0]}`, `flags`, `isa_version` |
| 1 | WRITE | 1+4N, N = 1..4 | `addr`, N words | RLEN 0. Writes `addr .. addr+N-1`; 0-63 = imem, 64-67 = cfg0-3 |
| 2 | READ | 1 | `addr` | **UNSUPPORTED in this revision** (no read port on the core bus, see §9.1). Reserved response: RLEN 4, the word |
| 3 | CTRL | 1 | bit0 = pulse `soft_reset` (bits 7:1 must be 0) | RLEN 0 |
| 4 | PUSH | 4N, N = 1..4 | N words for the engine's TX FIFO | RLEN 1: words accepted |
| 5 | POP | 1 | `n` = 1..4 | RLEN 1+4m: `m`, then m words from the engine's RX FIFO |

`flags` (STATUS byte 2) = `{burst[7:4] = 4, readback[3] = 0, 0, txf_full[1], rxf_empty[0]}`, where the FIFO flags
belong to the addressed engine.

Response codes (`STAT[7:4]`):

| code | name | meaning |
|---|---|---|
| 0 | OK | executed completely |
| 1 | BAD_CRC | CRC mismatch: **nothing was executed**. RLEN 0. |
| 2 | BAD_ARG | header fine but an argument is out of range (WRITE past address 67 or `addr` ≥ 128, POP `n` ∉ 1..4, CTRL reserved bits). Nothing was executed. |
| 3 | FULL | PUSH stopped because `txf_full` was high. The payload count says how many words went in, in order. |
| 4 | EMPTY | POP stopped because `rxf_empty` was high. The payload carries the words that were popped. |
| 5 | UNSUPPORTED | READ in this revision |

### Execution semantics

- **Nothing reaches the bus before the CRC has been checked.** The payload (at most 4 words) sits in a 128-bit
  buffer. After the last CRC byte arrives, the loader drives one bus operation per clock:
  - WRITE: `wr_en` for N clocks.
  - PUSH: `host_push` while `txf_full` is low. Following the contract, a push is accepted iff `txf_full` was low
    at the start of that clock. The loader stops at the first full clock and never pushes into a full FIFO.
  - POP: `host_pop` while `rxf_empty` is low, capturing `host_rdata` in the same clock.
  - CTRL: `soft_reset` for one clock.
- `eng` stays at the last packet's engine between packets, and every strobe is low outside execution.
- Flow control for the TX FIFO is the FULL response. The host re-sends the words that were not accepted
  (the library polls).

## 4. Link rules

1. **Stop-and-wait.** The host sends one packet and waits for its response. Bytes that arrive while the loader
   is executing or sending a response are ignored, and the loader is ready again once the last response byte
   is in its transmitter. That is half a bit before the host's UART sees the stop bit, so even a zero-turnaround
   host is safe. This is tested.
2. **Inter-byte timeout.** Inside a packet, a gap of `2^TO_BITS` clocks (default 2^17 = 2.9 ms at 45 MHz) aborts
   the packet without a response.
3. **Framing error** inside a packet aborts it without a response.
4. **Resync.** In HUNT, everything except `A5` is ignored. A false `A5` either fails the header check, which
   drops it at once, or starts a bogus packet that ends in a BAD_CRC NAK or the inter-byte timeout. So the
   host's recovery rule is: **after any timeout, NAK or unparsable response, stay silent for at least the
   inter-byte timeout (the library waits 6 ms), flush the input, and resend the packet unchanged.**
5. **Exactly-once FIFO operations.** WRITE, CTRL, STATUS and READ are idempotent, so retries do no harm. PUSH and
   POP are not. For these the host puts a sequence number 1, 2, 3, 1, ... in `seq`.
   - If a CRC-good packet has `seq ≠ 0` and its CMD byte equals that of the last CRC-good packet, the loader
     does not execute it. It re-sends the saved response, including the saved POP data.
   - A BAD_CRC NAK leaves the saved response alone, so a corrupted retry between two good copies does no harm.
   - A valid header whose CMD differs from the saved one clears the saved CMD.
   - `seq = 0` always executes. The host sends a seq-0 STATUS at the start of every session, so a stale saved
     CMD from an earlier session cannot match.
   - Residual risk: suppose a corrupted retry arrives whose *CMD byte* was itself corrupted into another valid
     command. That clears the saved CMD, so the real retry executes again. For POP this loses the words popped
     the first time. Hitting it takes two errors in one retry window.

## 5. Load sequence and timing

The host library (`Client.load`) and `load_rp2350.py` both do this:

| step | packet | bytes out + in |
|---|---|---|
| 1 | STATUS (checks the protocol version, clears the duplicate filter) | 5 + 9 |
| 2 | WRITE cfg1 with `enable` = 0 (stops a running engine) | 10 + 5 |
| 3 | WRITE imem, 4 words per packet, 16 packets for 64 words | 16 × (22 + 5) |
| 4 | WRITE cfg0-cfg3 (enable still 0), one packet | 22 + 5 |
| 5 | CTRL soft_reset (≡ model `Chip.load()`: writes, then one soft_reset clock) | 6 + 5 |
| 6 | WRITE cfg1 with the program's `enable` | 10 + 5 |

That is 77 + 432 bytes. At 500 kbaud (20 µs per byte) a full 64-word program takes about **10.2 ms of wire time
per engine**. Step 3 alone takes 8.64 ms with zero host turnaround (the cocotb test measured 4.32 ms when the loader ran at 1 Mbaud; the wire time scales with the bit time). On the RP2350 each
packet also costs MicroPython overhead (estimated 0.2-1 ms), so expect **roughly 15-30 ms per engine**. Project
selection (about 1 s) dominates the total.

The engine stays disabled from step 2 to step 6, and soft_reset happens while it is disabled, so it never runs
a half-written program. The hardware enforces the first part: an engine's program memory ignores WRITE data while that
engine's `cfg1.enable` is 1 (the packet is still ACKed; cfg words are always writable). Stop the engine
before patching its program. Engines start one at a time, a packet time apart. See §9.2 for a simultaneous start.

After a chip reset (`rst_n`) the host must reload every program. The latch-array program memory is not cleared
by `rst_n`, so its contents are undefined after power-up, and a reset that lands in the half clock right after a
write can corrupt one word. The engines' `soft_reset` does not touch program memory.

### Verification

Every WRITE is CRC-checked and ACKed, so a successful load proves the loader got exactly the intended words.
It does not prove the imem latches hold them: that needs READ (§9.1). `verify()` tries READ. If the answer is
UNSUPPORTED it reports `acked`; otherwise it compares every word and reports `readback-ok` or raises.
STATUS `flags[3]` tells the host in advance whether READ works.

## 6. Host tools

- `tools/host/kairos_host.py`: library and CLI, standard library only (pyserial is imported only by `--port`).
  - Sans-IO layer: `crc16`, `build_packet`, `pkt_*`, `parse_response`, `ResponseParser`.
  - `LoaderModel`: a byte-level Python model of the loader plus a stand-in core.
  - Transports: `SerialTransport` (a USB-UART adapter on the Pmods: chip RX = INPUT Pmod pin 4, chip TX =
    OUTPUT Pmod pin 7) and `SimTransport`, which wraps `LoaderModel` or any object with `feed(bytes) -> bytes`.
  - `Client`: retry and exactly-once logic, `load`, `verify`, `push`, `pop`, `status`, `soft_reset`, `enable`.
  - CLI: `status | load | verify | reset | push | pop | gen-rp2350` (`--sim` runs against the model).
- `tools/host/load_rp2350.py`: the same protocol in MicroPython for the demo board.
  - `run()` selects the project, starts the 45 MHz clock and then opens UART1 at `f_clk // 90` (in that order,
    because changing the clock can retune the RP system clock).
  - It then loads every program in the generated `kairos_prog.PROGRAMS` (`kairos_host.py gen-rp2350 a.kasm@0 b.kasm@1`).
  - `push`, `pop` and `status` stay available for interactive use.
- Tests:
  - `tests/test_host_protocol.py` (pytest): CRC vectors, encode and decode, framing errors, stream resync, client
    retry and dedup against the model, and the MicroPython script run under CPython with a fake `machine.UART`.
  - `test/unit/loader` (cocotb): bit-level UART against the RTL, plus a random packet mix checked response by
    response against `LoaderModel`.

## 7. Implementation summary

| block | flops |
|---|---|
| RX sync + UART receiver | 2 + 21 |
| UART transmitter | 21 |
| packet FSM, CMD, last CMD, LEN, index, arg/address, CRC (shared RX/TX), exec counter, saved response, timeout | 93 |
| payload/response buffer (4 words) | 128 |
| **total** | **265** (yosys generic synth: 1600 cells including the flops) |

One CRC network serves both directions, which works because of stop-and-wait. The buffer is a shift register:
received bytes shift in 8 bits at a time and popped or status words 32 at a time, so reads index from the top.

## 8. Versioning

STATUS byte 0 is the protocol version, currently 1. Hosts refuse a version they do not know. New ops or lengths
get a new version number. The header check rejects unknown ops silently, so an old chip just times out on a new
command.

## 9. Proposals and contract gaps (the contract is not changed by this block)

### 9.1 imem/cfg read-back port (needed for READ)
The core bus has no read path, so READ is reserved and returns UNSUPPORTED. A full second read port on the
64×32 latch array would be a 64:1 × 32-bit mux, around 2000 cells, so this proposal reuses the fetch mux:

```verilog
// kairos_core (and kairos_engine): new output, valid combinationally while the loader holds wr_en low
output wire [31:0] rd_data,   // eng-selected: wr_addr < 64 ? imem[wr_addr] : cfg[wr_addr[1:0]]
// kairos_loader: new input
input  wire [31:0] rd_data,
```

- Inside the engine, the instruction-fetch address is muxed to `wr_addr[5:0]` while the engine is not enabled
  (cfg1.enable = 0). Reading imem therefore costs a 6-bit address mux plus a 4:1 cfg mux.
- The engine must not be running during read-back, which the load sequence guarantees anyway.
- Loader side: READ with `LEN = 1` drives `wr_addr = addr` for one clock, captures `rd_data` into buffer word 0
  and answers with RLEN 4. That is about 10 cells, with no new flops apart from the buffer it already has.
  STATUS `flags[3]` becomes 1.

### 9.2 Broadcast soft reset / synchronous start
`soft_reset` and the cfg writes reach one engine at a time, so engines started by consecutive packets are about
150 µs apart. Some protocols want both engines (e.g. controller and target, or TX and RX) to start in the same
clock. Proposal: widen `soft_reset` to `soft_reset_mask[3:0]`. The CTRL payload already has room: bits 7:4 would
be an engine mask, and RTL CTRL bits 7:1 are currently required to be 0 for exactly this. With cfg1.enable = 1 written
during the load, a masked soft reset starts all engines together. Alternative without a contract change: the
programs start with `WAIT irq` and the host releases them with a single IRQ. That needs a loader op to set an
IRQ flag, which is also a contract addition.

### 9.3 Enable without rewriting cfg1
`enable` is a cfg1 bit, so starting or stopping an engine means rewriting all of cfg1. Hosts do that from the
cfg1 value they wrote (`Client.enable`). A read port (9.1) would allow read-modify-write.

### 9.4 Optional autobaud (not implemented)
If wanted: after reset, or after STATUS sees 16 consecutive framing errors, measure the 8-bit-time span of a
0x55 byte (its first to its fifth falling edge: start, b1, b3, b5, b7) with a 13-bit counter, and divide by 8
by dropping 3 bits, to get a runtime `clks_per_bit` register. Cost: about 25 flops and a little control logic. It would only matter if
the project clock is not known to the host, which the demo board flow never produces.
