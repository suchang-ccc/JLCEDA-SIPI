"""Command-line entry point for explicit, read-only channel workflows."""

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from . import __version__


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, redact_errors=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.redact_errors = redact_errors

    def error(self, message):
        super().error("invalid arguments; see --help" if self.redact_errors else message)


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("duplicate option")
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def _inspect_pads(args: argparse.Namespace) -> int:
    def reject(code, message):
        print(f"jlcsipi inspect-pads: error: {message}", file=sys.stderr)
        return code

    try:
        from .pipeline.analysis import _Failure, inspect_pads
    except ImportError:
        return reject(3, "Offline pad inspection is not available in this installation")
    try:
        payload = inspect_pads(
            capture=args.capture, manifest_sha256=args.manifest_sha256,
            pcb_input=getattr(sys.stdin, "buffer", None), expected=args.expected,
        )
    except _Failure as exc:
        # This operation exposes only fixed messages, never the original diagnostics.
        return reject(exc.exit_code, exc.diagnostics.items[0].message)
    except KeyboardInterrupt:
        return reject(130, "Interrupted")
    except Exception:
        # Do not print an unexpected exception or traceback containing local evidence.
        return reject(3, "Unexpected offline pad inspection failure")
    try:
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
    except (AttributeError, OSError, ValueError):
        return reject(3, "Cannot emit UTF-8 witness on stdout")
    return 0


