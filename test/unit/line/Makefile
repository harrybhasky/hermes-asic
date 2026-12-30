# cocotb unit tests for src/kairos_line.v: lockstep against tools/kairos/model.py LineUnit.
#   make                                   (icarus, all tests)
#   LINE_SEQS=100 LINE_CLOCKS=2000 make    (random lockstep size; these are the defaults)
#   COCOTB_TEST_FILTER=jitter make         (one test)
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
REPO := $(abspath $(CURDIR)/../../..)
VERILOG_SOURCES += $(REPO)/src/kairos_line.v
COMPILE_ARGS += -I$(REPO)/src
COCOTB_TOPLEVEL = kairos_line
COCOTB_TEST_MODULES = test_line
export PYTHONPATH := $(REPO)/tools:$(CURDIR):$(PYTHONPATH)
include $(shell cocotb-config --makefiles)/Makefile.sim
