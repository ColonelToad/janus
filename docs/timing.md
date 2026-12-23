# Checkable timing certificates

JANUS is built around cycle-accurate pin timing. A certificate turns that claim into a
**checkable finite-trace artifact** with three parts:

- **Contract** — declarative cycle constraints (YAML, embedded in the certificate).
- **Witness** — the assembled image digest and the cycle-stamped pin edges and instruction
  issue trace produced by the cycle-accurate ISS.
- **Checker** — a command that re-evaluates the embedded contract against the embedded
  witness without rerunning the ISS, rejects changed verdicts, and optionally binds the
  certificate to an assembled source image digest.

This follows the certifying-algorithm pattern (produce a result plus an independently
checkable witness), and borrows the witness/checker discipline of runtime verification and
proof-carrying artifacts. It is **not** a formal proof: it is evidence about one finite
trace and the contract checked on it.

Three protocol examples ship with certificates:

| Program | Spec | Timing | Checks | Cycles | Result |
|---|---|---|---|---:|---|
| `programs/uart_tx.s` | `programs/uart_tx.timing.yaml` | 218 cycles/bit (114,678 baud), 7 frames | grid + frame | 15,283 | PASS, slack 0 |
| `programs/spi_tx.s` | `programs/spi_tx.timing.yaml` | 26 cycles/bit (961,538 Hz), high 12 / low 14 | period, high/low pulse width, CS setup | 1,057 | PASS, slack 0 |
| `programs/i2c_write.s` | `programs/i2c_write.timing.yaml` | 62 cycles/bit (403,226 Hz), high 30, 70-cycle byte gap | SCL period + boundary, high width + START setup | 2,431 | PASS, slack 0 |

## Quick start

From the repository root:

```sh
export PYTHONPATH=sw
python -m janus timing programs/uart_tx.s --check
python -m janus timing programs/uart_tx.s --format json -o /tmp/uart.cert.json
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s --quiet
```

`--spec` defaults to `<source stem>.timing.yaml` next to the source. `--check` exits non-zero
if any constraint has negative slack (or produced no samples). `--quiet` prints only a
one-line summary. Without `--output`, a generated or verified report is written to stdout.

Verification is a separate command:

```sh
python -m janus timing --verify /tmp/uart.cert.json
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s
```

- Without `--source`, the checker verifies only that the certificate is well-formed and
  that its witness satisfies its embedded contract.
- With `--source`, it assembles the source and requires its image digest to match the
  certificate's `image_sha256` binding.
- Exit status is `0` only when verification succeeds **and** the recomputed constraints
  pass. Tampered or inconsistent certificates exit non-zero with an error.
- `--source` is an alternative to the positional source argument; both are optional with
  `--verify`.

CI checks and verifies every example that has a spec:

```sh
for spec in programs/*.timing.yaml; do
  source="${spec%.timing.yaml}.s"
  name="$(basename "${spec%.timing.yaml}")"
  python -m janus timing "$source" --spec "$spec" --check --quiet
  python -m janus timing "$source" --spec "$spec" --format json -o "/tmp/$name.cert.json"
  python -m janus timing --verify "/tmp/$name.cert.json" --source "$source" --quiet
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

## Certificate format

JSON certificates use format `janus-certificate/v2`:

```json
{
  "format": "janus-certificate/v2",
  "name": "uart_tx",
  "program": "programs/uart_tx.s",
  "isa_version": "0.1.0",
  "image_sha256": "<hash of assembled image bytes>",
  "contract_sha256": "<hash of canonical embedded contract>",
  "contract": {
    "name": "uart_tx",
    "signals": {"tx": {"pin": 8, "idle": 1}},
    "constraints": [{"type": "grid", "signal": "tx", "period": 218, "...": "..."}]
  },
  "witness": {
    "cycles": 15283,
    "halted": true,
    "signals": {"tx": [{"cycle": 16, "level": 1}, "..."]},
    "instructions": [{"cycle": 0, "context": 0, "pc": 0, "mnemonic": "LI"}]
  },
  "passed": true,
  "min_slack": 0,
  "checks": [{"label": "TX edges on the 218-cycle bit grid", "type": "grid"}]
}
```

The certificate embeds the canonical contract and full witness, so a consumer does not need
the original YAML or the ISS to check it. Markdown reports include the same identity fields,
constraint table, full edge list, instruction issue trace and the verification command.

## What verification checks

`janus timing --verify CERTIFICATE [--source PROGRAM]`:

1. Checks the format tag, non-empty name, ISA version matching the current tool, and a
   lowercase SHA-256 image digest.
2. Parses the embedded contract with the same schema validator, requires canonical form, and
   checks `contract_sha256`.
3. If `--source` is given, assembles the source and compares its image digest with
   `image_sha256`.
4. Validates the witness structure: cycles within the trace horizon, strictly increasing
   edge cycles, alternating edge levels, and well-formed instruction records.
5. Re-evaluates every constraint from the embedded contract and witness, computes pass/fail
   and worst slack, and rejects the certificate if any stored check, verdict or slack value
   disagrees. Stored verdicts are never trusted.
6. Returns success only if verification passes and the recomputed claim passes.

The output is deterministic: the same program and spec produce identical JSON.

## What this proves — and does not prove

| It proves | It does not prove |
|---|---|
| For the recorded input conditions, the witness edge trace satisfies the declared timing contract, with recomputed slack | That the program meets the timing contract for all possible inputs or paths |
| Stored results and verdicts are consistent with the embedded contract and witness | That the checker or ISS itself is free of bugs |
| With `--source`, the certificate is bound to the exact assembled image bytes | That the program was actually loaded and ran on silicon |
| Separately, `test_timing_certificates_match_rtl` shows the ISS edge lists match RTL top-level pins for the example programs | A formal equivalence proof for arbitrary firmware |

The RTL cross-check is deliberately separated: the certificate's checker does not need a
simulator, and the cocotb test is the bridge from the ISS witness to the RTL pins. A future
extension could export an RTL witness and run the same checker on it; that is not claimed
here.

## Tests

`sw/tests/test_timing.py` covers:

- synthetic perfect grids, one-cycle errors, tolerance boundaries, period boundaries,
  `skip_first`/`skip_last`, pulse widths, gated checks and offsets;
- spec validation errors;
- the three real program certificates, determinism, and Markdown/JSON output;
- self-contained verification without a source, and source-bound verification;
- tamper rejection: changed witness edge, non-alternating edges, edited verdict/check/slack,
  edited contract without matching digest, wrong source image, wrong certificate format;
- a deliberately broken UART timing constant (`UART_TX_BIT_WAIT` changed from 206 to 204)
  that makes generation fail and whose valid certificate of failure also verifies as a
  failing claim;
- CLI `--check`, `--verify`, `--quiet` and `--output` paths.

The RTL-side evidence is `test_timing_certificates_match_rtl` in `test/test_protocols.py`.
