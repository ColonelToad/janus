"""Supervisor/worker role-fluid demo tests (W3).

Context 0 supervises context 1 through a shared-memory heartbeat. If the
worker stops heartbeating, the supervisor writes BOOT_REQ so the UART
bootloader takes over and accepts a replacement image without an external
reset. The test starts the supervisor image directly (preloaded) and sets the
loader FSM to S_RUN, matching the state it has after a normal boot, so the
BOOT_REQ hand-back path is exercised quickly. This replaces the whole image,
not context 1 in isolation.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.assembler import assemble_file  # noqa: E402
from janus.flash import program_to_image  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

REPLACEMENT_SRC = """
        LI   r1, 0x100
        LI   r2, 0x5A
        SW   r2, 0(r1)
"""


async def _send_char(uart: UartAgent, value: int) -> None:
    # Do not wait out the stop bit: the supervisor replies as soon as it
    # samples the stop bit, which is before send_byte's full bit delay ends.
    await uart.send_byte(value, wait_stop=False)


async def _expect_line(uart: UartAgent, *, timeout_cycles: int = 60000) -> bytes:
    data = bytearray()
    while True:
        byte = await uart.recv_byte(timeout_cycles=timeout_cycles)
        if byte == 10:
            # Let the firmware finish the LF stop bit and return to its loop.
            await ClockCycles(uart.dut.clk, uart.div)
            return bytes(data)
        if byte != 13:
            data.append(byte)


async def _status(uart: UartAgent) -> int:
    await _send_char(uart, ord("S"))
    line = await _expect_line(uart)
    assert line.startswith(b"S "), f"status reply {line!r}"
    assert len(line) == 4, f"status reply {line!r}"
    return int(line[2:], 16)


@cocotb.test()
async def test_supervisor_watchdog_image_replacement(dut):
    """Heartbeat, pause, watchdog BOOT_REQ, then a replacement image over UART."""
    program = assemble_file(REPO / "programs" / "supervisor.s", H.ISA)
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    # start_program preloads SRAM and drops boot_hold directly; put the loader
    # FSM in S_RUN (14) as it would be after a normal UART boot so the
    # supervisor's BOOT_REQ hand-back takes the real loader path.
    dut.user_project.u_boot.state.value = 14

    uart = UartAgent(dut)
    await uart.idle()
    await ClockCycles(dut.clk, 200)

    hb1 = await _status(uart)
    await ClockCycles(dut.clk, 3000)
    hb2 = await _status(uart)
    assert hb2 > hb1, f"worker heartbeat did not advance: {hb1:#x} -> {hb2:#x}"

    # Pause the worker; the supervisor replies, then its watchdog expires and
    # requests the bootloader.
    await _send_char(uart, ord("P"))
    assert await _expect_line(uart) == b"P"
    pause_cycle = int(dut.user_project.cycle.value)

    for _ in range(30000):
        if (
            int(dut.user_project.u_boot.boot_hold_q.value) == 1
            and int(dut.user_project.u_boot.state.value) == 0
        ):
            break
        await ClockCycles(dut.clk, 1)
    else:
        raise AssertionError("supervisor watchdog did not hand back to the loader")
    handoff_cycles = int(dut.user_project.cycle.value) - pause_cycle
    # 64 watchdog polls at 64 cycles each plus polling overhead. The bound is
    # deliberately loose; the measured value is documented in docs/role-fluid.md.
    assert handoff_cycles < 10000, f"watchdog handoff took {handoff_cycles} cycles"
    dut._log.info("supervisor pause -> bootloader handoff: %d cycles", handoff_cycles)

    # The loader now accepts a replacement image over the same UART pins, with
    # no external reset: the old supervisor/worker are replaced at runtime.
    replacement = program_to_image(H.assemble(REPLACEMENT_SRC, H.ISA), H.ISA)
    await uart.send(replacement.blob, wait_last=False)
    await uart.expect(ord("K"))
    await ClockCycles(dut.clk, 500)

    state = H.rtl_state(dut)
    assert state["halted"] == [1, 1], f"replacement image did not halt: {state['halted']}"
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x40].value) == 0x5A, "replacement image did not write dmem"
    assert int(dut.user_project.u_boot.boot_hold_q.value) == 0
