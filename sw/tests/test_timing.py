import copy
import json
import yaml
from pathlib import Path

import pytest

from janus.__main__ import main
from janus.assembler import assemble_file
from janus.isa import default_isa
from janus.iss import Machine
from janus.timing import (
    Edge,
    MemWriteEvent,
    TimingError,
    _run_scenario,
    _sha256_hex,
    certify_file,
    certify_machine,
    evaluate,
    parse_spec,
    replay_certificate_dict,
    replay_certificate_file,
    spec_to_dict,
    verify_certificate_dict,
    verify_certificate_file,
)

REPO = Path(__file__).resolve().parents[2]


def _check(kind, edges, *, signal="sig", **extra):
    spec = parse_spec(
        {
            "name": "synthetic",
            "signals": {signal: {"pin": 8, "idle": 1}},
            "constraints": [{"type": kind, "signal": signal, **extra}],
        }
    )
    checks = evaluate(spec, {signal: edges})
    assert len(checks) == 1
    return checks[0]


def test_grid_exact_and_off_by_one():
    edges = [Edge(5, 0), Edge(15, 1), Edge(25, 0), Edge(35, 1)]
    check = _check("grid", edges, period=10, tolerance=0, start="falling")
    assert check.passed and check.slack == 0 and check.samples == 4
    assert check.jitter == 0

    bad = _check("grid", edges + [Edge(46, 0)], period=10, tolerance=0, start="falling")
    assert not bad.passed
    assert bad.max_error == 1
    assert bad.slack == -1


def test_grid_tolerance_boundary():
    edges = [Edge(0, 0), Edge(11, 1), Edge(20, 0)]
    at_boundary = _check("grid", edges, period=10, tolerance=1, start="falling")
    assert at_boundary.passed and at_boundary.slack == 0
    outside = _check("grid", edges, period=10, tolerance=0, start="falling")
    assert not outside.passed and outside.slack == -1


def test_period_skip_first_and_last():
    # Rising edges at 0, 20, 30, 40 give periods 20, 10, 10.
    edges = [
        Edge(0, 1),
        Edge(10, 0),
        Edge(20, 1),
        Edge(25, 0),
        Edge(30, 1),
        Edge(35, 0),
        Edge(40, 1),
    ]
    skipped = _check(
        "period",
        edges,
        polarity="rising",
        cycles=10,
        tolerance=0,
        skip_first=1,
    )
    assert skipped.passed and skipped.samples == 2
    skipped_last = _check(
        "period",
        edges,
        polarity="rising",
        cycles=10,
        tolerance=0,
        skip_first=1,
        skip_last=1,
    )
    assert skipped_last.passed and skipped_last.samples == 1
    not_skipped = _check("period", edges, polarity="rising", cycles=10, tolerance=0)
    assert not not_skipped.passed and not_skipped.max_error == 10


def test_period_boundary_cycles():
    # Rising edges at 0, 10 and 22 give periods 10 and 12.
    edges = [
        Edge(0, 1),
        Edge(5, 0),
        Edge(10, 1),
        Edge(16, 0),
        Edge(22, 1),
    ]
    good = _check(
        "period",
        edges,
        polarity="rising",
        cycles=10,
        tolerance=0,
        boundary={"every": 2, "cycles": 12, "tolerance": 0},
    )
    assert good.passed and good.samples == 2 and good.slack == 0

    bad = _check(
        "period",
        edges,
        polarity="rising",
        cycles=10,
        tolerance=0,
        boundary={"every": 2, "cycles": 11, "tolerance": 0},
    )
    assert not bad.passed and bad.max_error == 1


def test_pulse_width_first_cycles_and_tolerance():
    edges = [Edge(0, 1), Edge(14, 0), Edge(26, 1), Edge(38, 0)]
    check = _check("pulse_width", edges, level=1, cycles=12, first_cycles=14, tolerance=0)
    assert check.passed and check.samples == 2

    bad = _check("pulse_width", edges, level=1, cycles=12, first_cycles=13, tolerance=0)
    assert not bad.passed and bad.max_error == 1


def test_offset_and_gate():
    spec = parse_spec(
        {
            "name": "synthetic",
            "signals": {
                "cs": {"pin": 11, "idle": 1},
                "sclk": {"pin": 9, "idle": 0},
            },
            "constraints": [
                {
                    "type": "offset",
                    "from": {"signal": "cs", "edge": "falling"},
                    "to": {"signal": "sclk", "edge": "rising"},
                    "cycles": 26,
                    "tolerance": 0,
                },
                {
                    "type": "pulse_width",
                    "signal": "sclk",
                    "level": 1,
                    "cycles": 12,
                    "tolerance": 0,
                    "gate": {"signal": "cs", "level": 0},
                },
            ],
        }
    )
    edges = {
        "cs": [Edge(4, 0), Edge(60, 1)],
        "sclk": [Edge(30, 1), Edge(42, 0)],
    }
    checks = evaluate(spec, edges)
    assert all(check.passed for check in checks)
    assert checks[0].samples == 1 and checks[1].samples == 1

    edges["sclk"] = [Edge(31, 1), Edge(43, 0)]
    checks = evaluate(spec, edges)
    assert not checks[0].passed and checks[0].max_error == 1
    # The high pulse is still 12 cycles; only the offset broke.
    assert checks[1].passed


