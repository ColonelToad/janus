# Checkable timing certificates

JANUS is built around cycle-accurate pin timing. A certificate turns that claim into a
**checkable finite-trace artifact** with three parts:

- **Contract** — declarative cycle constraints (YAML, embedded in the certificate).
- **Witness** — the assembled image digest, cycle-stamped pin edges, instruction issue
  trace and data-memory store records produced by the cycle-accurate ISS; optionally also
  the resolved finite scenario (entry points, horizon and explicit input changes).
- **Checker** — a command that re-evaluates the embedded contract against the embedded
  witness without rerunning the ISS, validates scenario and data-memory-write records,
  rejects changed verdicts, and optionally binds the certificate to an assembled source
  image digest.

This follows the certifying-algorithm pattern (produce a result plus an independently
checkable witness), and borrows the witness/checker discipline of runtime verification and
proof-carrying artifacts. It is **not** a formal proof: it is evidence about one finite
trace and the contract checked on it. The checker verifies self-consistency of the
produced contract and witness; it trusts the producer to have run the scenario.

Six examples ship with certificates: three protocol pin-timing claims, two role-level
finite-scenario claims and one fused-pair glitch claim.

| Program | Spec | Claim | Checks | Cycles | Result |
|---|---|---|---|---:|---|
| `programs/uart_tx.s` | `programs/uart_tx.timing.yaml` | 218 cycles/bit (114,678 baud), 7 frames | grid + frame | 15,283 | PASS, slack 0 |
| `programs/spi_tx.s` | `programs/spi_tx.timing.yaml` | 26 cycles/bit (961,538 Hz), high 12 / low 14 | period, high/low pulse width, CS setup | 1,057 | PASS, slack 0 |
| `programs/i2c_write.s` | `programs/i2c_write.timing.yaml` | 64 cycles/bit (390,625 Hz), high 30 / low 34, 72-cycle byte gap, 36-cycle START setup | SCL period + boundary, high width + START setup | 2,543 | PASS, slack 0 |
| `programs/workbench.s` | `programs/workbench.timing.yaml` | `CAP 8` stores 8 words to `dmem[0x100+4*i]` every 10 cycles in context 1 | `write_cadence` in a fixed 13,600-cycle scenario | 13,600 | PASS, slack 0 |
| `programs/role_handoff.s` | `programs/role_handoff.timing.yaml` | `CAPM 8` stores 8 words across a live role handoff: contexts `[1,1,1,1,0,0,0,0]`, offsets `[0,10,20,30,41,51,61,71]` | `write_cadence` with per-store contexts and offsets in a fixed 16,100-cycle scenario | 16,100 | PASS, slack 0 |
| `programs/glitch_inject.s` | `programs/glitch_inject.timing.yaml` | fused pair toggles pin 9 twice one cycle (40 ns) apart on an even absolute `WAITABS` deadline | `pulse_width` + `wait_deadline` parity in a fixed 18,000-cycle scenario | 18,000 | PASS, slack 0 |

The workbench case is role-level, not a pin waveform claim. Its scenario resolves
`entry0: ctx0`, `entry1: ctx1`, 63 explicit input transitions (a host UART `CAP 8\r` at
218 cycles/bit from cycle 200, then `ui_in[2]` toggling every 20 cycles from cycle 13000)
and runs to cycle 13,600 without halting. `test_workbench_capture` separately observes
the RTL data-memory write port and asserts the same eight stores at a 10-cycle cadence.

The role-handoff case extends `write_cadence` with optional per-store `contexts` and
explicit `offsets`. Its scenario resolves `entry0: ctx0`, `entry1: ctx1`, 55 explicit
input transitions (`CAPM 8\r` on `ui_in[0]` at 218 cycles/bit from cycle 200, then
`ui_in[2]` toggling every 20 cycles from cycle 15800) and runs to cycle 16,100 without
halting. The ISS witness records data-memory stores at cycles `15,929..16,000`: context 1
stores samples 0..3 at offsets `0,10,20,30`, then context 0 stores samples 4..7 at
offsets `41,51,61,71` with values `[5,5,1,1,5,5,1,1]`. The 41-cycle offset is the
deterministic +1 cycle parity step forced by the alternating issue slots when the shell
takes over from the old data context; each half still advances every 10 cycles.
`test_role_handoff_live_swap_and_back` monitors the RTL write port and the issuing context
for both `CAPM 8` transitions and a normal `CAP 4`.

