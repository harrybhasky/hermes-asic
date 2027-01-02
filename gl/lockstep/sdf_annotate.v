`timescale 1ns / 1ps
// SDF back-annotation of the netlist instance tb.gl. The file comes from +sdf=<path> (run_gl_lockstep.py passes
// build/sdf_<corner>/design_icarus.sdf, see fix_sdf.py); without +sdf nothing is annotated.
module sdf_annotate;
  reg [8*1024-1:0] sdf_path;
  initial begin
    if ($value$plusargs("sdf=%s", sdf_path)) begin
      $display("SDF: annotating %0s", sdf_path);
      $sdf_annotate(sdf_path, tb.gl);
      $display("SDF: annotation done");
    end
  end
endmodule