def test_spec_validation_rejects_bad_input():
    with pytest.raises(TimingError, match="unknown signal"):
        parse_spec(
            {
                "name": "bad",
                "signals": {"sig": {"pin": 8}},
                "constraints": [{"type": "grid", "signal": "other", "period": 4}],
            }
        )
    with pytest.raises(TimingError, match="unknown type"):
        parse_spec(
            {
                "name": "bad",
                "signals": {"sig": {"pin": 8}},
                "constraints": [{"type": "wat", "signal": "sig"}],
            }
        )
    with pytest.raises(TimingError, match="output-capable"):
        parse_spec(
            {
                "name": "bad",
                "signals": {"sig": {"pin": 1}},
                "constraints": [{"type": "grid", "signal": "sig", "period": 4}],
            }
        )


@pytest.mark.parametrize("name", ["uart_tx", "spi_tx", "i2c_write"])
def test_real_program_certificates_pass(name):
    source = REPO / "programs" / f"{name}.s"
    spec = REPO / "programs" / f"{name}.timing.yaml"
    certificate = certify_file(source, spec)
    assert certificate.halted
    assert certificate.passed, [
        (check.label, check.max_error, check.detail)
        for check in certificate.checks
        if not check.passed
    ]
    assert certificate.min_slack == 0
    assert all(check.samples > 0 for check in certificate.checks)
    assert certificate.signals
    payload = json.loads(certificate.to_json())
    assert payload["format"] == "janus-certificate/v4"
    assert payload["name"] == name
    assert payload["passed"] is True
    assert payload["contract"]["name"] == name
    assert payload["contract_sha256"] == certificate.contract_sha256
    assert payload["image_sha256"] == certificate.image_sha256
    assert len(payload["checks"]) == len(certificate.checks)
    assert payload["witness"]["cycles"] == certificate.cycles
    assert "mem_writes" in payload["witness"]
    assert "scenario" not in payload["witness"]
    assert "scenario_sha256" not in payload
    markdown = certificate.to_markdown()
    assert "Result: **PASS**" in markdown
    assert "## Signal edges" in markdown
    assert "## Data-memory writes" in markdown
    assert "## Verification" in markdown


def test_i2c_timing_meets_fast_mode_minima():
    """I2C edges meet 25 MHz Fast-mode timing minima (not just nominal values)."""
    source = REPO / "programs" / "i2c_write.s"
    spec = REPO / "programs" / "i2c_write.timing.yaml"
    certificate = certify_file(source, spec)
    scl = certificate.signals["scl"]
    sda = certificate.signals["sda"]

    rises = [edge.cycle for edge in scl if edge.level == 1]
    falls = [edge.cycle for edge in scl if edge.level == 0]
    # 25 MHz Fast-mode limits: tLOW >= 1.3 us (32.5 cycles), tHIGH >= 0.6 us
    # (15 cycles), period >= 2.5 us (62.5 cycles), tBUF >= 1.3 us (32.5 cycles).
    for index in range(len(rises) - 1):
        if rises[index] >= falls[0] and falls[index] < rises[index + 1]:
            assert rises[index + 1] - falls[index] >= 33
    for index in range(len(falls)):
        matching = [r for r in rises if r > falls[index]]
        if matching:
            assert matching[0] - falls[index] >= 33
    for index in range(len(falls)):
        preceding = [r for r in rises if r < falls[index]]
        if preceding:
            assert falls[index] - preceding[-1] >= 15
    assert min(rises[i + 1] - rises[i] for i in range(len(rises) - 1)) >= 63
    # START setup/hold and STOP setup are at least 0.6 us = 15 cycles.
    start_fall = next(edge.cycle for edge in sda if edge.level == 0)
    start_rise_scl = [r for r in rises if r < start_fall][-1]
    start_fall_scl = [f for f in falls if f > start_fall][0]
    assert start_fall - start_rise_scl >= 15
    assert start_fall_scl - start_fall >= 15
    stop_rise = next(edge.cycle for edge in reversed(sda) if edge.level == 1)
    stop_rise_scl = [r for r in rises if r < stop_rise][-1]
    assert stop_rise - stop_rise_scl >= 15
    # Bus-free time after STOP: the program waits at least 33 cycles after STOP.
    assert certificate.cycles - stop_rise >= 33


def test_certificate_verifies_without_source_and_with_source(tmp_path, capsys):
    source = REPO / "programs" / "uart_tx.s"
    spec = REPO / "programs" / "uart_tx.timing.yaml"
    certificate = certify_file(source, spec)
    path = tmp_path / "uart_tx.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")

    # Self-contained check: no ISS run, no source file needed.
    self_contained = verify_certificate_file(path)
    assert self_contained.to_json() == certificate.to_json()
    # Source binding: assembled image digest must match.
    verified = verify_certificate_file(path, source=source)
    assert verified.passed and verified.min_slack == 0
    assert verified.contract_sha256 == certificate.contract_sha256
    assert verified.image_sha256 == certificate.image_sha256

    assert main(
        ["timing", "--verify", str(path), "--source", str(source), "--quiet"]
    ) == 0
    out = capsys.readouterr().out
    assert "uart_tx: VERIFIED PASS" in out
    assert "min slack 0" in out


