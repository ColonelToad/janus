import json
from pathlib import Path

import pytest

from janus.__main__ import main
from janus.timing import Edge, TimingError, certify_file, evaluate, parse_spec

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
    assert payload["passed"] is True
    assert len(payload["constraints"]) == len(certificate.checks)
    markdown = certificate.to_markdown()
    assert "Result: **PASS**" in markdown
    assert "## Signal edges" in markdown


def test_certificate_is_deterministic():
    source = REPO / "programs" / "uart_tx.s"
    spec = REPO / "programs" / "uart_tx.timing.yaml"
    first = certify_file(source, spec)
    second = certify_file(source, spec)
    assert first.to_json() == second.to_json()


def test_broken_timing_constant_fails_cli(tmp_path):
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