The glitch-injector case is a fused-only fused-pair claim: the same loaded image runs a
UART shell in context 0 and a partner in context 1. A host sends `G 0 1\r` on `ui_in[0]`
at 218 cycles/bit from cycle 200. Both contexts arm `WAITABS` on absolute deadline `13592`
(context 0 directly; context 1 schedules `T + width - 1 = T`), and context 0 toggles pin 9
at `13592`, context 1 toggles it again at `13593`. The `pulse_width` constraint checks the
one-cycle high pulse; `wait_deadline` requires every `WAITABS` deadline for contexts 0 and
1 to be even. In the width-1 witness both deadlines are equal (13592); the optional
`same_deadline` flag can require that explicitly. With an odd position, both deadlines are
odd, context 1 fires first and context 0 second; the pulse is still one cycle wide but the
parity contract rejects the certificate. `test_glitch_inject` separately sweeps positions
and odd widths (including width 3, whose two even deadlines differ by two), checks which
context issues each write, verifies the odd-deadline order flip, and confirms a single
context cannot produce a one-cycle pulse.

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
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s --replay
```

- Without `--source`, the checker verifies only that the certificate is well-formed and
  that its witness satisfies its embedded contract.
- With `--source`, it assembles the source and requires its image digest to match the
  certificate's `image_sha256` binding.
- Exit status is `0` only when verification succeeds **and** the recomputed constraints
  pass. Tampered or inconsistent certificates exit non-zero with an error.
- `--source` is an alternative to the positional source argument; both are optional with
  `--verify`.
- `--replay` requires `--verify` and a source. It reassembles the source, reruns the
  embedded scenario (or, for a scenario-free certificate, runs the recorded cycle horizon
  from the default entry points) on the ISS, and requires the regenerated signal edges,
  instruction trace and data-memory stores to match the certificate witness exactly.
  This is available for every shipped spec; CI runs it for all of them. Plain `--verify`
  remains self-contained and does not need the ISS or the original YAML.

CI checks and verifies every example that has a spec:

```sh
for spec in programs/*.timing.yaml; do
  source="${spec%.timing.yaml}.s"
  name="$(basename "${spec%.timing.yaml}")"
  python -m janus timing "$source" --spec "$spec" --check --quiet
  python -m janus timing "$source" --spec "$spec" --format json -o "/tmp/$name.cert.json"
  python -m janus timing --verify "/tmp/$name.cert.json" --source "$source" --quiet
  python -m janus timing --verify "/tmp/$name.cert.json" --source "$source" --replay --quiet
done
```

## Bounded path checker

A finite certificate checks one witness trace. `python -m janus pathcheck` is a
small static checker for a deliberately restricted firmware fragment: straight-line
instructions, direct calls/jumps, constant-counted loops, rejoining branches and
concrete `WAITABS`/`WAITREL` waits. It explores every control-flow path (an unknown input
bit branches) and evaluates the same timing spec on each path, rejecting the fragment if
anything is outside it—unbounded or input-dependent loops, `WAITPIN`, unknown wait
targets, unknown stores/I/O writes, and indirect jumps through unknown registers.

```sh
PYTHONPATH=sw python -m janus pathcheck programs/uart_tx.s --quiet
PYTHONPATH=sw python -m janus pathcheck programs/spi_tx.s --quiet
PYTHONPATH=sw python -m janus pathcheck programs/i2c_write.s --quiet
```

For those deterministic single-context programs, the checker's cycles and recomputed
checks match the ISS certificate exactly. `sw/tests/test_pathcheck.py` also includes the
jitter-bug negative control: a firmware branch whose one input path meets the contract
(yielding a passing finite-scenario certificate) while the other path shifts an edge,
caught by the path checker. The checker trusts its abstract interpreter for instruction
semantics; it is not a formal processor proof and does not cover interactive firmware
outside the fragment.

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
- A data-memory store instruction records `(cycle, context, pc, address, size, value)` in
  the witness. Memory-mapped I/O writes are not data-memory records; `write_cadence`
  checks only data-memory stores.
- A scenario, when used, drives inputs only at the explicit cycle transitions it lists.
  Other input bits hold their previous value; unspecified inputs start at zero.
- Wait instructions (`WAITABS`, `WAITREL`, and `WAITPIN` with a timeout) record their
  resolved 32-bit absolute deadline as `deadline` in the instruction witness; the checker
  rejects a deadline field on any other mnemonic or outside the 32-bit range.
- The RTL adds a two-cycle pipeline fill at reset, but the relative timing of every edge is
  identical to the ISS. `test_timing_certificates_match_rtl` in `test/test_protocols.py`
  captures the top-level pins of the RTL and asserts that every signal's edge list matches
  the ISS certificate after normalizing the first edge. The workbench cadence claim is
  linked to RTL by the data-memory write monitor in `test/test_workbench.py`, not by an
  ISS-generic RTL witness. The role-handoff cadence and issuer contexts are linked to RTL
  by the write-port monitor in `test/test_role_handoff.py`.

## Spec schema

A timing spec is a YAML file with `name`, `signals`, `constraints` and an optional
`scenario`:

```yaml
name: workbench_capture
scenario:
  entry0: ctx0
  entry1: ctx1
  cycles: 13600
  inputs:
    - {cycle: 0, value: 0x01}
    - {cycle: 200, value: 0x00}
    # ... 61 more explicit input transitions
signals:
  tx: {pin: 8, idle: 1}
constraints:
  - type: write_cadence
    label: 8 CAP stores at 10-cycle stride in context 1
    address: 0x100
    stride: 4
    count: 8
    cycles: 10
    tolerance: 0
    context: 1
```

The role-handoff spec uses the per-store fields:

```yaml
constraints:
  - type: write_cadence
    address: 0x100
    stride: 4
    count: 8
    cycles: 10
    tolerance: 0
    contexts: [1, 1, 1, 1, 0, 0, 0, 0]
    offsets: [0, 10, 20, 30, 41, 51, 61, 71]
```

`scenario` fields:

| Field | Meaning |
|---|---|
| `entry0` | Entry label or non-negative address for context 0 (default `0`) |
| `entry1` | Entry label or non-negative address for context 1 (`null`/absent leaves it unstarted) |
| `cycles` | Positive horizon; the scenario run stops at this cycle or earlier if halted |
| `inputs` | List of `{cycle, value}` changes in strictly increasing cycle order within the horizon, using only `INPUT_MASK` bits |

The scenario is resolved to concrete addresses and embedded in the witness. It is **not**
part of the canonical contract (`spec_to_dict` excludes it, so `contract_sha256` does not
cover it); the certificate binds the resolved scenario via top-level `scenario_sha256`.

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
| `write_cadence` | `address`, `stride`, `count`, `cycles`, and `context` or `contexts` | `tolerance`, `offsets` | Ordered data-memory stores to `address + stride*i` (`i=0..count-1`) occur once each, strictly increasing in cycle, with absolute cycle offsets from the first store within `tolerance` of the nominal offset (`i*cycles`, or explicit `offsets[i]`) and in the expected issuing context (`context` for all stores, or `contexts[i]`) |
| `wait_deadline` | `parity: even\|odd` | `mnemonic: WAITABS\|WAITREL\|WAITPIN` (default `WAITABS`), `contexts`, `same_deadline` | Every recorded wait instruction (for the listed contexts, if given) must have a recorded 32-bit absolute deadline with the requested parity; `same_deadline: true` requires all selected deadlines to be equal |

`period.boundary` stretches every Nth period: `{every: 9, cycles: 72, tolerance: 0}`.
`skip_first`/`skip_last` drop leading/trailing intervals (used by I2C for the START setup
interval and the final STOP-release interval). A `gate: {signal, level}` restricts a period or
pulse-width check to windows where the gate signal is at `level`; SPI uses this to measure
SCLK only while CS is low.

`write_cadence` needs `address >= 0`, `stride > 0`, `count >= 2`, `cycles > 0`,
`tolerance >= 0`, and exactly one of `context` or `contexts` (`context >= 0`, or a list of
`count` non-negative integers). Specifying both is an error. Optional `offsets` must be a
list of `count` integers, start at 0 and be strictly increasing; when omitted the nominal
offsets are `i*cycles`. Each expected address must have exactly one matching data-memory
store in the declared context; missing, duplicate, wrong-context or out-of-order stores
fail the check structurally (`slack` is `null`). Error for sample `i` is
`(store_cycle[i] - store_cycle[0]) - nominal_offset[i]`, so slack is
`tolerance - |error|`. Stores to other addresses and memory-mapped I/O writes are ignored.

## Certificate format

JSON certificates use format `janus-certificate/v4`:

```json
{
  "format": "janus-certificate/v4",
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
    "instructions": [{"cycle": 0, "context": 0, "pc": 0, "mnemonic": "LI"}],
    "mem_writes": []
  },
  "passed": true,
  "min_slack": 0,
  "checks": [{"label": "TX edges on the 218-cycle bit grid", "type": "grid"}]
}
```

When a spec has a scenario, the certificate additionally carries top-level
`scenario_sha256` and `witness.scenario`:

```json
{
  "scenario_sha256": "<hash of canonical resolved scenario>",
  "witness": {
    "scenario": {
      "entry0": 0,
      "entry1": 191,
      "cycles": 13600,
      "inputs": [{"cycle": 0, "value": 1}, "..."]
    },
    "mem_writes": [
      {"cycle": 13351, "context": 1, "pc": 227, "address": 256, "size": 4, "value": 1}
    ]
  }
}
```

The certificate embeds the canonical contract and full witness, so a consumer does not need
the original YAML or the ISS to check it. Markdown reports include the same identity fields,
scenario table, constraint table, full edge list, instruction issue trace, data-memory write
table and the verification command. The 13,600-cycle workbench certificate is about 0.8 MB
of JSON because the witness keeps the full instruction and write trace.

## What verification checks

`janus timing --verify CERTIFICATE [--source PROGRAM]`:

1. Checks the format tag, non-empty name, ISA version matching the current tool, and a
   lowercase SHA-256 image digest.
2. Parses the embedded contract with the same schema validator, requires canonical form, and
   checks `contract_sha256`.
3. If `--source` is given, assembles the source and compares its image digest with
   `image_sha256`.
4. Validates witness structure: cycles within the trace horizon, strictly increasing edge
   cycles, alternating edge levels, and well-formed instruction records, including any
   wait `deadline` values.
5. If a scenario is present, requires top-level `scenario_sha256`, validates entry
   addresses within instruction memory, the horizon, strictly increasing input cycles
   within the horizon and input values using only `INPUT_MASK` bits, and checks the
   canonical scenario digest. Any certificate with a `write_cadence` constraint must embed
   a scenario; per-store contexts and explicit offsets are part of the canonical contract
   and therefore bound by `contract_sha256`.
6. Validates every `mem_writes` record: strictly increasing cycles within the trace,
   valid context and PC, size 1/2/4, aligned data-memory range, value fitting the size, and
   a match to an `SB`/`SH`/`SW` instruction at that cycle/context/PC with the same size.
   This checks record consistency with the issue trace; it does not re-execute the store.
7. Re-evaluates every constraint from the embedded contract, edge lists and write records,
   computes pass/fail and worst slack, and rejects the certificate if any stored check,
   verdict or slack value disagrees. Stored verdicts are never trusted.
8. Returns success only if verification passes and the recomputed claim passes.
9. With `--replay`, also reruns the assembled source on the ISS from the witness scenario
   (or the default entries and recorded horizon when there is no scenario) and rejects
   any difference in the edge lists, instruction trace or data-memory-write records.

The output is deterministic: the same program and spec produce identical JSON.

## What this proves — and does not prove

| It proves | It does not prove |
|---|---|
| For the recorded input conditions, the witness edge trace and data-memory stores satisfy the declared contract, with recomputed slack | That the program meets the contract for all possible inputs, schedules or paths |
| Stored results and verdicts are consistent with the embedded contract and witness | That the checker or ISS itself is free of bugs |
| Scenario inputs are well-formed, bound by digest, and the write records agree structurally with the recorded store instructions | That the embedded scenario actually produced the witness trace under plain verification (the checker does not replay inputs); `--replay` closes that gap by re-executing the source and scenario on the ISS, still trusting the ISS itself |
| With `--source`, the certificate is bound to the exact assembled image bytes | That the program was actually loaded and ran on silicon |
| Separately, `test_timing_certificates_match_rtl` shows ISS pin-edge lists match RTL top-level pins, `test_workbench_capture` shows the RTL capture stores follow the 10-cycle cadence, and `test_role_handoff_live_swap_and_back` shows the RTL handoff store contexts and offsets | A formal equivalence proof for arbitrary firmware or a generic RTL witness/checker link |

The RTL cross-checks are deliberately separated: the certificate's checker does not need a
simulator, and the cocotb tests are the bridge from the ISS witness claims to RTL behavior.
`test_glitch_inject` checks the glitch certificate's RTL counterpart: swept edge spacing,
the issuing contexts of the two writes, the odd-deadline order flip, and the
single-context 80 ns spacing limit.
A future extension could export an RTL witness and run the same checker on it; that is not
claimed here.

`sw/tests/test_pathcheck.py` covers the static fragment checker: exact agreement with the
three deterministic protocol certificates, a constant-counted loop, equal-cost rejoining
branches, the jitter-bug negative control, rejection of `WAITPIN` and dynamic loops, and
the CLI summary/error paths.

## Tests

`sw/tests/test_timing.py` covers:

- synthetic perfect grids, one-cycle errors, tolerance boundaries, period boundaries,
  `skip_first`/`skip_last`, pulse widths, gated checks and offsets;
- `write_cadence` pass/fail, tolerance boundaries, missing/duplicate/wrong-context/
  out-of-order stores, per-store `contexts`, explicit `offsets`, and spec validation;
- scenario parsing/validation and the real workbench finite-scenario certificate
  (8 samples at cycles 13,351..13,421, values `[1,1,5,5,1,1,5,5]`);
- the real role-handoff finite-scenario certificate (8 stores at cycles
  15,929..16,000, per-store contexts `[1,1,1,1,0,0,0,0]`, offsets
  `[0,10,20,30,41,51,61,71]`, values `[5,5,1,1,5,5,1,1]`) and tampering of its context
  sequence, offsets, witnesses and stored checks;
- spec validation errors;
- the three protocol certificates, the workbench certificate, the role-handoff
  certificate and the glitch-inject certificate, determinism, and Markdown/JSON output;
- `wait_deadline` parity, context selection, equal-deadline checks, missing-deadline
  rejection, and the glitch-inject certificate passing for width 1 and width 3 while
  rejecting an odd position/deadline;
- self-contained verification without a source, source-bound verification, and `--replay`
  reproduction of all six shipped certificates plus rejection of witness edits that plain
  verification accepts;
- tamper rejection: changed witness edge, non-alternating edges, edited verdict/check/slack,
  edited contract without matching digest, wrong source image, wrong certificate format;
- scenario tampering (digest, input value/cycle/order, horizon, deletion) and
  data-memory-write tampering (missing/duplicate/out-of-order/aligned/range/size/value/
  instruction mismatch);
- a deliberately broken UART timing constant (`UART_TX_BIT_WAIT` changed from 206 to 204)
  that makes generation fail and whose valid certificate of failure also verifies as a
  failing claim, plus a broken workbench cadence spec whose failing certificate verifies as
  a failing claim;
- CLI `--check`, `--verify`, `--quiet` and `--output` paths.

The RTL-side evidence is `test_timing_certificates_match_rtl` in `test/test_protocols.py`
for pin edges, the data-memory write monitor in `test/test_workbench.py` for the
workbench store cadence, and the write-port/issuer-context monitor in
`test/test_role_handoff.py` for the live handoff.
