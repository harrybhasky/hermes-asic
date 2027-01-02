`timescale 1ns / 1ps
// Evidence that SDF delays are really applied: prints, for the first clocks after reset, the time from the
// rising edge of tb.clk to the change of one netlist flop output (core.g_eng[0].u_eng.now[0], toggles every
// clock) and of the RTL copy. Zero-delay: both 0. SDF: the netlist's clock-tree insertion + clk-to-Q delay.
module delay_probe;
  realtime t_edge;
  integer n = 0;
  always @(posedge tb.clk) t_edge = $realtime;
  always @(tb.gl.\core.g_eng[0].u_eng.now[0] ) begin
    if (tb.rst_n === 1'b1 && n < 8) begin
      $display("DELAY_PROBE gl now[0] -> %b at +%0.3f ns after the rising edge", tb.gl.\core.g_eng[0].u_eng.now[0] , $realtime - t_edge);
      n = n + 1;
    end
  end
  wire gl_uo4 = tb.g_uo[4];
endmodule
// Build and run (from gl/lockstep, after make build-sdf CORNER=typ and CORNER=slow):
//   iverilog -g2012 -gspecify -ginterconnect -DGL_TEST -DSIM -DPROBES -I../../src -Ibuild -s tb -s sdf_annotate \
//       -s delay_probe -Ptb.IN_DLY=5.0 -Ptb.CMP_DLY=21.5 -o build/sdf_check.vvp <the SDF_SRC list of the Makefile> \
//       sdf_check/delay_probe.v
//   cd sdf_check; vvp -n ../build/sdf_check.vvp +stim=stim100.txt                              > delay_zd.txt
//   vvp -n ../build/sdf_check.vvp +sdf=../build/sdf/design_typ.sdf  +stim=stim100.txt  > delay_typ.txt  (~1 h)
//   vvp -n ../build/sdf_check.vvp +sdf=../build/sdf/design_slow.sdf +stim=stim100.txt  > delay_slow.txt (~1 h)
// stim100.txt = the first 158 clocks of seed 0 (gen_case.build(0)).
