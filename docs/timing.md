# Timing certificates

JANUS is built around cycle-accurate pin timing. The timing certificate turns that claim into
a machine-checkable artifact: the instruction-set simulator (ISS) records the exact cycle of
every output-pin transition, evaluates a declarative timing spec against those edges, and
emits a Markdown or JSON report with per-constraint slack.

Three protocol examples ship with certificates:

| Program | Spec | Timing | Checks | Cycles | Result |
|---|---|---|---|---:|---|
| `programs/uart_tx.s` | `programs/uart_tx.timing.yaml` | 218 cycles/bit (114,678 baud), 7 frames | bit grid + frame start/stop | 15,283 | PASS, slack 0 |
| `programs/spi_tx.s` | `programs/spi_tx.timing.yaml` | 26 cycles/bit (961,538 Hz), high 12 / low 14 | period, high/low pulse width, CS setup | 1,057 | PASS, slack 0 |
| `programs/i2c_write.s` | `programs/i2c_write.timing.yaml` | 62 cycles/bit (403,226 Hz), high 30, 70-cycle byte gap | SCL period + boundary, high width + START setup | 2,431 | PASS, slack 0 |

## Quick start

From the repository root:

```sh
export PYTHONPATH=sw
python -m janus timing programs/uart_tx.s --check
python -m janus timing programs/spi_tx.s --format json -o /tmp/spi.json
python -m janus timing programs/i2c_write.s --check --quiet
```

`--spec` defaults to `<source stem>.timing.yaml` next to the source. `--check` exits non-zero
if any constraint has negative slack (or produced no samples). `--quiet` prints only a
one-line summary. Without `--output`, the certificate is written to stdout.

CI checks every example that has a spec:

```sh
for spec in programs/*.timing.yaml; do
  python -m janus timing "${spec%.timing.yaml}.s" --spec "$spec" --check --quiet
done
```

## Timing model and edge convention

- Context 0 issues on even cycles, context 1 on odd cycles. A stalled context leaves its slot
  idle, so every instruction issue cycle is statically determined.
- An I/O write updates `PIN_OUT`/`PIN_DIR` at the end of its issue cycle. The ISS snapshots
  the raw pin registers after every write and stamps the snapshot with that issue cycle.
- The certificate derives observable line levels from those snapshots:
  - pins 8..15 use `PIN_OUT`;
  - pins 16..23 use `PIN_OUT` when `PIN_DIR` selects output;
  - an `open_drain: true` signal is low only when the chip drives it low
    (`PIN_DIR = 1` and `PIN_OUT = 0`), otherwise the external pull-up holds it high.
- An edge is recorded when the observable level changes. All cycle numbers are integer
  clock cycles; at 25 MHz one cycle is 40 ns.
- The RTL adds a two-cycle pipeline fill at reset, but the relative timing of every edge is
  identical to the ISS. `test_timing_certificates_match_rtl` in `test/test_protocols.py`
  captures the top-level pins of the RTL and asserts that every signal's edge list matches
  the ISS certificate after normalizing the first edge.

## Spec schema

A timing spec is a YAML file with `name`, `signals`, and `constraints`:

```yaml
name: spi_tx
signals:
  sclk: {pin: 9, idle: 0}
  cs: {pin: 11, idle: 1}
constraints:
  - type: period
    signal: sclk
    polarity: rising
    cycles: 26
    tolerance: 0
    gate: {signal: cs, level: 0}
  - type: offset
    from: {signal: cs, edge: falling}
    to: {signal: sclk, edge: rising}
    cycles: 26
    tolerance: 0
```

Signal fields:

| Field | Meaning |
|---|---|
| `pin` | Output-capable pin 8..23 (or bidirectional pin 16..23) |
| `open_drain` | If true, released line reads high (external pull-up model) |
| `idle` | Optional idle level 0 or 1, used by `frame` stop/start checks |

Every constraint accepts `label` (for reports) and `tolerance` (allowed absolute deviation in
cycles). Slack is `tolerance - |error|`; worst slack is the minimum over all samples.

| Type | Required fields | Optional fields | Meaning |
|---|---|---|---|
| `grid` | `signal`, `period` | `start: falling\|rising`, `tolerance` | Every edge from the anchor lies on a `period`-cycle grid, with at most one edge per cell |
| `period` | `signal`, `cycles`, `polarity: rising\|falling` | `tolerance`, `skip_first`, `skip_last`, `gate`, `boundary` | Same-polarity edge-to-edge periods match `cycles` |
| `pulse_width` | `signal`, `cycles`, `level: 0\|1\|low\|high` | `tolerance`, `skip_first`, `first_cycles`, `gate` | Width of each pulse at `level` matches `cycles`; the first pulse can use `first_cycles` |
| `offset` | `from: {signal, edge}`, `to: {signal, edge}`, `cycles` | `tolerance` | For each `from` edge, the next `to` edge is `cycles` later |
| `frame` | `signal`, `bits`, `period`, `frames` | `tolerance`, `frame_cycles`, `start_edge` | `frames` frames start on a `frame_cycles` grid and have low start/high stop bits at the mid-bit samples |

`period.boundary` stretches every Nth period: `{every: 9, cycles: 70, tolerance: 0}`.
`skip_first`/`skip_last` drop leading/trailing intervals (used by I2C for the START setup
interval and the final STOP-release interval). A `gate: {signal, level}` restricts a period or
pulse-width check to windows where the gate signal is at `level`; SPI uses this to measure
SCLK only while CS is low.

## Certificate contents

Both Markdown and JSON certificates contain:

- program name, simulated cycles, halted flag, overall pass/fail and worst slack;
- every constraint check with type, signal, sample count, maximum error, jitter, slack and
  pass/fail;
- the full edge list for every declared signal (cycle and level);
- the instruction issue trace (`cycle`, `context`, `pc`, `mnemonic`).

The output is deterministic: running the same program and spec twice produces identical JSON.

## Tests

`sw/tests/test_timing.py` covers:

- synthetic perfect grids, one-cycle errors, tolerance boundaries, period boundaries,
  `skip_first`/`skip_last`, pulse widths, gated checks and offsets;
- spec validation errors;
- the three real program certificates, determinism, and Markdown/JSON output;
- a deliberately broken UART timing constant (`UART_TX_BIT_WAIT` changed from 206 to 204)
  that makes `--check` fail with negative slack;
- the CLI `--check`, `--quiet` and `--output` paths.

The RTL-side evidence is `test_timing_certificates_match_rtl` in `test/test_protocols.py`.
