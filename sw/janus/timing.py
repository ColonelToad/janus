"""Timing certificates for JANUS firmware.

The ISS records the raw output-pin state after every memory-mapped I/O write.
This module turns that trace into per-signal edges and checks them against a
small declarative timing spec (YAML).  The same checks can be applied to any
edge list, which is how the cocotb tests compare the certificate with the RTL
waveform.

Spec schema::

    name: uart_tx
    signals:
      tx: {pin: 8, idle: 1}
      scl: {pin: 16, open_drain: true}
    constraints:
      - {type: grid, signal: tx, period: 218, tolerance: 0, start: falling}
      - {type: frame, signal: tx, bits: 10, period: 218, frames: 7}
      - {type: period, signal: scl, polarity: rising, cycles: 62, tolerance: 0,
         skip_first: 1, boundary: {every: 9, cycles: 70, tolerance: 0}}
      - {type: pulse_width, signal: scl, level: 1, cycles: 30,
         first_cycles: 36, tolerance: 0, gate: {signal: cs, level: 0}}
      - {type: offset, from: {signal: cs, edge: falling},
         to: {signal: sclk, edge: rising}, cycles: 26, tolerance: 0}

All cycle counts are integer clock cycles.  ``tolerance`` is the allowed
absolute deviation from the nominal value; slack is ``tolerance - |error|``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from .assembler import assemble_file
from .isa import default_isa
from .iss import Machine, PinChange

CONSTRAINT_TYPES = {"grid", "period", "pulse_width", "offset", "frame"}


class TimingError(Exception):
    """Malformed timing spec or impossible certificate request."""


@dataclass(frozen=True)
class Edge:
    """A signal transition at a cycle boundary."""

    cycle: int
    level: int


@dataclass(frozen=True)
class SignalSpec:
    name: str
    pin: int
    open_drain: bool = False
    idle: int | None = None


@dataclass
class TimingSpec:
    name: str
    signals: dict[str, SignalSpec]
    constraints: list[dict[str, Any]]
    source: Path | None = None


@dataclass
class Check:
    label: str
    type: str
    signal: str
    passed: bool
    samples: int
    slack: int | None
    jitter: int
    max_error: int | None
    detail: str
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "type": self.type,
            "signal": self.signal,
            "passed": self.passed,
            "samples": self.samples,
            "slack": self.slack,
            "jitter": self.jitter,
            "max_error": self.max_error,
            "detail": self.detail,
            **self.extra,
        }


@dataclass
class Certificate:
    name: str
    program: str
    cycles: int
    halted: bool
    passed: bool
    min_slack: int | None
    checks: list[Check]
    signals: dict[str, list[Edge]]
    instructions: list[dict[str, Any]]
    spec: TimingSpec

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "program": self.program,
            "cycles": self.cycles,
            "halted": self.halted,
            "passed": self.passed,
            "min_slack": self.min_slack,
            "constraints": [check.to_dict() for check in self.checks],
            "signals": {
                name: [{"cycle": edge.cycle, "level": edge.level} for edge in edges]
                for name, edges in self.signals.items()
            },
            "instructions": self.instructions,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def to_markdown(self) -> str:
        lines: list[str] = []
        lines.append(f"# Timing certificate: {self.name}")
        lines.append("")
        lines.append(f"- Program: `{self.program}`")
        lines.append("- Reference model: JANUS cycle-accurate ISS")
        lines.append(f"- Simulated cycles: {self.cycles}")
        lines.append(f"- Halted: {'yes' if self.halted else 'no'}")
        lines.append(f"- Result: **{'PASS' if self.passed else 'FAIL'}**")
        slack = "n/a" if self.min_slack is None else f"{self.min_slack} cycles"
        lines.append(f"- Worst slack: {slack}")
        lines.append("")
        lines.append("## Constraints")
        lines.append("")
        lines.append("| Check | Type | Signal | Samples | Max error | Jitter | Slack | Result |")
        lines.append("|---|---|---|---:|---:|---:|---:|---|")
        for check in self.checks:
            max_error = "n/a" if check.max_error is None else str(check.max_error)
            check_slack = "n/a" if check.slack is None else str(check.slack)
            result = "PASS" if check.passed else "FAIL"
            lines.append(
                f"| {check.label} | {check.type} | {check.signal} | {check.samples} | "
                f"{max_error} | {check.jitter} | {check_slack} | {result} |"
            )
        lines.append("")
        lines.append("## Signal edges")
        for name, edges in self.signals.items():
            signal = self.spec.signals[name]
            open_drain = ", open-drain" if signal.open_drain else ""
            lines.append("")
            lines.append(f"### {name} (pin {signal.pin}{open_drain})")
            lines.append("")
            lines.append("| Cycle | Level |")
            lines.append("|---:|---:|")
            for edge in edges:
                lines.append(f"| {edge.cycle} | {edge.level} |")
        lines.append("")
        lines.append("## Instruction issue trace")
        lines.append("")
        lines.append("| Cycle | Context | PC | Instruction |")
        lines.append("|---:|---:|---|---|")
        for event in self.instructions:
            lines.append(
                f"| {event['cycle']} | {event['context']} | "
                f"0x{event['pc']:04x} | {event['mnemonic']} |"
            )
        lines.append("")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# spec loading
# ---------------------------------------------------------------------------


def _as_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TimingError(f"{what} must be an integer")
    return value


def load_spec(path: str | Path) -> TimingSpec:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TimingError(f"cannot read timing spec {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise TimingError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TimingError(f"{path}: top level must be a mapping")
    return parse_spec(data, source=path)


def parse_spec(data: dict[str, Any], *, source: Path | None = None) -> TimingSpec:
    name = data.get("name")
    if not isinstance(name, str) or not name:
        raise TimingError("timing spec needs a non-empty 'name'")
    raw_signals = data.get("signals")
    if not isinstance(raw_signals, dict) or not raw_signals:
        raise TimingError(f"{name}: 'signals' must be a non-empty mapping")
    signals: dict[str, SignalSpec] = {}
    for sig_name, raw in raw_signals.items():
        if not isinstance(sig_name, str) or not sig_name:
            raise TimingError(f"{name}: signal names must be strings")
        if not isinstance(raw, dict):
            raise TimingError(f"{name}: signal {sig_name!r} must be a mapping")
        pin = _as_int(raw.get("pin"), f"{name}.{sig_name}.pin")
        if not 8 <= pin <= 23:
            raise TimingError(f"{name}.{sig_name}.pin must be an output-capable pin 8..23")
        open_drain = bool(raw.get("open_drain", False))
        idle = raw.get("idle")
        if idle is not None:
            idle = _as_int(idle, f"{name}.{sig_name}.idle")
            if idle not in (0, 1):
                raise TimingError(f"{name}.{sig_name}.idle must be 0 or 1")
        signals[sig_name] = SignalSpec(
            name=sig_name, pin=pin, open_drain=open_drain, idle=idle
        )
    raw_constraints = data.get("constraints")
    if not isinstance(raw_constraints, list) or not raw_constraints:
        raise TimingError(f"{name}: 'constraints' must be a non-empty list")
    constraints: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_constraints):
        if not isinstance(raw, dict):
            raise TimingError(f"{name}: constraint {index} must be a mapping")
        kind = raw.get("type")
        if kind not in CONSTRAINT_TYPES:
            raise TimingError(
                f"{name}: constraint {index} has unknown type {kind!r}; "
                f"expected one of {sorted(CONSTRAINT_TYPES)}"
            )
        constraint = dict(raw)
        signal = constraint.get("signal")
        if signal is not None and signal not in signals:
            raise TimingError(f"{name}: constraint {index} references unknown signal {signal!r}")
        gate = constraint.get("gate")
        if gate is not None:
            if not isinstance(gate, dict) or gate.get("signal") not in signals:
                raise TimingError(f"{name}: constraint {index} has a bad gate")
            _as_int(gate.get("level"), f"{name}: constraint {index} gate level")
        if kind == "offset":
            for key in ("from", "to"):
                endpoint = constraint.get(key)
                if not isinstance(endpoint, dict) or endpoint.get("signal") not in signals:
                    raise TimingError(f"{name}: offset constraint {index} needs a valid {key!r}")
                if endpoint.get("edge") not in ("rising", "falling"):
                    raise TimingError(f"{name}: offset constraint {index} {key}.edge must be rising/falling")
        elif kind == "frame":
            if signal not in signals:
                raise TimingError(f"{name}: frame constraint {index} needs a signal")
        elif signal is None:
            raise TimingError(f"{name}: constraint {index} needs a signal")
        constraints.append(constraint)
    return TimingSpec(name=name, signals=signals, constraints=constraints, source=source)


# ---------------------------------------------------------------------------
# edge extraction
# ---------------------------------------------------------------------------


def line_level(pin_out: int, pin_dir: int, signal: SignalSpec) -> int:
    """Return the observable line level for a signal from raw pin state."""
    pin = signal.pin
    if 8 <= pin <= 15:
        return (pin_out >> pin) & 1
    if pin >= 16:
        if signal.open_drain:
            driven_low = ((pin_dir >> pin) & 1) and not ((pin_out >> pin) & 1)
            return 0 if driven_low else 1
        if (pin_dir >> pin) & 1:
            return (pin_out >> pin) & 1
        return 0
    return (pin_out >> pin) & 1


def initial_level(signal: SignalSpec) -> int:
    return line_level(0, 0, signal)


def edges_from_changes(
    changes: Iterable[PinChange], signal: SignalSpec, *, initial: int | None = None
) -> list[Edge]:
    """Derive transitions for one signal from raw ISS/RTL pin snapshots."""
    changes = list(changes)
    if changes:
        first = changes[0]
        prev = line_level(first.pin_out, first.pin_dir, signal)
        rest = changes[1:]
    else:
        prev = initial_level(signal) if initial is None else initial
        rest = []
    if initial is not None:
        prev = initial
    edges: list[Edge] = []
    for change in rest:
        level = line_level(change.pin_out, change.pin_dir, signal)
        if level != prev:
            edges.append(Edge(change.cycle, level))
            prev = level
    return edges


def extract_edges(machine: Machine, spec: TimingSpec) -> dict[str, list[Edge]]:
    return {
        name: edges_from_changes(machine.pin_changes, signal)
        for name, signal in spec.signals.items()
    }


# ---------------------------------------------------------------------------
# constraint evaluation
# ---------------------------------------------------------------------------


def _level_at(edges: list[Edge], initial: int, cycle: int) -> int:
    level = initial
    for edge in edges:
        if edge.cycle <= cycle:
            level = edge.level
        else:
            break
    return level


def _active_windows(
    edges: list[Edge], initial: int, active_level: int, horizon: int
) -> list[tuple[int, int]]:
    """Return half-open [start, end) intervals where a gate is active."""
    windows: list[tuple[int, int]] = []
    level = initial
    start: int | None = 0 if level == active_level else None
    for edge in edges:
        if edge.level == active_level and level != active_level:
            start = edge.cycle
        elif edge.level != active_level and level == active_level:
            if start is not None:
                windows.append((start, edge.cycle))
            start = None
        level = edge.level
    if level == active_level and start is not None:
        windows.append((start, horizon + 1))
    return windows


def _edge_level(name: str) -> int:
    if name == "rising":
        return 1
    if name == "falling":
        return 0
    raise TimingError(f"edge polarity must be 'rising' or 'falling', got {name!r}")


def _check_result(
    *,
    label: str,
    kind: str,
    signal: str,
    errors: list[int],
    tolerances: list[int],
    detail_ok: str,
    detail_fail: str,
    extra: dict[str, Any] | None = None,
) -> Check:
    if not errors:
        return Check(
            label=label,
            type=kind,
            signal=signal,
            passed=False,
            samples=0,
            slack=None,
            jitter=0,
            max_error=None,
            detail="no matching samples",
            extra=extra or {},
        )
    slack_values = [tol - abs(err) for err, tol in zip(errors, tolerances)]
    worst_slack = min(slack_values)
    max_error = max(errors, key=abs)
    jitter = max(errors) - min(errors)
    passed = worst_slack >= 0
    detail = detail_ok if passed else detail_fail
    return Check(
        label=label,
        type=kind,
        signal=signal,
        passed=passed,
        samples=len(errors),
        slack=worst_slack,
        jitter=jitter,
        max_error=max_error,
        detail=detail,
        extra=extra or {},
    )


def _eval_grid(constraint: dict[str, Any], edges: list[Edge], initial: int) -> Check:
    signal = constraint["signal"]
    period = _as_int(constraint.get("period"), "grid.period")
    tolerance = _as_int(constraint.get("tolerance", 0), "grid.tolerance")
    if period <= 0 or tolerance < 0:
        raise TimingError("grid requires period > 0 and tolerance >= 0")
    start_level = _edge_level(constraint.get("start", "falling"))
    anchor_index = next(
        (index for index, edge in enumerate(edges) if edge.level == start_level), None
    )
    label = constraint.get("label", f"grid {signal} every {period} cycles")
    if anchor_index is None:
        return _check_result(
            label=label,
            kind="grid",
            signal=signal,
            errors=[],
            tolerances=[],
            detail_ok="",
            detail_fail="",
        )
    anchor = edges[anchor_index].cycle
    errors: list[int] = []
    tolerances: list[int] = []
    violations: list[str] = []
    prev_cell: int | None = None
    for edge in edges[anchor_index:]:
        offset = edge.cycle - anchor
        cell = (offset + period // 2) // period
        error = offset - cell * period
        errors.append(error)
        tolerances.append(tolerance)
        if prev_cell is not None and cell <= prev_cell:
            violations.append(f"edge at {edge.cycle} shares bit cell {cell}")
        prev_cell = cell
    extra = {"anchor_cycle": anchor, "period": period, "tolerance": tolerance}
    result = _check_result(
        label=label,
        kind="grid",
        signal=signal,
        errors=errors,
        tolerances=tolerances,
        detail_ok="all edges lie on the cycle grid",
        detail_fail="edge off the cycle grid",
        extra=extra,
    )
    if violations:
        result.passed = False
        result.detail = "; ".join(violations)
    return result


def _eval_period(constraint: dict[str, Any], edges_by_signal: dict[str, list[Edge]], spec: TimingSpec, horizon: int) -> Check:
    signal = constraint["signal"]
    polarity = _edge_level(constraint.get("polarity", "rising"))
    cycles = _as_int(constraint.get("cycles"), "period.cycles")
    tolerance = _as_int(constraint.get("tolerance", 0), "period.tolerance")
    skip_first = _as_int(constraint.get("skip_first", 0), "period.skip_first")
    skip_last = _as_int(constraint.get("skip_last", 0), "period.skip_last")
    if cycles <= 0 or tolerance < 0 or skip_first < 0 or skip_last < 0:
        raise TimingError(
            "period requires cycles > 0, tolerance >= 0 and skip_first/skip_last >= 0"
        )
    edges = [edge for edge in edges_by_signal[signal] if edge.level == polarity]
    gate = constraint.get("gate")
    periods: list[int] = []
    if gate is not None:
        gate_signal = spec.signals[gate["signal"]]
        gate_edges = edges_by_signal[gate["signal"]]
        windows = _active_windows(
            gate_edges, initial_level(gate_signal), int(gate["level"]), horizon
        )
        for win_start, win_end in windows:
            in_window = [edge.cycle for edge in edges if win_start <= edge.cycle < win_end]
            periods.extend(in_window[i + 1] - in_window[i] for i in range(len(in_window) - 1))
    else:
        periods = [edges[i + 1].cycle - edges[i].cycle for i in range(len(edges) - 1)]
    end = len(periods) - skip_last if skip_last else len(periods)
    periods = periods[skip_first:end]
    boundary = constraint.get("boundary")
    errors: list[int] = []
    tolerances: list[int] = []
    if boundary is not None:
        every = _as_int(boundary.get("every"), "period.boundary.every")
        boundary_cycles = _as_int(boundary.get("cycles"), "period.boundary.cycles")
        boundary_tol = _as_int(
            boundary.get("tolerance", tolerance), "period.boundary.tolerance"
        )
        if every <= 0 or boundary_cycles <= 0 or boundary_tol < 0:
            raise TimingError("period.boundary requires positive every/cycles and tolerance >= 0")
    for index, actual in enumerate(periods):
        if boundary is not None and (index + 1) % every == 0:
            expected, tol = boundary_cycles, boundary_tol
        else:
            expected, tol = cycles, tolerance
        errors.append(actual - expected)
        tolerances.append(tol)
    label = constraint.get("label", f"period {signal} {cycles} cycles")
    extra = {
        "cycles": cycles,
        "tolerance": tolerance,
        "polarity": "rising" if polarity else "falling",
        "skip_first": skip_first,
        "skip_last": skip_last,
    }
    if boundary is not None:
        extra["boundary"] = boundary
    return _check_result(
        label=label,
        kind="period",
        signal=signal,
        errors=errors,
        tolerances=tolerances,
        detail_ok="periods match the timing spec",
        detail_fail="period outside tolerance",
        extra=extra,
    )


def _eval_pulse_width(constraint: dict[str, Any], edges_by_signal: dict[str, list[Edge]], spec: TimingSpec, horizon: int) -> Check:
    signal = constraint["signal"]
    raw_level = constraint.get("level", 1)
    if raw_level in ("high", 1):
        level = 1
    elif raw_level in ("low", 0):
        level = 0
    else:
        raise TimingError("pulse_width.level must be 0/1 or 'low'/'high'")
    cycles = _as_int(constraint.get("cycles"), "pulse_width.cycles")
    tolerance = _as_int(constraint.get("tolerance", 0), "pulse_width.tolerance")
    skip_first = _as_int(constraint.get("skip_first", 0), "pulse_width.skip_first")
    first_cycles = constraint.get("first_cycles")
    if first_cycles is not None:
        first_cycles = _as_int(first_cycles, "pulse_width.first_cycles")
    if cycles <= 0 or tolerance < 0 or skip_first < 0:
        raise TimingError("pulse_width requires cycles > 0, tolerance >= 0 and skip_first >= 0")
    edges = edges_by_signal[signal]
    pulses: list[tuple[int, int]] = []
    gate = constraint.get("gate")
    windows: list[tuple[int, int]] | None = None
    if gate is not None:
        gate_signal = spec.signals[gate["signal"]]
        windows = _active_windows(
            edges_by_signal[gate["signal"]], initial_level(gate_signal), int(gate["level"]), horizon
        )
    for index in range(len(edges) - 1):
        first, second = edges[index], edges[index + 1]
        if first.level != level or second.level != (1 - level):
            continue
        if windows is not None:
            if not any(start <= first.cycle and second.cycle <= end for start, end in windows):
                continue
        pulses.append((first.cycle, second.cycle - first.cycle))
    original_pulses = list(pulses)
    pulses = pulses[skip_first:]
    errors: list[int] = []
    tolerances: list[int] = []
    for index, (start_cycle, width) in enumerate(pulses):
        original_index = index + skip_first
        if first_cycles is not None and original_index == 0:
            expected = first_cycles
        else:
            expected = cycles
        errors.append(width - expected)
        tolerances.append(tolerance)
    label = constraint.get("label", f"pulse width {signal} level {level} {cycles} cycles")
    extra = {
        "cycles": cycles,
        "tolerance": tolerance,
        "level": level,
        "pulses": [start for start, _ in pulses],
    }
    if first_cycles is not None:
        extra["first_cycles"] = first_cycles
    return _check_result(
        label=label,
        kind="pulse_width",
        signal=signal,
        errors=errors,
        tolerances=tolerances,
        detail_ok="pulse widths match the timing spec",
        detail_fail="pulse width outside tolerance",
        extra=extra,
    )


def _eval_offset(constraint: dict[str, Any], edges_by_signal: dict[str, list[Edge]]) -> Check:
    source = constraint["from"]
    target = constraint["to"]
    source_signal = source["signal"]
    target_signal = target["signal"]
    source_level = _edge_level(source["edge"])
    target_level = _edge_level(target["edge"])
    cycles = _as_int(constraint.get("cycles"), "offset.cycles")
    tolerance = _as_int(constraint.get("tolerance", 0), "offset.tolerance")
    if cycles <= 0 or tolerance < 0:
        raise TimingError("offset requires cycles > 0 and tolerance >= 0")
    source_edges = [edge for edge in edges_by_signal[source_signal] if edge.level == source_level]
    target_edges = [edge for edge in edges_by_signal[target_signal] if edge.level == target_level]
    errors: list[int] = []
    tolerances: list[int] = []
    for edge in source_edges:
        match = next((other for other in target_edges if other.cycle > edge.cycle), None)
        if match is None:
            errors.append(10**9)
            tolerances.append(tolerance)
        else:
            errors.append(match.cycle - edge.cycle - cycles)
            tolerances.append(tolerance)
    label = constraint.get("label", f"offset {source_signal}->{target_signal} {cycles} cycles")
    extra = {"cycles": cycles, "tolerance": tolerance}
    return _check_result(
        label=label,
        kind="offset",
        signal=target_signal,
        errors=errors,
        tolerances=tolerances,
        detail_ok="offsets match the timing spec",
        detail_fail="offset outside tolerance",
        extra=extra,
    )


def _eval_frame(constraint: dict[str, Any], edges_by_signal: dict[str, list[Edge]], spec: TimingSpec) -> Check:
    signal_name = constraint["signal"]
    signal = spec.signals[signal_name]
    edges = edges_by_signal[signal_name]
    bits = _as_int(constraint.get("bits"), "frame.bits")
    period = _as_int(constraint.get("period"), "frame.period")
    tolerance = _as_int(constraint.get("tolerance", 0), "frame.tolerance")
    frames = _as_int(constraint.get("frames"), "frame.frames")
    frame_cycles = constraint.get("frame_cycles")
    if frame_cycles is None:
        frame_cycles = bits * period
    else:
        frame_cycles = _as_int(frame_cycles, "frame.frame_cycles")
    start_edge = constraint.get("start_edge", "falling")
    start_level = _edge_level(start_edge)
    if bits < 2 or period <= 0 or tolerance < 0 or frames <= 0 or frame_cycles <= 0:
        raise TimingError("frame requires bits >= 2, period > 0, frames > 0, frame_cycles > 0")
    start_edges = [edge for edge in edges if edge.level == start_level]
    label = constraint.get("label", f"frame {signal_name} {bits} bits x {frames}")
    if not start_edges:
        return _check_result(
            label=label,
            kind="frame",
            signal=signal_name,
            errors=[],
            tolerances=[],
            detail_ok="",
            detail_fail="",
        )
    anchor = start_edges[0].cycle
    errors: list[int] = []
    tolerances: list[int] = []
    violations: list[str] = []
    idle = signal.idle if signal.idle is not None else 1
    initial = initial_level(signal)
    for frame_index in range(frames):
        expected_start = anchor + frame_index * frame_cycles
        match = min(start_edges, key=lambda edge: abs(edge.cycle - expected_start))
        error = match.cycle - expected_start
        errors.append(error)
        tolerances.append(tolerance)
        if abs(error) > tolerance:
            violations.append(
                f"frame {frame_index} start at {match.cycle}, expected {expected_start}"
            )
            continue
        start_mid = expected_start + period // 2
        if _level_at(edges, initial, start_mid) != 1 - idle:
            violations.append(f"frame {frame_index} start bit not low at {start_mid}")
        stop_mid = expected_start + (bits - 1) * period + period // 2
        if _level_at(edges, initial, stop_mid) != idle:
            violations.append(f"frame {frame_index} stop bit not high at {stop_mid}")
    extra = {
        "anchor_cycle": anchor,
        "bits": bits,
        "period": period,
        "frames": frames,
        "frame_cycles": frame_cycles,
    }
    result = _check_result(
        label=label,
        kind="frame",
        signal=signal_name,
        errors=errors,
        tolerances=tolerances,
        detail_ok="start and stop bits match the frame grid",
        detail_fail="frame boundary outside tolerance",
        extra=extra,
    )
    if violations:
        result.passed = False
        result.detail = "; ".join(violations)
    return result


def evaluate(
    spec: TimingSpec, edges_by_signal: dict[str, list[Edge]], *, horizon: int | None = None
) -> list[Check]:
    """Evaluate all constraints in ``spec`` against extracted edges."""
    max_cycle = 0
    for edges in edges_by_signal.values():
        if edges:
            max_cycle = max(max_cycle, edges[-1].cycle)
    horizon = max_cycle if horizon is None else horizon
    checks: list[Check] = []
    for constraint in spec.constraints:
        kind = constraint["type"]
        if kind == "grid":
            signal = constraint["signal"]
            checks.append(
                _eval_grid(constraint, edges_by_signal[signal], initial_level(spec.signals[signal]))
            )
        elif kind == "period":
            checks.append(_eval_period(constraint, edges_by_signal, spec, horizon))
        elif kind == "pulse_width":
            checks.append(_eval_pulse_width(constraint, edges_by_signal, spec, horizon))
        elif kind == "offset":
            checks.append(_eval_offset(constraint, edges_by_signal))
        elif kind == "frame":
            checks.append(_eval_frame(constraint, edges_by_signal, spec))
        else:  # pragma: no cover - parse_spec validates
            raise TimingError(f"unknown constraint type {kind!r}")
    return checks


# ---------------------------------------------------------------------------
# certificate construction
# ---------------------------------------------------------------------------


def certify_machine(
    machine: Machine,
    spec: TimingSpec,
    *,
    program: str = "<asm>",
    cycles: int | None = None,
    entry0: int = 0,
    entry1: int | None = None,
) -> Certificate:
    machine.run(cycles)
    edges = extract_edges(machine, spec)
    checks = evaluate(spec, edges, horizon=machine.cycle)
    min_slack = min((check.slack for check in checks if check.slack is not None), default=None)
    passed = bool(checks) and all(check.passed for check in checks)
    instructions = [
        {
            "cycle": event.cycle,
            "context": event.context,
            "pc": event.pc,
            "mnemonic": event.mnemonic,
        }
        for event in machine.trace
    ]
    return Certificate(
        name=spec.name,
        program=program,
        cycles=machine.cycle,
        halted=machine.all_halted(),
        passed=passed,
        min_slack=min_slack,
        checks=checks,
        signals=edges,
        instructions=instructions,
        spec=spec,
    )


def certify_file(
    source: str | Path,
    spec_path: str | Path,
    *,
    cycles: int | None = None,
    entry0: str | int | None = None,
    entry1: str | int | None = None,
) -> Certificate:
    isa = default_isa()
    source_path = Path(source)
    program = assemble_file(source_path, isa)
    spec = load_spec(spec_path)

    def resolve_entry(value: str | int | None, default: int | None) -> int | None:
        if value is None:
            return default
        if isinstance(value, int):
            return value
        if value in program.symbols:
            return program.symbols[value]
        try:
            return int(value, 0)
        except ValueError as exc:
            raise TimingError(f"unknown entry label {value!r}") from exc

    entry0_value = resolve_entry(entry0, 0)
    assert entry0_value is not None
    entry1_value = resolve_entry(entry1, None)
    machine = Machine(
        isa,
        program,
        entry0=entry0_value,
        entry1=entry1_value,
    )
    return certify_machine(
        machine,
        spec,
        program=str(source_path),
        cycles=cycles,
    )
