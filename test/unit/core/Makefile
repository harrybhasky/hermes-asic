# kairos_core unit tests: the real core with the behavioural engine stub (kairos_engine_stub.v).
#   make            # NENG=2
#   make NENG=3     # any engine count 1-4
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
NENG ?= 2
REPO := $(abspath $(CURDIR)/../../..)

VERILOG_SOURCES = $(REPO)/src/kairos_core.v $(CURDIR)/kairos_engine_stub.v
COMPILE_ARGS += -I$(REPO)/src -g2012 -Pkairos_core.NENG=$(NENG)
SIM_BUILD = sim_build/neng$(NENG)
export KAIROS_NENG := $(NENG)

COCOTB_TOPLEVEL = kairos_core
TOPLEVEL = kairos_core
COCOTB_TEST_MODULES = test_core

include $(shell cocotb-config --makefiles)/Makefile.sim
