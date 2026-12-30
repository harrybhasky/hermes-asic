# kairos_loader unit test (cocotb + Icarus). Run from this directory:  make -B
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src
VERILOG_SOURCES = $(SRC_DIR)/kairos_loader.v $(CURDIR)/tb_loader.v
COMPILE_ARGS += -I$(SRC_DIR)
TOPLEVEL = tb_loader
COCOTB_TEST_MODULES = test_loader
include $(shell cocotb-config --makefiles)/Makefile.sim
