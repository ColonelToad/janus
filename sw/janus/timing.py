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
      - {type: write_cadence, address: 0x100, stride: 4, count: 8,
         cycles: 10, tolerance: 0, context: 1}
      - {type: write_cadence, address: 0x100, stride: 4, count: 8,
         cycles: 10, tolerance: 0,
         contexts: [1, 1, 1, 1, 0, 0, 0, 0],
         offsets: [0, 10, 20, 30, 41, 51, 61, 71]}

An optional ``scenario`` block fixes the entry points, cycle horizon and
explicit input-pin changes for a finite-scenario certificate.  A
``write_cadence`` constraint checks ordered data-memory stores at
``address + stride*i``.  ``context`` asserts one context for every store;
``contexts`` instead gives a per-store context sequence.  ``offsets`` gives
explicit nominal store offsets from the first store (first 0, strictly
increasing); when omitted the offsets are ``i * cycles``.

All cycle counts are integer clock cycles.  ``tolerance`` is the allowed
absolute deviation from the nominal value; slack is ``tolerance - |error|``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from .assembler import assemble_file
from .isa import default_isa
from .iss import INPUT_MASK, Machine, PinChange

CONSTRAINT_TYPES = {
    "grid",
    "period",
    "pulse_width",
    "offset",
    "frame",
    "write_cadence",
    "wait_deadline",
}
CERTIFICATE_FORMAT = "janus-certificate/v4"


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


@dataclass(frozen=True)
class InputChange:
    cycle: int
    value: int


@dataclass(frozen=True)
class ScenarioSpec:
    entry0: str | int | None
    entry1: str | int | None
    cycles: int
    inputs: tuple[InputChange, ...] = ()


@dataclass(frozen=True)
class MemWriteEvent:
    cycle: int
    context: int
    pc: int
    address: int
    size: int
    value: int

    def to_dict(self) -> dict[str, int]:
        return {
            "cycle": self.cycle,
            "context": self.context,
            "pc": self.pc,
            "address": self.address,
            "size": self.size,
            "value": self.value,
        }


