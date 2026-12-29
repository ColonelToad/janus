# JANUS testbench

`test/` holds the cocotb pin-level suite and Tiny Tapeout harness. Independent UART, SPI
and I2C agents drive the real top-level pins; boot tests drive the UART bootloader; role
tests run the bridge, workbench, live role-handoff and supervisor firmware. The RTL suite
is 39 tests, with a separate 78-test Python toolchain suite under `sw/tests`. Gate-level
simulation adds one separate boot-smoke test (`test_gl.py`).

## Layout

- `test.py`, `test_boot.py`, `test_protocols.py` — core, lockstep, bootloader, protocol
  agents, timing certificates and RTL edge-list checks
- `test_bridge.py`, `test_workbench.py`, `test_role_handoff.py`, `test_supervisor.py` —
  role-fluid demos; `test_workbench_capture` monitors the RTL data-memory write port for
  the certificate's 10-cycle capture-store cadence, and
  `test_role_handoff_live_swap_and_back` checks per-store issuing contexts and offsets on
  that port during a live role swap
- `test_gl.py` — gate-level UART boot/pin smoke test
- `agents/` — pin-level UART, SPI and I2C agents
- `janus_harness.py` — shared clock, reset, program loading and RTL/ISS comparison helpers
- `tb.v` — testbench wrapper for `tt_um_coloneltoad_janus`
- `Makefile`, `requirements.txt` — cocotb/simulator setup

## How to run

From this directory, with the repository Python environment on `PATH` (for example
`PATH=../.venv/bin:$PATH`):

```sh
make WAVES=0        # full suite without writing tb.fst
make                # full suite with waveform output
make SIM=verilator  # use Verilator
```

Targeted modules and filters are faster while iterating:

```sh
make WAVES=0 COCOTB_TEST_MODULES=test_bridge
make WAVES=0 COCOTB_TEST_MODULES=test_protocols \
  COCOTB_TEST_FILTER=test_timing_certificates_match_rtl
```

The toolchain tests are run from the repository root:

```sh
python -m pytest sw/tests -q
```

## Gate-level simulation

The `gds` GitHub Actions workflow downloads the hardened netlist and runs `test_gl.py` via
the Tiny Tapeout gate-level action. Locally, point `GATES=yes` at the netlist and PDK:

1. Copy the final gate-level netlist to `gate_level_netlist.v`.
2. Set `PDK_ROOT` to the IHP Open PDK checkout.
3. Run:

```sh
make -B GATES=yes
```

This is a boot and pin smoke test on the netlist, not a full protocol rerun.

## Viewing waveforms

Using GTKWave:

```sh
gtkwave tb.fst tb.gtkw
```

Using Surfer:

```sh
surfer tb.fst
```
