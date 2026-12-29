# `sw/`

Host-side toolchain.

- `janus/isa.py` — loads `isa/isa.yaml` and exposes instruction/format tables
- `janus/assembler.py` — two-pass assembler with labels, expressions, directives and aliases
- `janus/iss.py` — cycle-accurate two-context instruction-set simulator
- `janus/timing.py` — timing-spec checker and certificate generator (`janus timing`)
- `janus/__main__.py` — `asm`, `run`, `disasm`, `isa`, `image`, `flash` and `timing` commands
- `tests/` — pytest suites for the ISA, assembler, ISS and timing certificates

The Python implementation is the reference toolchain. It integrates directly with cocotb
and keeps the feedback loop short. A C++ or Rust component will only be added where a
concrete need (speed or an existing library) justifies it.

Usage from the repository root:

```sh
pip install -r sw/requirements.txt
export PYTHONPATH=sw
python -m janus run programs/hello.s
python -m janus timing programs/uart_tx.s --check
python -m pytest sw/tests
```

Reusable firmware libraries live in `programs/lib/` (`io.inc`, `uart.inc`, `spi.inc`,
`i2c.inc`). A possible future addition here is `host/` for a dedicated demo-board loader;
serial upload is already available through `python -m janus flash`.
