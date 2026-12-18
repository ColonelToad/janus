// Byte-wise CRC-32/ISO-HDLC update.
//
// `crc` is the running register (initialise to 32'hFFFFFFFF); `next` is the
// register after absorbing `data`. The final transmitted value is ~crc, which
// matches zlib.crc32() and the standard "CRC-32" used by Ethernet and PNG.

`default_nettype none

module janus_crc32 (
    input  logic [31:0] crc,
    input  logic [7:0]  data,
    output logic [31:0] next
);

  logic [31:0] c;
  integer i;

  always_comb begin
    c = crc ^ {24'd0, data};
    for (i = 0; i < 8; i = i + 1) begin
      if (c[0]) c = (c >> 1) ^ 32'hEDB8_8320;
      else      c = c >> 1;
    end
    next = c;
  end

endmodule

`default_nettype wire
