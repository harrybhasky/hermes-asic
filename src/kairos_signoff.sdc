# kairos_signoff.sdc - sign-off constraints (SIGNOFF_SDC_FILE).
#
# kairos.sdc plus ONE exception: set_disable_timing D->Q on the imem latches (sg13cmos5l_dlhq_1).
# Setup and hold checks INTO latch D stay on, so the write itself (wdata_q -> latch D before the row
# closes at the falling edge) is still signed off.
#
# Why the D->Q arc is not a functional path: a latch row is transparent only during the high phase of the
# clock that writes it, so a D->Q path matters only if the engine fetches that row in that same clock.
# The hardware makes this impossible: kairos_imem.v gates the row-select capture with the engine's own
# enable flop (we_n <= we & ~wlock, wlock = cfg1.enable from kairos_engine.v), so no row is ever written
# while its engine can fetch. test/unit/engine/test_engine.py::test_write_interlock writes a random word, often to
# the row being fetched, in every clock of a running program and checks the RTL against the golden model;
# without the gate it fails within 12 clocks (latch and flop imem). The host already stops an engine before loading it
# (docs/loader-protocol.md section 6), so the gate drops no write the protocol makes.
# Every latch read is still timed from its GATE (clk through the row AND) to Q, and setup/hold of the write
# into latch D are still checked.
# Without this exception STA borrows up to 3 ns through the latch and reports that write-through path as
# the critical fetch path (run 53132785074: all 9 setup violations at 22.222 ns started at one latch D pin).

source [file join [file dirname $::env(SIGNOFF_SDC_FILE)] kairos.sdc]

set kairos_latches [get_cells -hierarchical -filter "ref_name == sg13cmos5l_dlhq_1"]
puts "\[INFO] Kairos sign-off SDC: [llength $kairos_latches] imem latch cells (sg13cmos5l_dlhq_1)"
if { [llength $kairos_latches] == 0 } {
    error "kairos_signoff.sdc: no sg13cmos5l_dlhq_1 latches found"
}
set_disable_timing -from D -to Q $kairos_latches