@dataclass
class TimingSpec:
    name: str
    signals: dict[str, SignalSpec]
    constraints: list[dict[str, Any]]
    source: Path | None = None
    scenario: ScenarioSpec | None = None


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
    format: str = CERTIFICATE_FORMAT
    isa_version: str = ""
    image_sha256: str = ""
    contract_sha256: str = ""
    scenario: dict[str, Any] | None = None
    scenario_sha256: str = ""
    mem_writes: list[MemWriteEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        contract = spec_to_dict(self.spec)
        payload: dict[str, Any] = {
            "format": self.format,
            "name": self.name,
            "program": self.program,
            "isa_version": self.isa_version,
            "image_sha256": self.image_sha256,
            "contract_sha256": self.contract_sha256,
            "contract": contract,
        }
        if self.scenario is not None:
            payload["scenario_sha256"] = self.scenario_sha256
        witness: dict[str, Any] = {
            "cycles": self.cycles,
            "halted": self.halted,
            "signals": {
                name: [
                    {"cycle": edge.cycle, "level": edge.level}
                    for edge in edges
                ]
                for name, edges in self.signals.items()
            },
            "instructions": self.instructions,
            "mem_writes": [write.to_dict() for write in self.mem_writes],
        }
        if self.scenario is not None:
            witness["scenario"] = copy.deepcopy(self.scenario)
        payload["witness"] = witness
        payload.update(
            {
                "passed": self.passed,
                "min_slack": self.min_slack,
                "checks": [check.to_dict() for check in self.checks],
            }
        )
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def to_markdown(self) -> str:
        lines: list[str] = []
        lines.append(f"# Timing certificate: {self.name}")
        lines.append("")
        lines.append(f"- Format: `{self.format}`")
        lines.append(f"- Program: `{self.program}`")
        if self.isa_version:
            lines.append(f"- ISA: JANUS v{self.isa_version}")
        if self.image_sha256:
            lines.append(f"- Image SHA-256: `{self.image_sha256}`")
        if self.contract_sha256:
            lines.append(f"- Contract SHA-256: `{self.contract_sha256}`")
        if self.scenario_sha256:
            lines.append(f"- Scenario SHA-256: `{self.scenario_sha256}`")
        lines.append("- Reference model: JANUS cycle-accurate ISS")
        lines.append(f"- Simulated cycles: {self.cycles}")
        lines.append(f"- Halted: {'yes' if self.halted else 'no'}")
        lines.append(f"- Result: **{'PASS' if self.passed else 'FAIL'}**")
        slack = "n/a" if self.min_slack is None else f"{self.min_slack} cycles"
        lines.append(f"- Worst slack: {slack}")
        if self.scenario is not None:
            lines.append("")
            lines.append("## Scenario")
            lines.append("")
            lines.append(f"- Entry 0: {self.scenario['entry0']}")
            entry1 = self.scenario["entry1"]
            lines.append(f"- Entry 1: {'none' if entry1 is None else entry1}")
            lines.append(f"- Horizon: {self.scenario['cycles']} cycles")
            lines.append("")
            lines.append("| Input cycle | Value |")
            lines.append("|---:|---:|")
            for change in self.scenario["inputs"]:
                lines.append(f"| {change['cycle']} | 0x{change['value']:08x} |")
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
        lines.append("## Data-memory writes")
        lines.append("")
        if self.mem_writes:
            lines.append("| Cycle | Context | PC | Address | Size | Value |")
            lines.append("|---:|---:|---|---:|---:|---:|")
            for write in self.mem_writes:
                lines.append(
                    f"| {write.cycle} | {write.context} | 0x{write.pc:04x} | "
                    f"0x{write.address:04x} | {write.size} | 0x{write.value:08x} |"
                )
        else:
            lines.append("No data-memory stores recorded.")
        lines.append("")
        lines.append("## Verification")
        lines.append("")
        lines.append(
            "Verify this JSON certificate without rerunning the ISS:\n"
            "`python -m janus timing --verify certificate.json "
            "--source program.s --quiet`. "
            "The checker re-evaluates the embedded contract against the embedded "
            "witness, validates scenario/input and data-memory-write records, "
            "rejects stored verdicts or witness records that disagree, and (with "
            "`--source`) binds the certificate to the assembled image digest. This is "
            "finite-trace evidence, not a formal proof."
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


def parse_scenario(raw: Any, name: str) -> ScenarioSpec:
    if not isinstance(raw, dict):
        raise TimingError(f"{name}: 'scenario' must be a mapping")
    unknown = set(raw) - {"entry0", "entry1", "cycles", "inputs"}
    if unknown:
        raise TimingError(f"{name}: scenario has unknown field(s) {sorted(unknown)}")
    cycles = _as_int(raw.get("cycles"), f"{name}.scenario.cycles")
    if cycles <= 0:
        raise TimingError(f"{name}: scenario.cycles must be positive")
    entry0 = raw.get("entry0", 0)
    entry1 = raw.get("entry1")
    for field_name, value in (("entry0", entry0), ("entry1", entry1)):
        if field_name == "entry1" and value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise TimingError(
                f"{name}: scenario.{field_name} must be a label or non-negative address"
            )
        if isinstance(value, int) and value < 0:
            raise TimingError(
                f"{name}: scenario.{field_name} must be a label or non-negative address"
            )
        if isinstance(value, str) and not value:
            raise TimingError(f"{name}: scenario.{field_name} label must be non-empty")
    raw_inputs = raw.get("inputs", [])
    if not isinstance(raw_inputs, list):
        raise TimingError(f"{name}: scenario.inputs must be a list")
    inputs: list[InputChange] = []
    previous_cycle = -1
    for index, item in enumerate(raw_inputs):
        if not isinstance(item, dict):
            raise TimingError(f"{name}: scenario input {index} must be a mapping")
        if set(item) != {"cycle", "value"}:
            raise TimingError(
                f"{name}: scenario input {index} must contain exactly 'cycle' and 'value'"
            )
        cycle = _as_int(item["cycle"], f"{name}.scenario.inputs[{index}].cycle")
        value = _as_int(item["value"], f"{name}.scenario.inputs[{index}].value")
        if cycle < 0 or cycle >= cycles:
            raise TimingError(
                f"{name}: scenario input {index} cycle {cycle} is outside 0..{cycles - 1}"
            )
        if cycle <= previous_cycle:
            raise TimingError(f"{name}: scenario input cycles must be strictly increasing")
        if value < 0 or value > 0xFFFFFFFF or (value & ~INPUT_MASK) != 0:
            raise TimingError(
                f"{name}: scenario input {index} value {value:#x} uses bits outside INPUT_MASK"
            )
        inputs.append(InputChange(cycle=cycle, value=value))
        previous_cycle = cycle
    return ScenarioSpec(
        entry0=entry0, entry1=entry1, cycles=cycles, inputs=tuple(inputs)
    )


def _parse_write_cadence(constraint: dict[str, Any], where: str) -> dict[str, Any]:
    address = _as_int(constraint.get("address"), f"{where} address")
    stride = _as_int(constraint.get("stride"), f"{where} stride")
    count = _as_int(constraint.get("count"), f"{where} count")
    cycles = _as_int(constraint.get("cycles"), f"{where} cycles")
    tolerance = _as_int(constraint.get("tolerance", 0), f"{where} tolerance")
    if address < 0:
        raise TimingError(f"{where} address must be non-negative")
    if stride <= 0:
        raise TimingError(f"{where} stride must be positive")
    if count < 2:
        raise TimingError(f"{where} count must be at least 2")
    if cycles <= 0:
        raise TimingError(f"{where} cycles must be positive")
    if tolerance < 0:
        raise TimingError(f"{where} tolerance must be non-negative")

    has_context = "context" in constraint
    has_contexts = "contexts" in constraint
    if has_context and has_contexts:
        raise TimingError(f"{where} cannot specify both context and contexts")
    if has_contexts:
        raw_contexts = constraint["contexts"]
        if not isinstance(raw_contexts, list):
            raise TimingError(f"{where} contexts must be a list")
        if len(raw_contexts) != count:
            raise TimingError(f"{where} contexts must contain exactly {count} entries")
        contexts: list[int] = []
        for index, item in enumerate(raw_contexts):
            value = _as_int(item, f"{where} contexts[{index}]")
            if value < 0:
                raise TimingError(f"{where} contexts[{index}] must be non-negative")
            contexts.append(value)
        scalar_context: int | None = None
    else:
        scalar_context = _as_int(constraint.get("context"), f"{where} context")
        if scalar_context < 0:
            raise TimingError(f"{where} context must be non-negative")
        contexts = [scalar_context] * count

    explicit_offsets = "offsets" in constraint
    if explicit_offsets:
        raw_offsets = constraint["offsets"]
        if not isinstance(raw_offsets, list):
            raise TimingError(f"{where} offsets must be a list")
        if len(raw_offsets) != count:
            raise TimingError(f"{where} offsets must contain exactly {count} entries")
        offsets: list[int] = []
        previous: int | None = None
        for index, item in enumerate(raw_offsets):
            value = _as_int(item, f"{where} offsets[{index}]")
            if index == 0 and value != 0:
                raise TimingError(f"{where} offsets[0] must be 0")
            if previous is not None and value <= previous:
                raise TimingError(f"{where} offsets must be strictly increasing")
            offsets.append(value)
            previous = value
    else:
        offsets = [index * cycles for index in range(count)]

    return {
        "address": address,
        "stride": stride,
        "count": count,
        "cycles": cycles,
        "tolerance": tolerance,
        "contexts": contexts,
        "offsets": offsets,
        "scalar_context": scalar_context,
        "explicit_offsets": explicit_offsets,
    }


def _validate_write_cadence(constraint: dict[str, Any], where: str) -> None:
    _parse_write_cadence(constraint, where)


def _parse_wait_deadline(constraint: dict[str, Any], where: str) -> dict[str, Any]:
    mnemonic = constraint.get("mnemonic", "WAITABS")
    if mnemonic not in ("WAITABS", "WAITREL", "WAITPIN"):
        raise TimingError(f"{where} mnemonic must be WAITABS, WAITREL or WAITPIN")
    parity = constraint.get("parity", "even")
    if parity not in ("even", "odd"):
        raise TimingError(f"{where} parity must be 'even' or 'odd'")
    raw_contexts = constraint.get("contexts")
    contexts: list[int] | None = None
    if raw_contexts is not None:
        if not isinstance(raw_contexts, list) or not raw_contexts:
            raise TimingError(f"{where} contexts must be a non-empty list")
        contexts = []
        for index, item in enumerate(raw_contexts):
            value = _as_int(item, f"{where} contexts[{index}]")
            if value < 0:
                raise TimingError(f"{where} contexts[{index}] must be non-negative")
            if value in contexts:
                raise TimingError(f"{where} contexts must be unique")
            contexts.append(value)
    same_deadline = constraint.get("same_deadline", False)
    if not isinstance(same_deadline, bool):
        raise TimingError(f"{where} same_deadline must be a boolean")
    return {
        "mnemonic": mnemonic,
        "parity": parity,
        "contexts": contexts,
        "same_deadline": same_deadline,
    }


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
        elif kind == "write_cadence":
            _validate_write_cadence(constraint, f"{name}: constraint {index}")
        elif kind == "wait_deadline":
            _parse_wait_deadline(constraint, f"{name}: constraint {index}")
        elif signal is None:
            raise TimingError(f"{name}: constraint {index} needs a signal")
        constraints.append(constraint)
    raw_scenario = data.get("scenario")
    scenario = parse_scenario(raw_scenario, name) if raw_scenario is not None else None
    return TimingSpec(
        name=name,
        signals=signals,
        constraints=constraints,
        source=source,
        scenario=scenario,
    )


def spec_to_dict(spec: TimingSpec) -> dict[str, Any]:
    """Return the canonical, JSON-serializable contract for a timing spec."""
    signals: dict[str, Any] = {}
    for name, signal in spec.signals.items():
        entry: dict[str, Any] = {"pin": signal.pin}
        if signal.open_drain:
            entry["open_drain"] = True
        if signal.idle is not None:
            entry["idle"] = signal.idle
        signals[name] = entry
    return {
        "name": spec.name,
        "signals": signals,
        "constraints": copy.deepcopy(spec.constraints),
    }


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _contract_sha256(contract: dict[str, Any]) -> str:
    return _sha256_hex(_canonical_json(contract).encode("utf-8"))


def _scenario_sha256(scenario: dict[str, Any]) -> str:
    return _sha256_hex(_canonical_json(scenario).encode("utf-8"))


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


def _eval_write_cadence(
    constraint: dict[str, Any], mem_writes: list[MemWriteEvent] | None
) -> Check:
    fields = _parse_write_cadence(constraint, "write_cadence")
    address = fields["address"]
    stride = fields["stride"]
    count = fields["count"]
    cycles = fields["cycles"]
    tolerance = fields["tolerance"]
    contexts = fields["contexts"]
    offsets = fields["offsets"]
    expected_addresses = [address + index * stride for index in range(count)]
    expected_set = set(expected_addresses)
    relevant = [
        write for write in (mem_writes or []) if write.address in expected_set
    ]
    label = constraint.get(
        "label", f"write cadence dmem[{address:#x}] x {count} every {cycles} cycles"
    )
    extra: dict[str, Any] = {
        "address": address,
        "stride": stride,
        "count": count,
        "cycles": cycles,
        "tolerance": tolerance,
    }
    if fields["scalar_context"] is not None:
        extra["context"] = fields["scalar_context"]
    else:
        extra["contexts"] = list(contexts)
    if fields["explicit_offsets"]:
        extra["offsets"] = list(offsets)
    violations: list[str] = []
    by_address: dict[int, list[MemWriteEvent]] = {
        expected: [] for expected in expected_addresses
    }
    for write in relevant:
        by_address[write.address].append(write)
    sequence: list[MemWriteEvent] = []
    for index, expected in enumerate(expected_addresses):
        matches = by_address[expected]
        if not matches:
            violations.append(f"missing store at {expected:#x}")
        elif len(matches) > 1:
            violations.append(f"duplicate stores at {expected:#x}")
        else:
            write = matches[0]
            sequence.append(write)
            if write.context != contexts[index]:
                violations.append(
                    f"store at {write.address:#x} cycle {write.cycle} in context "
                    f"{write.context}, expected context {contexts[index]}"
                )
    sequence_complete = len(sequence) == count
    if sequence_complete:
        for index in range(count - 1):
            if sequence[index].cycle >= sequence[index + 1].cycle:
                violations.append("stores are not in strictly increasing cycle order")
                break
    store_cycles = [write.cycle for write in sequence] if sequence_complete else []
    extra["store_cycles"] = store_cycles
    if violations:
        return Check(
            label=label,
            type="write_cadence",
            signal="dmem",
            passed=False,
            samples=len(sequence),
            slack=None,
            jitter=0,
            max_error=None,
            detail="; ".join(violations),
            extra=extra,
        )
    anchor = sequence[0].cycle
    errors = [
        (write.cycle - anchor) - offsets[index]
        for index, write in enumerate(sequence)
    ]
    tolerances = [tolerance] * count
    return _check_result(
        label=label,
        kind="write_cadence",
        signal="dmem",
        errors=errors,
        tolerances=tolerances,
        detail_ok="stores follow the declared cadence",
        detail_fail="store cadence outside tolerance",
        extra=extra,
    )


def _eval_wait_deadline(
    constraint: dict[str, Any], instructions: list[dict[str, Any]] | None
) -> Check:
    fields = _parse_wait_deadline(constraint, "wait_deadline")
    mnemonic = fields["mnemonic"]
    parity = fields["parity"]
    contexts = fields["contexts"]
    same_deadline = fields["same_deadline"]
    label = constraint.get(
        "label", f"{mnemonic} deadline parity {parity}"
    )
    extra: dict[str, Any] = {
        "mnemonic": mnemonic,
        "parity": parity,
        "same_deadline": same_deadline,
    }
    if contexts is not None:
        extra["contexts"] = list(contexts)
    matching = [
        instruction
        for instruction in (instructions or [])
        if instruction.get("mnemonic") == mnemonic
        and (contexts is None or instruction.get("context") in contexts)
    ]
    violations: list[str] = []
    selected: list[tuple[int, int, int]] = []
    for instruction in matching:
        cycle = instruction["cycle"]
        context = instruction["context"]
        deadline = instruction.get("deadline")
        if deadline is None:
            violations.append(
                f"{mnemonic} at cycle {cycle} in context {context} has no recorded deadline"
            )
            continue
        expected_bit = 0 if parity == "even" else 1
        if deadline & 1 != expected_bit:
            violations.append(
                f"{mnemonic} at cycle {cycle} in context {context} has "
                f"{'odd' if deadline & 1 else 'even'} deadline {deadline}"
            )
        selected.append((cycle, context, deadline))
    if contexts is not None:
        present = {context for _, context, _ in selected}
        for context in contexts:
            if context not in present:
                violations.append(f"no {mnemonic} recorded for context {context}")
    if not selected:
        violations.append(f"no {mnemonic} instructions recorded")
    if same_deadline and selected:
        deadlines = sorted({deadline for _, _, deadline in selected})
        if len(deadlines) > 1:
            violations.append(
                "deadlines are not equal: " + ", ".join(str(value) for value in deadlines)
            )
    extra["deadlines"] = [deadline for _, _, deadline in selected]
    extra["deadline_cycles"] = [cycle for cycle, _, _ in selected]
    if violations:
        return Check(
            label=label,
            type="wait_deadline",
            signal="trace",
            passed=False,
            samples=len(selected),
            slack=None,
            jitter=0,
            max_error=None,
            detail="; ".join(violations),
            extra=extra,
        )
    return Check(
        label=label,
        type="wait_deadline",
        signal="trace",
        passed=True,
        samples=len(selected),
        slack=0,
        jitter=0,
        max_error=0,
        detail=f"all {mnemonic} deadlines have {parity} parity",
        extra=extra,
    )


def evaluate(
    spec: TimingSpec,
    edges_by_signal: dict[str, list[Edge]],
    *,
    horizon: int | None = None,
    mem_writes: list[MemWriteEvent] | None = None,
    instructions: list[dict[str, Any]] | None = None,
) -> list[Check]:
    """Evaluate all constraints in ``spec`` against extracted edges and writes."""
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
        elif kind == "write_cadence":
            checks.append(_eval_write_cadence(constraint, mem_writes))
        elif kind == "wait_deadline":
            checks.append(_eval_wait_deadline(constraint, instructions))
        else:  # pragma: no cover - parse_spec validates
            raise TimingError(f"unknown constraint type {kind!r}")
    return checks


# ---------------------------------------------------------------------------
# certificate construction
# ---------------------------------------------------------------------------


def _run_scenario(machine: Machine, scenario: dict[str, Any]) -> None:
    inputs = scenario["inputs"]
    index = 0
    while machine.cycle < scenario["cycles"] and not machine.stopped:
        if index < len(inputs) and inputs[index]["cycle"] == machine.cycle:
            machine.set_pin_in(inputs[index]["value"])
            index += 1
        machine.tick()


def _extract_mem_writes(machine: Machine) -> list[MemWriteEvent]:
    writes: list[MemWriteEvent] = []
    for event in machine.trace:
        for write in event.mem_writes:
            if write.address + write.size <= machine.data_size:
                writes.append(
                    MemWriteEvent(
                        cycle=event.cycle,
                        context=event.context,
                        pc=event.pc,
                        address=write.address,
                        size=write.size,
                        value=write.value,
                    )
                )
    return writes


def _extract_instructions(machine: Machine) -> list[dict[str, Any]]:
    instructions: list[dict[str, Any]] = []
    for event in machine.trace:
        record: dict[str, Any] = {
            "cycle": event.cycle,
            "context": event.context,
            "pc": event.pc,
            "mnemonic": event.mnemonic,
        }
        if event.wait_deadline is not None:
            record["deadline"] = event.wait_deadline
        instructions.append(record)
    return instructions


def certify_machine(
    machine: Machine,
    spec: TimingSpec,
    *,
    program: str = "<asm>",
    cycles: int | None = None,
    entry0: int = 0,
    entry1: int | None = None,
    isa_version: str = "",
    image_sha256: str = "",
    scenario: dict[str, Any] | None = None,
) -> Certificate:
    if scenario is not None:
        _run_scenario(machine, scenario)
    else:
        machine.run(cycles)
    edges = extract_edges(machine, spec)
    mem_writes = _extract_mem_writes(machine)
    instructions = _extract_instructions(machine)
    checks = evaluate(
        spec,
        edges,
        horizon=machine.cycle,
        mem_writes=mem_writes,
        instructions=instructions,
    )
    min_slack = min((check.slack for check in checks if check.slack is not None), default=None)
    passed = bool(checks) and all(check.passed for check in checks)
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
        isa_version=isa_version,
        image_sha256=image_sha256,
        contract_sha256=_contract_sha256(spec_to_dict(spec)),
        scenario=copy.deepcopy(scenario) if scenario is not None else None,
        scenario_sha256=(
            _scenario_sha256(scenario) if scenario is not None else ""
        ),
        mem_writes=mem_writes,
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

    if spec.scenario is not None:
        scenario_entry0 = resolve_entry(spec.scenario.entry0, 0)
        assert scenario_entry0 is not None
        scenario_entry1 = resolve_entry(spec.scenario.entry1, None)
        if entry0 is not None:
            given0 = resolve_entry(entry0, None)
            if given0 != scenario_entry0:
                raise TimingError("scenario entry0 conflicts with the explicit entry0")
        if entry1 is not None:
            given1 = resolve_entry(entry1, None)
            if given1 != scenario_entry1:
                raise TimingError("scenario entry1 conflicts with the explicit entry1")
        if cycles is not None and cycles != spec.scenario.cycles:
            raise TimingError("scenario cycles conflict with the explicit cycles")
        scenario = {
            "entry0": scenario_entry0,
            "entry1": scenario_entry1,
            "cycles": spec.scenario.cycles,
            "inputs": [
                {"cycle": change.cycle, "value": change.value}
                for change in spec.scenario.inputs
            ],
        }
        machine = Machine(
            isa,
            program,
            entry0=scenario_entry0,
            entry1=scenario_entry1,
        )
        return certify_machine(
            machine,
            spec,
            program=str(source_path),
            isa_version=isa.version,
            image_sha256=_sha256_hex(program.to_bytes()),
            scenario=scenario,
        )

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
        isa_version=isa.version,
        image_sha256=_sha256_hex(program.to_bytes()),
    )


# ---------------------------------------------------------------------------
# certificate verification
# ---------------------------------------------------------------------------
#
# Verification does not rerun the ISS. It trusts only the embedded contract
# and witness, re-evaluates every constraint from the witness edge lists, and
# rejects any certificate whose stored verdicts disagree with the recomputed
# ones. If a source file is supplied, the assembled image digest must also
# match. This is a finite-trace check, not a formal proof.


def _verify_edges(
    spec: TimingSpec, raw_signals: Any, cycles: int
) -> dict[str, list[Edge]]:
    if not isinstance(raw_signals, dict):
        raise TimingError("certificate witness signals must be a mapping")
    expected = set(spec.signals)
    actual = set(raw_signals)
    if actual != expected:
        raise TimingError(
            "certificate witness signals do not match the contract: "
            f"expected {sorted(expected)}, got {sorted(actual)}"
        )
    edges_by_signal: dict[str, list[Edge]] = {}
    for name in spec.signals:
        raw_edges = raw_signals[name]
        if not isinstance(raw_edges, list):
            raise TimingError(f"certificate witness signal {name!r} must be a list")
        edges: list[Edge] = []
        previous_cycle: int | None = None
        previous_level: int | None = None
        for index, raw in enumerate(raw_edges):
            if not isinstance(raw, dict):
                raise TimingError(f"certificate edge {name}[{index}] must be a mapping")
            cycle = _as_int(raw.get("cycle"), f"certificate edge {name}[{index}].cycle")
            level = _as_int(raw.get("level"), f"certificate edge {name}[{index}].level")
            if level not in (0, 1):
                raise TimingError(f"certificate edge {name}[{index}].level must be 0 or 1")
            if cycle < 0 or cycle > cycles:
                raise TimingError(
                    f"certificate edge {name}[{index}] cycle {cycle} is outside 0..{cycles}"
                )
            if previous_cycle is not None and cycle <= previous_cycle:
                raise TimingError(
                    f"certificate edges for {name} are not strictly increasing in cycle"
                )
            if previous_level is not None and level == previous_level:
                raise TimingError(
                    f"certificate edges for {name} do not alternate levels"
                )
            edges.append(Edge(cycle, level))
            previous_cycle = cycle
            previous_level = level
        edges_by_signal[name] = edges
    return edges_by_signal


def _verify_instructions(raw_instructions: Any, cycles: int) -> list[dict[str, Any]]:
    if not isinstance(raw_instructions, list):
        raise TimingError("certificate witness instructions must be a list")
    instructions: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_instructions):
        if not isinstance(raw, dict):
            raise TimingError(f"certificate instruction {index} must be a mapping")
        cycle = _as_int(raw.get("cycle"), f"certificate instruction {index}.cycle")
        context = _as_int(raw.get("context"), f"certificate instruction {index}.context")
        pc = _as_int(raw.get("pc"), f"certificate instruction {index}.pc")
        mnemonic = raw.get("mnemonic")
        if not isinstance(mnemonic, str):
            raise TimingError(f"certificate instruction {index}.mnemonic must be a string")
        if cycle < 0 or cycle > cycles or context < 0 or pc < 0:
            raise TimingError(f"certificate instruction {index} has an invalid cycle/context/PC")
        record: dict[str, Any] = {
            "cycle": cycle,
            "context": context,
            "pc": pc,
            "mnemonic": mnemonic,
        }
        if "deadline" in raw:
            if mnemonic not in ("WAITABS", "WAITREL", "WAITPIN"):
                raise TimingError(
                    f"certificate instruction {index} records a deadline on non-wait {mnemonic}"
                )
            deadline = _as_int(
                raw["deadline"], f"certificate instruction {index}.deadline"
            )
            if deadline < 0 or deadline > 0xFFFFFFFF:
                raise TimingError(
                    f"certificate instruction {index}.deadline must be a 32-bit unsigned value"
                )
            record["deadline"] = deadline
        instructions.append(record)
    return instructions


