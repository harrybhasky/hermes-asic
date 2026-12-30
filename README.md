# hermes-asic-janestreet

Entry for the [Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/).

The goal is a small reprogrammable protocol engine on Tiny Tapeout (IHP SG13CMOS5L 130 nm, 8x4 tiles). Protocols are written as firmware for the engine instead of fixed logic. The baseline is UART/SPI/I2C, with low-speed USB and 10BASE-T as stretch goals.

Deadline: 2027-01-18 23:59 AoE. Tapeout target: TTIHP27a (March 2027).

Status: research done. The Tiny Tapeout flow is set up with a placeholder design (a UART TX that repeats one byte); the architecture proposal in `research/architecture-proposal.md` is awaiting review, and no engine RTL has been written yet.

## Layout

```
src/                 RTL (placeholder: src/project.v, top tt_um_harrybhasky_protoemu) + LibreLane config
test/                cocotb testbench (RTL and gate-level)
docs/info.md         datasheet text used by the TT docs action
info.yaml            TT project metadata (8x4 tiles, 50 MHz)
research/            notes gathered before starting the design
  README.md          summary + key facts + tool list (read this first)
  competition.md     rules, FAQ, IO/clock limits, submission checklist, links
  toolflow-precheck-pdk.md
  hardcaml-and-entrants.md
  prior-art.md       PIO, PRU, FlexIO, XMOS, PRISM, area costs
  protocols.md       timing/electrical notes per protocol
  demo-board-fpga.md demo board pin map, program loading, FPGA options
  link-notes.md      notes from the links in the original post
  architecture-proposal.md  candidate engine architectures + recommendation (draft)
  entrants/          short digests of other public entries
  entrants.tsv
scripts/
  clone_refs.sh      re-clones the reference repos into refs/ (not committed, ~2.5 GB)
```

## Setup

```
# reference material (optional, read-only)
bash scripts/clone_refs.sh

# toolchain (Linux box does hardening)
python3 -m venv ~/ttsetup/venv && source ~/ttsetup/venv/bin/activate
pip install librelane==3.1.0 cocotb==2.1.0 pytest==8.4.2
export PDK_ROOT=~/ttsetup/pdk PDK=ihp-sg13cmos5l
```

Plus Docker, iverilog, verilator, gtkwave/surfer, KLayout and the OSS CAD Suite (yosys, sby, eqy). See `research/README.md` for the full list and versions.
