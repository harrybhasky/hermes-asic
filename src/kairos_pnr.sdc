# kairos_pnr.sdc - Kairos placement/CTS/routing constraints (PNR_SDC_FILE). Sign-off uses kairos.sdc.
#
# kairos.sdc plus two exceptions for the imem latch array (src/kairos_imem.v, LATCH = 1), the same
# approach as Escapement (escapement_pnr.sdc) and Wirelingo (protoemu_pnr.sdc):
#   1. set_disable_timing D->Q on the latches. A latch row opens at the rising edge that launches
#      wdata_q, so STA times every flop -> latch D path as time borrowed through the latch. All 4096
#      latch D pins then report exactly 0.00 setup slack, which hid every real path and forced zero
#      setup margins and TNS 0 % (runs 52940870945, 53043192777). With the arc off, a latch is timed
#      from its gate (clk through the row AND cell) to Q, like the flop it replaces, and the resizer
#      no longer re-propagates arrivals through 4096 latches after every edit (hold repair at 2.7 s
#      per buffer in run 53043192777).
#   2. set_false_path -setup to the latch D pins. That path is wdata_q (posedge flop) -> latch D with
#      half a cycle before the row closes at the falling edge; sign-off (kairos.sdc) still checks it.
#      Hold checks into latch D are NOT removed: the write race fixed in kairos_imem.v stays guarded.
# The filter is the exact latch cell name. Do not widen it to a prefix: "sg13cmos5l_dl*" also matches
# the sg13cmos5l_dlygate* hold-delay cells.

source [file join [file dirname $::env(PNR_SDC_FILE)] kairos.sdc]

set kairos_latches [get_cells -hierarchical -filter "ref_name == sg13cmos5l_dlhq_1"]
set kairos_n_latches [llength $kairos_latches]
puts "\[INFO] Kairos PnR SDC: $kairos_n_latches imem latch cells (sg13cmos5l_dlhq_1)"
if { $kairos_n_latches == 0 } {
    error "kairos_pnr.sdc: no sg13cmos5l_dlhq_1 latches found; the latch exceptions would silently not apply"
}
set_disable_timing -from D -to Q $kairos_latches

set kairos_latch_d {}
foreach c $kairos_latches {
    foreach p [get_pins -of_objects $c] {
        if { [get_property $p lib_pin_name] == "D" } { lappend kairos_latch_d $p }
    }
}
set_false_path -setup -to $kairos_latch_d
