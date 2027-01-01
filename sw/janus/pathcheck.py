"""Bounded path checker for deterministic JANUS firmware fragments.

The finite-scenario timing certificates follow one execution witness.  This
module adds a small static path checker for a deliberately restricted fragment
of firmware: straight-line instructions, direct calls/jumps, constant-counted
loops, branches that rejoin, and timed waits with concrete targets.  It
explores every control-flow path (treating unknown input bits as branching)
and evaluates the same timing contract on each path.

Anything outside the fragment is rejected rather than approximated: unbounded
or input-dependent loops, unknown wait targets, ``WAITPIN``, indirect jumps
through unknown registers, and unknown I/O writes raise ``PathCheckError``.
The checker trusts the abstract interpreter's instruction semantics; it is not
a replacement for RTL simulation or a formal processor proof.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .assembler import Program, assemble_file
from .isa import ISA, default_isa, sign_extend
from .iss import BOOT_MAGIC, BIDIR_MASK, INPUT_MASK, OUTPUT_MASK, PinChange, to_signed
from .timing import (
    Check,
    MemWriteEvent,
    TimingSpec,
    edges_from_changes,
    evaluate,
    load_spec,
)


class PathCheckError(Exception):
    """Program/spec is outside the supported path-check fragment."""


@dataclass
class PathResult:
    index: int
    cycles: int
    halted: bool
    passed: bool
    min_slack: int | None
    checks: list[Check]
    instructions: list[dict[str, Any]]
    mem_writes: list[MemWriteEvent]
    pin_changes: list[PinChange]

    def failed_labels(self) -> list[str]:
        return [check.label for check in self.checks if not check.passed]


@dataclass
class PathCheckResult:
    name: str
    source: str
    entry: int
    context: int
    fragment: str
    paths: list[PathResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.paths) and all(path.passed for path in self.paths)

    @property
    def min_slack(self) -> int | None:
        values = [path.min_slack for path in self.paths if path.min_slack is not None]
        return min(values) if values else None

    def to_markdown(self) -> str:
        lines = [
            f"# Path check: {self.name}",
            "",
            f"- Program: `{self.source}`",
            f"- Entry: 0x{self.entry:04x}",
            f"- Context: {self.context}",
            f"- Paths explored: {len(self.paths)}",
            f"- Fragment: {self.fragment}",
            f"- Result: **{'PASS' if self.passed else 'FAIL'}**",
            "",
            "| Path | Cycles | Halted | Checks | Failed | Worst slack |",
            "|---:|---:|---|---:|---|---:|",
        ]
        for path in self.paths:
            failed = ", ".join(path.failed_labels()) or "-"
            slack = "n/a" if path.min_slack is None else str(path.min_slack)
            lines.append(
                f"| {path.index} | {path.cycles} | {'yes' if path.halted else 'no'} | "
                f"{len(path.checks)} | {failed} | {slack} |"
            )
        failures = [path for path in self.paths if not path.passed]
        if failures:
            lines.append("")
            lines.append("## Failures")
            for path in failures:
                for check in path.checks:
                    if not check.passed:
                        lines.append(
                            f"- path {path.index}: {check.label}: {check.detail} "
                            f"(max error {check.max_error}, slack {check.slack})"
                        )
        return "\n".join(lines) + "\n"


@dataclass
class _State:
    context: int
    pc: int
    cycle: int
    regs: list[int | None]
    mem: list[int | None]
    pin_out: int = 0
    pin_dir: int = 0
    halted: bool = False
    stopped: bool = False
    pin_changes: list[PinChange] = field(default_factory=lambda: [PinChange(0, 0, 0)])
    mem_writes: list[MemWriteEvent] = field(default_factory=list)
    instructions: list[dict[str, Any]] = field(default_factory=list)

    def read(self, index: int) -> int | None:
        if index == 0:
            return 0
        return self.regs[index]

    def write(self, index: int, value: int | None) -> None:
        if index != 0:
            self.regs[index] = None if value is None else value & 0xFFFFFFFF


def _binary(a: int | None, b: int | None, op) -> int | None:
    if a is None or b is None:
        return None
    return op(a, b) & 0xFFFFFFFF


def _compare(name: str, a: int | None, b: int | None) -> bool | None:
    if a is None or b is None:
        return None
    if name == "BEQ":
        return a == b
    if name == "BNE":
        return a != b
    if name == "BLT":
        return to_signed(a) < to_signed(b)
    if name == "BGE":
        return to_signed(a) >= to_signed(b)
    if name == "BLTU":
        return a < b
    if name == "BGEU":
        return a >= b
    raise PathCheckError(f"unsupported branch {name}")


def _wake_cycle(issue_cycle: int, deadline: int, mnemonic: str) -> int:
    """Return the first context slot at or after the deadline.

    Matches the ISS/RTL wake rule: a slot wakes when the forward distance from
    the slot cycle to the deadline is in 0..2^31-1.  This single-context view
    only visits the context's own slots (issue_cycle + 2, + 4, ...).
    """
    deadline &= 0xFFFFFFFF
    first = issue_cycle + 2
    past = (first - deadline) & 0xFFFFFFFF
    if past < 0x80000000:
        return first
    future = (deadline - first) & 0xFFFFFFFF
    if future >= 0x80000000:
        raise PathCheckError(
            f"{mnemonic} at cycle {issue_cycle} has unreachable deadline {deadline:#x} "
            f"(outside the 2^31-cycle wait window)"
        )
    steps = (future + 1) // 2
    wake = first + 2 * steps
    check = (wake - deadline) & 0xFFFFFFFF
    if check >= 0x80000000:  # pragma: no cover - defensive
        raise PathCheckError(f"{mnemonic} deadline arithmetic failed")
    return wake


def _instruction_word(program: Program, pc: int) -> int:
    if not 0 <= pc < len(program.words):
        return 0
    return program.words[pc]


def _execute_instruction(
    state: _State,
    program: Program,
    isa: ISA,
    imem_size: int,
    data_size: int,
    *,
    max_cycle: int | None,
    horizon: int | None,
) -> list[_State]:
    if not 0 <= state.pc < imem_size:
        raise PathCheckError(
            f"context {state.context}: pc {state.pc} outside instruction memory"
        )
    old_pc = state.pc
    word = program.words[old_pc] if 0 <= old_pc < len(program.words) else 0
    try:
        insn, fields = isa.decode_word(word)
    except ValueError as exc:
        raise PathCheckError(str(exc)) from exc

    name = insn.name
    issue_cycle = state.cycle
    next_pc = old_pc + 1
    next_cycle = issue_cycle + 2
    wait_deadline: int | None = None
    branch_outcomes: tuple[int, int] | None = None
    ctx = state.context

    def read(reg: int) -> int | None:
        return state.read(reg)

    def write(reg: int, value: int | None) -> None:
        state.write(reg, value)

    if name in ("ADD", "SUB", "AND", "OR", "XOR", "SLL", "SRL", "SRA", "SLT", "SLTU"):
        a = read(fields["rs1"])
        b = read(fields["rs2"])
        if name == "ADD":
            value = _binary(a, b, lambda x, y: x + y)
        elif name == "SUB":
            value = _binary(a, b, lambda x, y: x - y)
        elif name == "AND":
            value = _binary(a, b, lambda x, y: x & y)
        elif name == "OR":
            value = _binary(a, b, lambda x, y: x | y)
        elif name == "XOR":
            value = _binary(a, b, lambda x, y: x ^ y)
        elif name == "SLL":
            value = None if a is None or b is None else (a << (b & 31)) & 0xFFFFFFFF
        elif name == "SRL":
            value = None if a is None or b is None else (a & 0xFFFFFFFF) >> (b & 31)
        elif name == "SRA":
            value = None if a is None or b is None else to_signed(a) >> (b & 31)
        elif name == "SLT":
            value = None if a is None or b is None else int(to_signed(a) < to_signed(b))
        else:  # SLTU
            value = None if a is None or b is None else int(a < b)
        write(fields["rd"], value)
    elif name == "NOT":
        a = read(fields["rs1"])
        write(fields["rd"], None if a is None else ~a)
    elif name in ("ADDI", "ANDI", "ORI", "XORI", "SLTI", "SLTIU", "LI", "LUI"):
        a = read(fields["rs1"]) if "rs1" in fields else 0
        imm = fields.get("imm16", 0)
        if name == "ADDI":
            value = None if a is None else a + sign_extend(imm, 16)
        elif name == "ANDI":
            value = None if a is None else a & imm
        elif name == "ORI":
            value = None if a is None else a | imm
        elif name == "XORI":
            value = None if a is None else a ^ imm
        elif name == "SLTI":
            value = None if a is None else int(to_signed(a) < sign_extend(imm, 16))
        elif name == "SLTIU":
            value = (
                None
                if a is None
                else int(a < (sign_extend(imm, 16) & 0xFFFFFFFF))
            )
        elif name == "LI":
            value = imm
        else:  # LUI
            value = imm << 16
        write(fields["rd"], value)
    elif name in ("SLLI", "SRLI", "SRAI"):
        a = read(fields["rs1"])
        shamt = fields["shamt"]
        if name == "SLLI":
            value = None if a is None else a << shamt
        elif name == "SRLI":
            value = None if a is None else (a & 0xFFFFFFFF) >> shamt
        else:
            value = None if a is None else to_signed(a) >> shamt
        write(fields["rd"], value)
    elif name in ("LB", "LH", "LW", "LBU", "LHU"):
        base = read(fields["rs1"])
        size = {"LB": 1, "LH": 2, "LW": 4, "LBU": 1, "LHU": 2}[name]
        signed = name in ("LB", "LH", "LW")
        if base is None:
            value = None
        else:
            address = (base + sign_extend(fields["imm16"], 16)) & 0xFFFFFFFF
            address &= ~({1: 0, 2: 1, 4: 3}[size])
            io_base = int(isa.memory["io"]["base"])
            io_end = io_base + int(isa.memory["io"].get("size_bytes", 256))
            if io_base <= address < io_end:
                if size != 4:
                    raise PathCheckError(
                        f"context {ctx}: I/O reads must be word sized at pc 0x{old_pc:04x}"
                    )
                if address == isa.io_address("CYCLE"):
                    value = issue_cycle & 0xFFFFFFFF
                elif address == isa.io_address("PIN_IN"):
                    value = None  # input pins are unknown in the static fragment
                elif address == isa.io_address("PIN_OUT"):
                    value = state.pin_out
                elif address == isa.io_address("PIN_DIR"):
                    value = state.pin_dir
                elif address == isa.io_address("PIN_EDGE"):
                    value = None
                elif address == isa.io_address("CTX_ID"):
                    value = ctx
                else:
                    value = 0
            elif address + size <= data_size:
                data = state.mem[address : address + size]
                if any(byte is None for byte in data):
                    value = None
                else:
                    raw = int.from_bytes(bytes(data), "little")
                    value = sign_extend(raw, size * 8) if signed else raw
            else:
                raise PathCheckError(
                    f"context {ctx}: load at {address:#x} outside memory at pc 0x{old_pc:04x}"
                )
        write(fields["rd"], value)
    elif name in ("SB", "SH", "SW"):
        base = read(fields["rs1"])
        value = read(fields["rd"])
        size = {"SB": 1, "SH": 2, "SW": 4}[name]
        if base is None:
            raise PathCheckError(
                f"context {ctx}: store address is unknown at pc 0x{old_pc:04x}"
            )
        address = (base + sign_extend(fields["imm16"], 16)) & 0xFFFFFFFF
        address &= ~({1: 0, 2: 1, 4: 3}[size])
        io_base = int(isa.memory["io"]["base"])
        io_end = io_base + int(isa.memory["io"].get("size_bytes", 256))
        if io_base <= address < io_end:
            if size != 4:
                raise PathCheckError(
                    f"context {ctx}: I/O writes must be word sized at pc 0x{old_pc:04x}"
                )
            if value is None:
                raise PathCheckError(
                    f"context {ctx}: unknown I/O write value at pc 0x{old_pc:04x}"
                )
            value &= 0xFFFFFFFF
            if address == isa.io_address("PIN_OUT"):
                state.pin_out = value & OUTPUT_MASK
            elif address == isa.io_address("PIN_DIR"):
                state.pin_dir = value & BIDIR_MASK
            elif address == isa.io_address("PIN_SET"):
                state.pin_out |= value & OUTPUT_MASK
            elif address == isa.io_address("PIN_CLR"):
                state.pin_out &= ~(value & OUTPUT_MASK)
            elif address == isa.io_address("PIN_XOR"):
                state.pin_out ^= value & OUTPUT_MASK
            elif address == isa.io_address("PIN_DIR_SET"):
                state.pin_dir = (state.pin_dir | value) & BIDIR_MASK
            elif address == isa.io_address("PIN_DIR_CLR"):
                state.pin_dir &= ~(value & BIDIR_MASK)
            elif address == isa.io_address("PIN_EDGE"):
                pass  # edge flags are not needed for output timing
            elif address == isa.io_address("BOOT_REQ"):
                if value == BOOT_MAGIC:
                    state.stopped = True
        elif address + size <= data_size:
            state.mem_writes.append(
                MemWriteEvent(
                    cycle=issue_cycle,
                    context=ctx,
                    pc=old_pc,
                    address=address,
                    size=size,
                    value=0 if value is None else (value & ((1 << (size * 8)) - 1)),
                )
            )
            if value is None:
                for offset in range(size):
                    state.mem[address + offset] = None
            else:
                stored = value & ((1 << (size * 8)) - 1)
                for offset in range(size):
                    state.mem[address + offset] = (stored >> (8 * offset)) & 0xFF
        else:
            raise PathCheckError(
                f"context {ctx}: store at {address:#x} outside memory at pc 0x{old_pc:04x}"
            )
    elif name in ("BEQ", "BNE", "BLT", "BGE", "BLTU", "BGEU"):
        taken_target = old_pc + sign_extend(fields["imm16"], 16)
        outcome = _compare(name, read(fields["rs1"]), read(fields["rs2"]))
        if outcome is None:
            branch_outcomes = (taken_target, old_pc + 1)
        else:
            next_pc = taken_target if outcome else old_pc + 1
    elif name == "JMP":
        next_pc = old_pc + sign_extend(fields["imm20"], 20)
    elif name == "CALL":
        write(fields["rd"], old_pc + 1)
        next_pc = old_pc + sign_extend(fields["imm20"], 20)
    elif name == "JR":
        target = read(fields["rs1"])
        if target is None:
            raise PathCheckError(
                f"context {ctx}: indirect jump target is unknown at pc 0x{old_pc:04x}"
            )
        next_pc = target & 0xFFFFFFFF
    elif name in ("WAITABS", "WAITREL"):
        target = read(fields["rs1"])
        if target is None:
            raise PathCheckError(
                f"context {ctx}: {name} target is not a concrete constant "
                f"at pc 0x{old_pc:04x}"
            )
        target &= 0xFFFFFFFF
        deadline = target if name == "WAITABS" else (issue_cycle + target) & 0xFFFFFFFF
        next_cycle = _wake_cycle(issue_cycle, deadline, name)
        if max_cycle is not None and next_cycle > max_cycle + 2:
            if horizon is None:
                raise PathCheckError(
                    f"context {ctx}: {name} at pc 0x{old_pc:04x} jumps beyond the "
                    f"checker's instruction bound"
                )
            # The next slot is beyond the requested horizon; clamp only the
            # traversal cycle so ints stay small while the instruction record
            # still carries the real deadline above.
            next_cycle = max_cycle + 2
        wait_deadline = deadline
    elif name == "WAITPIN":
        raise PathCheckError(
            f"context {ctx}: WAITPIN is input-dependent and outside the path-check fragment "
            f"at pc 0x{old_pc:04x}"
        )
    elif name == "NOP":
        pass
    elif name == "HALT":
        state.halted = True
    else:
        raise PathCheckError(f"unsupported instruction {name} at pc 0x{old_pc:04x}")

    record: dict[str, Any] = {
        "cycle": issue_cycle,
        "context": ctx,
        "pc": old_pc,
        "mnemonic": name,
    }
    if wait_deadline is not None:
        record["deadline"] = wait_deadline
    state.instructions.append(record)

    if state.pin_out != state.pin_changes[-1].pin_out or state.pin_dir != state.pin_changes[-1].pin_dir:
        state.pin_changes.append(PinChange(issue_cycle, state.pin_out, state.pin_dir))

    if branch_outcomes is not None:
        branch_states: list[_State] = []
        for target in branch_outcomes:
            clone = copy.deepcopy(state)
            clone.pc = target
            clone.cycle = next_cycle
            branch_states.append(clone)
        return branch_states

    state.pc = next_pc
    state.cycle = next_cycle
    if state.halted or state.stopped:
        # ISS advances the global cycle by one after the halting tick.
        state.cycle = issue_cycle + 1
    return [state]


def check_paths(
    source: str | Path,
    spec_path: str | Path,
    *,
    entry: str | int | None = None,
    context: int = 0,
    start_cycle: int | None = None,
    cycles: int | None = None,
    max_paths: int = 64,
    max_steps: int = 200_000,
) -> PathCheckResult:
    """Explore all supported paths from ``entry`` and check ``spec`` on each."""
    if context not in (0, 1):
        raise PathCheckError("context must be 0 or 1")
    if max_paths <= 0 or max_steps <= 0:
        raise PathCheckError("max_paths and max_steps must be positive")

    isa = default_isa()
    source_path = Path(source)
    program = assemble_file(source_path, isa)
    spec: TimingSpec = load_spec(spec_path)

    if entry is None:
        entry_pc = 0
    elif isinstance(entry, int):
        entry_pc = entry
    elif entry in program.symbols:
        entry_pc = program.symbols[entry]
    else:
        try:
            entry_pc = int(entry, 0)
        except ValueError as exc:
            raise PathCheckError(f"unknown entry label {entry!r}") from exc

    if start_cycle is None:
        start_cycle = context
    if start_cycle < 0 or start_cycle % 2 != context:
        raise PathCheckError(
            f"start cycle {start_cycle} does not match context {context}'s slot parity"
        )

    horizon = cycles
    if horizon is None and spec.scenario is not None:
        horizon = spec.scenario.cycles
    if horizon is not None and horizon <= 0:
        raise PathCheckError("cycles horizon must be positive")

    imem_size = int(isa.memory["instruction"].get("size_words", 1024))
    data_size = int(isa.memory["data"].get("size_bytes", 2048))
    if not 0 <= entry_pc < imem_size:
        raise PathCheckError(f"entry pc {entry_pc} is outside instruction memory")

    initial = _State(
        context=context,
        pc=entry_pc,
        cycle=start_cycle,
        regs=[0] * 16,
        mem=[0] * data_size,
        pin_changes=[PinChange(0, 0, 0)],
    )

    pending = [initial]
    finished: list[_State] = []
    steps = 0
    max_cycle = horizon if horizon is not None else start_cycle + max_steps * 2

    while pending:
        state = pending.pop()
        while True:
            if state.halted or state.stopped:
                finished.append(state)
                break
            if horizon is not None and state.cycle >= horizon:
                finished.append(state)
                break
            steps += 1
            if steps > max_steps:
                raise PathCheckError(
                    f"path exploration exceeded {max_steps} instruction steps; "
                    "program is likely an unbounded or dynamic loop outside the fragment"
                )
            next_states = _execute_instruction(
                state,
                program,
                isa,
                imem_size,
                data_size,
                max_cycle=max_cycle,
                horizon=horizon,
            )
            if len(next_states) > 1:
                if len(finished) + len(pending) + len(next_states) > max_paths:
                    raise PathCheckError(
                        f"path count exceeded max_paths={max_paths}; "
                        "reduce branching or raise --max-paths explicitly"
                    )
                pending.extend(next_states[1:])
            state = next_states[0]

    if not finished:
        raise PathCheckError("no path reached a halt, stop, or cycle horizon")
    if len(finished) > max_paths:
        raise PathCheckError(f"path count {len(finished)} exceeded max_paths={max_paths}")

    result = PathCheckResult(
        name=spec.name,
        source=str(source_path),
        entry=entry_pc,
        context=context,
        fragment=(
            "straight-line + direct calls/jumps + constant-counted loops + "
            "rejoining branches + concrete WAITABS/WAITREL"
        ),
    )

    for index, path in enumerate(finished):
        # Match ISS horizon convention: halt stops before the next tick, while a
        # horizon-terminated run has already observed all cycles below horizon.
        if path.halted or path.stopped:
            path_horizon = path.cycle
        elif horizon is not None:
            path_horizon = horizon
        else:  # pragma: no cover - only reachable if no horizon and not halted
            path_horizon = path.cycle
        edges = {
            signal_name: edges_from_changes(path.pin_changes, signal)
            for signal_name, signal in spec.signals.items()
        }
        checks = evaluate(
            spec,
            edges,
            horizon=path_horizon,
            mem_writes=path.mem_writes,
            instructions=path.instructions,
        )
        min_slack = min(
            (check.slack for check in checks if check.slack is not None),
            default=None,
        )
        result.paths.append(
            PathResult(
                index=index,
                cycles=path.cycle,
                halted=path.halted or path.stopped,
                passed=bool(checks) and all(check.passed for check in checks),
                min_slack=min_slack,
                checks=checks,
                instructions=path.instructions,
                mem_writes=path.mem_writes,
                pin_changes=path.pin_changes,
            )
        )
    return result
