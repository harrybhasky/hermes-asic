# Lockstep: kairos_core (real engines) vs tools/kairos/model.py Chip, compared every clock.
#
#   make                                  # examples + fuzz seeds 0-49 (500 clocks each)
#   make LOCKSTEP_SEEDS=0-299             # more fuzz cases; also "7" or "3,9,12"
#   make COCOTB_TEST_FILTER=fuzz LOCKSTEP_SEEDS=17    # reproduce one case
#   make LOCKSTEP_PROGRAM=../../examples/uart_tx.kasm,prog1.kasm COCOTB_TEST_FILTER=program
#   make NENG=3 | LOCKSTEP_CYCLES=5000 | LOCKSTEP_PC=0 (skip the per-engine pc comparison)
#   make RTL_FILES="/abs/a.v /abs/b.v"    # engine-side RTL file list (default: src/kairos_engine.v,
#                                         # src/kairos_imem.v, src/kairos_line.v, whichever exist)
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
NENG ?= 2
# IMEM_LATCH=1 (default) is the latch-array program memory the chip ships with (src/project.v); 0 = flop array.
IMEM_LATCH ?= 1
REPO := $(abspath $(CURDIR)/../..)

ifndef RTL_FILES
  ifeq ($(wildcard $(REPO)/src/kairos_engine.v),)
    $(error lockstep: $(REPO)/src/kairos_engine.v does not exist yet. Merge the engine (and kairos_imem.v / kairos_line.v), or pass RTL_FILES="...")
  endif
  RTL_FILES := $(wildcard $(REPO)/src/kairos_engine.v $(REPO)/src/kairos_imem.v $(REPO)/src/kairos_line.v)
endif

VERILOG_SOURCES = $(RTL_FILES) $(REPO)/src/kairos_core.v
COMPILE_ARGS += -I$(REPO)/src -g2012 -Pkairos_core.NENG=$(NENG) -Pkairos_core.IMEM_LATCH=$(IMEM_LATCH)
SIM_BUILD = sim_build/neng$(NENG)_latch$(IMEM_LATCH)
export KAIROS_NENG := $(NENG)

COCOTB_TOPLEVEL = kairos_core
TOPLEVEL = kairos_core
COCOTB_TEST_MODULES = test_lockstep

include $(shell cocotb-config --makefiles)/Makefile.sim