def test_verifier_rejects_tampering_and_wrong_source(tmp_path, capsys):
    source = REPO / "programs" / "uart_tx.s"
    spec = REPO / "programs" / "uart_tx.timing.yaml"
    base = json.loads(certify_file(source, spec).to_json())

    # Changing a witness edge invalidates the stored check results.
    tampered = copy.deepcopy(base)
    tampered["witness"]["signals"]["tx"][1]["cycle"] += 1
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)
    bad_path = tmp_path / "tampered.cert.json"
    bad_path.write_text(json.dumps(tampered), encoding="utf-8")
    assert main(
        ["timing", "--verify", str(bad_path), "--source", str(source), "--quiet"]
    ) == 1
    assert "checks do not match" in capsys.readouterr().err

    # Non-alternating edges are rejected structurally.
    tampered = copy.deepcopy(base)
    tampered["witness"]["signals"]["tx"][1]["level"] = tampered["witness"]["signals"]["tx"][0]["level"]
    with pytest.raises(TimingError, match="alternate levels"):
        verify_certificate_dict(tampered)

    # A stored verdict or per-check result cannot simply be edited.
    tampered = copy.deepcopy(base)
    tampered["passed"] = False
    with pytest.raises(TimingError, match="pass/fail verdict"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["checks"][0]["slack"] = 99
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)

    # Changing the contract without updating its digest is caught.
    tampered = copy.deepcopy(base)
    tampered["contract"]["constraints"][0]["period"] = 999
    with pytest.raises(TimingError, match="contract digest"):
        verify_certificate_dict(tampered)

    # The image digest binds a certificate to the assembled source.
    tampered = copy.deepcopy(base)
    tampered["image_sha256"] = "0" * 64
    with pytest.raises(TimingError, match="source image digest"):
        verify_certificate_dict(tampered, source=source)
    path = tmp_path / "uart_tx.cert.json"
    path.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(TimingError, match="source image digest"):
        verify_certificate_file(path, source=REPO / "programs" / "spi_tx.s")

    # Wrong certificate format is rejected.
    tampered = copy.deepcopy(base)
    tampered["format"] = "janus-certificate/v1"
    with pytest.raises(TimingError, match="unsupported certificate format"):
        verify_certificate_dict(tampered)


def test_certificate_is_deterministic():
    source = REPO / "programs" / "uart_tx.s"
    spec = REPO / "programs" / "uart_tx.timing.yaml"
    first = certify_file(source, spec)
    second = certify_file(source, spec)
    assert first.to_json() == second.to_json()


def _cadence_spec(**overrides):
    constraint = {
        "type": "write_cadence",
        "address": 0x100,
        "stride": 4,
        "count": 3,
        "cycles": 10,
        "tolerance": 0,
        "context": 1,
    }
    if "contexts" in overrides and "context" not in overrides:
        constraint.pop("context")
    constraint.update(overrides)
    return parse_spec(
        {
            "name": "cadence",
            "signals": {"tx": {"pin": 8, "idle": 1}},
            "constraints": [constraint],
        }
    )


def _cadence_writes(cycles, *, address=0x100, stride=4, context=1):
    if isinstance(context, (list, tuple)):
        contexts = list(context)
    else:
        contexts = [context] * len(cycles)
    return [
        MemWriteEvent(
            cycle=cycle,
            context=contexts[index],
            pc=0x20,
            address=address + index * stride,
            size=4,
            value=index,
        )
        for index, cycle in enumerate(cycles)
    ]


def test_write_cadence_passes_tolerance_and_ignores_other_addresses():
    spec = _cadence_spec()
    writes = _cadence_writes([5, 15, 25])
    check = evaluate(spec, {"tx": []}, mem_writes=writes)[0]
    assert check.passed and check.slack == 0 and check.samples == 3
    assert check.max_error == 0 and check.jitter == 0
    assert check.extra["store_cycles"] == [5, 15, 25]

    # Other data-memory addresses are outside this constraint.
    unrelated = writes + [
        MemWriteEvent(cycle=17, context=0, pc=0x30, address=0x200, size=4, value=9)
    ]
    assert evaluate(spec, {"tx": []}, mem_writes=unrelated)[0].passed

    # Error is measured from the first store, so drift accumulates.
    drifted = _cadence_writes([5, 16, 28])
    check = evaluate(_cadence_spec(tolerance=2), {"tx": []}, mem_writes=drifted)[0]
    assert not check.passed and check.max_error == 3 and check.slack == -1
    check = evaluate(_cadence_spec(tolerance=3), {"tx": []}, mem_writes=drifted)[0]
    assert check.passed and check.max_error == 3 and check.slack == 0


def test_write_cadence_structural_failures():
    spec = _cadence_spec()
    writes = _cadence_writes([5, 15, 25])

    missing = evaluate(spec, {"tx": []}, mem_writes=writes[:-1])[0]
    assert not missing.passed and "missing store at 0x108" in missing.detail
    assert missing.slack is None and missing.samples == 2

    duplicate = evaluate(spec, {"tx": []}, mem_writes=writes + [writes[1]])[0]
    assert not duplicate.passed and "duplicate stores at 0x104" in duplicate.detail

    wrong_context = _cadence_writes([5, 15, 25])
    wrong_context[1] = MemWriteEvent(
        cycle=15, context=0, pc=0x20, address=0x104, size=4, value=1
    )
    check = evaluate(spec, {"tx": []}, mem_writes=wrong_context)[0]
    assert not check.passed and "expected context 1" in check.detail

    out_of_order = _cadence_writes([25, 15, 5])
    check = evaluate(spec, {"tx": []}, mem_writes=out_of_order)[0]
    assert not check.passed and "strictly increasing cycle order" in check.detail

    no_writes = evaluate(spec, {"tx": []}, mem_writes=None)[0]
    assert not no_writes.passed and no_writes.samples == 0


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"address": -4}, "address"),
        ({"stride": 0}, "stride"),
        ({"count": 1}, "count"),
        ({"cycles": 0}, "cycles"),
        ({"tolerance": -1}, "tolerance"),
        ({"context": -1}, "context"),
    ],
)
def test_write_cadence_spec_validation(override, message):
    with pytest.raises(TimingError, match=message):
        _cadence_spec(**override)


