"""Command-line entry point for explicit, read-only channel analysis."""

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from . import __version__


def _outputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", type=Path, required=True, help="New run directory (never overwritten)")
    parser.add_argument("--source-root", type=Path, action="append", default=[],
                        help="Additional source directory to protect from writes; repeatable")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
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

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    if args.command == "analyze" and (args.overrides is None) != (args.raw is None):
        analyze.error("--raw requires --overrides; the other source modes do not take --overrides")

    # Help, version and usage errors do not import the solver or the adapter.
    from .contracts import to_document
    from .pipeline.analysis import analyze_run, capture_run

    options = vars(args).copy()
    command = options.pop("command")
    result = capture_run(**options) if command == "capture" else analyze_run(**options)
    loaded = result.run
    print(json.dumps({
        "id": loaded.run.id if loaded else None,
        "status": loaded.run.status if loaded else "FAILED",
        "comparison_key": loaded.run.comparison_key if loaded else None,
        "manifest_sha256": loaded.manifest_sha256 if loaded else None,
        "diagnostics": to_document(result.diagnostics),
    }, allow_nan=False))
    if result.exit_code:
        codes = ", ".join(dict.fromkeys(item.code for item in result.diagnostics.items if item.blocking))
        print(f"jlcsipi {command}: error: {codes}", file=sys.stderr)
    return result.exit_code