def _outputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", type=Path, required=True, help="New run directory (never overwritten)")
    parser.add_argument("--source-root", type=Path, action="append", default=[],
                        help="Additional source directory to protect from writes; repeatable")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(
        prog="jlcsipi",
        description="JLCEDA-SIPI differential channel tool.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")

    capture = commands.add_parser(
        "capture", help="Read an already open and saved PCB without switching documents",
        allow_abbrev=False,
    )
    capture.add_argument("--session", required=True, help="Explicit existing JLCEDA session ID")
    capture.add_argument("--project", type=Path, required=True, help=".eprj3 index or its unambiguous directory")
    capture.add_argument("--board-uuid", required=True, help="PCB document UUID")
    capture.add_argument("--board-file", required=True, help="Project-relative PCB path, e.g. pcb/selected.epcb2")
    capture.add_argument("--selection", type=Path, required=True, help="v1 four-pad Selection JSON")
    capture.add_argument("--overrides", type=Path, required=True,
                         help="D04 JSON options (requires reference_net and return_margin_m)")
    capture.add_argument("--with-copper-witness", action="store_true",
                         help="Save copper-witness.json as evidence only; does not certify coverage or produce a snapshot")
    _outputs(capture)

    inspect = commands.add_parser(
        "inspect-pads", help="Verify saved PCB pad-center candidates offline",
        description="Emit only the independent pad-center witness on stdout (UTF-8 JSON). "
                    "Rechecks any native copper attachment without certifying effective copper. "
                    "Does not modify the capture, read an editor session or qualify a board.",
        epilog="Obtain the manifest SHA-256 independently from the trusted capture producer or "
               "archive record; hashing the same untrusted directory does not authenticate it. "
               "Pipe the original, unmodified PCB bytes to stdin in binary mode.",
        allow_abbrev=False, redact_errors=True,
    )
    inspect.add_argument("--capture", action=_Once, type=Path, required=True, help="Published K04 capture directory")
    inspect.add_argument("--manifest-sha256", action=_Once, required=True, metavar="SHA",
                         help="Independently obtained lowercase SHA-256 of the original manifest bytes")
    inspect.add_argument("--source-pcb-stdin", action=_Once, nargs=0, required=True,
                         help="Explicitly read original PCB bytes from binary stdin (max 16 MiB)")
    inspect.add_argument("--expected", action=_Once, type=Path, metavar="FILE",
                         help="Optional independent pad-center witness to check (max 64 KiB)")

    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "inspect-pads":
        # Parse this subcommand separately so argparse doesn't echo unknown input on error.
        return _inspect_pads(inspect.parse_args(argv[1:]))

    analyze = commands.add_parser(
        "analyze", help="Solve a supported path offline and publish its evidence",
        allow_abbrev=False,
    )
    source = analyze.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="A normalized v1 Snapshot JSON")
    source.add_argument("--raw", type=Path, help="A v1 RawBoard JSON; requires --overrides")
    source.add_argument("--capture", type=Path, help="Complete capture run to verify and replay, not a live read")
    analyze.add_argument("--overrides", type=Path, help="Explicit D04 JSON options for --raw only")
    analyze.add_argument("--setup", type=Path, required=True, help="Complete v1 electrical Setup JSON")
    analyze.add_argument("--mesh", type=Path, help="v1 MeshPolicy JSON; omitted uses the recorded K04 default")
    _outputs(analyze)

    optimize = commands.add_parser(
        "optimize", help="Evaluate a finite process grid from a verified analysis",
        epilog="Example: jlcsipi optimize --run runs/B0 --limits limits.json --out runs/B-plan",
        allow_abbrev=False,
    )
    optimize.add_argument("--run", type=Path, required=True, help="Complete K04 analysis directory")
    optimize.add_argument("--limits", type=Path, required=True, help="Original v1 Limits JSON")
    optimize.add_argument("--capture", type=Path, help="Explicit pinned parent of a capture-backed analysis")
    _outputs(optimize)

    compare = commands.add_parser(
        "compare", help="Compare an original, a plan and a distinctly captured actual revision",
        epilog=("Example: jlcsipi compare --base runs/B0 --plan runs/B-plan --actual runs/B1 "
                "--base-capture runs/B0-input --actual-capture runs/B1-input --out runs/B-diff"),
        allow_abbrev=False,
    )
    compare.add_argument("--base", type=Path, required=True, help="Original K04 analysis directory")
    compare.add_argument("--plan", type=Path, required=True, help="K05 KEEP or CHANGE plan directory")
    compare.add_argument("--actual", type=Path, required=True, help="Independently captured K04 analysis directory")
    compare.add_argument("--base-capture", type=Path, help="Explicit pinned capture parent of --base")
    compare.add_argument("--actual-capture", type=Path, help="Explicit pinned capture parent of --actual")
    _outputs(compare)

    report = commands.add_parser(
        "report", help="Render verified product evidence as self-contained offline HTML",
        epilog="Example: jlcsipi report --run runs/B-diff --out runs/B-report",
        allow_abbrev=False,
    )
    report.add_argument("--run", type=Path, required=True,
                        help="Published analyze, optimize or compare run; published failures show diagnostics")
    _outputs(report)

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    if args.command == "analyze" and (args.overrides is None) != (args.raw is None):
        analyze.error("--raw requires --overrides; the other source modes do not take --overrides")
    if args.command == "compare" and (args.base_capture is None) != (args.actual_capture is None):
        compare.error("--base-capture and --actual-capture must be provided together")

    # Help, version and usage errors do not import the solver or the adapter.
    from .contracts import to_document

    options = vars(args).copy()
    command = options.pop("command")
    if command in ("capture", "analyze"):
        from .pipeline.analysis import analyze_run, capture_run

        result = (capture_run if command == "capture" else analyze_run)(**options)
    else:
        from .pipeline.decisions import compare_run, optimize_run, report_run

        result = {"optimize": optimize_run, "compare": compare_run, "report": report_run}[command](**options)
    loaded = result.run
    summary = {
        "id": loaded.run.id if loaded else None,
        "status": loaded.run.status if loaded else "FAILED",
        "comparison_key": loaded.run.comparison_key if loaded else None,
        "manifest_sha256": loaded.manifest_sha256 if loaded else None,
        "diagnostics": to_document(result.diagnostics),
    }
    if command in ("optimize", "compare"):
        summary["decision" if command == "optimize" else "diff"] = result.business_status
    print(json.dumps(summary, allow_nan=False))
    if result.exit_code:
        codes = ", ".join(dict.fromkeys(item.code for item in result.diagnostics.items if item.blocking))
        print(f"jlcsipi {command}: error: {codes}", file=sys.stderr)
    return result.exit_code
