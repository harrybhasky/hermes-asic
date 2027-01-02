# Gate-level lockstep: routed netlist vs RTL top, same stimulus, outputs compared every clock.
#
#   make build                 # zero-delay build (like Tiny Tapeout's gl_test: -DFUNCTIONAL, no specify)
#   make build-sdf CORNER=typ  # SDF-annotated build (typ | slow | fast), needs the artifacts directory
#   make run SEEDS=0-255 JOBS=120 [RUN_CYCLES=60000] [NENG=2] [SDF=1 CORNER=typ]
#   make one SEED=17 [VCD=1]   # rerun one case, keep its stimulus/log (and a VCD) under runs/
#
# Nothing here reads or writes src/ or test/: the RTL top is copied into the build dir with its module renamed.
REPO      := $(abspath $(CURDIR)/../..)
PY        ?= $(HOME)/hermes-exp/venv/bin/python
PDK_ROOT  ?= $(HOME)/ttsetup/pdk
PDK       ?= ihp-sg13cmos5l
CELLS     := $(PDK_ROOT)/$(PDK)/libs.ref/sg13cmos5l_stdcell/verilog
ARTIFACTS ?= $(HOME)/hermes-exp/gl-artifacts
NETLIST_GZ := $(REPO)/gl/netlist/tt_um_harrybhasky_kairos.v.gz
CORNER    ?= typ
SDF_typ   := nom_typ_1p20V_25C
SDF_slow  := nom_slow_1p08V_125C
SDF_fast  := nom_fast_1p32V_m40C
SDF_FILE  ?= $(ARTIFACTS)/sdf/$(SDF_$(CORNER))/tt_um_harrybhasky_kairos__$(SDF_$(CORNER)).sdf
SEEDS     ?= 0-127
JOBS      ?= 120
RUN_CYCLES ?= 60000
NENG      ?= 2
SDF       ?= 0
SEED      ?= 0

RTL_SRC   := kairos_loader.v kairos_core.v kairos_engine.v kairos_imem.v kairos_line.v
B0        := build/zd
BS        := build/sdf_$(CORNER)

.PHONY: build build-sdf run one clean

build: $(B0)/sim.vvp
build-sdf: $(BS)/sim.vvp

build/netlist.v: $(NETLIST_GZ)
	mkdir -p build
	gunzip -c $< > $@

build/rtl_project.v: $(REPO)/src/project.v
	mkdir -p build
	sed 's/^module tt_um_harrybhasky_kairos\b/module rtl_tt_um_harrybhasky_kairos/' $< > $@
	grep -q '^module rtl_tt_um_harrybhasky_kairos' $@

build/probes.vh: build/netlist.v gen_probes.py
	$(PY) gen_probes.py build/netlist.v build/probes.vh build/probes.txt

COMMON_SRC = build/rtl_project.v $(addprefix $(REPO)/src/,$(RTL_SRC)) $(CELLS)/sg13cmos5l_udp.v \
             $(CELLS)/sg13cmos5l_stdcell.v build/netlist.v tb_gl_lockstep.v

$(B0)/sim.vvp: $(COMMON_SRC) build/probes.vh
	mkdir -p $(B0)
	iverilog -g2012 -DGL_TEST -DFUNCTIONAL -DSIM -DPROBES -I$(REPO)/src -Ibuild -s tb -o $@ $(COMMON_SRC)

# SDF: specify blocks on (-gspecify), interconnect delays on (-ginterconnect). fix_sdf.py renames the 1280
# escaped instance names (Icarus's SDF reader aborts on them) consistently in a netlist copy and the SDF.
# The SDF file is passed at run time (+sdf=..., sdf_annotate.v), so one build serves every corner.
SDF_SRC = build/rtl_project.v $(addprefix $(REPO)/src/,$(RTL_SRC)) $(CELLS)/sg13cmos5l_udp.v \
          $(CELLS)/sg13cmos5l_stdcell.v build/sdf/netlist_sdf.v tb_gl_lockstep.v sdf_annotate.v

build/sdf/netlist_sdf.v build/sdf/design_$(CORNER).sdf: build/netlist.v fix_sdf.py
	mkdir -p build/sdf
	$(PY) fix_sdf.py build/netlist.v $(SDF_FILE) build/sdf/netlist_sdf.v build/sdf/design_$(CORNER).sdf

$(BS)/sim.vvp: $(SDF_SRC) build/probes.vh build/sdf/design_$(CORNER).sdf
	mkdir -p $(BS)
	iverilog -g2012 -gspecify -ginterconnect -DGL_TEST -DSIM -DPROBES -I$(REPO)/src -Ibuild -s tb -s sdf_annotate \
	    -Ptb.IN_DLY=5.0 -Ptb.CMP_DLY=21.5 -o $@ $(SDF_SRC) 2> $(BS)/iverilog.log

run: $(if $(filter 1,$(SDF)),build-sdf,build)
	$(PY) run_gl_lockstep.py --seeds $(SEEDS) --jobs $(JOBS) --run-cycles $(RUN_CYCLES) --neng $(NENG) \
	    $(if $(filter 1,$(SDF)),--sdf $(CORNER),)

one: $(if $(filter 1,$(SDF)),build-sdf,build)
	$(PY) run_gl_lockstep.py --seeds $(SEED) --jobs 1 --run-cycles $(RUN_CYCLES) --neng $(NENG) --keep \
	    $(if $(filter 1,$(VCD)),--vcd,) $(if $(filter 1,$(SDF)),--sdf $(CORNER),) --no-summary

clean:
	rm -rf build runs
