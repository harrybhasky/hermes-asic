# Beyond PIO: two things Kairos does that RP2040 PIO cannot

Kairos runs most public PIO code (see [pio-census.md](pio-census.md)), but it is not only a PIO clone. It has two
capabilities the RP2040 PIO instruction set has no equivalent for. Each one has a working program, tested on the
Python model and on the RTL.

## 1. Deadline timing (`WAITT`)

**What PIO has.** On RP2040 PIO, when an edge happens is the sum of the instruction cycles and delay fields
since the previous edge. If the code between two edges takes a different path depending on the data, the edge
moves. PIO has no clock it can read and no way to wait for an absolute time.

**What Kairos has.** `waitt` stalls until the free-running clock `NOW` reaches the deadline register `T`, then
adds the period `P` to `T` in the same cycle (`isa/isa.yaml`). Edges placed after a `waitt` land on a fixed grid,
however long the code in between took (as long as it fits in one period).

**Demo.** [`examples/uart_tx_branchy_deadline.kasm`](../examples/uart_tx_branchy_deadline.kasm) is an 8N1 UART
transmitter that runs 8 extra clocks of code for every 1 bit (a deliberate data-dependent detour) and still puts
every edge exactly one bit period (391 clocks, 115 090 baud at 45 MHz) after the previous one.

| Check | Where | Result |
|---|---|---|
| Every edge in every frame is an exact multiple of 391 clocks after the start edge, with random gaps in host data, 5 seeds; bytes decoded by an independent decoder | `tests/test_beyond_pio.py::test_deadline_edges_are_exact_despite_data_dependent_code` | pass |
| Control: the same program with the `waitt`s removed (the PIO way) gives bit periods 8 clocks apart | `tests/test_beyond_pio.py::test_same_code_without_deadlines_drifts` | pass |
| RTL matches the model on every pin, every clock, 40 000 clocks of random stimulus | `make -C test/lockstep COCOTB_TEST_FILTER=program LOCKSTEP_PROGRAM=../../examples/uart_tx_branchy_deadline.kasm LOCKSTEP_CYCLES=40000` | pass |

`uart_tx_deadline`, `ws2812`, `dmx512_tx` and `nec_tx` use the same mechanism.

**Limit.** The grid is exact only if the code between two deadlines is shorter than the period. If it runs
longer, the `waitt` completes late (immediately), and the program must re-arm `T` from `NOW`, as the demo does
after each `pull`.

## 2. Hardware line coding and CRC (the line unit)

**What PIO has.** The PIO instruction set has no addition, no XOR and no CRC hardware: its only arithmetic is
the X--/Y-- decrement, so a PIO program cannot compute a CRC on its own; PIO-based protocol stacks compute it
elsewhere, typically on the CPU.

**What Kairos has.** Each engine drives a line unit (`cfg` to configure, `out line` / `in line` to move bits)
that does NRZI, bit stuffing, Manchester coding and a programmable CRC (any polynomial, width 1 to 32; the
demos use CRC-16 for USB and CRC-15 for CAN) in hardware as the bits go out. It can also drive a complementary pin (USB D-) from the same engine.

**Demo.** [`examples/usb_ls_tx.kasm`](../examples/usb_ls_tx.kasm) sends USB low-speed packets (SYNC, PID, NRZI,
bit stuffing, CRC-16, SE0 end of packet) from one engine. [`examples/can_tx.kasm`](../examples/can_tx.kasm)
sends CAN frames with bit stuffing and CRC-15. The host pushes only the packet header and payload: no CRC bytes.

| Check | Where | Result |
|---|---|---|
| The host sends header + payload only; the wire carries a valid CRC-16 on every data packet (independent USB decoder) | `tests/test_beyond_pio.py::test_usb_crc16_is_computed_on_chip` | pass |
| USB-LS at 1.5 Mbit/s (30 clocks/bit) and at 16, 13, 12 clocks/bit; CAN at 1 Mbit/s and faster, including CRC/stuffing corner frames; independent decoders | `tests/test_protocols.py` (cases `usb_ls_tx_*`, `can_tx_*`) | pass |
| The same 10 cases on the RTL: RTL equals the model on every clock, and the protocol checks pass on the RTL pin trace | `make -C test/lockstep COCOTB_TEST_FILTER=protocols PROTO_CASES=usb_ls_tx,can_tx` | pass (final RTL, 2027-01-02) |

**Limits.** USB is transmit only and has not been tested against a real USB host. CAN is transmit only
(no arbitration). Neither has run on hardware.

## What this does not claim

These are differences in the instruction set, checked in simulation of the model and the RTL. We have not
measured them on silicon. Other entrants' engines may have similar features; this page compares Kairos with
RP2040 PIO only.
