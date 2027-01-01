# kairos_signoff.sdc - sign-off constraints (SIGNOFF_SDC_FILE).
#
# kairos.sdc plus ONE exception: set_disable_timing D->Q on the imem latches (sg13cmos5l_dlhq_1).
# Setup and hold checks INTO latch D stay on, so the write itself (wdata_q -> latch D before the row
# closes at the falling edge) is still signed off.
#
# Why the D->Q arc is not a real path: only the one row being written is transparent, and only during the
# high phase of its write clock. A D->Q path therefore matters only if an engine fetches the exact word the
# loader is writing in that same clock. The loader protocol forbids that (the host disables an engine
# before writing its program memory, docs/loader-protocol.md section 6), and its value would be half-old,
# half-new in any case. Every latch read is still timed from its GATE (clk through the row AND) to Q.
# Without this exception STA borrows up to 3 ns through the latch and reports that write-through path as
# the critical fetch path (run 53132785074: all 9 setup violations at 22.222 ns started at one latch D pin).

source [file join [file dirname $::env(SIGNOFF_SDC_FILE)] kairos.sdc]

set kairos_latches [get_cells -hierarchical -filter "ref_name == sg13cmos5l_dlhq_1"]
puts "\[INFO] Kairos sign-off SDC: [llength $kairos_latches] imem latch cells (sg13cmos5l_dlhq_1)"
if { [llength $kairos_latches] == 0 } {
    error "kairos_signoff.sdc: no sg13cmos5l_dlhq_1 latches found"
}
set_disable_timing -from D -to Q $kairos_latches
