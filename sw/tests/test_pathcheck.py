"""Tests for the bounded path checker and its jitter-bug negative control."""

from pathlib import Path

import pytest
import yaml

from janus.__main__ import main
from janus.pathcheck import PathCheckError, check_paths
from janus.timing import certify_file

REPO = Path(__file__).resolve().parents[2]


def _write(tmp_path: Path, source: str, spec: dict) -> tuple[Path, Path]:
    src = tmp_path / "program.s"
    src.write_text(source, encoding="utf-8")
    spec_path = tmp_path / "program.timing.yaml"
    spec_path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return src, spec_path


@pytest.mark.parametrize(
    "name",
    ["uart_tx", "spi_tx", "i2c_write"],
)
def test_path_checker_matches_finite_witness_on_deterministic_programs(name):
    source = REPO / "programs" / f"{name}.s"
    spec = REPO / "programs" / f"{name}.timing.yaml"
    result = check_paths(source, spec)
    assert result.passed
    assert len(result.paths) == 1
    certificate = certify_file(source, spec)
    assert result.paths[0].cycles == certificate.cycles
    assert [check.to_dict() for check in result.paths[0].checks] == [
        check.to_dict() for check in certificate.checks
    ]


def test_path_checker_constant_counted_loop(tmp_path):
    source = """
        .org 0
        LI   r1, 0x8000
        LI   r2, 0x0100
        LI   r3, 8
loop:   SW   r2, 0x18(r1)
        ADDI r3, r3, -1
        BNE  r3, r0, loop
        HALT
    """
    spec = {
        "name": "counted_loop",
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 6, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, source, spec)
    result = check_paths(src, spec_path)
    assert result.passed
    assert len(result.paths) == 1
    assert result.paths[0].halted
    assert result.paths[0].checks[0].samples == 4


def test_path_checker_rejoining_branches_with_equal_timing(tmp_path):
    source = """
        .org 0
        LI   r1, 0x8000
        LI   r2, 0x0100
        SW   r2, 0x18(r1)
        LW   r4, 0x04(r1)
        ANDI r4, r4, 1
        BEQ  r4, r0, left
        ADDI r5, r0, 1
        JMP  join
left:   ADDI r6, r0, 1
        JMP  join
join:   SW   r2, 0x18(r1)
        HALT
    """
    spec = {
        "name": "rejoining_branch",
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 12, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, source, spec)
    result = check_paths(src, spec_path)
    assert result.passed
    assert len(result.paths) == 2


def test_jitter_bug_passes_single_witness_but_path_checker_rejects(tmp_path):
    """Negative control: one input makes clean edges, the other path jitters."""
    source = """
        .org 0
        LI   r1, 0x8000
        LI   r2, 0x0100
        SW   r2, 0x18(r1)
        LW   r4, 0x04(r1)
        ANDI r4, r4, 1
        BEQ  r4, r0, left
        NOP
left:   SW   r2, 0x18(r1)
        HALT
    """
    spec = {
        "name": "jitter_bug",
        "scenario": {
            "entry0": 0,
            "entry1": None,
            "cycles": 100,
            "inputs": [{"cycle": 0, "value": 0}],
        },
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 8, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, source, spec)

    certificate = certify_file(src, spec_path)
    assert certificate.passed

    result = check_paths(src, spec_path)
    assert not result.passed
    assert len(result.paths) == 2
    assert sum(path.passed for path in result.paths) == 1
    failed = [path for path in result.paths if not path.passed]
    assert len(failed) == 1
    check = failed[0].checks[0]
    assert not check.passed
    assert check.max_error == 2


def test_path_checker_rejects_waitpin_outside_fragment(tmp_path):
    source = """
        .org 0
        WAITPIN r0, r0
        HALT
    """
    spec = {
        "name": "waitpin",
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 2, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, source, spec)
    with pytest.raises(PathCheckError, match="WAITPIN"):
        check_paths(src, spec_path)


def test_path_checker_rejects_dynamic_loop_outside_fragment(tmp_path):
    source = """
        .org 0
        LI   r1, 0x8000
loop:   LW   r4, 0x04(r1)
        ANDI r4, r4, 1
        BEQ  r4, r0, loop
        HALT
    """
    spec = {
        "name": "dynamic_loop",
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 2, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, source, spec)
    with pytest.raises(PathCheckError, match="outside the fragment|max_paths|exceeded"):
        check_paths(src, spec_path, cycles=200, max_paths=8, max_steps=200)


def test_path_checker_cli_quiet_and_negative_exit(tmp_path, capsys):
    source = REPO / "programs" / "uart_tx.s"
    assert main(["pathcheck", str(source), "--quiet"]) == 0
    assert "PATH CHECK PASS" in capsys.readouterr().out

    bad_source = """
        .org 0
        WAITPIN r0, r0
        HALT
    """
    spec = {
        "name": "bad",
        "signals": {"sig": {"pin": 8, "idle": 0}},
        "constraints": [
            {"type": "pulse_width", "signal": "sig", "level": 1, "cycles": 2, "tolerance": 0}
        ],
    }
    src, spec_path = _write(tmp_path, bad_source, spec)
    assert main(["pathcheck", str(src), "--spec", str(spec_path), "--quiet"]) == 1
    assert "WAITPIN" in capsys.readouterr().err