def test_scenario_spec_parsing_and_validation():
    def spec_with(scenario):
        return parse_spec(
            {
                "name": "scenario",
                "scenario": scenario,
                "signals": {"tx": {"pin": 8, "idle": 1}},
                "constraints": [
                    {
                        "type": "write_cadence",
                        "address": 0x100,
                        "stride": 4,
                        "count": 2,
                        "cycles": 10,
                        "tolerance": 0,
                        "context": 1,
                    }
                ],
            }
        )

    good = spec_with(
        {
            "entry0": "ctx0",
            "entry1": "ctx1",
            "cycles": 100,
            "inputs": [
                {"cycle": 0, "value": 0x01},
                {"cycle": 50, "value": 0x05},
            ],
        }
    )
    assert good.scenario is not None
    assert good.scenario.cycles == 100
    assert [change.cycle for change in good.scenario.inputs] == [0, 50]
    assert "scenario" not in spec_to_dict(good)

    bad_cases = [
        ({"cycles": 0}, "cycles must be positive"),
        ({"unknown": 1}, "unknown field"),
        ({"entry0": True}, "label or non-negative address"),
        ({"inputs": "bad"}, "scenario.inputs must be a list"),
        (
            {
                "inputs": [
                    {"cycle": 50, "value": 1},
                    {"cycle": 50, "value": 2},
                ]
            },
            "strictly increasing",
        ),
        ({"inputs": [{"cycle": 100, "value": 1}]}, "outside"),
        ({"inputs": [{"cycle": 0, "value": 0x100}]}, "INPUT_MASK"),
        ({"inputs": [{"cycle": 0, "value": 1, "extra": 2}]}, "exactly"),
    ]
    for overrides, message in bad_cases:
        scenario = {
            "entry0": "ctx0",
            "entry1": "ctx1",
            "cycles": 100,
            "inputs": [{"cycle": 0, "value": 1}],
        }
        scenario.update(overrides)
        with pytest.raises(TimingError, match=message):
            spec_with(scenario)


def test_workbench_role_certificate_passes_and_verifies(tmp_path, capsys):
    source = REPO / "programs" / "workbench.s"
    spec = REPO / "programs" / "workbench.timing.yaml"
    certificate = certify_file(source, spec)
    assert not certificate.halted
    assert certificate.passed and certificate.min_slack == 0
    assert certificate.cycles == 13600
    assert len(certificate.checks) == 1
    check = certificate.checks[0]
    assert check.type == "write_cadence"
    assert check.samples == 8 and check.max_error == 0 and check.slack == 0
    assert check.extra["store_cycles"] == [13351 + 10 * i for i in range(8)]
    assert certificate.signals["tx"]

    assert certificate.scenario is not None
    assert certificate.scenario["entry0"] == 0
    assert certificate.scenario["entry1"] == 191
    assert certificate.scenario["cycles"] == 13600
    assert len(certificate.scenario["inputs"]) == 63
    assert len(certificate.scenario_sha256) == 64

    cap_writes = [
        write
        for write in certificate.mem_writes
        if 0x100 <= write.address < 0x120
    ]
    assert [write.cycle for write in cap_writes] == [
        13351 + 10 * i for i in range(8)
    ]
    assert [write.address for write in cap_writes] == [
        0x100 + 4 * i for i in range(8)
    ]
    assert all(write.context == 1 and write.size == 4 for write in cap_writes)
    assert [write.value for write in cap_writes] == [1, 1, 5, 5, 1, 1, 5, 5]

    payload = json.loads(certificate.to_json())
    assert payload["format"] == "janus-certificate/v4"
    assert payload["witness"]["scenario"] == certificate.scenario
    assert payload["scenario_sha256"] == certificate.scenario_sha256
    assert payload["contract_sha256"] == certificate.contract_sha256

    path = tmp_path / "workbench.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")
    self_contained = verify_certificate_file(path)
    assert self_contained.to_json() == certificate.to_json()
    verified = verify_certificate_file(path, source=source)
    assert verified.to_json() == certificate.to_json()
    assert main(
        ["timing", "--verify", str(path), "--source", str(source), "--quiet"]
    ) == 0
    assert "workbench_capture: VERIFIED PASS" in capsys.readouterr().out

    markdown = certificate.to_markdown()
    assert "## Scenario" in markdown
    assert "## Data-memory writes" in markdown
    assert "8 CAP stores at 10-cycle stride" in markdown

    assert main(
        ["timing", str(source), "--spec", str(spec), "--check", "--quiet"]
    ) == 0
    assert "workbench_capture: PASS" in capsys.readouterr().out


