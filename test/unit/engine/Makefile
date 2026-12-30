# Engine unit tests: kairos_engine in lockstep with tools/kairos/model.py (cocotb 2.x + icarus).
#   make                     all tests, flop imem
#   make LATCH=1             same with the latch-array imem
#   make COCOTB_TEST_FILTER=test_random  RANDOM_PROGRAMS=500 RANDOM_SEED=7
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
LATCH ?= 0
REPO := $(abspath $(CURDIR)/../../..)
SRC_DIR := $(REPO)/src

SIM_BUILD = sim_build/latch$(LATCH)
VERILOG_SOURCES = $(SRC_DIR)/kairos_engine.v $(SRC_DIR)/kairos_imem.v $(CURDIR)/kairos_line_stub.v $(CURDIR)/tb_engine.v
COMPILE_ARGS += -I$(SRC_DIR) -g2012 -Ptb_engine.LATCH=$(LATCH)

COCOTB_TOPLEVEL = tb_engine
TOPLEVEL = tb_engine
COCOTB_TEST_MODULES = test_engine
export PYTHONPATH := $(REPO)/tools:$(PYTHONPATH)
export KAIROS_REPO := $(REPO)

include $(shell cocotb-config --makefiles)/Makefile.sim