def _verify_scenario(
    raw: Any, witness_cycles: int, *, imem_words: int
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise TimingError("certificate witness scenario must be a mapping")
    if set(raw) != {"entry0", "entry1", "cycles", "inputs"}:
        raise TimingError(
            "certificate witness scenario must contain exactly entry0, entry1, cycles and inputs"
        )
    entry0 = _as_int(raw["entry0"], "certificate scenario.entry0")
    entry1_raw = raw["entry1"]
    entry1 = (
        None
        if entry1_raw is None
        else _as_int(entry1_raw, "certificate scenario.entry1")
    )
    cycles = _as_int(raw["cycles"], "certificate scenario.cycles")
    if entry0 < 0 or entry0 >= imem_words:
        raise TimingError("certificate scenario.entry0 is outside instruction memory")
    if entry1 is not None and (entry1 < 0 or entry1 >= imem_words):
        raise TimingError("certificate scenario.entry1 is outside instruction memory")
    if cycles <= 0:
        raise TimingError("certificate scenario.cycles must be positive")
    if witness_cycles > cycles:
        raise TimingError("certificate witness cycles exceed the scenario horizon")
    raw_inputs = raw["inputs"]
    if not isinstance(raw_inputs, list):
        raise TimingError("certificate scenario inputs must be a list")
    inputs: list[dict[str, int]] = []
    previous_cycle = -1
    for index, item in enumerate(raw_inputs):
        if not isinstance(item, dict):
            raise TimingError(f"certificate scenario input {index} must be a mapping")
        if set(item) != {"cycle", "value"}:
            raise TimingError(
                f"certificate scenario input {index} must contain exactly cycle and value"
            )
        cycle = _as_int(item["cycle"], f"certificate scenario input {index}.cycle")
        value = _as_int(item["value"], f"certificate scenario input {index}.value")
        if cycle < 0 or cycle >= cycles:
            raise TimingError(
                f"certificate scenario input {index} cycle {cycle} is outside 0..{cycles - 1}"
            )
        if cycle <= previous_cycle:
            raise TimingError("certificate scenario input cycles must be strictly increasing")
        if value < 0 or value > 0xFFFFFFFF or (value & ~INPUT_MASK) != 0:
            raise TimingError(
                f"certificate scenario input {index} value {value:#x} uses bits outside INPUT_MASK"
            )
        inputs.append({"cycle": cycle, "value": value})
        previous_cycle = cycle
    return {
        "entry0": entry0,
        "entry1": entry1,
        "cycles": cycles,
        "inputs": inputs,
    }


def _verify_mem_writes(
    raw_writes: Any,
    cycles: int,
    instructions: list[dict[str, Any]],
    *,
    data_size: int,
    context_count: int,
    imem_words: int,
) -> list[MemWriteEvent]:
    if not isinstance(raw_writes, list):
        raise TimingError("certificate witness mem_writes must be a list")
    by_cycle = {event["cycle"]: event for event in instructions}
    writes: list[MemWriteEvent] = []
    previous_cycle = -1
    for index, raw in enumerate(raw_writes):
        if not isinstance(raw, dict):
            raise TimingError(f"certificate mem_write {index} must be a mapping")
        if set(raw) != {"cycle", "context", "pc", "address", "size", "value"}:
            raise TimingError(
                f"certificate mem_write {index} must contain exactly "
                "cycle, context, pc, address, size and value"
            )
        cycle = _as_int(raw["cycle"], f"certificate mem_write {index}.cycle")
        context = _as_int(raw["context"], f"certificate mem_write {index}.context")
        pc = _as_int(raw["pc"], f"certificate mem_write {index}.pc")
        address = _as_int(raw["address"], f"certificate mem_write {index}.address")
        size = _as_int(raw["size"], f"certificate mem_write {index}.size")
        value = _as_int(raw["value"], f"certificate mem_write {index}.value")
        if cycle < 0 or cycle > cycles:
            raise TimingError(
                f"certificate mem_write {index} cycle {cycle} is outside 0..{cycles}"
            )
        if cycle <= previous_cycle:
            raise TimingError("certificate mem_writes are not strictly increasing in cycle")
        if context < 0 or context >= context_count:
            raise TimingError(
                f"certificate mem_write {index} context {context} is invalid"
            )
        if pc < 0 or pc >= imem_words:
            raise TimingError(
                f"certificate mem_write {index} pc {pc} is outside instruction memory"
            )
        if size not in (1, 2, 4):
            raise TimingError(f"certificate mem_write {index} size must be 1, 2 or 4")
        if address < 0 or address % size != 0 or address + size > data_size:
            raise TimingError(
                f"certificate mem_write {index} address {address:#x} is not an aligned "
                f"{size}-byte data-memory range"
            )
        if value < 0 or value >= (1 << (size * 8)):
            raise TimingError(
                f"certificate mem_write {index} value {value:#x} does not fit size {size}"
            )
        event = by_cycle.get(cycle)
        if (
            event is None
            or event["context"] != context
            or event["pc"] != pc
            or event["mnemonic"] not in ("SB", "SH", "SW")
        ):
            raise TimingError(
                f"certificate mem_write {index} does not match a store instruction "
                f"at cycle {cycle}"
            )
        expected_size = {"SB": 1, "SH": 2, "SW": 4}[event["mnemonic"]]
        if size != expected_size:
            raise TimingError(
                f"certificate mem_write {index} size {size} does not match "
                f"{event['mnemonic']} at cycle {cycle}"
            )
        writes.append(
            MemWriteEvent(
                cycle=cycle,
                context=context,
                pc=pc,
                address=address,
                size=size,
                value=value,
            )
        )
        previous_cycle = cycle
    return writes


def verify_certificate_dict(
    payload: Any,
    *,
    source: str | Path | None = None,
) -> Certificate:
    """Verify a certificate mapping from its contract and witness."""
    if not isinstance(payload, dict):
        raise TimingError("certificate must be a JSON object")
    if payload.get("format") != CERTIFICATE_FORMAT:
        raise TimingError(
            f"unsupported certificate format {payload.get('format')!r}; "
            f"expected {CERTIFICATE_FORMAT!r}"
        )
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise TimingError("certificate name must be a non-empty string")
    program = payload.get("program")
    if not isinstance(program, str):
        raise TimingError("certificate program must be a string")
    isa_version = payload.get("isa_version")
    isa = default_isa()
    if not isinstance(isa_version, str) or not isa_version:
        raise TimingError("certificate is missing its ISA version")
    if isa_version != isa.version:
        raise TimingError(
            f"certificate ISA version {isa_version!r} does not match tool ISA {isa.version!r}"
        )
    image_sha256 = payload.get("image_sha256")
    if (
        not isinstance(image_sha256, str)
        or len(image_sha256) != 64
        or any(ch not in "0123456789abcdef" for ch in image_sha256)
    ):
        raise TimingError("certificate image_sha256 must be a lowercase SHA-256 hex digest")

    contract = payload.get("contract")
    if not isinstance(contract, dict):
        raise TimingError("certificate is missing its embedded contract")
    spec = parse_spec(contract)
    canonical_contract = spec_to_dict(spec)
    if contract != canonical_contract:
        raise TimingError("certificate contract is not in canonical form")
    contract_sha256 = payload.get("contract_sha256")
    expected_contract_sha = _contract_sha256(canonical_contract)
    if contract_sha256 != expected_contract_sha:
        raise TimingError("certificate contract digest does not match the embedded contract")
    if name != spec.name:
        raise TimingError("certificate name does not match the embedded contract")

    if source is not None:
        program_obj = assemble_file(Path(source), isa)
        source_digest = _sha256_hex(program_obj.to_bytes())
        if source_digest != image_sha256:
            raise TimingError(
                f"source image digest {source_digest} does not match certificate {image_sha256}"
            )

    witness = payload.get("witness")
    if not isinstance(witness, dict):
        raise TimingError("certificate is missing its witness")
    cycles = _as_int(witness.get("cycles"), "certificate witness cycles")
    if cycles < 0:
        raise TimingError("certificate witness cycles must be non-negative")
    halted = witness.get("halted")
    if not isinstance(halted, bool):
        raise TimingError("certificate witness halted must be a boolean")
    edges_by_signal = _verify_edges(spec, witness.get("signals"), cycles)
    instructions = _verify_instructions(witness.get("instructions"), cycles)
    imem_words = int(isa.memory.get("instruction", {}).get("size_words", 512))
    stored_scenario_sha = payload.get("scenario_sha256")
    scenario: dict[str, Any] | None = None
    scenario_sha256 = ""
    if "scenario" in witness or stored_scenario_sha is not None:
        if "scenario" not in witness:
            raise TimingError("certificate has scenario_sha256 but no witness scenario")
        if (
            not isinstance(stored_scenario_sha, str)
            or len(stored_scenario_sha) != 64
            or any(ch not in "0123456789abcdef" for ch in stored_scenario_sha)
        ):
            raise TimingError(
                "certificate scenario_sha256 must be a lowercase SHA-256 hex digest"
            )
        scenario = _verify_scenario(
            witness["scenario"], cycles, imem_words=imem_words
        )
        expected_scenario_sha = _scenario_sha256(scenario)
        if stored_scenario_sha != expected_scenario_sha:
            raise TimingError(
                "certificate scenario digest does not match the witness scenario"
            )
        scenario_sha256 = expected_scenario_sha
    if scenario is None and any(
        constraint["type"] == "write_cadence" for constraint in spec.constraints
    ):
        raise TimingError(
            "certificate with a write_cadence constraint requires an embedded scenario"
        )
    data_size = int(isa.memory.get("data", {}).get("size_bytes", 2048))
    mem_writes = _verify_mem_writes(
        witness.get("mem_writes"),
        cycles,
        instructions,
        data_size=data_size,
        context_count=isa.context_count,
        imem_words=imem_words,
    )

    checks = evaluate(
        spec,
        edges_by_signal,
        horizon=cycles,
        mem_writes=mem_writes,
        instructions=instructions,
    )
    min_slack = min((check.slack for check in checks if check.slack is not None), default=None)
    passed = bool(checks) and all(check.passed for check in checks)

    stated_checks = payload.get("checks")
    if not isinstance(stated_checks, list):
        raise TimingError("certificate checks must be a list")
    if stated_checks != [check.to_dict() for check in checks]:
        raise TimingError("certificate checks do not match the embedded contract and witness")
    if payload.get("passed") is not passed:
        raise TimingError("certificate pass/fail verdict does not match its checks")
    stated_slack = payload.get("min_slack")
    if stated_slack != min_slack:
        raise TimingError("certificate worst slack does not match its checks")

    return Certificate(
        name=name,
        program=program,
        cycles=cycles,
        halted=halted,
        passed=passed,
        min_slack=min_slack,
        checks=checks,
        signals=edges_by_signal,
        instructions=instructions,
        spec=spec,
        isa_version=isa_version,
        image_sha256=image_sha256,
        contract_sha256=expected_contract_sha,
        scenario=scenario,
        scenario_sha256=scenario_sha256,
        mem_writes=mem_writes,
    )


def _replay_first_difference(kind: str, expected: Any, actual: Any) -> str:
    """Describe where two replay witnesses first differ."""
    if isinstance(expected, list) and isinstance(actual, list):
        for index, (left, right) in enumerate(zip(expected, actual)):
            if left != right:
                return (
                    f"replay mismatch: {kind}[{index}] is {left!r} in the "
                    f"certificate but {right!r} on replay"
                )
        return (
            f"replay mismatch: {kind} has {len(expected)} entries in the "
            f"certificate but {len(actual)} on replay"
        )
    return (
        f"replay mismatch: {kind} is {expected!r} in the certificate "
        f"but {actual!r} on replay"
    )


def replay_certificate_dict(
    payload: Any,
    *,
    source: str | Path,
) -> Certificate:
    """Verify a certificate and rerun its source image and scenario on the ISS.

    This goes beyond :func:`verify_certificate_dict`: instead of trusting the
    embedded edge, instruction and data-memory-write witness, it reassembles
    ``source`` and reruns the scenario (or, for a scenario-free certificate,
    the recorded cycle horizon from the default entry points) and requires the
    regenerated witness to match the certificate exactly. Mismatch raises
    ``TimingError``. The returned certificate is the source-bound, verified
    certificate; its recomputed claims are unchanged because the witness
    matched.
    """
    certificate = verify_certificate_dict(payload, source=source)
    isa = default_isa()
    program = assemble_file(Path(source), isa)
    source_digest = _sha256_hex(program.to_bytes())
    if source_digest != certificate.image_sha256:
        raise TimingError(
            f"source image digest {source_digest} does not match certificate "
            f"{certificate.image_sha256}"
        )
    scenario = certificate.scenario
    if scenario is not None:
        machine = Machine(
            isa,
            program,
            entry0=scenario["entry0"],
            entry1=scenario["entry1"],
        )
        _run_scenario(machine, scenario)
    else:
        machine = Machine(isa, program, entry0=0, entry1=None)
        machine.run(certificate.cycles)

    if machine.cycle != certificate.cycles:
        raise TimingError(
            f"replay mismatch: certificate ran to cycle {certificate.cycles} "
            f"but replay stopped at {machine.cycle}"
        )
    if machine.all_halted() != certificate.halted:
        raise TimingError(
            "replay mismatch: halted is "
            f"{certificate.halted} in the certificate but "
            f"{machine.all_halted()} on replay"
        )

    edges = extract_edges(machine, certificate.spec)
    for name in certificate.spec.signals:
        expected_edges = certificate.signals[name]
        actual_edges = edges[name]
        if expected_edges != actual_edges:
            expected = [{"cycle": edge.cycle, "level": edge.level} for edge in expected_edges]
            actual = [{"cycle": edge.cycle, "level": edge.level} for edge in actual_edges]
            raise TimingError(
                f"replay mismatch: signal {name!r} edges differ; "
                + _replay_first_difference("edge", expected, actual)
            )

    instructions = _extract_instructions(machine)
    if instructions != certificate.instructions:
        raise TimingError(
            _replay_first_difference(
                "instruction", certificate.instructions, instructions
            )
        )

    mem_writes = _extract_mem_writes(machine)
    replay_writes = [write.to_dict() for write in mem_writes]
    certificate_writes = [write.to_dict() for write in certificate.mem_writes]
    if replay_writes != certificate_writes:
        raise TimingError(
            _replay_first_difference(
                "mem_write", certificate_writes, replay_writes
            )
        )
    return certificate


def verify_certificate_file(
    path: str | Path, *, source: str | Path | None = None
) -> Certificate:
    """Load and verify a JSON certificate, optionally binding it to a source."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TimingError(f"cannot read certificate {path}: {exc}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TimingError(f"invalid JSON certificate {path}: {exc}") from exc
    return verify_certificate_dict(payload, source=source)


def replay_certificate_file(
    path: str | Path, *, source: str | Path
) -> Certificate:
    """Load a JSON certificate, verify it, and rerun its witness on the ISS."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TimingError(f"cannot read certificate {path}: {exc}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TimingError(f"invalid JSON certificate {path}: {exc}") from exc
    return replay_certificate_dict(payload, source=source)
