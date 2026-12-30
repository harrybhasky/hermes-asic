# Tiny Tapeout IHP SG13CMOS5L toolflow, precheck and PDK (shuttle ttihp27a)

Research date: 2026-12-30. Competition deadline: 2027-01-18 23:59 AoE.
Local clones used, all under `refs/`:

| Clone | Ref / commit | Notes |
|---|---|---|
| `tt-gds-action` | tag `ttihp27a` -> commit `cb8b4224` (2026-12-23, "chore: bump LibreLane to 3.1.0 for all PDKs") | GitHub Actions used by the template |
| `tt-support-tools` | `main` @ `c32fff6a` (2026-12-28) | the action checks out `main` by default (not pinned!) |
| `ihp-open-pdk` | `e73adb4045731ddec21634146d536380057f6a26` (2026-11-10, merge PR #1344 from dev), sparse | the PDK commit pinned by precheck AND by LibreLane 3.1.0 |
| `librelane` | tag `3.1.0` @ `0bd32f68` (2026-12-23) | |
| `tinytapeout_www` | `main` (2026-12-29) | source of tinytapeout.com |
| `tinytapeout-ihp-27a` | `main` (2026-12-29) | the actual shuttle repo |
| `tt-multiplexer` | branch `dev-ihp-sg13cmos5l` (2026-12-10) | chip top / mux |


---

## 0. TL;DR (most important facts)

1. Pin your flow to these versions: `TinyTapeout/tt-gds-action@ttihp27a`, `pdk: ihp-sg13cmos5l`, LibreLane 3.1.0 (action default; action says ">= 3.1.0 required for ihp-sg13cmos5l"), IHP-Open-PDK commit `e73adb4045731ddec21634146d536380057f6a26` (LibreLane 3.1.0's `pdk_hashes.yaml` key `ihp-sg13` AND precheck's hardcoded `PDK_VERSION` agree). [VERIFIED: `tt-gds-action/action.yml`, `tt-gds-action/precheck/action.yml`, `librelane/librelane/pdk_hashes.yaml`]
2. 8x4 tile on CMOS5L = 1724.16 x 710.64 µm die (1.225 mm²), 186 rows x 3580 sites (site 0.48 x 3.78 µm) = 1.208 mm² of placeable row area - i.e. ~22% more than the "~1.0 mm² nominal" in the blog (32 x 202 x 155). [VERIFIED: `tt-support-tools/tech/ihp-sg13cmos5l/tile_sizes.yaml`, `def/tt_block_8x4_pgvdd.def`]
3. Routing layers available to the project: Metal1-Metal4 only. TopMetal1 is reserved for chip-level power and is a *forbidden layer* in precheck. All signal pins AND VPWR/VGND power pins are on Metal4. [VERIFIED: `tech.py` IHPCmos5lTech, `precheck/tech_data.py`]
4. All 43 signal pins sit on the TOP edge in the LEFT-most ~200 µm (x = 29.76 … 191.04 µm, 3.84 µm pitch) of the 1724 µm wide block. Floorplan your I/O logic near the top-left. [VERIFIED: 8x4 DEF]
5. Precheck for ihp-sg13cmos5l runs (no Magic checks, no antenna check): KLayout pin-label check, KLayout SG13CMOS5L DRC (full PDK deck), KLayout zero-area, top-cell-name/forbidden-layer/prBoundary, pin check vs. template DEF, boundary check, layer whitelist, cell-name chars, analog pin check, Verilog syntax (yowasp-yosys). See §2.
6. Std-cell library is small (84 cells): every flop has an async reset (`dfrbpq_1` = 48.99 µm², `dfrbp_1` = 52.62 µm²); there is no plain DFF without reset; clock-gate cells `lgcp_1`/`slgcp_1` and set/reset flop `sdfbbp_1` are excluded from synthesis AND PnR. Latches exist (`dlhq`, `dlhrq`, `dllrq`...). [VERIFIED: LEF/lib + `libs.tech/librelane/sg13cmos5l_stdcell/synth_exclude.cells`]
7. SRAM: `sg13cmos5l_sram` is a symlink to `sg13g2_sram` - 30 macros `RM_IHPSG13_{1P,2P}_*`, all use only Metal1-Metal4 (compatible). Typical clk->Q 3.0-5.6 ns (tc), 5-9.4 ns (wc). Smallest useful: 1P_256x16 = 236.8 x 118.78 µm. Requires the `ExtendPowerStripes` LibreLane plugin from `ttihp-cmos5l-sram-example`. 8. Shuttle: ttihp27a = "Tiny Tapeout IHP 27a", pdk `ihp-sg13cmos5l`, `end_date: '2027-03-08'`; website countdown `deadline="2027-03-08T20:00:00Z"`. The competition deadline (2027-01-18 AoE) is ~7 weeks before the shuttle closes. [VERIFIED: `tinytapeout-ihp-27a/config.yaml`, `tinytapeout_www/content/_index.en.md`]
9. Real calibration from the ttihp27a shuttle: `tt_um_dssoftx_tinyrv32e` (4x2 = 8 tiles): 9,041 synthesized cells (~1,130/tile), 989 `dfrbpq_1`, synth cell area 130,312 µm², post-PnR utilization 60%, fmax 89.2 MHz typ / 56.4 MHz slow corner. Extrapolated to 8x4: ~36k cells / ~4k flops at the default 60% density [UNCERTAIN extrapolation].
10. Known LibreLane bug: Yosys/ABC `mfs` assertion abort on some ihp-sg13cmos5l designs (librelane issue #1099, open; seen with 3.1.0rc1/Yosys 0.71 on ttihp27a designs). Workaround: `SYNTH_STRATEGY: "AREA 1"` + custom `SYNTH_ABC_STRATEGY_SCRIPT` with the `mfs` line removed. LibreLane 3.1.0 still emits `mfs`. 
---

## 1. tt-gds-action @ ttihp27a

Source: https://github.com/TinyTapeout/tt-gds-action/tree/ttihp27a (tag object `7ca937fe`, points at commit `cb8b42247b1281559588339aa31dc0229e10a273`, 2026-12-23).

### 1.1 Main action (`action.yml`) - the GDS build
Inputs :
- `pdk` (required): `gf180mcuD | ihp-sg13g2 | ihp-sg13cmos5l | sky130A`
- `librelane-version`: default `3.1.0` - description: *"Must be >= 3.1.0 for ihp-sg13cmos5l."*
- `tools-repo` default `TinyTapeout/tt-support-tools`; `tools-ref` default `main` (so tt-support-tools is NOT pinned by the tag - precheck/tile data can change under you).

Steps :
1. env: `PDK=$pdk`, `TT_ARGS=--pdk $PDK`, `PDK_ROOT=/home/runner/pdk`
2. apt: `librsvg2-bin pngquant ghdl-llvm`
3. checkout tt-support-tools to `./tt`
4. Python 3.11, `pip install -r tt/requirements.txt`
5. `./tt/tt_tool.py --create-user-config --pdk ihp-sg13cmos5l`
6. `pip install librelane==3.1.0`. Step 7 calls `tt_tool.py --harden` without `--no-docker`, so LibreLane runs `--dockerized`, i.e. in the Docker image `ghcr.io/librelane/librelane:3.1.0` (see §2.1)
7. `./tt/tt_tool.py --harden --pdk ihp-sg13cmos5l`
8. Prints Verilator lint log (`runs/wokwi/*-verilator-lint/verilator-lint.log`), `--print-warnings`, `--print-stats`, `--print-cell-category` into the job summary
9. Artifacts: `GDS_logs` (src/*, runs/wokwi/*), `tt_submission` (`src/*`, `docs/*`, `tt_submission/*`, `info.yaml`, `LICENSE`), `gds_render` (PNG via `--create-png`)

### 1.2 `precheck/action.yml` - Downloads `tt_submission` artifact; reads `PDK` from `tt_submission/pdk.json`.
- Hardcoded PDK versions:
  - `ihp-sg13cmos5l` → `e73adb4045731ddec21634146d536380057f6a26`
  - `ihp-sg13g2` → `22f43352dd8219f9007eb659e422e0d5fe28c5fb`
  - `sky130A` → `0536d02d…`, `gf180mcuD` → `e8daeda7…`
- Installs PDK with `TinyTapeout/ciel-action@v1` (ciel 3.2.0, runs `ciel enable --pdk "$PDK_NAME" "$PDK_VERSION"` with `PDK_ROOT=/home/runner/pdk`; source https://github.com/TinyTapeout/ciel-action/blob/main/action.yaml).
- Installs Nix, `nix-build` of `tt/precheck/default.nix` (KLayout from nixpkgs `ffa10e26…` "0.30.8 required", Magic from nixpkgs `cee01fe2…`).
- Runs: `nix-shell --run "python precheck.py --gds $GITHUB_WORKSPACE/tt_submission/*.gds* --tech $PDK"` in `tt/precheck`.
- Outputs `tt/precheck/reports/results.xml` + `results.md`, artifact `precheck_reports`.

### 1.3 `gl_test/action.yml` - Downloads `tt_submission`; reads `PDK`, `PDK_SOURCE`, `PDK_VERSION` from `pdk.json` (written by the harden step from LibreLane's resolved config → it is the PDK commit LibreLane actually used).
- Installs the PDK via ciel-action, Python 3.11, `pip install -r test/requirements.txt` (template pins cocotb==2.1.0, pytest==8.4.2; fallback cocotb 1.8.0 if no requirements file).
- Installs iverilog 13.0 from `https://github.com/TinyTapeout/iverilog/releases/download/v13.0/iverilog_13.0-1_amd64.deb`.
- Runs: `cp tt_submission/*.v test/gate_level_netlist.v; cd test; make clean; GATES=yes make`, then `python -m cocotb_tools.check_results results.xml` (cocotb ≥ 2) or greps for `<failure|<error`.
- Input `test-dir` default `test`.

### 1.4 `custom_gds/action.yml` - what a custom-GDS submission needs Inputs: `pdk` (incl. `ihp-sg13cmos5l`), `top_module`, `gds_path`, `lef_path`, optional `verilog_path` (GL netlist; if omitted an empty `.v` is created), `tools-repo/ref`.
It: writes `tt_submission/commit_id.json` (`app: "custom_gds action"`, repo, commit, workflow_url) and `tt_submission/pdk.json` (`{PDK: …}` only - no PDK_VERSION, so the gl_test action would install an empty version [UNCERTAIN: gl_test probably won't work after custom_gds]); installs KLayout 0.30.12 deb from `TinyTapeout/klayout` releases; copies GDS → `tt_submission/<top>.gds`, `strm2oas` → `<top>.oas`, LEF → `<top>.lef`, netlist → `<top>.v`; uploads `tt_submission` (with `info.yaml`, `LICENSE`, `docs/*`) and renders PNG.
Requirements implied: the GDS/LEF must still pass the full precheck (§2) - i.e. die = tile size, prBoundary, pins exactly as in template DEF, top cell name = `top_module`, Verilog netlist must parse in Yosys (the empty file passes `read_verilog`). Use it when the GitHub-hosted 6-hour job limit is exceeded (blog: "use the latest ttihp27a release"). Typical workflow: harden locally with the *same* LibreLane 3.1.0 + PDK e73adb40, commit `runs/wokwi/final/gds/<top>.gds`, `final/lef/<top>.lef`, `final/nl/<top>.nl.v` to the repo, and in `gds.yaml` replace the `tt-gds-action@ttihp27a` step with:
```yaml
      - name: Build GDS (custom)
        uses: TinyTapeout/tt-gds-action/custom_gds@ttihp27a
        with:
          pdk: ihp-sg13cmos5l
          top_module: tt_um_yourname_proto
          gds_path: gds/tt_um_yourname_proto.gds
          lef_path: gds/tt_um_yourname_proto.lef
          verilog_path: gds/tt_um_yourname_proto.v
```
(the `precheck` and `viewer` jobs stay unchanged). Example pattern also in `ttihp-analog-template` (which already ships a custom-GDS `gds.yaml`).

### 1.5 Other sub-actions - `docs/action.yml`: `./tt/tt_tool.py --check-docs --pdk …` then builds `datasheet.pdf` with pandoc + Typst 0.13.1. Docs check requires `docs/info.md` and info.yaml fields (author, title, description, how it works / how to test sections, language - FAQ list).
- `fpga/ice40up5k/action.yml`: oss-cad-suite + `python tt/tt_fpga.py harden` → `fpga_bitstream` artifact. (An 8x4 design will likely not fit an iCE40UP5K's 5,280 LUTs (unverified) - the template's `fpga.yaml` job may fail; it is not required for submission.)
- `viewer/action.yml`: deploys GDS/OAS + PNG to GitHub Pages and links `https://gds-viewer.tinytapeout.com/?pdk=ihp-sg13cmos5l&model=…`. Fails unless repo Settings → Pages → Source = "GitHub Actions" (FAQ). If you enable Pages after a run, rerun the whole workflow (FAQ: "Multiple artifacts named github-pages").
- `eqy_test`: sky130-only, not relevant.

### 1.6 Template workflow (`ttihp-verilog-template/.github/workflows/gds.yaml`) Jobs `gds` (uses `TinyTapeout/tt-gds-action@ttihp27a` with `pdk: ihp-sg13cmos5l`), `precheck` (`…/precheck@ttihp27a`), `gl_test` (`…/gl_test@ttihp27a`), `viewer` (`…/viewer@ttihp27a`, needs `pages: write`, `id-token: write`). `runs-on: ubuntu-26.04`. Also `test.yaml` (RTL cocotb with apt iverilog), `docs.yaml`, `fpga.yaml`.

---

## 2. tt-support-tools (main @ c32fff6a)

### 2.1 `tt_tool.py` commands `--project-dir`, `--yaml`, `--debug`, `--pdk {sky130A,ihp-sg13g2,ihp-sg13cmos5l,gf180mcuD}` (`--ihp`, `--gf` deprecated), `--print-cell-summary`, `--print-cell-category`, `--print-stats`, `--print-warnings`, `--print-wokwi-id`, `--print-top-module`, `--check-docs`, `--create-pdf`, `--template-version`, `--create-svg`, `--create-png`, `--no-docker`, `--no-venv`, `--create-user-config`, `--harden`, `--create-tt-submission`, `--open-in-klayout`, `--open-in-openroad`.

`--harden` runs (from `project.py`):
```
python -m librelane [--pdk-root "$PDK_ROOT" --docker-no-tty --dockerized] [--pdk-root "$PDK_ROOT"] --pdk ihp-sg13cmos5l \
    --run-tag wokwi --force-run-dir runs/wokwi [--hide-progress-bar if CI] src/config_merged.json
```
i.e. Docker by default; `--no-docker` drops `--dockerized` (for nix-shell use). Output under `runs/wokwi/final/{gds,lef,nl,pnl,...}`; writes `runs/wokwi/final/commit_id.json` and `pdk.json`.

`--create-user-config` writes `src/user_config.json` and merges with `src/config.json` into `src/config_merged.json` (user config overrides). Injected keys (`librelane_utils.py`): `DESIGN_NAME`, `VERILOG_FILES`, `DIE_AREA` (from tile_sizes.yaml), `FP_DEF_TEMPLATE=…/def/tt_block_<tiles>_pgvdd.def`, `VDD_PIN=VPWR`, `GND_PIN=VGND`, `RT_MAX_LAYER=Metal4`.

### 2.2 Tech data for ihp-sg13cmos5l (`tech.py`, class `IHPCmos5lTech`) - Docstring: *"SG13CMOS5L has five metal layers (Metal1-Metal4 + TopMetal1). Projects may use up to Metal4, TopMetal1 is reserved for the chip-level power grid."*
- `project_top_metal_layer = "Metal4"`, `tt_corner = "nom_typ_1p20V_25C"`, `netlist_type = "nl"` (GL netlist is unpowered; IHP cell models have no power pins), `def_suffix="pgvdd"`, logo on Metal4.
- GDS layers: Metal1 8/0, Metal2 10/0, Metal3 30/0 (pin 30/2, text 30/25), Via2 29/0, Via3 49/0, Metal4 50/0, TopMetal1 126/x, prBoundary 189/4.
- Mux config name `ihp-sg13cmos5l-18.yaml` (but the shuttle BUILDING.md uses `TT_CONFIG=ihp-sg13cmos5l-36.yaml`, see §4).

### 2.3 Tile sizes for ihp-sg13cmos5l (`tech/ihp-sg13cmos5l/tile_sizes.yaml`) | tiles | die (µm) | | tiles | die (µm) |
|---|---|---|---|---|
| micro | 86.40 x 68.04 | | 4x2 | 854.40 x 313.74 |
| 1x1 | 202.08 x 154.98 | | 4x4 | 854.40 x 710.64 |
| 1x2 | 202.08 x 313.74 | | 5x4 | 1071.84 x 710.64 |
| 2x2 | 419.52 x 313.74 | | 6x2 | 1289.28 x 313.74 |
| 3x2 | 636.96 x 313.74 | | 6x4 | 1289.28 x 710.64 |
| 3x4 | 636.96 x 710.64 | | 8x2 | 1724.16 x 313.74 |
| | | | 8x4 | 1724.16 x 710.64 |
(also 2x1, 3x1, 4x1, 6x1, 8x1 rows exist in the file). Note: 8x4 had been accidentally dropped in the cmos5l rename and was restored (tt-support-tools issue #189, closed: https://github.com/TinyTapeout/tt-support-tools/issues/189).

8x4 template DEF (`def/tt_block_8x4_pgvdd.def`): `DIEAREA (0 0) (1724160 710640)`, `ROW … CoreSite 2880 3780 … DO 3580 BY 1 STEP 480 0` x 186 rows (row pitch 3.78 µm, first row at y=3.78, x origin 2.88) → 3580 x 186 = 665,880 sites ≈ 1,208,173 µm² placeable.

### 2.4 Pin positions (8x4) All 43 signal pins: layer Metal4, rect (-150,-500)(150,500) DBU = 0.3 µm x 1.0 µm, placed at y = 710.14 µm (top edge), x (µm), 3.84 µm pitch, left → right:
`uio_oe[7..0]` 29.76-56.64, `uio_out[7..0]` 60.48-87.36, `uo_out[7..0]` 91.2-118.08, `uio_in[7..0]` 121.92-148.8, `ui_in[7..0]` 152.64-179.52, `rst_n` 183.36, `clk` 187.2, `ena` 191.04.
Identical x positions for every tile size (only y changes) - the pins are always in the left-most 1x1-tile width.
Power: `VPWR` (USE POWER), `VGND` (USE GROUND) special nets; PDN generated by LibreLane as vertical Metal4 stripes.

### 2.5 What precheck checks (`precheck/precheck.py`, `tech_data.py`, `pin_check.py`) Invocation: `python precheck.py --gds <path>/<top>.gds|.oas --tech ihp-sg13cmos5l` (needs env `PDK_ROOT`, `PDK`; finds `info.yaml` by walking up from the GDS dir; LEF expected at `<stem>.lef` or `../lef/<top>.lef`; Verilog at `<stem>.v`).
Checks run for ihp-sg13cmos5l:
1. KLayout pin label overlapping drawing (`pin_label_check`).
2. KLayout SG13CMOS5L DRC - full PDK deck `$PDK_ROOT/ihp-sg13cmos5l/libs.tech/klayout/tech/drc/ihp-sg13cmos5l.drc` (run single-threaded).
3. KLayout zero area (`tech-files/zeroarea.rb.drc`).
4. KLayout Checks: top cell name == `top_module`; forbidden layers `TopMetal1.drawing/.pin/.label` absent; `prBoundary.boundary` present.
5. Pin check vs template DEF: LEF die origin (0,0) and size == DEF; each of the 43 pins present with exactly one rect, same layer and same dimensions as template; power pins `VPWR`/`VGND` on Metal4, width ≥ 2.1 µm, reaching within 10 µm of bottom and top edges, entirely inside the project; no overlapping/abutting pins; ports present on `Metal4.pin` in GDS.
6. Boundary check: GDS bbox exactly (0,0)-(die_w,die_h), single top cell, top-level prBoundary rectangle of exact size.
7. Layer check: only whitelisted layers (`valid_layers_ihp_sg13cmos5l`): Substrate, Activ, GatPoly, PolyRes, NWell, PWell.block, pSD, nSD, SalBlock, ThickGateOx, Cont, Metal1-4 (drawing/label/nofill/pin/slit/text/res), Via1-3, `TopMetal1.nofill`, TEXT, Recog.*, RES, `SRAM.drawing`, `DigiBnd.drawing`, HeatRes, EXTBlock, prBoundary. No MIM, no Metal5/TopMetal2, no nBuLay.
8. Cell name check: only `[A-Za-z0-9_$-]`.
9. Analog pin check (irrelevant if `analog_pins: 0`).
10. Verilog syntax check: `yowasp-yosys -p 'read_verilog -sv <top>.v'`.
NOT run for cmos5l: Magic DRC, Magic LEF read, power-pin Verilog/LEF check, antenna check (sky130/gf only). Note LibreLane itself still runs its own antenna/DRC/LVS steps during hardening.
Precheck Python deps (`precheck/requirements.txt`): `klayout>=0.30.8,<0.31.0`, `gdstk==0.9.52`, `yowasp-yosys==0.63.0.0.post1107`, pyyaml, pytest. (`tool-versions.json` still says klayout 0.30.4 / magic 8.3.568 - stale.)

Run precheck locally (macOS/Linux) - derived from the action, untested [UNCERTAIN on macOS]:
```sh
export PDK_ROOT=~/ttsetup/pdk PDK=ihp-sg13cmos5l
pip install ciel==3.2.0 && ciel enable --pdk ihp-sg13cmos5l e73adb4045731ddec21634146d536380057f6a26
./tt/tt_tool.py --pdk $PDK --create-tt-submission        # fills ./tt_submission/
cd tt/precheck && pip install -r requirements.txt
# KLayout >= 0.30.8 on PATH (nix-shell default.nix, brew, or the pip klayout package for the python API)
nix-shell --run "python precheck.py --gds ../../tt_submission/tt_um_xxx.gds --tech ihp-sg13cmos5l"
```

### 2.6 info.yaml spec (`project_info.py`, `YAML_VERSION = 6`) Required: `yaml_version: 6`; `project.title/author/description` non-empty; `project.tiles` ∈ tile_sizes keys (use `"8x4"`); `language` non-empty; `top_module` must start with `tt_um_` (and not `tt_um_microtile_group_`); `source_files` non-empty list (files in `./src`); `clock_hz` integer (e.g. `60000000`); full `pinout` section with all 24 `ui[i]/uo[i]/uio[i]` keys. Optional: `discord`, `doc_link`, `analog_pins` (0), `uses_vapwr`.
`docs/info.md` needs "How it works", "How to test", "External hardware" sections; images < 512 kB each, < 1 MB total (template comment).

---

## 3. IHP-Open-PDK - SG13CMOS5L @ e73adb40

### 3.1 CMOS5L vs SG13G2 [VERIFIED: PDK `README.md`]
- SG13CMOS5L = *"CMOS-only 0.13 µm process node from the same platform as SG13G2, but without the SiGe:C npn-HBT devices… The aluminium backend offers 4 thin metal layers and one thick top metal layer (M1-M4-TM1). The MIM layer is not available, metal-oxide-metal capacitors are offered instead."* SG13G2 has 5 thin metals + TopMetal1/2 + MIM.
- Status: IHP classifies SG13CMOS5L PDK as "preview only" (SG13G2 = "early access"), "not intended for production use".
- 1.2 V core (thin oxide), 3.3 V thick oxide.
- For TT: tiles get Metal1-Metal4; TopMetal1 for chip power grid (tt-multiplexer `TopMetal1` tracks pitch 3.4 µm, width 1.6 µm).
- Tech LEF routing tracks (`libs.tech/librelane/sg13cmos5l_stdcell/tracks.info`): Metal1 0.42 pitch… M1/M3 Y pitch 0.42, M2/M4 X pitch 0.48; TopMetal1 2.28 pitch.
- PDK-side LibreLane config (`libs.tech/librelane/config.tcl`): STA corners `nom_fast_1p32V_m40C`, `nom_slow_1p08V_125C`, `nom_typ_1p20V_25C` (default typ); `RT_MIN_LAYER Metal2`; IO layers H=Metal3/V=Metal2; `FP_PDN_VERTICAL_LAYER Metal4`; `MACRO_BLOCKAGES_LAYER "Metal1 Metal2 Metal3 Metal4 TopMetal1"`; KLayout DRC with `no_recommended true`, `run_mode deep`.
- Std-cell lib config (`…/sg13cmos5l_stdcell/config.tcl`): `PLACE_SITE CoreSite`, `SYNTH_DRIVING_CELL sg13cmos5l_buf_4/X`, `OUTPUT_CAP_LOAD 6.0` (fF), `CTS_ROOT_BUFFER sg13cmos5l_buf_16`, `CTS_CLK_BUFFERS buf_8 buf_4 buf_2`, `MAX_FANOUT_CONSTRAINT 10`, `CLOCK_UNCERTAINTY_CONSTRAINT 0.25` ns, `CLOCK_TRANSITION_CONSTRAINT 0.15`, `TIME_DERATING_CONSTRAINT 5` (%), `IO_DELAY_CONSTRAINT 20` (% of period), `DIODE_CELL sg13cmos5l_antennanp/A`, `FILL_CELLS fill_1 fill_2`, decap `decap_*`, `GPL/DPL_CELL_PADDING 0`, tristate `ebufn_*/einvn_*`, latch map `latch_map.v`.

### 3.2 Standard cells `sg13cmos5l_stdcell` (84 macros, all 3.78 µm tall, site 0.48 µm) [VERIFIED: `lef/sg13cmos5l_stdcell.lef`, `lib/…typ_1p20V_25C.lib`]
Full list (width x height µm): a21o_1 3.36, a21o_2 3.84, a21oi_1 2.4, a21oi_2 3.84, a221oi_1 3.84, a22oi_1 2.88, and2_1 2.4, and2_2 2.88, and3_1/2 3.36, and4_1 3.84, and4_2 4.32, antennanp 1.44, buf_1 1.92, buf_2 2.4, buf_4 3.84, buf_8 6.24, buf_16 12.0, decap_4 1.92, decap_8 3.36, dfrbp_1 13.92, dfrbp_2 14.4, dfrbpq_1 12.96, dfrbpq_2 13.44, dlhq_1 8.16, dlhr_1 8.64, dlhrq_1 7.2, dllr_1 9.12, dllrq_1 7.68, dlygate4sd1/2_1 3.84, dlygate4sd3_1 4.32, ebufn_2/4/8, einvn_2/4/8, fill_1/2/4/8, inv_1 1.44, inv_2 1.92, inv_4 2.88, inv_8 4.8, inv_16 9.12, lgcp_1 7.2, mux2_1 4.8, mux2_2 5.28, mux4_1 10.08, nand2_1 1.92, nand2_2 2.88, nand2b_1/2, nand3_1, nand3b_1, nand4_1, nor2_1/2, nor2b_1/2, nor3_1/2, nor4_1/2, o21ai_1 2.4, or2_1/2, or3_1/2, or4_1/2, sdfbbp_1 16.8, sdfrbp_1 18.24, sdfrbp_2 19.2, sdfrbpq_1 16.8, sdfrbpq_2 17.28, sighold 2.4, slgcp_1 8.16, tiehi, tielo, xnor2_1 3.84, xor2_1 3.84.

Highlights:
- Flops: `dfrbpq_1` (D-FF, async active-low reset, Q only) 48.99 µm²; `dfrbp_1` (Q+QN) 52.62 µm²; scan variants `sdfrbp*`. No non-reset DFF → Yosys maps every flop onto a reset flop (reset tied off if unused). No async-set flop usable (`sdfbbp_1` is excluded) - async set is emulated by inversion; a Wokwi FAQ entry warns of "unmapped dff cell" for set+reset flops on IHP.
- Clock gates `lgcp_1` (27.2 µm²) / `slgcp_1` exist but are in `synth_exclude.cells` and `pnr_exclude.cells` (along with `sighold`, `sdfbbp_1`, `dfrbp_2`) → don't plan on ICG-based clock gating; use enables. (unverified) whether manually instantiating them survives the flow.
- Latches: `dlhq_1` 30.8 µm², `dlhrq_1` 27.2 µm², `dllrq_1` 29.0 µm² (positive/negative, with reset) - latch-based register files are ~40% smaller than flop-based.
- Other areas: inv_1 5.44, nand2_1 7.26, buf_1 7.26, xor2_1 14.5, mux2_1 18.1, mux4_1 38.1 µm².
- Timing (typ 1.2 V 25 °C), from NLDM table at input slew 0.0966 ns / load 23.4 fF: `dfrbpq_1` CLK→Q ≈ 0.26 ns rise (0.16-0.99 ns across table); inv_1 ≈ 0.13 ns; nand2_1 ≈ 0.13 ns; xor2_1 ≈ 0.24 ns; mux2_1 ≈ 0.18 ns. Setup of dfrbpq_1 ≈ 0.0-0.1 ns at fast slews. Slow corner (1.08 V/125 °C) is ~1.6x slower (consistent with shuttle data: typ/slow fmax ratio ≈ 1.58).
- Liberty corners shipped: typ 1p20V 25C, typ 1p50V, fast 1p32V −40C, fast 1p65V, slow 1p08V 125C, slow 1p35V. Datasheet PDFs: `libs.ref/sg13cmos5l_stdcell/doc/sg13cmos5l_stdcell_typ_1p20V_25C.pdf`.

### 3.3 SRAM macros (`libs.ref/sg13cmos5l_sram` → symlink `../../ihp-sg13g2/libs.ref/sg13g2_sram`) All are 1.08-1.32 V, one-cycle access, `A_DLY` must be tied 1; LEF layers used: Metal1-Metal4 only (pins on Metal2/Metal4; power `VDD!`, `VDDARRAY!`, `VSS!` as vertical Metal4 columns on 11.24 µm pitch). Views: `.gds .lef .lib (typ_1p20V_25C, fast_1p32V_m55C, slow_1p08V_125C) .v .cdl .txt`.

| Macro | W x H (µm) | Area mm² | CLK→DOUT tc / wc (ns) | Leak tc (nW) |
|---|---|---|---|---|
| RM_IHPSG13_1P_64x16_c2 | 236.8 x 64.36 | 0.0152 | 3.01 / 5.05 | 12 |
| RM_IHPSG13_1P_64x64_c2_bm_bist | 784.48 x 64.36 | 0.0505 | 3.11 / 5.22 | 50 |
| RM_IHPSG13_1P_256x8_c3_bm_bist | 236.8 x 74.1 | 0.0175 | 3.00 / 5.03 | 25 |
| RM_IHPSG13_1P_256x16_c2_bm_bist | 236.8 x 118.78 | 0.0281 | 3.02 / 5.06 | 50 |
| RM_IHPSG13_1P_256x32_c2_bm_bist | 416.64 x 118.78 | 0.0495 | 3.09 / 5.19 | 99 |
| RM_IHPSG13_1P_256x48_c2_bm_bist | 596.48 x 118.78 | 0.0709 | 3.16 / 5.32 | 149 |
| RM_IHPSG13_1P_256x64_c2_bm_bist | 784.48 x 118.78 | 0.0932 | 3.11 / 5.22 | 198 |
| RM_IHPSG13_1P_512x8_c3_bm_bist | 236.8 x 110.38 | 0.0261 | 3.00 / 5.02 | 50 |
| RM_IHPSG13_1P_512x16_c2_bm_bist | 236.8 x 191.34 | 0.0453 | 3.77 / 6.31 | 99 |
| RM_IHPSG13_1P_512x32_c2_bm_bist | 416.64 x 191.34 | 0.0797 | 3.85 / 6.45 | 198 |
| RM_IHPSG13_1P_512x64_c2_bm_bist | 784.48 x 191.34 | 0.1501 | 3.87 / 6.48 | 396 |
| RM_IHPSG13_1P_1024x8_c2_bm_bist | 146.88 x 336.46 | 0.0494 | 4.26 / 7.12 | 99 |
| RM_IHPSG13_1P_1024x16_c2_bm_bist | 236.8 x 336.46 | 0.0797 | 4.30 / 7.19 | 198 |
| RM_IHPSG13_1P_1024x32_c2_bm_bist | 416.64 x 336.46 | 0.1402 | 4.37 / 7.32 | 396 |
| RM_IHPSG13_1P_1024x64_c2_bm_bist | 784.48 x 336.46 | 0.2640 | 4.38 / 7.35 | 792 |
| RM_IHPSG13_1P_2048x32_c2_bm_bist | 416.64 x 626.7 | 0.2611 | 5.41 / 9.03 | 792 |
| RM_IHPSG13_1P_2048x64_c2_bm_bist | 784.48 x 626.7 | 0.4916 | 5.43 / 9.05 | 1584 |
| RM_IHPSG13_1P_4096x8_c3_bm_bist | 236.8 x 618.3 | 0.1464 | 5.32 / 8.86 | 396 |
| RM_IHPSG13_1P_4096x16_c3_bm_bist | 416.64 x 618.3 | 0.2576 | 5.37 / 8.95 | 792 |
| RM_IHPSG13_1P_8192x32_c4 | 1520.16 x 618.3 | 0.9399 | 5.64 / 9.43 | 3168 |
| RM_IHPSG13_2P_64x22_c2_bm_bist | 526.03 x 74.87 | 0.0394 | 3.07 / 5.15 | 27 |
| RM_IHPSG13_2P_64x32_c2 | 702.83 x 74.87 | 0.0526 | 3.14 / 5.28 | 40 |
| RM_IHPSG13_2P_256x8_c2_bm_bist | 278.51 x 136.97 | 0.0381 | 2.99 / 5.05 | 40 |
| RM_IHPSG13_2P_256x16_c2_bm_bist | 419.95 x 136.97 | 0.0575 | 3.02 / 5.14 | 80 |
| RM_IHPSG13_2P_256x32_c2_bm_bist | 702.83 x 136.97 | 0.0963 | 3.08 / 5.32 | 159 |
| RM_IHPSG13_2P_512x8_c2_bm_bist | 261.17 x 219.77 | 0.0574 | 3.77 / 6.32 | 80 |
| RM_IHPSG13_2P_512x16_c2_bm_bist | 402.61 x 219.77 | 0.0885 | 3.83 / 6.42 | 159 |
| RM_IHPSG13_2P_512x32_c2_bm_bist | 685.49 x 219.77 | 0.1507 | 3.94 / 6.62 | 319 |
| RM_IHPSG13_2P_1024x16_c2_bm_bist | 402.61 x 385.37 | 0.1552 | 4.35 / 7.28 | 319 |
| RM_IHPSG13_2P_1024x32_c2_bm_bist | 685.49 x 385.37 | 0.2642 | 4.47 / 7.48 | 638 |
(Source: `ihp-sg13g2/libs.ref/sg13g2_sram/lef/*.lef` SIZE and `doc/*.txt` datasheets "Timing Characteristics" tc_1d20V_25C / wc_1d08V_125C.) Note IHP datasheets are generated for SG13G2; there are no separate CMOS5L characterizations [UNCERTAIN whether CMOS5L silicon matches]. Bit density: 256x16 = 4 kbit in 0.028 mm² vs. 4096 `dfrbpq_1` = 0.2 mm² of flops (≈7x denser).
Sizing for 8x4 (core height ~703 µm): every macro except 8192x32 fits vertically; 1P_256x16 / 512x8 fit in a 1x1-tile-width column.
- At 60 MHz (16.7 ns) the 3-5.6 ns clk→Q of SRAMs is fine, but note SRAM in clock period: tc clk→Q + downstream logic must meet slow corner (5-9 ns wc).
- Shuttle precedent: `tt_um_tinytracer` (UW-ASIC, 6x2) on ttihp27a uses `RM_IHPSG13_1P_512x16_c2_bm_bist`.
- SRAM DRC: SG13G2 deck flags ~1830 violations inside SRAM macros, but the ihp-sg13cmos5l.drc deck reports 0 on the same macro (tt-support-tools issue #190, https://github.com/TinyTapeout/tt-support-tools/issues/190).
- Integration recipe: `ttihp-cmos5l-sram-example` (already cloned; README) - `meta.substituting_steps: {"+OpenROAD.GeneratePDN": "Project.ExtendPowerStripes"}`, `MACROS`, `PDN_MACRO_CONNECTIONS` (two lines per instance: `VDD!` and `VDDARRAY!`), `PDN_CFG: dir::pdn_cfg.tcl`, stripes `VPITCH 44.96 / VWIDTH 2.1 / VSPACING 3.52 / VOFFSET 6.15`, macro x = 3.36 + n·11.24 µm, orientation N or FS only, `RUN_MAGIC_DRC: 0`, `ERROR_ON_ILLEGAL_OVERLAPS: 0`, `ERROR_ON_PDN_VIOLATIONS: 0`. Verify `*-project-extendpowerstripes` log, LVS, and `runs/wokwi/*-openroad-irdropreport/irdrop.rpt`. Ken Pettit's walkthrough (https://kdp1965.github.io/ihp-um-janestreet-prism/ihp_sram_macro.html) additionally uses `FP_MACRO_HORIZONTAL_HALO 2`, `ROUTING_OBSTRUCTIONS` on Metal2-4 over the macro, antenna diodes on SRAM inputs; it was written against PDK `2bbec755…` (older than current `e73adb40`).
- LibreLane issue #940 (open): synthesis does not read macro Liberty files → macro area "unknown" in synth stats and ABC unaware of macro timing (https://github.com/librelane/librelane/issues/940).

---

## 4. The ttihp27a shuttle

- Shuttle repo `TinyTapeout/tinytapeout-ihp-27a` `config.yaml` : `id: 'ttihp27a'`, `name: 'Tiny Tapeout IHP 27a'`, `pdk: 'ihp-sg13cmos5l'`, `end_date: '2027-03-08'`, `top_level_macro: 'tt_ihp_wrapper'`, `powered_netlists: false`, `no_power_gating: false` (designs are power-gated → state lost when deselected, matches blog).
- Website countdown: `{{< countdown shuttle="ttihp27a" name="IHP27a" deadline="2027-03-08T20:00:00Z" pcbs="100" >}}`; 2026 review: *"TTIHP27a is open now and closes on 8 March 2027"* (https://app.tinytapeout.com/shuttles/ttihp27a - JS app, page content not fetchable).
- Competition page (https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/): deadline 2027-01-18; winners early Feb 2027; shuttle "March 2027 CMOS5L, subject to the foundry schedule"; max area 8x4 (about 1.0 mm²); ~4 designs taped out.
- Shuttle submodules: `tt-multiplexer` branch `dev-ihp-sg13cmos5l`, `IHP-Open-PDK` fork `TinyTapeout/IHP-Open-PDK` branch `tt-cmos5l` (chip-level build uses a TT fork of the PDK [UNCERTAIN which commit]), `BUILDING.md` uses `TT_CONFIG=ihp-sg13cmos5l-36.yaml` → die 5.4 x 6.45 mm, grid 20 x 28 blocks (other configs: `-18` 3.6x5.0 mm 12x20, `-25` 4.47x5.7 mm 16x24).
- Current content (2026-12-29): 139 project dirs, 113 are `micro` tiles (a workshop), largest digital: 6x2 (`tt_um_apex_bf16_systolic`, `tt_um_tinytracer`), 4x2 (`tt_um_dssoftx_tinyrv32e`). Also present: `tt_um_fixel_tinypio` ("TinyPIO", 1x1, 50 MHz, 94% util, fmax 250 MHz typ) and `tt_um_sl_apb_uart` - prior art.
- PDK versions recorded in shuttle projects: most `e73adb40…` (LibreLane 3.1.0rc1); older ones `2bbec755…` (LibreLane 3.1.0.dev3). Both accepted.

### 4.1 Calibration data from shuttle metrics (`projects/*/stats/metrics.csv`) | Project | tiles | util | fmax typ (MHz) | fmax slow (MHz) |
|---|---|---|---|---|
| tt_um_dssoftx_tinyrv32e (RV32E) | 4x2 | 0.60 | 89.2 | 56.4 |
| tt_um_apex_bf16_systolic | 6x2 | 0.69 | 129.1 | 81.5 |
| tt_um_sl_apb_uart | 1x2 | 0.94 | 217.9 | 139.8 |
| tt_um_fixel_tinypio | 1x1 | 0.94 | 250.0 | 159.9 |
| tt_um_seekbytes_schnorr | 1x1 | 0.97 | 153.9 | 98.3 |
tinyrv32e synthesis-stats: 9,041 cells, 989 `dfrbpq_1`, chip area 130,312 µm² (≈ 50% of its 259,837 µm² core). Post-PnR instance count 24,670 (includes fill/decap/taps). Utilization up to ~0.94-0.97 has been achieved on small designs on this shuttle (but template default is `PL_TARGET_DENSITY_PCT: 60`).

### 4.2 Chip I/O limits (mux / pads) - Blog/competition page: ~10 ns round trip through pads+mux, ~66 MHz max output frequency - *estimates, no CMOS5L silicon back yet*; RP2350 generates clk (60 MHz confirmed OK); demo board 3.3 V I/O; tiles at 1.2 V.
- tinytapeout.com `/specs/gpio/` and `/specs/clock/` numbers are SKY130-specific (sky130 pad: 33 MHz out / 66 MHz in, 4 mA, clock insertion delay up to 10 ns, TT3.5 round trip measured 20 ns, <2 ns pin-to-pin skew). Don't treat them as CMOS5L numbers.
- Mux behaviour (tt-multiplexer `docs/INFO.md`): inactive designs get `clk, rst_n, ui_in, uio_in` tied to 0, outputs tri-stated; active design inputs pass through buffers.
- Custom SDC only constrains inside the project, not the mux/pad path (FAQ).

---

## 5. Tiny Tapeout docs (relevant extracts)

### 5.1 Gate-level testing (`/hdl/testing/`, `/guides/local-hardening/`, template `test/Makefile`) [VERIFIED/DOC]
- `make` (RTL) / `GATES=yes make` (GL). For IHP the Makefile adds `-DGL_TEST -DFUNCTIONAL -DSIM`, and sources `$(PDK_ROOT)/$(PDK)/libs.ref/sg13cmos5l_io/verilog/sg13cmos5l_io.v`, `…/sg13cmos5l_stdcell/verilog/sg13cmos5l_udp.v` (if exists) and `sg13cmos5l_stdcell.v`, plus `gate_level_netlist.v`. `PDK ?= ihp-sg13cmos5l`.
- IHP netlist is unpowered → copy `runs/wokwi/final/nl/$TOP_MODULE.nl.v` (NOT `pnl`):
```sh
cd test
pip install -r requirements.txt
TOP_MODULE=$(cd .. && ./tt/tt_tool.py --pdk $PDK --print-top-module)
cp ../runs/wokwi/final/nl/$TOP_MODULE.nl.v gate_level_netlist.v
make -B GATES=yes
```
- If `primitives.v`/models missing: `ciel ls`, `ciel enable <hash>`.
- Template tb dumps `tb.fst` (FST); simulator icarus. SRAM designs need IHP behavioural model (`test/sram_model` in the sram example) in GL too, since the macro is a black box in the netlist.
- GL sim catches: uninitialized flops (no reset → X), X-propagation through reset-less paths, synthesis optimisations. The doc's sky130 netlist snippet (VPWR/VGND pins) does not apply to IHP.

### 5.2 FAQ items relevant here (`content/faq/_index.en.md`) - *GitHub action failing on 'pages'*: Settings → Pages → Source → GitHub Actions.
- *viewer fails after enabling Pages*: rerun action / push another commit.
- *Long GDS action*: typical 5 min small designs; 20-25+ min suggests area trouble; try bigger `tiles`.
- *Target density 60%*: routing needs space; ~62% has worked (sky130-era note; CMOS5L shuttle shows much higher works for small blocks).
- *Unmapped dff cell on IHP*: set+reset flops unsupported → use reset-only flops.
- *Reharden for correct PDK*: copy template `.github/workflows`, `.devcontainer`, `test/Makefile`.
- *Additional external clock on a GPIO*: `"CLOCK_PORT": ["clk", "ui_in[0]"], "PNR_SDC_FILE": "dir::project.sdc", "SIGNOFF_SDC_FILE": "dir::project.sdc"`; full example SDC (based on LibreLane `base.sdc`): input/output delay = `CLOCK_PERIOD * IO_DELAY_CONSTRAINT / 100`, `create_clock` for each, `set_clock_groups -asynchronous`, uncertainty/transition/driving cell/load/derate/propagated clock. *"synthesis only uses CLOCK_PERIOD, not your SDC file"*. The SDC replaces defaults entirely.
- Top clock speed answer ("At least 50 MHz") is under "Chip Specs for TT04 to TT10" = sky130.
- Docs action needs author, title, description, how_it_works, how_to_test, language.

### 5.3 Pin/IO rules (`/hdl/important/`, `/specs/gpio/`) Exact port list: `ui_in[7:0]`, `uo_out[7:0]`, `uio_in[7:0]`, `uio_out[7:0]`, `uio_oe[7:0]` (1 = output), `ena`, `clk`, `rst_n`. Unique `tt_um_<github>_…` module name. Don't let synthesis optimise logic away (drive outputs).

### 5.4 Demo board (ETR, `/guides/get-started-demoboard-etr/`, `/specs/pcb-etr/`) RP2350B MCU running MicroPython + TT SDK (https://github.com/TinyTapeout/tt-micropython-firmware); Commander web app https://commander.tinytapeout.com; `tt.shuttle.tt_um_xxx.enable()`, `tt.clock_project_PWM(10e6)`, `tt.clock_project_once()`, `tt.reset_project(...)`, `tt.ui_in = 0xfe`, `tt.uo_out`; `config.ini` keys `project`, `mode` (SAFE / ASIC_RP_CONTROL / ASIC_MANUAL_INPUTS), `rp_clock_frequency`, `start_in_reset`, `clock_frequency`; on-board `microcotb` for hardware-in-the-loop cocotb tests; file transfer with `mpremote`. All I/O 3.3 V; Pmod headers (Digilent spec). This is the natural program-loading host for the competition.

---

## 6. LibreLane

### 6.1 Versions - tt-gds-action@ttihp27a default 3.1.0 (released 2026-12-23). 3.1.1 released 2026-12-24 (fixes NDR routing regression; OpenROAD v26.4.post6) - not what TT uses; stick to 3.1.0 for parity unless TT bumps the tag.
- `librelane/pdk_hashes.yaml` @3.1.0: `ihp-sg13: e73adb4045731ddec21634146d536380057f6a26`. LibreLane picks the PDK version → different LibreLane versions may harden with a different PDK than precheck uses (local-hardening guide warning).
- Docker image: `ghcr.io/librelane/librelane:3.1.0` (override with env `LIBRELANE_IMAGE_OVERRIDE`).
- Stale doc: tinytapeout.com local-hardening page still says `LIBRELANE_TAG=3.1.0.dev8` for IHP SG13CMOS5L and refers to a `LIBRELANE_VERSION` variable in action.yml; the action now uses input `librelane-version` default `3.1.0`. Use 3.1.0.

### 6.2 Template `src/config.json` (ttihp-verilog-template) User-tunable: `PL_TARGET_DENSITY_PCT: 60`, `CLOCK_PERIOD: 20` (ns), `PL_RESIZER_HOLD_SLACK_MARGIN: 0.1`, `GRT_RESIZER_HOLD_SLACK_MARGIN: 0.05`, `RUN_LINTER: 1`, `LINTER_INCLUDE_PDK_MODELS: 1`, `CLOCK_PORT: "clk"`.
"Do not change": `RUN_KLAYOUT_XOR: 0`, `RUN_KLAYOUT_DRC: 0`, `DESIGN_REPAIR_BUFFER_OUTPUT_PORTS: 0`, margins TOP/BOTTOM 1, LEFT/RIGHT 6 (site multiples), `FP_SIZING: absolute`, `GRT_ALLOW_CONGESTION: 1`, `IO_PIN_H_LENGTH: 2`, `IO_PIN_V_LENGTH: 2`, `PDN_VPITCH: 50.0`, `PDN_VWIDTH: 2.1`, `RUN_CTS: 1`, `PDN_MULTILAYER: 0` (no rings, Metal4-only stripes), `MAGIC_DEF_LABELS: 0`, `MAGIC_WRITE_LEF_PINONLY: 1`.
(The SRAM example still uses deprecated aliases `FP_PDN_*`, `FP_IO_HLENGTH` - accepted by LibreLane 3.1.0 as `deprecated_names`.)

### 6.3 Key LibreLane 3.1.0 variables (defaults from source) [VERIFIED: `librelane/config/flow.py`, `steps/*.py`]
| Variable | Default | Notes |
|---|---|---|
| CLOCK_PERIOD | 10.0 ns | template sets 20 |
| CLOCK_PORT / CLOCK_NET | - | list allowed for multi-clock |
| PL_TARGET_DENSITY_PCT | FP_CORE_UTIL + 5·GPL_CELL_PADDING + 10 | template 60 |
| FP_CORE_UTIL | 50 | irrelevant with absolute sizing |
| SYNTH_STRATEGY | "DELAY 4" | options DEFAULT, AREA 0-3, DELAY 0-4 |
| SYNTH_ABC_NEW | (new, experimental) | uses `abc_new` |
| SYNTH_ABC_STRATEGY_SCRIPT | - | custom ABC script (workaround for #1099) |
| SYNTH_HIERARCHY_MODE | flatten | also deferred_flatten, keep |
| SYNTH_SHARE_RESOURCES | True | |
| SYNTH_ABC_DFF | False | |
| SYNTH_ABC_BUFFERING / SYNTH_SIZING | False / False | |
| SYNTH_PARAMETERS, VERILOG_DEFINES, VERILOG_INCLUDE_DIRS | - | |
| USE_SLANG | False | better SystemVerilog frontend |
| ERROR_ON_SYNTH_CHECKS | True | comb loops / undriven |
| ERROR_ON_LINTER_WARNINGS | False | |
| RUN_POST_CTS_RESIZER_TIMING | True | |
| RUN_POST_GRT_RESIZER_TIMING | False | enable to fix setup at the end |
| PL_TIMING_DRIVEN | False | enable for timing-critical designs |
| PL_ROUTABILITY_DRIVEN | True | |
| PL_RESIZER_SETUP_SLACK_MARGIN / GRT_… | 0.05 / 0.025 | |
| PL_RESIZER_HOLD_SLACK_MARGIN / GRT_… | 0.1 / 0.05 | |
| RUN_ANTENNA_REPAIR | True | GRT_ANTENNA_REPAIR_ITERS 3 |
| RUN_HEURISTIC_DIODE_INSERTION | False | |
| DESIGN_REPAIR_MAX_WIRE_LENGTH | 0 (off) | consider for long wires across 1.7 mm die |
| MAX_TRANSITION_CONSTRAINT | - | |
| PNR_SDC_FILE / SIGNOFF_SDC_FILE | - | custom constraints |
| MACROS / PDN_MACRO_CONNECTIONS / PDN_CFG | - | SRAM integration |
Full reference: https://librelane.readthedocs.io/en/latest/reference/configuration.html (docs source `docs/source/reference/configuration.md`).

### 6.4 Running locally on macOS [VERIFIED: librelane docs `docs/source/installation/*`; tinytapeout local-hardening]
Option A - Docker (what `tt_tool.py --harden` uses by default):
```sh
brew install make python python-tk libpng qhull cairo
brew install --cask docker            # Docker Desktop: share /Users, consider Full Disk Access
git clone https://github.com/TinyTapeout/tt-support-tools tt   # inside your project repo
python3 -m venv ~/ttsetup/venv && source ~/ttsetup/venv/bin/activate
pip install -r tt/requirements.txt
export PDK_ROOT=~/ttsetup/pdk PDK=ihp-sg13cmos5l LIBRELANE_TAG=3.1.0
pip install librelane==$LIBRELANE_TAG
./tt/tt_tool.py --pdk $PDK --create-user-config
./tt/tt_tool.py --pdk $PDK --harden        # pulls ghcr.io/librelane/librelane:3.1.0, PDK via ciel
./tt/tt_tool.py --pdk $PDK --print-warnings
./tt/tt_tool.py --pdk $PDK --print-stats
./tt/tt_tool.py --pdk $PDK --open-in-klayout   # or --open-in-openroad, --create-png
```
Docker min reqs (macOS 15+, 16 GiB RAM). Docker Desktop VM memory should be raised (devcontainer uses `--memory=10GB`). (unverified) arm64 image availability - docs say Docker supports x86-64 and aarch64.

Option B - Nix (native, Apple Silicon only from 3.1; "Best"):
```sh
curl --proto '=https' --tlsv1.2 -fsSL https://artifacts.nixos.org/nix-installer | sh -s -- install --no-confirm --extra-conf "
    extra-substituters = https://nix-cache.fossi-foundation.org
    extra-trusted-public-keys = nix-cache.fossi-foundation.org:3+K59iFwXqKsL7BNu6Guy0v+uTlwsxYQxjspXzqLYQs=
    extra-experimental-features = nix-command flakes
"
git clone --branch 3.1.0 https://github.com/librelane/librelane && cd librelane && nix-shell
librelane --smoke-test
# then in your project, inside that nix-shell:
./tt/tt_tool.py --pdk ihp-sg13cmos5l --harden --no-docker
```
Intel Macs: from LibreLane 3.1 no native binaries → use Docker or a Lima VM.
Option C: VS Code devcontainer in the template (`.devcontainer`, Ubuntu 24.04, `PDK=ihp-sg13cmos5l`, iverilog/verilator/gtkwave, docker-in-docker).

### 6.5 Known issues for CMOS5L
- librelane #1099 (open, 2026-12-11): ABC aborts in `Yosys.Synthesis` on ihp-sg13cmos5l designs (`Abc_NtkUpdateReverseLevel` assertion, duplicated fanin) - reported on ttihp27a designs (incl. Ken Pettit). Workaround from kdp1965: `"SYNTH_STRATEGY": "AREA 1", "SYNTH_ABC_STRATEGY_SCRIPT": "dir::area_no_mfs.abc"` (copy of LibreLane's AREA 1 ABC script without `mfs`). LibreLane 3.1.0's `construct_abc_script.py` still emits `mfs`. https://github.com/librelane/librelane/issues/1099
- librelane #940 (open): macro Liberty not read in synthesis (SRAM area unknown, possible hold issues).
- librelane #1039 (closed): OpenROAD single-threaded in 3.1.0.dev3 (`-threads None`) - fixed; relevant if you see slow runs on older dev versions.
- tt-support-tools #189 (closed): 8x4 missing for cmos5l - fixed on `main`.
- Magic DRC false "illegal overlap" with SRAM Metal4 obstruction → disable Magic DRC (`RUN_MAGIC_DRC: 0`), precheck uses KLayout.
- Wokwi/flops with set+reset → "unmapped dff cell" on IHP.

---

## 7. Practical implications for an 8x4 protocol-emulator design

1. Budget: ~1.2 mm² rows; at 60% density ≈ 0.72 mm² cells. A 4096-bit flop array alone = 0.2 mm² (28% of budget); one 1P_256x16 SRAM (4 kbit) = 0.028 mm² → use SRAM for instruction memory (blog advice confirmed by numbers).
2. Clock target 60 MHz (16.7 ns) is comfortably achievable (RV32E closes 56 MHz at slow corner on 4x2; small blocks 150+ MHz slow). Design for the slow corner; TT signoff reports all three corners.
3. Pins are clustered top-left; a 1.7 mm-wide die means long routes to the right side (~1.5 mm, several ns on Metal2-4). Keep the I/O sampling/drive registers near the pins; consider `DESIGN_REPAIR_MAX_WIRE_LENGTH`, `PL_TIMING_DRIVEN: 1`.
4. Always reset (`rst_n`) every state flop; no plain DFF exists anyway. No ICG: use clock enables.
5. GitHub Actions limit: 6 hours per job - an 8x4 run is much larger than anything currently on the shuttle (biggest 6x2); measure early. If needed, harden locally and use `custom_gds@ttihp27a`.
6. Keep everything on LibreLane 3.1.0 + PDK e73adb40 so local == CI == precheck.

---

## 8. Sources
- Blog: https://blog.janestreet.com/protocol-emulator-asic-competition/
- Competition page: https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/ (source `tinytapeout_www/content/competitions/jane-street-tt-protocol-emulator/_index.en.md`)
- tt-gds-action @ttihp27a: https://github.com/TinyTapeout/tt-gds-action/tree/ttihp27a (`action.yml`, `precheck/`, `gl_test/`, `custom_gds/`, `docs/`, `fpga/ice40up5k/`, `viewer/`)
- ciel-action: https://github.com/TinyTapeout/ciel-action/blob/main/action.yaml
- tt-support-tools: https://github.com/TinyTapeout/tt-support-tools (`tt_tool.py`, `project.py`, `librelane_utils.py`, `tech.py`, `project_info.py`, `tech/ihp-sg13cmos5l/tile_sizes.yaml`, `tech/ihp-sg13cmos5l/def/tt_block_8x4_pgvdd.def`, `precheck/precheck.py`, `precheck/tech_data.py`, `precheck/pin_check.py`, `precheck/default.nix`, `precheck/requirements.txt`)
- Issues: https://github.com/TinyTapeout/tt-support-tools/issues/189, https://github.com/TinyTapeout/tt-support-tools/issues/190, https://github.com/librelane/librelane/issues/1099, https://github.com/librelane/librelane/issues/940, https://github.com/librelane/librelane/issues/1039
- IHP-Open-PDK @ e73adb40: https://github.com/IHP-GmbH/IHP-Open-PDK/tree/e73adb4045731ddec21634146d536380057f6a26 (`README.md`, `ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/{lef,lib}`, `ihp-sg13cmos5l/libs.tech/librelane/**`, `ihp-sg13g2/libs.ref/sg13g2_sram/{lef,doc}`)
- LibreLane 3.1.0: https://github.com/librelane/librelane/tree/3.1.0 (`librelane/pdk_hashes.yaml`, `Changelog.md`, `docs/source/installation/**`), docs https://librelane.readthedocs.io/en/latest/
- Shuttle repo: https://github.com/TinyTapeout/tinytapeout-ihp-27a (`config.yaml`, `BUILDING.md`, `.gitmodules`, `projects/*/stats/metrics.csv`)
- tt-multiplexer (dev-ihp-sg13cmos5l): https://github.com/TinyTapeout/tt-multiplexer/tree/dev-ihp-sg13cmos5l (`cfg/ihp-sg13cmos5l-*.yaml`, `docs/INFO.md`)
- TT docs: https://tinytapeout.com/faq/, https://tinytapeout.com/hdl/testing/, https://tinytapeout.com/guides/local-hardening/, https://tinytapeout.com/hdl/important/, https://tinytapeout.com/specs/gpio/, https://tinytapeout.com/specs/clock/, https://tinytapeout.com/guides/get-started-demoboard-etr/, https://tinytapeout.com/specs/pcb-etr/
- Ken Pettit SRAM walkthrough: https://kdp1965.github.io/ihp-um-janestreet-prism/ihp_sram_macro.html
- Templates (local): `refs/ttihp-verilog-template`, `refs/ttihp-cmos5l-sram-example`
