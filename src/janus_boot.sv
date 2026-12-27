// UART bootloader: receive a self-describing image, fill instruction and data
// memory, verify a CRC-32, and release the core at the image's entry points.
//
// Packet format (little endian):
//
//   magic        5 bytes   4A 41 4E 55 53   ("JANUS")
//   version      u8        1
//   flags        u8        bit0 = reserved, bit1 = verify only
//   entry0       u32       context 0 reset PC (word address)
//   entry1       u32       context 1 reset PC (word address)
//   code_words   u16       <= 1024
//   data_words   u16       <= 512
//   crc32        u32       CRC-32/ISO-HDLC over the 19 header bytes above
//                          and the payload, excluding the crc32 field
//   payload      code_words * 4 bytes, then data_words * 4 bytes
//
// Responses are a single 'K' (0x4B) on success or 'N' (0x4E) followed by an
// error code on failure:
//
//   2 bad version, 3 length overflow, 4 CRC mismatch, 6 bad flags.
//
// The magic matcher keeps a sliding five-byte window, so stray bytes and
// overlapping partial magics (for example "JJANUS") are harmless. A partial
// packet that goes silent for TIMEOUT cycles is abandoned silently and the
// loader returns to idle.
//
// While boot_hold is high the core is held in reset and this block owns both
// SRAM write ports. A firmware write of IO_BOOT_REQ with the magic value pulls
// boot_hold high again so a new image can be loaded without an external reset.

