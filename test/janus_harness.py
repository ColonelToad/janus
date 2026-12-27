"""Reusable cocotb helpers for the JANUS RTL.

The central idea is lockstep: the same assembly source runs on the RTL and on
the Python ISS, and after every clock edge the two architectural states must be
identical. The RTL starts issuing two cycles later than the ISS because the
SRAM read and the instruction register add a pipe stage, so the ISS is started
at cycle 2 and the comparison begins once the RTL has completed cycle 2.
"""

from __future__ import annotations

import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "sw"))

from janus.assembler import Program, assemble  # noqa: E402
from janus.isa import default_isa  # noqa: E402
from janus.iss import Machine  # noqa: E402

BOOT_DELAY = 2  # RTL cycles of pipe fill before the first instruction retires

ISA = default_isa()


def find_memory(dut, keyword: str):
    """Locate an SRAM storage array by instance keyword.

    RTL simulation exposes ``u_imem.u_sram.mem``; the gate-level netlist uses
    the PDK model's ``i_SRAM_1P_behavioral_bm_bist.memory``. Searching the
    hierarchy keeps the tests independent of the exact netlist structure.
    """

    def walk(handle, path: str, depth: int):
        if depth > 8:
            return None
        try:
            items = list(handle._items())
        except Exception:
            return None
        for name, child in items:
            child_path = f"{path}.{name}" if path else name
            if name in ("mem", "memory") and keyword in path:
                return child
            found = walk(child, child_path, depth + 1)
            if found is not None:
                return found
        return None

    memory = walk(dut, "", 0)
    if memory is None:
        raise AssertionError(f"no {keyword} storage array found in the design")
    return memory


def load_image(dut, program: Program, *, words: list[int] | None = None) -> None:
    """Preload instruction and data memory through the behavioural models."""
    imem = find_memory(dut, "imem")
    dmem = find_memory(dut, "dmem")
    image = program.words if words is None else words
    for i in range(1024):
        imem[i].value = image[i] if i < len(image) else 0
    for i in range(512):
        dmem[i].value = 0


def set_entry(dut, context: int, pc: int) -> None:
    """Set a context's reset PC while the core is held in reset.

    The bootloader will own this in hardware; until it exists the testbench
    pokes the register directly.
    """
    dut.user_project.u_core.pc[context].value = pc


def release_boot(dut) -> None:
    """Release the core for tests that preload memory instead of booting.

    RTL tests have the full hierarchy, so they can drop the loader's hold
    directly. Gate-level tests boot through the real UART instead.
    """
    boot = getattr(dut.user_project, "u_boot", None)
    if boot is None:
        return
    hold = getattr(boot, "boot_hold_q", None)
    if hold is not None:
        hold.value = 0


async def wait_halted(dut, context: int = 0, *, timeout_cycles: int = 2000) -> None:
    """Wait until the given context reaches HALT."""
    for _ in range(timeout_cycles):
        if rtl_state(dut)["halted"][context]:
            return
        await ClockCycles(dut.clk, 1)
    raise AssertionError(f"context {context} did not halt within {timeout_cycles} cycles")


_CLOCK_TASK = None


async def start_program(
    dut,
    program: Program,
    *,
    entry0: int = 0,
    entry1: int | None = None,
    ui_in: int = 0,
    uio_in: int = 0,
    reset_cycles: int = 4,
    settle_cycles: int = 2,
    initial_cycle: int = 0,
) -> None:
    """Reset, preload a program into SRAM and release the core.

    This is the fast path for protocol tests: the program is loaded through
    the behavioural SRAM models instead of the UART bootloader, and the
    bootloader's hold register is dropped directly. Gate-level and
    boot-path tests use the real UART loader instead.
    """
    start_clock(dut)
    dut.ena.value = 1
    dut.ui_in.value = ui_in & 0xFF
    dut.uio_in.value = uio_in & 0xFF
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, reset_cycles)
    words = list(program.words)
    if entry1 is None:
        # Match program_to_image: park context 1 on an appended HALT so a
        # single-context program does not run twice.
        halt_word = (int(ISA.instructions["HALT"].opcode) & 0xFF) << 24
        entry1 = len(words)
        words.append(halt_word)
    load_image(dut, program, words=words)
    if entry0 != 0:
        set_entry(dut, 0, entry0)
    set_entry(dut, 1, entry1)
    release_boot(dut)
    if initial_cycle:
        # Load the cycle counter just before reset release so tests can exercise
        # 32-bit wrap behaviour without simulating 4 billion clocks.
        dut.user_project.cycle.value = initial_cycle & 0xFFFFFFFF
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, settle_cycles)


