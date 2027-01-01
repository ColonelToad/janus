// Sample/replay buffer: 512x16 IHP single-port SRAM, packed as 2,048 4-bit
// samples (~81.92 us at 25 MHz, ~163.84 us at prescaler 2).
//
// This revision is the empty live-macro trial: the macro is instantiated and
// kept for floorplan/PDN verification, with its controls held inactive. The
// capture/replay engine and the firmware-visible register window replace the
// tie-offs in the next revision; see notes/plan-2026-12-29-role-fluid.md.
// SIM uses the behavioural SRAM so the RTL test suite compiles unchanged.

`default_nettype none

module janus_sampbuf (
    input logic clk,
    input logic rst_n,
    input logic boot_hold
);

  wire [15:0] dout;

`ifdef SIM
  janus_sram_1p #(
      .ADDR_W(9),
      .DATA_W(16)
  ) u_sram (
      .clk (clk),
      .men (1'b0),
      .wen (1'b0),
      .ren (1'b0),
      .addr(9'd0),
      .din (16'd0),
      .bm  (16'd0),
      .dout(dout)
  );
`else
  // Keep the empty macro in the synthesized netlist for the trial flow.
  (* keep *)
  RM_IHPSG13_1P_512x16_c2_bm_bist u_sram (
      .A_CLK      (clk),
      .A_MEN      (1'b0),
      .A_WEN      (1'b0),
      .A_REN      (1'b0),
      .A_ADDR     (9'd0),
      .A_DIN      (16'd0),
      .A_DLY      (1'b1),
      .A_DOUT     (dout),
      .A_BM       (16'd0),
      .A_BIST_CLK (1'b0),
      .A_BIST_EN  (1'b0),
      .A_BIST_MEN (1'b0),
      .A_BIST_WEN (1'b0),
      .A_BIST_REN (1'b0),
      .A_BIST_ADDR(9'd0),
      .A_BIST_DIN (16'd0),
      .A_BIST_BM  (16'd0)
  );
`endif

  wire _unused = &{rst_n, boot_hold, dout, 1'b0};

endmodule

`default_nettype wire
