"""Run the public V01 benchmark protocol from a source checkout."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import sys

from analytic import plates, t1, t2, t3


HERE = Path(__file__).resolve().parent
TOLERANCES = HERE / "tolerances-v1.json"
FREEZE = HERE / "sections-v1.freeze.json"
MATRIX = HERE.parent / "sections-v1.csv"
FIELDNAMES = (
    "id", "split", "kind", "width_mm", "gap_mm", "trace_mm", "lower_mm", "upper_mm", "coat_mm", "er"
)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sections(matrix=MATRIX):
    frozen = json.loads(FREEZE.read_text(encoding="utf-8"))
    raw = matrix.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != frozen["sha256"]:
        raise ValueError(f"section matrix SHA-256 mismatch: expected {frozen['sha256']}, got {actual}")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
    rows = list(reader)
    if tuple(reader.fieldnames or ()) != FIELDNAMES or any(
        None in row or any(v is None for v in row.values()) for row in rows
    ):
        raise ValueError("section matrix columns do not match v1")
    expected = [
        (case, kind, split)
        for kind, splits in frozen["groups"].items()
        for split, ids in splits.items()
        for case in ids
    ]
    if sorted((r["id"], r["kind"], r["split"]) for r in rows) != sorted(expected):
        raise ValueError("section matrix does not match frozen IDs, kinds and splits")
    return frozen, rows


def section_references(case):
    frozen, rows = verify_sections()
    dev = {row["id"]: row for row in rows if row["split"] == "dev"}
    if case is not None and case not in dev:
        raise ValueError("public section references accept only frozen dev IDs: " + ", ".join(dev))

    import numpy
    import scipy
    from section_fem import BOUNDARY_REL_MAX, GRID_REL_MAX, RESIDUAL_REL_MAX, converged_reference

    results = []
    for row in dev.values() if case is None else (dev[case],):
        try:
            results.append(converged_reference(row))
        except ValueError as exc:
            raise ValueError(f"{row['id']}: {exc}") from exc
    return {
        "format_version": 1,
        "method": "V01 Q1-FEM odd half-domain energy (reference only)",
        "matrix_sha256": frozen["sha256"],
        "split": "dev",
        "python_version": sys.version.split()[0],
        "numpy_version": numpy.__version__,
        "scipy_version": scipy.__version__,
        "file_sha256": {p.name: sha256(p) for p in (
            Path(__file__), HERE / "section_fem.py", HERE / "analytic.py", FREEZE, TOLERANCES
        )},
        "reference_quality_limits": {
            "fine_grid_relative_change_max": GRID_REL_MAX,
            "far_boundary_relative_change_max": BOUNDARY_REL_MAX,
            "relative_residual_max": RESIDUAL_REL_MAX,
        },
        "results": results,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="check the frozen CSV bytes and split IDs")
    verify.add_argument("--matrix", type=Path, default=MATRIX, help="optional copy of the frozen CSV")
    analytic = commands.add_parser("analytic", help="emit closed-form oracles as finite JSON")
    cases = {"T1": t1, "T2": t2, "T3": t3}
    analytic.add_argument("--case", choices=("plates", *cases), help="default: every analytic case")
    analytic.add_argument("--curves", action="store_true", help="include numerical curves and PRBS bits")
    sections = commands.add_parser("sections", help="emit independently computed dev references as JSON")
    sections.add_argument("--case", metavar="DEV_ID", help="default: all 8 development sections")
    args = cli.parse_args()
    try:
        if args.command == "verify":
            result, _ = verify_sections(args.matrix)
        elif args.command == "analytic":
            selected = (args.case,) if args.case else ("plates", *cases)
            result = {
                "format_version": 1,
                "tolerances_sha256": sha256(TOLERANCES),
                "analytic_sha256": sha256(HERE / "analytic.py"),
                "cases": {c: plates() if c == "plates" else cases[c](args.curves) for c in selected},
            }
        else:
            result = section_references(args.case)
        data = json.dumps(result, ensure_ascii=True, allow_nan=False, indent=2)
    except ImportError as exc:
        cli.error(f"{exc}; use the repository's locked Python environment for FEM")
    except (ValueError, OSError) as exc:
        cli.error(str(exc))
    print(data)


if __name__ == "__main__":
    main()