`default_nettype none

module janus_boot #(
    parameter int unsigned DIV     = 217,
    parameter logic [31:0] TIMEOUT = 32'd250_000
) (
    input  logic        clk,
    input  logic        rst_n,
    // UART pins
    input  logic        uart_rx,
    output logic        uart_tx,
    // host hand-back request from the pin block
    input  logic        boot_req,
    output logic        boot_clear,
    // core control
    output logic        boot_hold,
    output logic [31:0] entry0,
    output logic [31:0] entry1,
    // instruction memory write port
    output logic        imem_men,
    output logic        imem_wen,
    output logic [9:0]  imem_addr,
    output logic [31:0] imem_din,
    // data memory write port
    output logic        dmem_men,
    output logic        dmem_wen,
    output logic [8:0]  dmem_addr,
    output logic [31:0] dmem_din,
    // free-running global cycle counter
    input  logic [31:0] cycle
);

  localparam logic [4:0]
      S_IDLE    = 5'd0,
      S_MAGIC   = 5'd1,
      S_VERSION = 5'd2,
      S_FLAGS   = 5'd3,
      S_ENTRY0  = 5'd4,
      S_ENTRY1  = 5'd5,
      S_CODEW   = 5'd6,
      S_DATAW   = 5'd7,
      S_CRC     = 5'd8,
      S_PAYLOAD = 5'd9,
      S_CHECK   = 5'd10,
      S_ACK     = 5'd11,
      S_ACKWAIT = 5'd12,
      S_RELEASE = 5'd13,
      S_RUN     = 5'd14,
      S_ERR     = 5'd15,
      S_ERR1    = 5'd16,
      S_ERR2    = 5'd17;

  localparam logic [39:0] MAGIC = 40'h4A_414E_5553;
  localparam logic [7:0]  ACK   = 8'h4B;  // 'K'
  localparam logic [7:0]  NAK   = 8'h4E;  // 'N'
  localparam int unsigned TX_CYCLES = 10 * DIV + 4;

  // ---------------------------------------------------------------------
  // UART and CRC
  // ---------------------------------------------------------------------
  logic [7:0] rx_data;
  logic       rx_valid;

  janus_uart_rx #(.DIV(DIV)) u_rx (
      .clk  (clk),
      .rst_n(rst_n),
      .rx   (uart_rx),
      .data (rx_data),
      .valid(rx_valid)
  );

  logic       tx_start;
  logic [7:0] tx_data;

  janus_uart_tx #(.DIV(DIV)) u_tx (
      .clk  (clk),
      .rst_n(rst_n),
      .start(tx_start),
      .data (tx_data),
      .tx   (uart_tx)
  );

  // ---------------------------------------------------------------------
  // Parser state
  // ---------------------------------------------------------------------
  logic [4:0]  state;
  logic        boot_hold_q;
  logic        boot_clear_q;

  logic [39:0] magic_shift;
  logic [2:0]  magic_count;

  logic        verify_only;
  logic        release_after_ack;

  logic [31:0] entry0_q;
  logic [31:0] entry1_q;
  logic [15:0] code_words_q;
  logic [15:0] data_words_q;
  logic [31:0] crc_q;
  logic [31:0] crc_exp_q;
  logic [31:0] field_q;
  logic [1:0]  field_idx;

  logic [15:0] payload_left;
  logic [15:0] word_idx;
  logic [1:0]  lane;
  logic [31:0] word_buf;

  logic [7:0]  err_code;

  logic        tx_start_q;
  logic [7:0]  tx_data_q;
  logic [15:0] tx_timer;

  logic [31:0] timeout_q;

  wire receiving = (state == S_MAGIC) || (state == S_VERSION) || (state == S_FLAGS) ||
                   (state == S_ENTRY0) || (state == S_ENTRY1) || (state == S_CODEW) ||
                   (state == S_DATAW) || (state == S_CRC) || (state == S_PAYLOAD);

  wire crc_en = rx_valid &&
                (((state == S_IDLE) && (rx_data == 8'h4A)) ||
                 (state == S_MAGIC) || (state == S_VERSION) || (state == S_FLAGS) ||
                 (state == S_ENTRY0) || (state == S_ENTRY1) || (state == S_CODEW) ||
                 (state == S_DATAW) || (state == S_PAYLOAD));

  wire [39:0] magic_full = {magic_shift[31:0], rx_data};
  wire        magic_match = (state == S_MAGIC) && rx_valid &&
                            (magic_count >= 3'd4) && (magic_full == MAGIC);
  // Raw (uncomplemented) CRC register after absorbing the five magic bytes.
  // The loader rescans overlapping windows, so the CRC restarts here whenever
  // a complete magic is found.
  localparam logic [31:0] CRC_AFTER_MAGIC = 32'h479C_7EC7;

  wire [17:0] total_bytes = {code_words_q, 2'b00} + {data_words_q, 2'b00};
  wire [31:0] field16_next = (field_q >> 8) | ({24'd0, rx_data} << 8);

  wire [31:0] crc_in = (state == S_IDLE) ? 32'hFFFF_FFFF : crc_q;
  wire [31:0] crc_next;

  janus_crc32 u_crc (
      .crc (crc_in),
      .data(rx_data),
      .next(crc_next)
  );

  // ---------------------------------------------------------------------
  // Payload writes
  // ---------------------------------------------------------------------
  wire        is_code      = (word_idx < code_words_q);
  wire [31:0] full_word    = word_buf | ({24'd0, rx_data} << (8 * lane));
  wire        payload_write = (state == S_PAYLOAD) && rx_valid &&
                              (lane == 2'd3) && !verify_only;
  wire [15:0] dmem_word_idx = word_idx - code_words_q;

  assign imem_men  = payload_write && is_code;
  assign imem_wen  = payload_write && is_code;
  assign imem_addr = word_idx[9:0];
  assign imem_din  = full_word;

  assign dmem_men  = payload_write && !is_code;
  assign dmem_wen  = payload_write && !is_code;
  assign dmem_addr = dmem_word_idx[8:0];
  assign dmem_din  = full_word;

  // ---------------------------------------------------------------------
  // Control
  // ---------------------------------------------------------------------
  assign boot_hold  = boot_hold_q;
  assign boot_clear = boot_clear_q;
  assign entry0     = entry0_q;
  assign entry1     = entry1_q;

  assign tx_start = tx_start_q;
  assign tx_data  = tx_data_q;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state           <= S_IDLE;
      boot_hold_q     <= 1'b1;
      boot_clear_q    <= 1'b0;
      magic_shift     <= 40'd0;
      magic_count     <= 3'd0;
      verify_only     <= 1'b0;
      release_after_ack <= 1'b0;
      entry0_q        <= 32'd0;
      entry1_q        <= 32'd0;
      code_words_q    <= 16'd0;
      data_words_q    <= 16'd0;
      crc_q           <= 32'hFFFF_FFFF;
      crc_exp_q       <= 32'd0;
      field_q         <= 32'd0;
      field_idx       <= 2'd0;
      payload_left    <= 16'd0;
      word_idx        <= 16'd0;
      lane            <= 2'd0;
      word_buf        <= 32'd0;
      err_code        <= 8'd0;
      tx_start_q      <= 1'b0;
      tx_data_q       <= 8'd0;
      tx_timer        <= 16'd0;
      timeout_q       <= 32'd0;
    end else begin
      tx_start_q  <= 1'b0;
      boot_clear_q <= 1'b0;

      // Inter-byte timeout, only while a packet is in progress.
      if (!receiving) begin
        timeout_q <= 32'd0;
      end else if (rx_valid) begin
        timeout_q <= 32'd0;
      end else if (timeout_q != TIMEOUT) begin
        timeout_q <= timeout_q + 32'd1;
      end

      // Firmware hand-back. While running, a request re-holds the core and
      // returns to the idle listener. While already held, just clear the
      // sticky request so it does not fire again after release.
      if (boot_req) begin
        boot_clear_q <= 1'b1;
        if (state == S_RUN) begin
          boot_hold_q <= 1'b1;
          state       <= S_IDLE;
        end
      end

      case (state)
        S_IDLE: begin
          if (rx_valid && (rx_data == 8'h4A)) begin
            magic_shift <= {32'd0, rx_data};
            magic_count <= 3'd1;
            word_idx    <= 16'd0;
            lane        <= 2'd0;
            word_buf    <= 32'd0;
            payload_left <= 16'd0;
            verify_only <= 1'b0;
            state       <= S_MAGIC;
          end
        end

        S_MAGIC: begin
          if (rx_valid) begin
            magic_shift <= magic_full;
            if (magic_count < 3'd5) begin
              magic_count <= magic_count + 3'd1;
            end
            if (magic_match) begin
              field_q   <= 32'd0;
              field_idx <= 2'd0;
              state     <= S_VERSION;
            end
          end
        end

        S_VERSION: begin
          if (rx_valid) begin
            if (rx_data != 8'h01) begin
              err_code <= 8'd2;
              state    <= S_ERR;
            end else begin
              state <= S_FLAGS;
            end
          end
        end

        S_FLAGS: begin
          if (rx_valid) begin
            if ((rx_data & 8'hFC) != 8'h00) begin
              err_code <= 8'd6;
              state    <= S_ERR;
            end else begin
              verify_only <= rx_data[1];
              field_q     <= 32'd0;
              field_idx   <= 2'd0;
              state       <= S_ENTRY0;
            end
          end
        end

        S_ENTRY0: begin
          if (rx_valid) begin
            field_q <= (field_q >> 8) | ({24'd0, rx_data} << 24);
            if (field_idx == 2'd3) begin
              entry0_q  <= (field_q >> 8) | ({24'd0, rx_data} << 24);
              field_q   <= 32'd0;
              field_idx <= 2'd0;
              state     <= S_ENTRY1;
            end else begin
              field_idx <= field_idx + 2'd1;
            end
          end
        end

        S_ENTRY1: begin
          if (rx_valid) begin
            field_q <= (field_q >> 8) | ({24'd0, rx_data} << 24);
            if (field_idx == 2'd3) begin
              entry1_q  <= (field_q >> 8) | ({24'd0, rx_data} << 24);
              field_q   <= 32'd0;
              field_idx <= 2'd0;
              state     <= S_CODEW;
            end else begin
              field_idx <= field_idx + 2'd1;
            end
          end
        end

        S_CODEW: begin
          if (rx_valid) begin
            field_q <= (field_q >> 8) | ({24'd0, rx_data} << 8);
            if (field_idx == 2'd1) begin
              if (field16_next > 32'd1024) begin
                err_code <= 8'd3;
                state    <= S_ERR;
              end else begin
                code_words_q <= field16_next[15:0];
                field_q      <= 32'd0;
                field_idx    <= 2'd0;
                state        <= S_DATAW;
              end
            end else begin
              field_idx <= field_idx + 2'd1;
            end
          end
        end

        S_DATAW: begin
          if (rx_valid) begin
            field_q <= (field_q >> 8) | ({24'd0, rx_data} << 8);
            if (field_idx == 2'd1) begin
              if (field16_next > 32'd512) begin
                err_code <= 8'd3;
                state    <= S_ERR;
              end else begin
                data_words_q <= field16_next[15:0];
                field_q      <= 32'd0;
                field_idx    <= 2'd0;
                state        <= S_CRC;
              end
            end else begin
              field_idx <= field_idx + 2'd1;
            end
          end
        end

        S_CRC: begin
          if (rx_valid) begin
            field_q <= (field_q >> 8) | ({24'd0, rx_data} << 24);
            if (field_idx == 2'd3) begin
              crc_exp_q  <= (field_q >> 8) | ({24'd0, rx_data} << 24);
              field_q    <= 32'd0;
              field_idx  <= 2'd0;
              word_idx   <= 16'd0;
              lane       <= 2'd0;
              word_buf   <= 32'd0;
              payload_left <= total_bytes[15:0];
              if (total_bytes == 18'd0) begin
                state <= S_CHECK;
              end else begin
                state <= S_PAYLOAD;
              end
            end else begin
              field_idx <= field_idx + 2'd1;
            end
          end
        end

        S_PAYLOAD: begin
          if (rx_valid) begin
            payload_left <= payload_left - 16'd1;
            if (lane == 2'd3) begin
              word_buf <= 32'd0;
              lane     <= 2'd0;
              word_idx <= word_idx + 16'd1;
            end else begin
              word_buf <= word_buf | ({24'd0, rx_data} << (8 * lane));
              lane     <= lane + 2'd1;
            end
            if (payload_left == 16'd1) begin
              state <= S_CHECK;
            end
          end
        end

        S_CHECK: begin
          if (~crc_q == crc_exp_q) begin
            release_after_ack <= ~verify_only;
            state <= S_ACK;
          end else begin
            err_code <= 8'd4;
            state    <= S_ERR;
          end
        end

        S_ACK: begin
          tx_data_q  <= ACK;
          tx_start_q <= 1'b1;
          tx_timer   <= TX_CYCLES[15:0];
          state      <= S_ACKWAIT;
        end

        S_ACKWAIT: begin
          if (tx_timer == 16'd0) begin
            if (release_after_ack) begin
              state <= S_RELEASE;
            end else begin
              state <= S_IDLE;
            end
          end else begin
            tx_timer <= tx_timer - 16'd1;
          end
        end

        S_RELEASE: begin
          // Release on an odd cycle so context 0 owns the first even cycle.
          if (cycle[0] == 1'b1) begin
            boot_hold_q <= 1'b0;
            state       <= S_RUN;
          end
        end

        S_RUN: begin
          // Firmware controls the chip until it asks for a new image. The
          // boot_req block above moves the FSM back to S_IDLE; do not assign
          // state here or it would override that transition.
        end

        S_ERR: begin
          tx_data_q  <= NAK;
          tx_start_q <= 1'b1;
          tx_timer   <= TX_CYCLES[15:0];
          state      <= S_ERR1;
        end

        S_ERR1: begin
          if (tx_timer == 16'd0) begin
            tx_data_q  <= err_code;
            tx_start_q <= 1'b1;
            tx_timer   <= TX_CYCLES[15:0];
            state      <= S_ERR2;
          end else begin
            tx_timer <= tx_timer - 16'd1;
          end
        end

        S_ERR2: begin
          if (tx_timer == 16'd0) begin
            state <= S_IDLE;
          end else begin
            tx_timer <= tx_timer - 16'd1;
          end
        end

        default: state <= S_IDLE;
      endcase

      if (crc_en) begin
        crc_q <= crc_next;
      end
      if (magic_match) begin
        crc_q <= CRC_AFTER_MAGIC;
      end

      if (receiving && (timeout_q == TIMEOUT)) begin
        state <= S_IDLE;
      end
    end
  end

endmodule

`default_nettype wire
