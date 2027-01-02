# Tiny Tapeout's own gate-level test (test/test.py + test/tb.v, as CI's gl_test runs it with GATES=yes),
# rerun locally against the committed copy of the run-53238902089 netlist, without touching test/.
#   make            -> results.xml (cocotb JUnit), read by ../lockstep/run_gl_lockstep.py for results.json
REPO      := $(abspath $(CURDIR)/../..)
PDK_ROOT  ?= $(HOME)/ttsetup/pdk
PDK       ?= ihp-sg13cmos5l
CELLS     := $(PDK_ROOT)/$(PDK)/libs.ref/sg13cmos5l_stdcell/verilog
IO        := $(PDK_ROOT)/$(PDK)/libs.ref/sg13cmos5l_io/verilog/sg13cmos5l_io.v

SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SIM_BUILD = sim_build/gl
COMPILE_ARGS += -DGL_TEST -DFUNCTIONAL -DSIM -I$(REPO)/src
VERILOG_SOURCES = $(IO) $(CELLS)/sg13cmos5l_udp.v $(CELLS)/sg13cmos5l_stdcell.v $(CURDIR)/gate_level_netlist.v \
                  $(REPO)/test/tb.v
TOPLEVEL = tb
COCOTB_TOPLEVEL = tb
COCOTB_TEST_MODULES = test
export PYTHONPATH := $(REPO)/test:$(PYTHONPATH)

.DEFAULT_GOAL := sim
$(CURDIR)/gate_level_netlist.v: $(REPO)/gl/netlist/tt_um_harrybhasky_kairos.v.gz
	gunzip -c $< > $@

include $(shell cocotb-config --makefiles)/Makefile.sim
