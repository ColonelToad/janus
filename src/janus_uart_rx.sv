// UART receiver: 8 data bits, no parity, one stop bit, LSB first.
//
// DIV is the number of clock cycles per bit. The receiver synchronises the
// input, waits half a bit from the falling start edge to sample the middle of
// the start bit, then samples every DIV cycles. A framing error (stop bit low)
// is silently dropped; the boot controller's timeout handles recovery.

`default_nettype none

module janus_uart_rx #(
    parameter int unsigned DIV = 217
) (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       rx,
    output logic [7:0] data,
    output logic       valid
);

  localparam int unsigned HALF = DIV / 2;
  localparam logic [15:0] DIV_MINUS_1 = 16'(DIV - 1);

  localparam logic [1:0] S_IDLE  = 2'd0;
  localparam logic [1:0] S_START = 2'd1;
  localparam logic [1:0] S_DATA  = 2'd2;
  localparam logic [1:0] S_STOP  = 2'd3;

  logic [1:0]  state;
  logic [15:0] timer;
  logic [2:0]  bit_idx;
  logic [7:0]  shift;
  logic        rx_sync0;
  logic        rx_sync1;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rx_sync0 <= 1'b1;
      rx_sync1 <= 1'b1;
    end else begin
      rx_sync0 <= rx;
      rx_sync1 <= rx_sync0;
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state   <= S_IDLE;
      timer   <= 16'd0;
      bit_idx <= 3'd0;
      shift   <= 8'd0;
      data    <= 8'd0;
      valid   <= 1'b0;
    end else begin
      valid <= 1'b0;
      case (state)
        S_IDLE: begin
          if (!rx_sync1) begin
            state <= S_START;
            timer <= HALF[15:0];
          end
        end
        S_START: begin
          if (timer == 16'd0) begin
            if (!rx_sync1) begin
              state   <= S_DATA;
              timer   <= DIV_MINUS_1;
              bit_idx <= 3'd0;
            end else begin
              state <= S_IDLE;
            end
          end else begin
            timer <= timer - 16'd1;
          end
        end
        S_DATA: begin
          if (timer == 16'd0) begin
            shift <= {rx_sync1, shift[7:1]};
            timer <= DIV_MINUS_1;
            if (bit_idx == 3'd7) begin
              state <= S_STOP;
            end else begin
              bit_idx <= bit_idx + 3'd1;
            end
          end else begin
            timer <= timer - 16'd1;
          end
        end
        S_STOP: begin
          if (timer == 16'd0) begin
            if (rx_sync1) begin
              data  <= shift;
              valid <= 1'b1;
            end
            state <= S_IDLE;
          end else begin
            timer <= timer - 16'd1;
          end
        end
        default: state <= S_IDLE;
      endcase
    end
  end

endmodule

`default_nettype wire
