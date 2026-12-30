# Hardcaml, Jane Street context, competing entries, HDL and verification tools

Research date: 2026-12-30. Deadline: 2027-01-18 23:59 AoE, 19 days away.
Every fact has a source URL. Local clones of the repos read for this note are in
`refs/hardcaml/` and `refs/entrants/`.
Uncertain items are marked (likely) or (unverified).

---

## 0. TL;DR

1. Hardcaml has two install tracks. (a) Stock opam has `hardcaml v0.17.1`, which needs OCaml >= 5.3.0. Several Hardcaml TT entrants use this track, and it is the easy one on macOS. (b) The OxCaml switch `5.2.0+ox` carries `v0.18~preview`. The official `hardcaml_template_project` uses this track: it is on the `oxcaml` branch and needs `hardcaml_test_harness`, which is not on stock opam.
2. There is no official Hardcaml Tiny Tapeout template. In practice, generate `src/tt_um_<name>.v` from OCaml and drop it into `ttihp-verilog-template`. `neight777/EXPEM` has a clean pattern for the `tt_um` pin interface, Cyclesim wrapper and SRAM black box to copy.
3. Formal in Hardcaml: `hardcaml_verify` provides SAT/CNF (minisat, picosat, z3), combinational SEC, NuSMV LTL export, and EBMC (master branch only). Core `hardcaml` has `Property_manager` and LTL/SVA properties. For sequential model checking, most entrants use SymbiYosys on the generated Verilog.
4. Jane Street's taste: they judge on write-up quality, "understanding over answers", verification that tests the tests, real-hardware evidence, and honest documentation. They distrust AI used as a black box but welcome AI that is clearly described. [confirmed, puzzle-results and Advent of FPGA results posts]
5. The field is crowded and strong. I found more than 150 public entrant repos. The top tier already has PIO-style multi-engine cores with hardware line coders, CRC units and bit-stuffers, plus Lean 4 proofs, drand-beacon "sealed random protocol" trials, browser playgrounds, FPGA runs and Linux driver interop. Section 4 lists them.
6. Name collision: `github.com/jaxongrove/HERMES` is already an entry with that name (a three-engine VLIW design). Consider renaming our project.

---

## 1. The competition: facts beyond the brief

Source: https://blog.janestreet.com/protocol-emulator-asic-competition/ (Sep 10, 2026, Benjamin Devlin and Anish Singhani). Mirrored at https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/

- The TT competition page says the JS post was updated November 9. The blog index preview reads: *"If you signed up for updates about the competition, you should have received the submission form by email."* For problems, contact `asic-competition@janestreet.com`. ACTION: sign up via the form and check email for the submission form. Sign-up form: https://docs.google.com/forms/d/e/1FAIpQLSeF7fq756MegxZRQxotBwUJYZx-cL9MrGjxV0z4uD_J0sADxQ/viewform
- JS quote: "At Jane Street, we use Hardcaml to generate the RTL for our FPGA and ASIC designs… We are excited to see the languages and verification techniques you use, including formal methods, random constrained tests, AI-assisted verification." The FAQ says: "Use whatever tools you like, just describe them in your write-up." It "strongly recommend[s] gate-level simulation to catch design (and occasionally tool) errors."
- The TT page adds:
  - Fixed-function chips with one circuit per protocol "do not meet the brief".
  - A CPU is the common approach, but other architectures count.
  - The `ttihp-verilog-template` main branch now targets CMOS5L, so the `cmos5l` branch is no longer needed.
  - If a run exceeds the 6 h GitHub Actions limit, harden locally and use the custom GDS action.
  - I/O estimates: about 10 ns round trip through the pads and mux, and about 66 MHz maximum output. These are not measured.
  - The clock comes from the RP2350. 60 MHz is fine.
  - Internal analog such as a PLL is allowed if precheck passes.
