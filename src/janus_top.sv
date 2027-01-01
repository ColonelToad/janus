/*
 * Copyright (c) 2026 Christopher Onyiuke
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

/*
 * JANUS top level: two-context core, instruction and data SRAMs, the
 * memory-mapped pin block and the UART bootloader.
 *
 * The 24 protocol pins are numbered as in isa/isa.yaml:
 *   pins 0..7   ui_in[7:0]    inputs only
 *   pins 8..15  uo_out[7:0]   outputs only
 *   pins 16..23 uio[7:0]      bidirectional, direction from PIN_DIR
 *
 * At power-on the bootloader holds the core in reset and listens for a UART
 * image on ui_in[0], transmitting acknowledgements on uo_out[0]. After a
 * valid image the core starts at the entry points from the image header and
 * both pins return to normal firmware control.
 */
module tt_um_coloneltoad_janus (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  logic [31:0] cycle;

  logic [23:0] pin_in_raw;
  logic [23:0] pin_out;
  logic [23:0] pin_dir;
  logic [23:0] pin_edge;

  logic        io_we;
  logic        io_re;
  logic [31:0] io_addr;
  logic [31:0] io_wdata;
  logic [31:0] io_rdata;
  logic        boot_req;
  logic        boot_clear;

  logic        imem_men;
  logic        imem_ren;
  logic [9:0]  imem_addr;
  logic [31:0] imem_dout;

  logic        dmem_men;
  logic        dmem_wen;
  logic        dmem_ren;
  logic [8:0]  dmem_addr;
  logic [31:0] dmem_din;
  logic [31:0] dmem_bm;
  logic [31:0] dmem_dout;

  // Boot controller ports.
  logic        boot_hold;
  logic [31:0] boot_entry0;
  logic [31:0] boot_entry1;
  logic        boot_tx;

  logic        boot_imem_men;
  logic        boot_imem_wen;
  logic [9:0]  boot_imem_addr;
  logic [31:0] boot_imem_din;

  logic        boot_dmem_men;
  logic        boot_dmem_wen;
  logic [8:0]  boot_dmem_addr;
  logic [31:0] boot_dmem_din;

  logic [1:0]  halted;

  // Free-running cycle counter. Firmware reads it at IO_CYCLE and WAIT uses it.
  always_ff @(posedge clk) begin
    if (!rst_n) cycle <= 32'd0;
    else cycle <= cycle + 32'd1;
  end

  assign pin_in_raw = {uio_in, 8'h00, ui_in};

  // The core is held in reset while the bootloader owns the memories.
  wire core_rst_n = rst_n && !boot_hold;

  janus_core u_core (
      .clk         (clk),
      .rst_n       (core_rst_n),
      .imem_men    (imem_men),
      .imem_ren    (imem_ren),
      .imem_addr   (imem_addr),
      .imem_dout   (imem_dout),
      .dmem_men    (dmem_men),
      .dmem_wen    (dmem_wen),
      .dmem_ren    (dmem_ren),
      .dmem_addr   (dmem_addr),
      .dmem_din    (dmem_din),
      .dmem_bm     (dmem_bm),
      .dmem_dout   (dmem_dout),
      .io_we       (io_we),
      .io_re       (io_re),
      .io_addr     (io_addr),
      .io_wdata    (io_wdata),
      .io_rdata    (io_rdata),
      .pin_edge    (pin_edge),
      .cycle       (cycle),
      .boot_entry0 (boot_entry0),
      .boot_entry1 (boot_entry1),
      .halted      (halted)
  );

  // Memory arbitration: the bootloader owns both SRAM ports while it holds the
  // core in reset. The core never writes instruction memory on its own.
  wire        imem_men_s  = boot_hold ? boot_imem_men : imem_men;
  wire        imem_wen_s  = boot_hold ? boot_imem_wen : 1'b0;
  wire        imem_ren_s  = boot_hold ? 1'b0 : imem_ren;
  wire [9:0]  imem_addr_s = boot_hold ? boot_imem_addr : imem_addr;
  wire [31:0] imem_din_s  = boot_hold ? boot_imem_din : 32'd0;

  wire        dmem_men_s  = boot_hold ? boot_dmem_men : dmem_men;
  wire        dmem_wen_s  = boot_hold ? boot_dmem_wen : dmem_wen;
  wire        dmem_ren_s  = boot_hold ? 1'b0 : dmem_ren;
  wire [8:0]  dmem_addr_s = boot_hold ? boot_dmem_addr : dmem_addr;
  wire [31:0] dmem_din_s  = boot_hold ? boot_dmem_din : dmem_din;
  wire [31:0] dmem_bm_s   = boot_hold ? 32'hFFFF_FFFF : dmem_bm;

  janus_imem u_imem (
      .clk (clk),
      .men (imem_men_s),
      .wen (imem_wen_s),
      .ren (imem_ren_s),
      .addr(imem_addr_s),
      .din (imem_din_s),
      .bm  (32'hFFFF_FFFF),
      .dout(imem_dout)
  );

  janus_dmem u_dmem (
      .clk (clk),
      .men (dmem_men_s),
      .wen (dmem_wen_s),
      .ren (dmem_ren_s),
      .addr(dmem_addr_s),
      .din (dmem_din_s),
      .bm  (dmem_bm_s),
      .dout(dmem_dout)
  );

  janus_sampbuf u_sampbuf (
      .clk      (clk),
      .rst_n    (rst_n),
      .boot_hold(boot_hold)
  );

  janus_io u_io (
      .clk        (clk),
      .rst_n      (rst_n),
      .pin_in_raw (pin_in_raw),
      .pin_out    (pin_out),
      .pin_dir    (pin_dir),
      .pin_edge   (pin_edge),
      .io_we      (io_we),
      .io_re      (io_re),
      .io_addr    (io_addr),
      .io_wdata   (io_wdata),
      .io_rdata   (io_rdata),
      .cycle      (cycle),
      .ctx_id     (cycle[0]),
      .boot_req   (boot_req),
      .boot_clear (boot_clear),
      .boot_hold  (boot_hold)
  );

  janus_boot u_boot (
      .clk        (clk),
      .rst_n      (rst_n),
      .uart_rx    (ui_in[0]),
      .uart_tx    (boot_tx),
      .boot_req   (boot_req),
      .boot_clear (boot_clear),
      .boot_hold  (boot_hold),
      .entry0     (boot_entry0),
      .entry1     (boot_entry1),
      .imem_men   (boot_imem_men),
      .imem_wen   (boot_imem_wen),
      .imem_addr  (boot_imem_addr),
      .imem_din   (boot_imem_din),
      .dmem_men   (boot_dmem_men),
      .dmem_wen   (boot_dmem_wen),
      .dmem_addr  (boot_dmem_addr),
      .dmem_din   (boot_dmem_din),
      .cycle      (cycle)
  );

  // During boot, uo_out[0] carries the loader's UART TX and every other
  // output-capable pin is released/held low; after release the pins return
  // to firmware control through PIN_OUT and PIN_DIR.
  assign uo_out[7:1] = boot_hold ? 7'b0 : pin_out[15:9];
  assign uo_out[0]   = boot_hold ? boot_tx : pin_out[8];
  assign uio_out     = boot_hold ? 8'b0 : pin_out[23:16];
  assign uio_oe      = boot_hold ? 8'b0 : pin_dir[23:16];

  // List all unused inputs to prevent warnings
  wire _unused = &{ena, halted, 1'b0};

endmodule

`default_nettype wire
