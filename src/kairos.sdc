# Kairos timing constraints: LibreLane's default constraints plus one exception for the latch program memory.
source $::env(SCRIPTS_DIR)/base.sdc

# Program-memory latches (kairos_imem LATCH=1) open while clk is low, so STA launches their read paths at the
# falling edge and gives the instruction fetch half a cycle. Those paths are static in operation: a latch only
# changes while the loader writes that engine's memory, and the host protocol disables an engine (cfg1 enable=0)
# before writing it (docs/loader-protocol.md), so the fetch never captures a changing word. The write side stays
# fully checked: flop -> latch D setup/hold and the clock-gating checks on the row enables.
set kairos_imem_latches [get_cells -hierarchical -filter "ref_name =~ sg13cmos5l_dl*"]
puts "\[INFO] Kairos: [llength $kairos_imem_latches] program-memory latches, read paths false-pathed"
if { [llength $kairos_imem_latches] > 0 } {
    set_false_path -from $kairos_imem_latches
}