async def start_program_source(dut, source: str, **kwargs) -> None:
    await start_program(dut, assemble(source, ISA), **kwargs)


def start_clock(dut, period_ns: int = 20) -> None:
    """Start the test clock once per test, even across several programs."""
    global _CLOCK_TASK
    if _CLOCK_TASK is not None and not _CLOCK_TASK.done():
        return
    _CLOCK_TASK = cocotb.start_soon(Clock(dut.clk, period_ns, unit="ns").start())


async def reset(dut, *, cycles: int = 4) -> None:
    """Hold reset low long enough for every synchroniser to settle."""
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, cycles)
    dut.rst_n.value = 1


def rtl_state(dut) -> dict:
    """Snapshot the architectural state the debug port exposes."""
    regs = int(dut.user_project.u_core.dbg_regs.value)
    pcs = int(dut.user_project.u_core.dbg_pc.value)
    return {
        "regs": [
            [(regs >> (ctx * 512 + reg * 32)) & 0xFFFFFFFF for reg in range(16)]
            for ctx in range(2)
        ],
        "pc": [(pcs >> (ctx * 32)) & 0xFFFFFFFF for ctx in range(2)],
        "waiting": [int(dut.user_project.u_core.dbg_waiting.value) >> ctx & 1 for ctx in range(2)],
        "halted": [int(dut.user_project.u_core.dbg_halted.value) >> ctx & 1 for ctx in range(2)],
    }


def iss_state(machine: Machine) -> dict:
    return {
        "regs": [list(ctx.regs) for ctx in machine.contexts],
        "pc": [ctx.pc for ctx in machine.contexts],
        "waiting": [int(ctx.waiting) for ctx in machine.contexts],
        "halted": [int(ctx.halted) for ctx in machine.contexts],
    }


def compare(dut, machine: Machine, cycle: int) -> None:
    rtl = rtl_state(dut)
    ref = iss_state(machine)
    for ctx in range(2):
        assert rtl["pc"][ctx] == ref["pc"][ctx], (
            f"cycle {cycle} ctx {ctx}: pc {rtl['pc'][ctx]:#x} != {ref['pc'][ctx]:#x}"
        )
        for reg in range(16):
            assert rtl["regs"][ctx][reg] == ref["regs"][ctx][reg], (
                f"cycle {cycle} ctx {ctx} r{reg}: "
                f"{rtl['regs'][ctx][reg]:#x} != {ref['regs'][ctx][reg]:#x}"
            )
        assert rtl["waiting"][ctx] == ref["waiting"][ctx], (
            f"cycle {cycle} ctx {ctx}: waiting {rtl['waiting'][ctx]} != {ref['waiting'][ctx]}"
        )
        assert rtl["halted"][ctx] == ref["halted"][ctx], (
            f"cycle {cycle} ctx {ctx}: halted {rtl['halted'][ctx]} != {ref['halted'][ctx]}"
        )


def compare_memory(dut, machine: Machine) -> None:
    dmem = find_memory(dut, "dmem")
    for i in range(512):
        word = int(dmem[i].value)
        ref = int.from_bytes(machine.data[i * 4 : i * 4 + 4], "little")
        assert word == ref, f"dmem word {i:#x}: {word:#x} != {ref:#x}"


async def run_lockstep(
    dut,
    source: str,
    *,
    cycles: int = 200,
    entry1: int | None = 0,
    entry0: int = 0,
    base_dir: str | Path | None = None,
) -> Machine:
    """Run `source` on RTL and ISS and assert the states stay identical."""
    program = assemble(source, ISA, base_dir=base_dir)
    machine = Machine(
        ISA, program, entry0=entry0, entry1=entry1, start_cycle=BOOT_DELAY
    )

    start_clock(dut)
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)

    # Load while the core is held in reset, then release it.
    load_image(dut, program)
    if entry1 is not None:
        set_entry(dut, 1, entry1)
    if entry0 != 0:
        set_entry(dut, 0, entry0)
    release_boot(dut)
    dut.rst_n.value = 1

    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.user_project.cycle.value) == 1, "cycle counter did not start at zero"

    completed = 0
    while completed < cycles:
        if completed >= BOOT_DELAY:
            assert machine.cycle == completed, (
                f"model at cycle {machine.cycle}, RTL at {completed}"
            )
            machine.tick()
            compare(dut, machine, completed)
        await RisingEdge(dut.clk)
        await ReadOnly()
        completed += 1

    compare_memory(dut, machine)
    # Leave the ReadOnly phase so a later run in the same test can drive pins.
    await RisingEdge(dut.clk)
    return machine
