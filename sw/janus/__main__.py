"""Command-line front end for the JANUS toolchain.

    python -m janus asm programs/hello.s -o hello.bin
    python -m janus run programs/hello.s --trace
    python -m janus disasm hello.bin
    python -m janus isa
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .assembler import AsmError, assemble_file
from .flash import FlashError, load_image_file, send_image
from .isa import default_isa
from .iss import IssError, Machine
from .pathcheck import PathCheckError, check_paths
from .timing import (
    TimingError,
    certify_file,
    replay_certificate_file,
    verify_certificate_file,
)


def _load_isa():
    try:
        return default_isa()
    except OSError as exc:
        print(f"error: cannot read isa/isa.yaml: {exc}", file=sys.stderr)
        raise SystemExit(2)


def cmd_asm(args: argparse.Namespace) -> int:
    isa = _load_isa()
    program = assemble_file(args.source, isa, check_size=not args.no_size_check)
    if args.hex:
        text = program.to_hex()
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
    else:
        data = program.to_bytes()
        if args.output:
            Path(args.output).write_bytes(data)
        else:
            sys.stdout.buffer.write(data)
    if args.symbols:
        for name, value in sorted(program.symbols.items(), key=lambda item: item[1]):
            print(f"{value:04x} {name}", file=sys.stderr)
    return 0


def cmd_disasm(args: argparse.Namespace) -> int:
    isa = _load_isa()
    path = Path(args.image)
    if path.suffix in (".hex", ".txt"):
        words = [int(line, 16) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        data = path.read_bytes()
        words = [int.from_bytes(data[i : i + 4], "little") for i in range(0, len(data) - 3, 4)]
    for pc, word in enumerate(words):
        try:
            insn, fields = isa.decode_word(word)
        except ValueError:
            print(f"{pc:04x}: {word:08x}  .word {word:#010x}")
            continue
        parts = []
        index = 0
        while index < len(insn.operands):
            op = insn.operands[index]
            value = fields.get(op.field, 0)
            if op.kind == "memoff":
                base = fields.get(insn.operands[index + 1].field, 0)
                parts.append(f"{value}({isa.reg_names[base]})")
                index += 2
                continue
            if op.kind == "membase":
                index += 1
                continue
            if op.kind == "reg":
                parts.append(isa.reg_names[value])
            elif op.kind == "label":
                bits = op.bits or 16
                sign = 1 << (bits - 1)
                offset = (value ^ sign) - sign
                parts.append(f"{pc + offset}")
            else:
                parts.append(str(value))
            index += 1
        print(f"{pc:04x}: {word:08x}  {insn.name:<7} {', '.join(parts)}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    isa = _load_isa()
    program = assemble_file(args.source, isa)
    entry0 = program.symbols.get(args.entry0, 0) if args.entry0 else 0
    entry1 = None
    if args.entry1:
        if args.entry1 not in program.symbols:
            print(f"error: no label {args.entry1!r}", file=sys.stderr)
            return 2
        entry1 = program.symbols[args.entry1]
    machine = Machine(isa, program, entry0=entry0, entry1=entry1)
    machine.run(args.cycles)
    for event in machine.trace:
        if args.trace:
            writes = " ".join(f"r{reg}={value:#x}" for reg, value in event.writes.items())
            print(f"{event.cycle:6d} ctx{event.context} {event.pc:04x} {event.mnemonic:<7} {writes}")
    print(f"halted={machine.all_halted()} cycles={machine.cycle}")
    for context in machine.contexts:
        print(
            f"ctx{context.index}: issued={context.cycles_issued} pc={context.pc:04x} "
            f"halted={context.halted} regs="
            + " ".join(f"{value:#x}" for value in context.regs)
        )
    data = machine.data[: args.dump]
    if args.dump:
        print("data:", data.hex())
    return 0


def _emit_timing(certificate, args: argparse.Namespace, *, verifying: bool) -> None:
    if args.format == "json":
        text = certificate.to_json()
    else:
        text = certificate.to_markdown()
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    elif not args.quiet:
        sys.stdout.write(text)
    if args.quiet:
        result = "PASS" if certificate.passed else "FAIL"
        if verifying:
            result = "VERIFIED " + result
        slack = "n/a" if certificate.min_slack is None else str(certificate.min_slack)
        print(
            f"{certificate.name}: {result} "
            f"({len(certificate.checks)} checks, {certificate.cycles} cycles, "
            f"min slack {slack})"
        )


def cmd_timing(args: argparse.Namespace) -> int:
    if args.source is not None and args.source_option is not None:
        print("error: give the source program only once", file=sys.stderr)
        return 2
    source = args.source_option if args.source_option is not None else args.source
    if args.verify is not None:
        if args.spec is not None:
            print("error: --spec cannot be used with --verify", file=sys.stderr)
            return 2
        if args.replay:
            if source is None:
                print("error: --replay needs --source PROGRAM", file=sys.stderr)
                return 2
            certificate = replay_certificate_file(args.verify, source=source)
        else:
            certificate = verify_certificate_file(args.verify, source=source)
        _emit_timing(certificate, args, verifying=True)
        return 0 if certificate.passed else 1

    if args.replay:
        print("error: --replay requires --verify CERTIFICATE", file=sys.stderr)
        return 2
    if source is None:
        print("error: timing needs a source program (or --verify CERTIFICATE)", file=sys.stderr)
        return 2
    spec_path = args.spec
    if spec_path is None:
        spec_path = source.with_suffix(".timing.yaml")
    if not spec_path.exists():
        print(f"error: timing spec not found: {spec_path}", file=sys.stderr)
        return 2
    certificate = certify_file(
        source,
        spec_path,
        cycles=args.cycles,
        entry0=args.entry0,
        entry1=args.entry1,
    )
    _emit_timing(certificate, args, verifying=False)
    if args.check and not certificate.passed:
        return 1
    return 0



def cmd_pathcheck(args: argparse.Namespace) -> int:
    spec_path = args.spec
    if spec_path is None:
        spec_path = args.source.with_suffix(".timing.yaml")
    if not spec_path.exists():
        print(f"error: timing spec not found: {spec_path}", file=sys.stderr)
        return 2
    result = check_paths(
        args.source,
        spec_path,
        entry=args.entry,
        context=args.context,
        start_cycle=args.start_cycle,
        cycles=args.cycles,
        max_paths=args.max_paths,
        max_steps=args.max_steps,
    )
    if args.quiet:
        status = "PASS" if result.passed else "FAIL"
        slack = "n/a" if result.min_slack is None else str(result.min_slack)
        print(
            f"{result.name}: PATH CHECK {status} "
            f"({len(result.paths)} path{'s' if len(result.paths) != 1 else ''}, "
            f"{len(result.paths[0].checks) if result.paths else 0} checks, "
            f"min slack {slack})"
        )
    else:
        sys.stdout.write(result.to_markdown())
    return 0 if result.passed else 1


def cmd_isa(args: argparse.Namespace) -> int:
    isa = _load_isa()
    print(f"{isa.name} v{isa.version}: {len(isa.instructions)} instructions, {isa.context_count} contexts")
    for insn in sorted(isa.instructions.values(), key=lambda item: item.opcode):
        print(f"  {insn.opcode:#04x}  {insn.name:<7} {insn.format:<4} {insn.semantics}")
    return 0


def cmd_image(args: argparse.Namespace) -> int:
    isa = _load_isa()
    image = load_image_file(
        args.source,
        isa,
        entry0=args.entry0,
        entry1=args.entry1,
        data_path=args.data,
        verify_only=args.verify_only,
    )
    output = args.output or args.source.with_suffix(".img")
    output.write_bytes(image.blob)
    print(
        f"{output}: {len(image.blob)} bytes, {image.code_words} code words, "
        f"{image.data_words} data words, entry0={image.entry0}, entry1={image.entry1}"
    )
    return 0


def cmd_flash(args: argparse.Namespace) -> int:
    isa = _load_isa()
    image = load_image_file(
        args.source,
        isa,
        entry0=args.entry0,
        entry1=args.entry1,
        data_path=args.data,
        verify_only=args.verify_only,
    )
    print(
        f"sending {len(image.blob)} bytes to {args.port} at {args.baud} baud "
        f"(entry0={image.entry0}, entry1={image.entry1})",
        file=sys.stderr,
    )
    send_image(image, args.port, baud=args.baud)
    print("ok: image accepted")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="janus", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    asm = sub.add_parser("asm", help="assemble a source file")
    asm.add_argument("source", type=Path)
    asm.add_argument("-o", "--output", type=Path)
    asm.add_argument("--hex", action="store_true", help="write hexadecimal text instead of binary")
    asm.add_argument("--symbols", action="store_true", help="print the symbol table to stderr")
    asm.add_argument("--no-size-check", action="store_true")
    asm.set_defaults(func=cmd_asm)

    disasm = sub.add_parser("disasm", help="disassemble a binary or hex image")
    disasm.add_argument("image", type=Path)
    disasm.set_defaults(func=cmd_disasm)

    run = sub.add_parser("run", help="assemble and run a program on the ISS")
    run.add_argument("source", type=Path)
    run.add_argument("--cycles", type=int, default=None)
    run.add_argument("--trace", action="store_true")
    run.add_argument("--entry0", default=None)
    run.add_argument("--entry1", default=None)
    run.add_argument("--dump", type=int, default=0, help="hex dump this many bytes of data memory")
    run.set_defaults(func=cmd_run)

    isa_cmd = sub.add_parser("isa", help="print the instruction set")
    isa_cmd.set_defaults(func=cmd_isa)

    timing = sub.add_parser(
        "timing", help="emit or verify a timing certificate for a program"
    )
    timing.add_argument(
        "source",
        type=Path,
        nargs="?",
        help="program source (required unless --verify is given)",
    )
    timing.add_argument(
        "--source",
        dest="source_option",
        type=Path,
        help="program source for --verify image binding (alternative to the positional source)",
    )
    timing.add_argument(
        "--verify",
        type=Path,
        metavar="CERTIFICATE",
        help="verify an existing JSON certificate instead of generating one",
    )
    timing.add_argument("--spec", type=Path, help="timing YAML (default: <source>.timing.yaml)")
    timing.add_argument("--format", choices=("markdown", "json"), default="markdown")
    timing.add_argument("-o", "--output", type=Path)
    timing.add_argument("--cycles", type=int, default=None)
    timing.add_argument("--entry0", default=None, help="context 0 entry label or address")
    timing.add_argument("--entry1", default=None, help="context 1 entry label or address")
    timing.add_argument(
        "--replay",
        action="store_true",
        help="with --verify and --source: rerun the ISS and require its witness to match",
    )
    timing.add_argument("--check", action="store_true", help="exit non-zero if any check fails")
    timing.add_argument("--quiet", action="store_true", help="print only a one-line summary")
    timing.set_defaults(func=cmd_timing)

    pathcheck = sub.add_parser(
        "pathcheck",
        help="explore a bounded firmware path fragment and check timing on every path",
    )
    pathcheck.add_argument("source", type=Path)
    pathcheck.add_argument("--spec", type=Path, help="timing YAML (default: <source>.timing.yaml)")
    pathcheck.add_argument("--entry", default=None, help="entry label or address (default 0)")
    pathcheck.add_argument("--context", type=int, choices=(0, 1), default=0, help="context slot (default 0)")
    pathcheck.add_argument("--start-cycle", type=int, default=None, help="start cycle; default is the context parity")
    pathcheck.add_argument("--cycles", type=int, default=None, help="cycle horizon; defaults to spec scenario cycles if present")
    pathcheck.add_argument("--max-paths", type=int, default=64)
    pathcheck.add_argument("--max-steps", type=int, default=200_000)
    pathcheck.add_argument("--quiet", action="store_true", help="print only a one-line summary")
    pathcheck.set_defaults(func=cmd_pathcheck)

    image = sub.add_parser("image", help="build a boot image without uploading it")
    image.add_argument("source", type=Path)
    image.add_argument("-o", "--output", type=Path)
    image.add_argument("--entry0", default="0", help="context 0 entry label or address")
    image.add_argument("--entry1", default=None, help="context 1 entry label or address")
    image.add_argument("--data", type=Path, help="optional data-memory image")
    image.add_argument("--verify-only", action="store_true")
    image.set_defaults(func=cmd_image)

    flash = sub.add_parser("flash", help="build an image and upload it to a board")
    flash.add_argument("source", type=Path)
    flash.add_argument("--port", required=True, help="serial port, e.g. /dev/ttyUSB0")
    flash.add_argument("--baud", type=int, default=115200)
    flash.add_argument("--entry0", default="0", help="context 0 entry label or address")
    flash.add_argument("--entry1", default=None, help="context 1 entry label or address")
    flash.add_argument("--data", type=Path, help="optional data-memory image")
    flash.add_argument("--verify-only", action="store_true")
    flash.set_defaults(func=cmd_flash)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (AsmError, IssError, FlashError, TimingError, PathCheckError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