def test_workbench_certificate_tampering_is_rejected():
    source = REPO / "programs" / "workbench.s"
    spec = REPO / "programs" / "workbench.timing.yaml"
    base = json.loads(certify_file(source, spec).to_json())

    # Scenario input edits without a matching scenario digest.
    tampered = copy.deepcopy(base)
    tampered["witness"]["scenario"]["inputs"][1]["value"] = 0x03
    with pytest.raises(TimingError, match="scenario digest"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["scenario_sha256"] = "0" * 64
    with pytest.raises(TimingError, match="scenario digest"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    del tampered["scenario_sha256"]
    with pytest.raises(TimingError, match="scenario_sha256"):
        verify_certificate_dict(tampered)

    # Deleting the scenario/digest cannot silently strip a cadence claim.
    tampered = copy.deepcopy(base)
    del tampered["witness"]["scenario"]
    del tampered["scenario_sha256"]
    with pytest.raises(TimingError, match="requires an embedded scenario"):
        verify_certificate_dict(tampered)

    tampered = copy.deepcopy(base)
    tampered["witness"]["scenario"]["inputs"][1]["cycle"] = 0
    with pytest.raises(TimingError, match="strictly increasing"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["witness"]["scenario"]["cycles"] = 13599
    with pytest.raises(TimingError, match="exceed the scenario horizon"):
        verify_certificate_dict(tampered)

    # Mem-write structural checks.
    tampered = copy.deepcopy(base)
    missing_index = next(
        index
        for index, write in enumerate(tampered["witness"]["mem_writes"])
        if write["address"] == 0x104
    )
    del tampered["witness"]["mem_writes"][missing_index]
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)

    tampered = copy.deepcopy(base)
    cap_writes = [
        write
        for write in tampered["witness"]["mem_writes"]
        if 0x100 <= write["address"] < 0x120
    ]
    cap_writes[1]["address"] = 0x108
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)

    tampered = copy.deepcopy(base)
    cap_writes = [
        write
        for write in tampered["witness"]["mem_writes"]
        if 0x100 <= write["address"] < 0x120
    ]
    cap_writes[1]["cycle"] += 1
    with pytest.raises(TimingError, match="does not match a store instruction"):
        verify_certificate_dict(tampered)

    tampered = copy.deepcopy(base)
    cap_index = next(
        index
        for index, write in enumerate(tampered["witness"]["mem_writes"])
        if write["address"] == 0x104
    )
    writes = tampered["witness"]["mem_writes"]
    writes[cap_index], writes[cap_index + 1] = writes[cap_index + 1], writes[cap_index]
    with pytest.raises(TimingError, match="strictly increasing in cycle"):
        verify_certificate_dict(tampered)

    for field, value, message in (
        ("context", 2, "context 2 is invalid"),
        ("size", 3, "size must be 1, 2 or 4"),
        ("address", 0x105, "aligned"),
        ("address", 0x800, "data-memory range"),
        ("value", 0x100000000, "does not fit size 4"),
    ):
        tampered = copy.deepcopy(base)
        write = next(
            write
            for write in tampered["witness"]["mem_writes"]
            if write["address"] == 0x104
        )
        write[field] = value
        with pytest.raises(TimingError, match=message):
            verify_certificate_dict(tampered)

    # Contract edits, verdict edits and source binding.
    tampered = copy.deepcopy(base)
    tampered["contract"]["constraints"][0]["cycles"] = 11
    with pytest.raises(TimingError, match="contract digest"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["passed"] = False
    with pytest.raises(TimingError, match="pass/fail verdict"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["checks"][0]["slack"] = 99
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)
    with pytest.raises(TimingError, match="source image digest"):
        verify_certificate_dict(
            base, source=REPO / "programs" / "supervisor.s"
        )


def test_workbench_scenario_conflicts_and_failing_cadence(tmp_path, capsys):
    source = REPO / "programs" / "workbench.s"
    spec = REPO / "programs" / "workbench.timing.yaml"
    with pytest.raises(TimingError, match="entry0"):
        certify_file(source, spec, entry0="ctx1")
    with pytest.raises(TimingError, match="entry1"):
        certify_file(source, spec, entry1="ctx0")
    with pytest.raises(TimingError, match="cycles"):
        certify_file(source, spec, cycles=13599)

    text = spec.read_text(encoding="utf-8")
    broken = text.replace("    cycles: 10\n", "    cycles: 11\n", 1)
    assert broken != text
    broken_spec = tmp_path / "workbench_broken.timing.yaml"
    broken_spec.write_text(broken, encoding="utf-8")
    certificate = certify_file(source, broken_spec)
    assert not certificate.passed
    assert certificate.min_slack == -7
    check = certificate.checks[0]
    assert check.samples == 8 and check.max_error == -7 and check.slack == -7

    path = tmp_path / "workbench_broken.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")
    verified = verify_certificate_file(path, source=source)
    assert not verified.passed and verified.min_slack == certificate.min_slack
    assert main(
        ["timing", "--verify", str(path), "--source", str(source), "--quiet"]
    ) == 1
    assert "workbench_capture: VERIFIED FAIL" in capsys.readouterr().out
    assert main(
        [
            "timing",
            str(source),
            "--spec",
            str(broken_spec),
            "--check",
            "--quiet",
        ]
    ) == 1


def test_broken_timing_constant_fails_cli(tmp_path, capsys):
    # Copy the UART example with one library constant deliberately broken.
    lib = tmp_path / "lib"
    lib.mkdir()
    uart_inc = (REPO / "programs" / "lib" / "uart.inc").read_text(encoding="utf-8")
    broken = uart_inc.replace(
        ".equ UART_TX_BIT_WAIT,    206", ".equ UART_TX_BIT_WAIT,    204"
    )
    assert broken != uart_inc
    (lib / "uart.inc").write_text(broken, encoding="utf-8")
    (lib / "io.inc").write_text(
        (REPO / "programs" / "lib" / "io.inc").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    source = tmp_path / "uart_tx.s"
    source.write_text(
        (REPO / "programs" / "uart_tx.s").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    spec = REPO / "programs" / "uart_tx.timing.yaml"

    certificate = certify_file(source, spec)
    assert not certificate.passed
    assert certificate.min_slack is not None and certificate.min_slack < 0

    assert main(["timing", str(source), "--spec", str(spec), "--check", "--quiet"]) == 1
    # A valid certificate of a failing program still verifies its own claim.
    path = tmp_path / "broken.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")
    verified = verify_certificate_file(path, source=source)
    assert not verified.passed and verified.min_slack == certificate.min_slack
    assert main(
        ["timing", "--verify", str(path), "--source", str(source), "--quiet"]
    ) == 1


def test_cli_timing_output_and_check(tmp_path, capsys):
    source = REPO / "programs" / "spi_tx.s"
    output = tmp_path / "spi.json"
    code = main(
        [
            "timing",
            str(source),
            "--format",
            "json",
            "--output",
            str(output),
            "--check",
            "--quiet",
        ]
    )
    assert code == 0
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["name"] == "spi_tx"
    assert data["passed"] is True
    summary = capsys.readouterr().out
    assert "spi_tx: PASS" in summary
    assert "min slack 0" in summary

def test_write_cadence_contexts_and_offsets():
    spec = _cadence_spec(contexts=[1, 1, 0], offsets=[0, 10, 21])
    writes = _cadence_writes([5, 15, 26], context=[1, 1, 0])
    check = evaluate(spec, {"tx": []}, mem_writes=writes)[0]
    assert check.passed and check.slack == 0 and check.samples == 3
    assert check.max_error == 0 and check.jitter == 0
    assert check.extra["contexts"] == [1, 1, 0]
    assert check.extra["offsets"] == [0, 10, 21]
    assert "context" not in check.extra
    assert check.extra["store_cycles"] == [5, 15, 26]

    # Wrong issuer at the handoff store is rejected.
    wrong_context = _cadence_writes([5, 15, 26], context=[1, 0, 0])
    check = evaluate(spec, {"tx": []}, mem_writes=wrong_context)[0]
    assert not check.passed
    assert "store at 0x104 cycle 15 in context 0, expected context 1" in check.detail

    # Explicit offsets measure from the first store, allowing the +1 step.
    drifted = _cadence_writes([5, 15, 25], context=[1, 1, 0])
    check = evaluate(spec, {"tx": []}, mem_writes=drifted)[0]
    assert not check.passed and check.max_error == -1 and check.slack == -1
    check = evaluate(
        _cadence_spec(contexts=[1, 1, 0], offsets=[0, 10, 21], tolerance=1),
        {"tx": []},
        mem_writes=drifted,
    )[0]
    assert check.passed and check.max_error == -1 and check.slack == 0


def test_write_cadence_contexts_and_offsets_validation():
    cases = [
        ({"context": 1, "contexts": [1, 1, 0]}, "both context and contexts"),
        ({"contexts": 1}, "contexts must be a list"),
        ({"contexts": [1, 1]}, "contexts must contain exactly 3 entries"),
        ({"contexts": [1, -1, 0]}, "contexts\\[1\\] must be non-negative"),
        ({"contexts": [1, True, 0]}, "contexts\\[1\\] must be an integer"),
        ({"offsets": 1}, "offsets must be a list"),
        ({"offsets": [0, 10]}, "offsets must contain exactly 3 entries"),
        ({"offsets": [1, 10, 20]}, "offsets\\[0\\] must be 0"),
        ({"offsets": [0, 10, 10]}, "offsets must be strictly increasing"),
        ({"offsets": [0, 10, 5]}, "offsets must be strictly increasing"),
        ({"offsets": [0, True, 20]}, "offsets\\[1\\] must be an integer"),
    ]
    for overrides, message in cases:
        with pytest.raises(TimingError, match=message):
            _cadence_spec(**overrides)


def test_role_handoff_certificate_passes_and_verifies(tmp_path, capsys):
    source = REPO / "programs" / "role_handoff.s"
    spec = REPO / "programs" / "role_handoff.timing.yaml"
    certificate = certify_file(source, spec)
    assert not certificate.halted
    assert certificate.passed and certificate.min_slack == 0
    assert certificate.cycles == 16100
    assert len(certificate.checks) == 1
    check = certificate.checks[0]
    assert check.type == "write_cadence"
    assert check.samples == 8 and check.max_error == 0 and check.slack == 0
    assert check.extra["contexts"] == [1, 1, 1, 1, 0, 0, 0, 0]
    assert check.extra["offsets"] == [0, 10, 20, 30, 41, 51, 61, 71]
    assert "context" not in check.extra
    assert check.extra["store_cycles"] == [
        15929, 15939, 15949, 15959, 15970, 15980, 15990, 16000
    ]

    assert certificate.scenario is not None
    assert certificate.scenario["entry0"] == 0
    assert certificate.scenario["entry1"] == 196
    assert certificate.scenario["cycles"] == 16100
    assert len(certificate.scenario["inputs"]) == 55
    assert len(certificate.scenario_sha256) == 64

    cap_writes = [
        write
        for write in certificate.mem_writes
        if 0x100 <= write.address < 0x120
    ]
    assert [write.address for write in cap_writes] == [
        0x100 + 4 * i for i in range(8)
    ]
    assert [write.context for write in cap_writes] == [1, 1, 1, 1, 0, 0, 0, 0]
    assert [write.value for write in cap_writes] == [5, 5, 1, 1, 5, 5, 1, 1]
    assert all(write.size == 4 for write in cap_writes)

    payload = json.loads(certificate.to_json())
    assert payload["format"] == "janus-certificate/v4"
    assert payload["witness"]["scenario"] == certificate.scenario
    assert payload["scenario_sha256"] == certificate.scenario_sha256
    assert payload["contract"]["constraints"][0]["contexts"] == [
        1, 1, 1, 1, 0, 0, 0, 0
    ]
    assert payload["contract"]["constraints"][0]["offsets"] == [
        0, 10, 20, 30, 41, 51, 61, 71
    ]

    path = tmp_path / "role_handoff.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")
    self_contained = verify_certificate_file(path)
    assert self_contained.to_json() == certificate.to_json()
    verified = verify_certificate_file(path, source=source)
    assert verified.to_json() == certificate.to_json()
    assert main(
        ["timing", "--verify", str(path), "--source", str(source), "--quiet"]
    ) == 0
    assert "role_handoff_capture: VERIFIED PASS" in capsys.readouterr().out
    assert main(
        ["timing", str(source), "--spec", str(spec), "--check", "--quiet"]
    ) == 0
    assert "role_handoff_capture: PASS" in capsys.readouterr().out


def test_role_handoff_certificate_tampering_is_rejected():
    source = REPO / "programs" / "role_handoff.s"
    spec = REPO / "programs" / "role_handoff.timing.yaml"
    base = json.loads(certify_file(source, spec).to_json())

    # The per-store context sequence and explicit offsets are bound by the
    # contract digest.
    tampered = copy.deepcopy(base)
    tampered["contract"]["constraints"][0]["contexts"][4] = 1
    with pytest.raises(TimingError, match="contract digest"):
        verify_certificate_dict(tampered)
    tampered = copy.deepcopy(base)
    tampered["contract"]["constraints"][0]["offsets"][4] = 40
    with pytest.raises(TimingError, match="contract digest"):
        verify_certificate_dict(tampered)

    # Re-labelling the handoff store's issuer to another valid context breaks
    # consistency with the instruction trace and the stored check results.
    tampered = copy.deepcopy(base)
    handoff = next(
        write
        for write in tampered["witness"]["mem_writes"]
        if write["address"] == 0x110
    )
    handoff["context"] = 1
    with pytest.raises(TimingError, match="does not match a store instruction"):
        verify_certificate_dict(tampered)

    # Changing a capture-store cycle likewise breaks trace/store consistency.
    tampered = copy.deepcopy(base)
    cap = next(
        write
        for write in tampered["witness"]["mem_writes"]
        if write["address"] == 0x110
    )
    cap["cycle"] += 1
    with pytest.raises(TimingError, match="does not match a store instruction|checks do not match"):
        verify_certificate_dict(tampered)

    # A certificate with a wrong claimed sequence cannot simply keep its
    # stored PASS verdict.
    tampered = copy.deepcopy(base)
    tampered["checks"][0]["contexts"] = [1, 1, 1, 1, 1, 1, 1, 1]
    with pytest.raises(TimingError, match="checks do not match"):
        verify_certificate_dict(tampered)

    # Scenario and source binding remain enforced for this image too.
    tampered = copy.deepcopy(base)
    tampered["witness"]["scenario"]["inputs"][1]["value"] = 0x03
    with pytest.raises(TimingError, match="scenario digest"):
        verify_certificate_dict(tampered)
    with pytest.raises(TimingError, match="source image digest"):
        verify_certificate_dict(base, source=REPO / "programs" / "workbench.s")


def _glitch_scenario_inputs(command: str):
    """Build the UART input schedule used by the glitch-inject certificates."""
    inputs = [{"cycle": 0, "value": 0x01}]
    previous = 0x01

    def change(cycle, value):
        nonlocal previous
        if value != previous:
            inputs.append({"cycle": cycle, "value": value})
            previous = value

    for index, byte in enumerate(command.encode("ascii")):
        start = 200 + index * 10 * 218
        change(start, 0)
        for bit in range(8):
            change(start + (bit + 1) * 218, (byte >> bit) & 1)
        change(start + 9 * 218, 1)
    return inputs


def _glitch_spec_for(command: str, pulse_cycles: int = 1):
    data = yaml.safe_load(
        (REPO / "programs" / "glitch_inject.timing.yaml").read_text(encoding="utf-8")
    )
    data["scenario"]["inputs"] = _glitch_scenario_inputs(command)
    data["constraints"][0]["cycles"] = pulse_cycles
    return parse_spec(data)


def test_wait_deadline_even_odd_and_same_deadline():
    spec = parse_spec(
        {
            "name": "wait-parity",
            "signals": {"sig": {"pin": 8, "idle": 1}},
            "constraints": [
                {
                    "type": "wait_deadline",
                    "mnemonic": "WAITABS",
                    "parity": "even",
                    "contexts": [0, 1],
                    "same_deadline": True,
                }
            ],
        }
    )
    instructions = [
        {"cycle": 4, "context": 0, "pc": 1, "mnemonic": "WAITABS", "deadline": 20},
        {"cycle": 5, "context": 1, "pc": 3, "mnemonic": "WAITABS", "deadline": 20},
    ]
    check = evaluate(spec, {"sig": []}, instructions=instructions)[0]
    assert check.passed and check.samples == 2 and check.slack == 0
    assert check.extra["deadlines"] == [20, 20]

    odd = copy.deepcopy(instructions)
    odd[0]["deadline"] = 21
    odd[1]["deadline"] = 21
    check = evaluate(spec, {"sig": []}, instructions=odd)[0]
    assert not check.passed and "odd deadline" in check.detail

    unequal = copy.deepcopy(instructions)
    unequal[1]["deadline"] = 22
    check = evaluate(spec, {"sig": []}, instructions=unequal)[0]
    assert not check.passed and "not equal" in check.detail

    missing_context = evaluate(spec, {"sig": []}, instructions=instructions[:1])[0]
    assert not missing_context.passed and "no WAITABS recorded for context 1" in missing_context.detail


def _glitch_certificate(command: str, pulse_cycles: int = 1):
    source = REPO / "programs" / "glitch_inject.s"
    spec = _glitch_spec_for(command, pulse_cycles)
    isa = default_isa()
    program = assemble_file(source, isa)
    entry0 = program.symbols["ctx0"]
    entry1 = program.symbols["ctx1"]
    scenario = {
        "entry0": entry0,
        "entry1": entry1,
        "cycles": 18000,
        "inputs": _glitch_scenario_inputs(command),
    }
    machine = Machine(isa, program, entry0=entry0, entry1=entry1)
    _run_scenario(machine, scenario)
    certificate = certify_machine(
        machine,
        spec,
        program=str(source),
        isa_version=isa.version,
        image_sha256=_sha256_hex(program.to_bytes()),
        scenario=scenario,
    )
    return certificate


def test_glitch_inject_certificate_passes_and_rejects_odd_deadline():
    certificate = _glitch_certificate("G 0 1\r")
    assert certificate.passed
    by_type = {check.type: check for check in certificate.checks}
    assert by_type["pulse_width"].passed
    assert by_type["pulse_width"].samples == 1
    assert by_type["wait_deadline"].passed
    assert by_type["wait_deadline"].extra["deadlines"] == [13592, 13592]
    assert [edge.cycle for edge in certificate.signals["glitch"]] == [13592, 13593]
    assert [edge.level for edge in certificate.signals["glitch"]] == [1, 0]

    # An odd width schedules context 1 two cycles after context 0; the two
    # deadlines are both even and the pulse is three cycles wide.
    wide = _glitch_certificate("G 0 3\r", pulse_cycles=3)
    assert wide.passed
    wide_checks = {check.type: check for check in wide.checks}
    assert wide_checks["wait_deadline"].passed
    assert wide_checks["wait_deadline"].extra["deadlines"] == [13592, 13594]
    assert [edge.cycle for edge in wide.signals["glitch"]] == [13592, 13595]

    # An odd position makes both WAITABS deadlines odd. The pulse is still one
    # cycle wide, but context 1 now fires first at the odd cycle and context 0
    # second at the even cycle; the parity contract rejects it.
    odd_certificate = _glitch_certificate("G 1 1\r")
    assert not odd_certificate.passed
    odd_checks = {check.type: check for check in odd_certificate.checks}
    assert odd_checks["pulse_width"].passed
    assert not odd_checks["wait_deadline"].passed
    assert "odd deadline" in odd_checks["wait_deadline"].detail
    assert [edge.cycle for edge in odd_certificate.signals["glitch"]] == [13593, 13594]
    assert [edge.cycle & 1 for edge in odd_certificate.signals["glitch"]] == [1, 0]


@pytest.mark.parametrize(
    "name",
    ["uart_tx", "spi_tx", "i2c_write", "workbench", "role_handoff", "glitch_inject"],
)
def test_replay_reproduces_real_certificates(tmp_path, capsys, name):
    source = REPO / "programs" / f"{name}.s"
    spec = REPO / "programs" / f"{name}.timing.yaml"
    certificate = certify_file(source, spec)
    assert certificate.passed
    path = tmp_path / f"{name}.cert.json"
    path.write_text(certificate.to_json(), encoding="utf-8")

    replayed = replay_certificate_file(path, source=source)
    assert replayed.to_json() == certificate.to_json()
    assert main(
        [
            "timing",
            "--verify",
            str(path),
            "--source",
            str(source),
            "--replay",
            "--quiet",
        ]
    ) == 0
    output = capsys.readouterr().out
    assert f"{certificate.name}: VERIFIED PASS" in output


def test_replay_rejects_witness_edits_that_plain_verification_accepts():
    source = REPO / "programs" / "uart_tx.s"
    spec = REPO / "programs" / "uart_tx.timing.yaml"
    base = json.loads(certify_file(source, spec).to_json())
    verify_certificate_dict(base, source=source)

    # The plain checker validates instruction records structurally but does
    # not re-execute them; an edited issue cycle still verifies.
    tampered = copy.deepcopy(base)
    tampered["witness"]["instructions"][0]["cycle"] = 1
    assert verify_certificate_dict(tampered, source=source).passed
    with pytest.raises(TimingError, match="replay mismatch: instruction"):
        replay_certificate_dict(tampered, source=source)

    # write_cadence checks store timing/context, not stored values. An edited
    # store value still verifies structurally and is caught only by replay.
    wb_source = REPO / "programs" / "workbench.s"
    wb_spec = REPO / "programs" / "workbench.timing.yaml"
    wb_payload = json.loads(certify_file(wb_source, wb_spec).to_json())
    verify_certificate_dict(wb_payload, source=wb_source)
    cap_index = next(
        index
        for index, write in enumerate(wb_payload["witness"]["mem_writes"])
        if write["address"] == 0x100
    )
    wb_payload["witness"]["mem_writes"][cap_index]["value"] ^= 1
    assert verify_certificate_dict(wb_payload, source=wb_source).passed
    with pytest.raises(TimingError, match="replay mismatch: mem_write"):
        replay_certificate_dict(wb_payload, source=wb_source)

    with pytest.raises(TimingError, match="source image digest"):
        replay_certificate_dict(base, source=REPO / "programs" / "spi_tx.s")


def test_replay_cli_requires_source_and_verify(tmp_path, capsys):
    source = REPO / "programs" / "spi_tx.s"
    spec = REPO / "programs" / "spi_tx.timing.yaml"
    path = tmp_path / "spi.cert.json"
    path.write_text(certify_file(source, spec).to_json(), encoding="utf-8")

    assert main(["timing", "--verify", str(path), "--replay"]) == 2
    assert "--replay needs --source" in capsys.readouterr().err
    assert main(["timing", str(source), "--replay"]) == 2
    assert "--replay requires --verify" in capsys.readouterr().err

    assert main(
        [
            "timing",
            "--verify",
            str(path),
            "--source",
            str(source),
            "--replay",
            "--quiet",
        ]
    ) == 0
