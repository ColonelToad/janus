// UART transmitter: 8 data bits, no parity, one stop bit, LSB first.
//
// DIV is the number of clock cycles per bit. `start` is a one-cycle pulse and
// `data` must be stable while it is high. The transmitter drives the stop bit
// high once the eight data bits finish.

`default_nettype none

module janus_uart_tx #(
    parameter int unsigned DIV = 217
) (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       start,
    input  logic [7:0] data,
    output logic       tx
);

  localparam logic [1:0] S_IDLE = 2'd0;
  localparam logic [1:0] S_DATA = 2'd1;
  localparam logic [1:0] S_STOP = 2'd2;

  localparam logic [15:0] DIV_MINUS_1 = 16'(DIV - 1);

  logic [1:0]  state;
  logic [15:0] timer;
  logic [2:0]  bit_idx;
  logic [7:0]  shift;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state   <= S_IDLE;
      timer   <= 16'd0;
      bit_idx <= 3'd0;
      shift   <= 8'd0;
      tx      <= 1'b1;
    end else begin
      case (state)
        S_IDLE: begin
          tx   <= 1'b1;
          if (start) begin
            shift   <= data;
            tx      <= 1'b0;
            timer   <= DIV_MINUS_1;
            bit_idx <= 3'd0;
            state   <= S_DATA;
          end
        end
        S_DATA: begin
          if (timer == 16'd0) begin
            tx    <= shift[0];
            shift <= {1'b0, shift[7:1]};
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
            tx    <= 1'b1;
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
