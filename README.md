# hermes-asic-janestreet

**Write-up: [docs/writeup/](docs/writeup/README.md).** Kairos runs code written for another chip: of the public RP2040/RP2350 PIO programs on GitHub, most translate to Kairos unmodified and match an independent PIO reference clock by clock. [Summary and headline numbers](docs/writeup/01-summary.md) · [the PIO census](docs/writeup/04-pio-census.md) · [evidence index](docs/writeup/EVIDENCE.md).

This is my entry for Jane Street's [protocol emulator ASIC challenge](https://blog.janestreet.com/protocol-emulator-asic-competition/). If they like your design, they pay to get it fabricated on a Tiny Tapeout shuttle, which is honestly the main reason I'm doing this. Getting a real chip I designed back in the mail sounds insane.

## what I'm trying to build

The idea is a tiny chip that can "speak" different hardware protocols (UART, SPI, I2C, maybe USB and Ethernet if I get time) without each one being hardwired. Instead there's a small engine inside with its own little instruction set (read a pin, set a pin, wait N cycles, shift bits around), and each protocol is just a program you load into it. So if someone wants a protocol I never thought about, they write a new program instead of needing a new chip.

It's kind of like the PIO blocks on the Raspberry Pi RP2040, which is where a lot of the inspiration comes from.

The chip itself is going on IHP's 130nm process through Tiny Tapeout, and I get an 8x4 tile area, roughly 1 mm². That sounds like a lot until you realise how fast flip-flops eat it.

## where it's at

- Read through the rules, the Tiny Tapeout docs, and a bunch of other people's entries. My notes are in `research/`
- Got the Tiny Tapeout flow working end to end with a dummy design (a UART that just keeps sending the same byte), so at least the build/test pipeline isn't going to surprise me later
- Picked the architecture (`research/architecture-proposal.md`, §0.1): two small PIO-style engines with deadline timing and a hardware line coder. The project is now called **Kairos** (the name HERMES was already taken by another entrant). No real engine RTL yet

Deadline is Jan 18, 2027, so this is going to be a busy few weeks.

## repo stuff

- `src/`: the Verilog (just the placeholder for now)
- `test/`: cocotb tests, both RTL and gate level
- `docs/info.md`: the datasheet page Tiny Tapeout builds
- `isa/isa.yaml`: the instruction set, written once. `tools/gen_isa.py` turns it into the Verilog constants (`src/kairos_isa.vh`), the Python tables and `docs/isa.md`
- `tools/kairos/`: the assembler and a cycle-accurate Python model of the engines (the model is the spec the RTL has to match)
- `examples/`: example programs (`.kasm`), assemble with `python tools/kasm.py examples/uart_tx.kasm`
- `tests/`: pytest tests for the ISA, assembler and model
- `research/`: all my notes (rules, toolflow, how PIO works, protocol timings, the demo board, etc.)
- `scripts/clone_refs.sh`: pulls down the reference repos I was reading into `refs/` (not committed, it's like 2.5 GB)

## running it

You need Python, Icarus Verilog and cocotb for the tests:

```
cd test
pip install -r requirements.txt
make -B
```

The ISA/model tests just need Python with pyyaml and pytest:

```
python tools/gen_isa.py --check
python -m pytest -q tests
```

To build the actual chip layout locally you also need Docker and LibreLane (I use 3.1.0). I run that part on a Linux machine because my laptop doesn't have enough RAM:

```
export PDK_ROOT=~/ttsetup/pdk PDK=ihp-sg13cmos5l
pip install librelane==3.1.0
git clone https://github.com/TinyTapeout/tt-support-tools tt
./tt/tt_tool.py --pdk $PDK --create-user-config
./tt/tt_tool.py --pdk $PDK --harden
```

GitHub Actions runs the same flow plus the Tiny Tapeout precheck on every push.