- Shuttle: the TT runs page lists TTIHP27a, launched 2026-12-10, closing 2027-03-08, shuttle IHP-2703, chips expected 2027-07-12 (https://www.tinytapeout.com/runs). Many entrants name `ttihp27a` as the target shuttle. [likely that the JS winners go on TTIHP27a]
- Winners are announced in early Feb 2027. About 4 designs are planned, and each gets a full 8x4 slot.

## 2. Jane Street's previous puzzles and what they reveal about taste

### 2a. "Can you reverse engineer an ASIC?" (Aug 5, 2026)
https://blog.janestreet.com/can-you-reverse-engineer-an-asic/ · repo https://github.com/janestreet/asic-puzzle-2026
- Entrants got only a GDS plus sample I/O. They had to recover the netlist, work out what the circuit does, and find the input that raises `success`. Recommended tools were KLayout and Magic. Easter eggs were hidden in the chip and the repo.
- AI rule: don't feed the puzzle files into AI or have AI write the write-up. AI was allowed for scripts. Submissions closed Sep 4, 2026.

### 2b. "Results from the ASIC puzzle" (Oct 2, 2026)
https://blog.janestreet.com/asic-puzzle-results/
- The chip was an 11x11 Star Battle ("Two Not Touch") checker. It reads 121 cycles of input, runs parallel checks, ANDs them, and an LFSR-deobfuscated output emits "TWO STARS". It was built on SKY130 with LibreLane.
- There were about 400 submissions from more than 30 countries. Tools ranged from KLayout, Yosys and Z3 to custom solvers in Python, Rust, C++, OCaml, Haskell and Odin.
- Featured approaches:
  - a C++ GDS-to-netlist pipeline
  - custom evaluators by Stephen Ebert, who is now a protocol-competition entrant (`stephenebert/buscraft-jane-street-asic`)
  - a tie-high cell bug caught by differential testing against Icarus
  - floorplan "islands" used to split the logic
  - single-bit impulse probing
  - SAT solving to find the input
  - LFSR seed recovery
  - interactive visualizations (the favorite was https://kjartanvandriel.github.io/asic/)
  - a run on an FPGA, a build in Minecraft, a SPICE simulation, and a Groth16 ZK proof of the solution
- Values stated: understanding over answers; verification that cross-checks tools and uses deliberately failing inputs; caution about handing the whole problem to AI agents; detailed write-ups others can follow.

### 2c. Advent of FPGA 2025 results (Feb 11, 2026)
https://blog.janestreet.com/advent-of-fpga-challenge-2025-results/
- There were 213 submissions, and 151 used Hardcaml. Others used SV, VHDL, Chisel, Spade, Bluespec, Veryl, Clash, SpinalHDL and PipelineC.
- Winners stood out for:
  - real hardware, including 74-series logic via a Hardcaml-to-KiCad flow, and a Hardcaml design taped out on Tiny Tapeout (https://github.com/robertsaabwoo/advent_of_fpga_2025_day_12_tiny_tapeout)
  - bounded model checking used to find a solution
  - honest documentation of tool bugs, such as a Vivado JTAG bug
  - benchmarking
  - thorough write-ups
- They want work "others can reference and learn from."

Takeaway for our write-up: lead with *why* the architecture is flexible, show evidence that can be reproduced, show that the tests were tested (mutation and fault injection), admit limitations, and include visual or interactive material. Hardcaml is not required, but it is clearly appreciated.

## 3. Hardcaml

### 3.1 What it is
- An OCaml library (an embedded HDL, not HLS) for design, Cyclesim simulation, waveforms and Verilog/VHDL generation. https://hardcaml.org/ · https://github.com/janestreet/hardcaml · docs at https://docs.hardcaml.org (TOC: design, Always DSL, state machines, interfaces/ppx, scopes and hierarchy, Cyclesim, waveforms, the interactive viewer, RTL generation). There is no dedicated docs page on formal or quickcheck.
- Paper: "Hardcaml: An OCaml Hardware Domain-Specific Language…", https://arxiv.org/abs/2312.15035
- Hardcaml.org lists "constrained-random testing with Quickcheck" (https://blog.janestreet.com/quickcheck-for-core/), inline ASCII waveforms with expect-tests (https://blog.janestreet.com/using-ascii-waveforms-to-test-hardware-designs/, https://blog.janestreet.com/the-joy-of-expect-tests/), and formal via SAT.

### 3.2 Install (macOS arm64)
Track A: stock OCaml (simplest; used by EXPEM and protean). hardcaml v0.17.1 requires `ocaml >= 5.3.0` (https://opam.ocaml.org/packages/hardcaml/hardcaml.v0.17.1/).
```sh
brew install opam
opam init -y && eval $(opam env)
opam switch create hc 5.4.1 && eval $(opam env --switch hc)     # protean pins 5.4.1
opam install -y dune core core_unix ppx_jane hardcaml ppx_hardcaml hardcaml_waveterm \
  hardcaml_circuits hardcaml_step_testbench hardcaml_verify hardcaml_of_verilog \
  hardcaml_verilator utop ocaml-lsp-server ocamlformat
```
Packages available on stock opam (checked 2026-12-30 at https://opam.ocaml.org/packages/):

| Package | Latest on stock opam |
|---|---|
| hardcaml | v0.17.1 |
| ppx_hardcaml | v0.17.1 |
| hardcaml_waveterm | v0.17.0 |
| hardcaml_circuits | v0.17.0 |
| hardcaml_step_testbench | v0.17.0 |
| hardcaml_verify | v0.17.0 |
| hardcaml_test_harness | missing |
| hardcaml_lws | missing |

Track B: OxCaml (what Jane Street recommends; what the template uses). From https://oxcaml.org/get-oxcaml/ and https://github.com/janestreet/hardcaml_template_project:
```sh
opam update --all
opam switch create 5.2.0+ox --repos ox=git+https://github.com/oxcaml/opam-repository.git,default
eval $(opam env --switch 5.2.0+ox)
opam install -y ocamlformat merlin ocaml-lsp-server utop parallel core_unix
opam install -y hardcaml hardcaml_test_harness hardcaml_waveterm ppx_hardcaml core core_unix ppx_jane rope re dune
```
- OxCaml supports x86_64 and ARM64 on glibc Linux. macOS is not mentioned on the OxCaml page, so treat macOS support as (unverified). It needs autoconf.
- `MarcosAsh/protocol-emulator` and `bopurtell/hardcaml_asic` pin `hardcaml v0.18~preview.130.106+341` on `5.2.0+ox`. [confirmed from their opam files]
- Recommendation: use Track A on the Mac. Use Track B only for `hardcaml_test_harness`, `hardcaml_lws` or the EBMC wrapper, possibly in a Linux Docker container.

### 3.3 Generating a `tt_um_*` top
- Template generator pattern (`hardcaml_template_project/bin/generate.ml`): `Circuit.With_interface(I)(O)`, then `C.create_exn ~name`, then `Rtl.create ~database:(Scope.circuit_database scope) Verilog [circuit]`, then `Rtl.full_hierarchy |> Rope.to_string`.
- TT pin interface, adapted from `refs/entrants/neight777_EXPEM/lib/tt/pins.ml`:
  ```ocaml
  module I = struct type 'a t = { clk:'a; rst_n:'a; ena:'a; ui_in:'a[@bits 8]; uio_in:'a[@bits 8] } [@@deriving hardcaml] end
  module O = struct type 'a t = { uo_out:'a[@bits 8]; uio_out:'a[@bits 8]; uio_oe:'a[@bits 8] } [@@deriving hardcaml] end
  ```
  - Every submodule needs a globally unique Verilog name prefixed with `tt_um_<project>_`, because all TT projects share one chip (see `EXPEM lib/tt/naming.ml` and `hier.ml`).
  - Use `Hierarchy.In_scope` with that prefix.
  - Pass inputs through a 2-flop synchronizer (`pipeline spec ~n:2`).
  - Make the IHP SRAM a black-box instantiation for synthesis, with a Hardcaml model when `Target.is_simulation ()` (EXPEM `lib/tt/target.ml`, `lib/ihp/`).
- In the Makefile, `make verilog` writes `src/<top>.v`, and `-check` fails CI if the generated Verilog is stale. `make test` runs dune expect tests plus cocotb on the generated Verilog. `make gds` runs tt-support-tools with LibreLane `3.1.0rc1`, which the EXPEM Makefile says is the version tt-gds-action uses for ihp-sg13cmos5l.
- Other Hardcaml TT examples:
  - `gigamonster256/protean`: Nix and opam-nix through LibreLane, with no Docker.
  - `MarcosAsh/protocol-emulator`: Hardcaml, 35 `.sby` files, SRAM LibreLane plugins.
  - `vignesh-nagarajan-vn/Chameleon-ASIC`: Hardcaml, EQY, SBY.
  - `jlsviper/fipe`: Hardcaml; Yosys temporal induction plus mutants; RTL-vs-IHP-gate-netlist equivalence.
  - `a-lalit/jpe30-hardcaml-asic`, `Kleven2k/silverfox-tt`, `bopurtell/electrum`.
  - `matthewelse/tt` (2024, minimal).
  - Not Jane Street: `bopurtell/hardcaml_asic` is an OCaml toolkit that emits TT bundles (RTL, SDC, LibreLane config) for 6x4 only, with the stock IHP 256x16 SRAM, and is heavyweight (Docker and Nix). Its README says "not developed, sponsored, or maintained by Jane Street".

### 3.4 Simulation, waveforms, tests
- Cyclesim: `Cyclesim.With_interface(I)(O).create`, `Cyclesim.inputs/outputs`, `:=`, `cycle`. Use `Vcd.wrap oc sim` for VCD output, viewable in Surfer or GTKWave. https://docs.hardcaml.org/hardcaml-docs/simulating-circuits/simulation/
- hardcaml_waveterm: ASCII waveforms inline in `let%expect_test`. Run `dune promote` to accept output. The interactive viewer is `hardcaml-waveform-viewer show file.hardcamlwaveform`. https://github.com/janestreet/hardcaml_waveterm
- hardcaml_step_testbench: a monad with `spawn` and `wait_for` threads synchronised per cycle (functional and imperative styles). https://github.com/janestreet/hardcaml_step_testbench
- hardcaml_test_harness: `Cyclesim_harness.Make(I)(O)`, `Harness.run_advanced ~waves_config ~create`. OxCaml only. https://github.com/janestreet/hardcaml_test_harness
- hardcaml_lws: a lightweight concurrent testbench scheduler, preferred in the agents docs. OxCaml only. https://github.com/janestreet/hardcaml_lws
- hardcaml_verilator and hardcaml_c: faster simulation backends. https://github.com/janestreet/hardcaml_verilator
- Constrained random: Core's `Quickcheck` drives Cyclesim against an OCaml reference model in the same language. This is a strong story for the write-up.

### 3.5 Formal and equivalence
From the local read of `refs/hardcaml/hardcaml_verify` (master) and the v0.17.0 tag:
- `Solver`: minisat, picosat and z3 via DIMACS. `Cnf`, `Tseitin`, `Sat.solve` work on combinational circuits.
- `Sec`: combinational "sequential equivalence" between two Hardcaml circuits with matching state. Its own doc comment suggests using it to check `hardcaml_of_verilog` conversions. Idea: synthesize with Yosys, re-import the netlist into Hardcaml with `hardcaml_of_verilog`, then run SEC against the source. This is a Hardcaml-native check of the tool flow.
- `Nusmv`: exports the circuit plus LTL to NuSMV and converts counterexample traces back to waveterm waveforms (`Trace_to_waveform`). It is in v0.17.
- `Ebmc.expect_all_properties`: runs EBMC (https://github.com/diffblue/hw-cbmc) with SVA properties registered through `Property_manager.add_sva` and prints counterexamples as ASCII waves in expect tests. It is on master/v0.18 only; v0.17.0 has nusmv and sec but no ebmc.
- Core `hardcaml` v0.17.1 already has `Property`, `Property_manager`, `Assertions` and `Assertion_manager`.
- Solvers on brew: `minisat`, `z3`, `bitwuzla`. Not on brew: picosat, NuSMV, EBMC. These need manual binary downloads. [confirmed brew; macOS binaries for EBMC are unverified]
- What entrants actually do: generate Verilog, then prove properties with SymbiYosys (`yosys-smtbmc`) and check RTL against the gate netlist with EQY or Yosys. Of the 24 cloned repos, 10 have `.sby` files (MarcosAsh 35, pemu 37, metronome 41) and 2 have EQY. Lean 4 is used by metronome (1367 Lean files: per-block equivalence), wirelingo (288 theorems plus a "Hardcaml twin" checked equivalent) and jpe30. [confirmed by file counts]

### 3.6 AI tooling for Hardcaml
- Official agent prompts: https://github.com/janestreet/hardcaml_agents_docs
  - `hardcaml_design_guideline.md` (575 lines): Config functor pattern, ppx, `let%hw` naming, `reg_fb`, `Hierarchy.In_scope`, pitfalls such as never writing `~enable:vdd`.
  - `hardcaml_simulation_guideline.md`: Bits, Lws, Cyclesim, Step testbench, expect tests.
  - `hardcaml_variant_interfaces.md`
  - The docs page `docs/using_ai.md` in the hardcaml repo says: "AI models are able to parse Hardcaml, as well as being able to write testbenches quite well when given a few hand-crafted prompts." It recommends loading these via AGENTS.md. ACTION: put these files in our CLAUDE.md or AGENTS.md if we use Hardcaml.
- I found no official "Hardcaml MCP" server. There are third-party OCaml MCP and LSP projects, for example https://discuss.ocaml.org/t/building-ocaml-mcp-what-features-would-you-want/16914 [unverified quality]
- Entrants' AI practice:
  - `EXPEM/docs/ai_usage.md` keeps a dated log of what AI did, what a person decided, and how each result was checked.
  - MarcosAsh had Codex invent 24 timed exchanges, then had fresh Claude agents write firmware for them from the docs and simulator alone (all passed). This is AI-as-adversary or AI-as-new-user flexibility testing.
  - Chameleon has `docs/ai-log.md`.

## 4. Other entrants (public GitHub repos found 2026-12-30)

I found these with `gh search repos` queries ("protocol emulator asic", "jane street asic", "hardcaml", "ttihp protocol", and others). There are more than 150 repos. Many are empty or template-only, and many are puzzle solutions. Below are the notable ones, cloned into `refs/entrants/`.

| Repo | Lang | Architecture (2-3 lines) and differentiator |
|---|---|---|
| [kdp1965/ihp-um-janestreet-prism](https://github.com/kdp1965/ihp-um-janestreet-prism) (Ken Pettit, author of the SRAM guide JS links) | Verilog + Hardcaml chromas | PRISM: write the protocol as a Verilog FSM, compile it to a table, run one state transition per clock in 2 "shards", with TinyQV RISC-V host on chip. Claims UART/SPI/I2C/CAN/10BASE-T/USB host+device/SpaceWire/floppy/VGA. Strongest "insider" entry. |
| [josusanmartin/wirelingo](https://github.com/josusanmartin/wirelingo) (45 stars) | SV + OCaml | Three 32-bit timing cores, each with a private 256x32 SRAM; hot-swap one core over SPI while the others keep running; 96 firmware programs; timing-typed OCaml DSL `wlcc` that emits Lean deadline certificates; 288 Lean theorems; 35 SBY tasks; Hardcaml twin; 50 MHz. Signal Lab web demos. |
| [vignesh-nagarajan-vn/Chameleon-ASIC](https://github.com/vignesh-nagarajan-vn/Chameleon-ASIC) | Hardcaml | Hardware frozen, then a sealed list of 37 protocols all pass; 927/1000 random protocols; learns protocols by listening on real wires (FPGA); halts the bus on a wrong byte so GDB finds the source line. Exhaustive proof over all 2^32 instruction words. 60 MHz, 39.5k cells. |
| [MarcosAsh/protocol-emulator](https://github.com/MarcosAsh/protocol-emulator) | Hardcaml | "Proved on time, or it doesn't run": the chip refuses firmware whose timing it can't prove. 14 unseen protocols drawn by public random beacon; 24 AI-invented exchanges. 35 SBY files; 48 MHz; YouTube demo. |
| [AKLN0401/Nuntius](https://github.com/AKLN0401/Nuntius) | SV | 2 engines at 60 MHz, cycle-exact; 50 protocol families; drand-beacon flexibility trial (Qi, HDMI-CEC, SD); unmodified Linux enumerates it as USB; OpenOCD uses it as JTAG; margin testing. |
| [danieltyukov/jane-street-protocol-emulator](https://github.com/danieltyukov/jane-street-protocol-emulator) "Vernier" | Verilog | 4 processors on 8 pins; sub-cycle edge placement with about 0.23 ns delay lines (1/256-clock time units in the ISA); 115 programs; fault-injection of 2,190 mutants; FPGA measurements vs datasheets; browser page. |
| [dhruvauppaluri/...JaneStreetASIC](https://github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC) "Splice" | Verilog | No CPU. A protocol is a state graph in SRAM (64-bit record per state); 8 barrel-scheduled lanes; bit engine (NRZ/NRZI/Manchester/stuffing/CRC32); 2 KB "tape"; 102 programs. |
| [jaxongrove/HERMES](https://github.com/jaxongrove/HERMES) (name clash) | Verilog + C model | Three VLIW engines with 32-bit micro-instructions (shift, counters, LUT4 conditions, line coder, CRC, FIFOs); C golden model in lockstep with Verilated RTL. The 4-engine version did not route on 8x4. |
| [ArkaKhorchidian/tt-protocol-emulator](https://github.com/ArkaKhorchidian/tt-protocol-emulator) "Polyglot" | Verilog | 3 PIO/PRU-like cores, each with a hardware line coder (CRC of any width, stuffing, NRZI, Manchester, differential); UART/SPI/I2C/USB-LS/CAN/10BASE-T/logic analyser; 6x4. |
| [a-lalit/jpe30-hardcaml-asic](https://github.com/a-lalit/jpe30-hardcaml-asic) | Hardcaml + Lean | 2 16-bit engines plus 2x 512x16 IHP SRAM; LUT-based universal line coder; polarity-agnostic bit stuffer; 1-32-bit CRC; hardware RX-to-TX crossbar; Lean 4 spec; 60 MHz. |
| [brentius/metronome](https://github.com/brentius/metronome) | Verilog + Lean | 4 "timing lines" schedule samples and edges within a bit period; 2 move-instruction cores; learns an unknown UART rate and framing; per-block Lean equivalence; 41 SBY files. |
| [stephenebert/buscraft-jane-street-asic](https://github.com/stephenebert/buscraft-jane-street-asic) | Verilog | 4 engines, 512 words each, shared 1 KiB SRAM; peripheral emulation for driver testing (found a real Linux driver error-caching bug); signed evidence verifier. Author was featured in the puzzle results. |
| [kashif/jane-street-protocol-emulator](https://github.com/kashif/jane-street-protocol-emulator) | Verilog | 4 pin-owned tiles with a hardware-checked disjoint owner mask; elastic 192-word bank pool; 16-bit ISA; 1-clock edge timestamping; inter-tile event bus; 54% utilisation at 50 MHz (useful area and timing data points). |
| [MatthewK84/protocol-emulator-asic](https://github.com/MatthewK84/protocol-emulator-asic) | Verilog (+ Hardcaml dir) | Dual-engine "Pin CPU", 4 pins per lane, 16-bit ISA, 60 MHz; 3D die viewer; "watch the chip stop a bad order" demo. |
| [prasadp4009/tt_um_pemu](https://github.com/prasadp4009/tt_um_pemu) "Tarang" | Verilog | 32-bit timed ISA (delay field per instruction) plus an independent Observer trace block with its own SRAM and no data path from the engine; 37 SBY files. |
| [pragyaangaur/linecraft](https://github.com/pragyaangaur/linecraft) | Verilog | 4 "shuttles" with a table-driven line coder; proves receiver inverts transmitter, predicts clock-error tolerance, derives the receiver from the TX rule; 25 MHz. |
| [jlsviper/fipe](https://github.com/jlsviper/fipe) | Hardcaml | Fault-injecting protocol emulator: event queue plus sequencer plus monitors; symbolic timing checker; Yosys temporal induction with mutants; RTL-vs-IHP-gate equivalence; CDC netlist check; 6x4. |
| [neight777/EXPEM](https://github.com/neight777/EXPEM) | Hardcaml | Barrel-processor serial protocol emulator; best reference for a Hardcaml-to-TT build (Makefile, tt pin library, SRAM model swap); AI usage log. |
| [DiffusionMachines/duet](https://github.com/DiffusionMachines/duet) | Verilog | 2 engines x 4 pins, 2 pages of 64 instructions, hardware relay A to B; Python/Pydantic protocol classes; design paper PDF. |
| [Sheffield-Chip-Design-Team/piolab](https://github.com/Sheffield-Chip-Design-Team/piolab) | Python | Pre-RTL framework: ISA described in YAML generates an assembler, timing-accurate model, bench with independent decoders, debugger, and area study. Could be reused for architecture exploration. |
| [bopurtell/electrum](https://github.com/bopurtell/electrum) | Hardcaml | "Hardcaml Protemu" built on `hardcaml_asic`; independent reference model, host link, Silver workbench. |
| [gigamonster256/protean](https://github.com/gigamonster256/protean) | Hardcaml + Nix | Reproducible Nix flow from Hardcaml through LibreLane to GDS. Mostly infrastructure as of Sep. |
| [Kleven2k/silverfox-tt](https://github.com/Kleven2k/silverfox-tt) | Hardcaml | Single PIO-inspired core; decisions log. |
| [RISC-M/COMMS-M](https://github.com/RISC-M/COMMS-M) | SV | Dual-core transport-triggered architecture with its own assembler and linker. |
| [JoshuaShunk/protocol-emulator-asic](https://github.com/JoshuaShunk/protocol-emulator-asic) | Verilog | Infrastructure only (as of Oct); good macOS setup notes (OSS CAD Suite's `vvp` wrapper sets PYTHONHOME and breaks cocotb, so put Homebrew Icarus first on PATH). |

Other repos seen (not reviewed): see `research/entrants.tsv` (stars, repo, lang, updated, description). Examples: Pinforge, Weft, Rotor, Tessera, Polyglot, Dioscuri, SCARAB-130, Yodha-ProtoCore, ChronIO, SoCratics, Edgeloom, Timed-Lane Engine, WireSpec, JANUS (interposer/fuzzer), and the nyu-silicon and uoftasic team repos.

Patterns in the field:
- The default design is 2-4 PIO-like engines plus a hardware line coder, CRC, bit-stuffing and FIFOs, with SRAM for instructions, at 48-60 MHz.
- The top entries differ through:
  - flexibility evidence: sealed or beacon-drawn protocol lists, "the last N programs didn't touch RTL", AI-invented protocols
  - interop with real software: Linux USB, OpenOCD JTAG, GDB, sigrok decoders
  - formal depth: Lean, SBY induction, EQY RTL-to-gates, exhaustive ISA proofs
  - tested tests: mutation and fault injection
  - unusual capabilities: sub-cycle edges, an independent observer, timing-certified firmware, protocol learning, driver fault injection
  - presentation: browser playgrounds, 3D die viewers, videos
- Open space: this is the strategist's call, but uncrowded angles include a typed Hardcaml-native verification story (Quickcheck plus SEC plus expect-test waves). Few entries lean on Hardcaml's own formal tools.

## 5. Alternative HDL and verification tools (macOS install)

Versions checked 2026-12-30 via PyPI, the GitHub API and `brew info`. Local machine already has Verilator 5.044 and Icarus 12.0.

| Tool | What / why | macOS install | Source |
|---|---|---|---|
| OSS CAD Suite | One bundle with yosys, yosys-smtbmc, sby, eqy, verilator, iverilog, nextpnr, boolector, bitwuzla, z3, yices, cocotb; nightly build 2026-12-29 | Download the `darwin-arm64` tgz from releases, extract, `source oss-cad-suite/environment` (macOS may need `xattr -d com.apple.quarantine`) | https://github.com/YosysHQ/oss-cad-suite-build |
| Yosys 0.72 | Synthesis, `prep`, `sat`, `equiv_*`, `read_verilog -formal` | `brew install yosys` | https://github.com/YosysHQ/yosys |
| SymbiYosys (sby) | BMC, k-induction (`prove`), cover; engines smtbmc (yices/boolector/bitwuzla/z3), abc pdr | OSS CAD Suite (not on brew) | https://github.com/YosysHQ/sby · https://yosyshq.readthedocs.io/projects/sby |
| EQY | Equivalence checking RTL vs gate netlist (post-synth or post-PnR from LibreLane) | OSS CAD Suite | https://github.com/YosysHQ/eqy |
| Verilator 5.054 | Fast simulation, lint (`--lint-only -Wall`), C++ lockstep against a golden model, cocotb backend, coverage | `brew install verilator` | https://github.com/verilator/verilator |
| Icarus 13.0 | TT template default simulator; gate-level simulation with IHP cell models | `brew install icarus-verilog` | https://github.com/steveicarus/iverilog |
| cocotb 2.1.0 | Python testbenches; the TT template pins `cocotb==2.1.0`, `pytest==8.4.2` (`refs/ttihp-verilog-template/test/requirements.txt`). Python >= 3.9 | `uv pip install cocotb==2.1.0 pytest` | https://www.cocotb.org · https://pypi.org/project/cocotb/ |
| cocotbext-uart 0.1.4 / cocotbext-spi 0.6.2 / pyuvm 5.0.0 / cocotb-coverage 2.0 / hypothesis | Ready-made bus models; UVM in Python; functional coverage; property-based (constrained random) stimulus | `uv pip install ...` | PyPI |
| sigrok-cli | Independent protocol decoders as a verification oracle (used by Nuntius and MarcosAsh) | `brew install sigrok-cli` | https://sigrok.org |
| Surfer 0.7.0 / GTKWave | Waveform viewers (VCD/FST) | `brew install surfer`; `brew install --cask gtkwave` [cask unverified] | https://surfer-project.org |
| Amaranth 0.5.10 | Python HDL with built-in simulator and formal (`Assert`/`Assume` via sby) | `uv pip install amaranth amaranth-yosys` | https://github.com/amaranth-lang/amaranth |
| SpinalHDL 1.15.0 | Scala HDL; SpinalSim (Verilator); SpinalFormal | Needs JDK, `brew install sbt` or `mill` | https://github.com/SpinalHDL/SpinalHDL |
| Chisel 7.17.0 | Scala HDL (CIRCT/firtool); ChiselSim; official user-contributed TT IHP template | JDK, `brew install mill` or `sbt` | https://github.com/chipsalliance/chisel · https://github.com/TinyTapeout/ttihp-chisel-template |
| Veryl 0.23.0 | Modern SV-like HDL with built-in formatter, linter and testbench support | `cargo install veryl veryl-ls` or verylup | https://github.com/veryl-lang/veryl |
| Lean 4 | Used by 3 entrants for spec and ISA proofs | `curl https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh -sSf \| sh` | https://lean-lang.org |
| LibreLane 3.1.x | TT hardening flow; the TT action used `3.1.0rc1` for CMOS5L per the EXPEM Makefile; latest release 3.1.1 (2026-12-24). Local runs need Docker or Nix | Docker Desktop + tt-support-tools | https://github.com/librelane/librelane · https://tinytapeout.com/guides/local-hardening/ |

riscv-formal-style approach: riscv-formal (https://github.com/YosysHQ/riscv-formal) defines a fixed interface (RVFI) for retired instructions, then checks each instruction's semantics separately with BMC against a spec, plus consistency checks (PC continuity, register file). For a custom ISA we can copy the pattern:
- expose a `retire` trace port (pc, insn, pin effects, cycle count)
- write one small SBY check per opcode against a spec
- add a "timing contract" check: instruction k retires exactly `1+delay` cycles after k-1

Several entrants do a version of this. Chameleon covers all 2^32 instruction words; MarcosAsh and wirelingo prove timing contracts.

AI-assisted verification ideas (described in the write-up, as JS requests):
1. AI as a naive user. Give fresh agents only the docs, ISA and simulator, and ask them to write firmware for protocols they invent or draw at random. Score it automatically with independent sigrok decoders. This tests flexibility and documentation quality together.
2. AI-generated mutants. Have AI propose plausible RTL bugs, then confirm that the test and formal suite kills each one (mutation score).
3. AI-written properties. Have AI draft SVA or Hardcaml LTL properties from the spec, then have a person review them. Report which properties found bugs.
4. Differential triple. Compare an OCaml or Python golden model, the RTL (Cyclesim or Verilator), and the gate-level netlist (Icarus with IHP cells) in lockstep under Quickcheck or Hypothesis random programs.
5. AI usage log. Keep a dated log in the EXPEM style: what AI did, what a person decided, how each result was checked.

## 6. Open questions and uncertainties
- Whether OxCaml builds natively on macOS arm64 is (unverified). Plan to fall back to Linux Docker.
- The EBMC macOS binary is (unverified). NuSMV is available from https://nusmv.fbk.eu.
- Whether the JS winners go specifically on TTIHP27a (closes 2027-03-08) is (likely), not confirmed by JS.
- The submission form contents are unknown; it was emailed to sign-ups. Sign up now.
- I found no HN thread about the competition itself. The HN item 49562657 is about the puzzle. Discord, X and LinkedIn not searched.
