"""Independent design-time reference for the three frozen B02 synthetic sections only."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
ORACLES = HERE.parents[2] / "benchmarks/protocol"
DESIGN_SHA256 = "fddd1aeb8a33001f6e8d60f748479397fab101c9290585fc047ed398a863e56c"
ORACLE_SHA256 = {
    "analytic.py": "45f7fc7f6fbc6606eec458a93fa63e08e4a0a5be3006d9411d7c839fb4eff468",
    "section_fem.py": "340d2f88af2b63369d4a32183307f1c3f025a829a63ab61f0a70d0ad2ced83dd",
}


def frozen(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"Unexpected reference input: {path.name}")
    return data


def reference():
    design = json.loads(frozen(HERE / "design.v1.json", DESIGN_SHA256))
    for name, digest in ORACLE_SHA256.items():
        frozen(ORACLES / name, digest)
    # V01's standalone scripts import their helper by name. No product imports,
    # frozen section matrix, external models or user-supplied geometry here.
    sys.path.insert(0, str(ORACLES))
    try:
        import analytic
        import section_fem
    finally:
        sys.path.pop(0)
    if any(Path(m.__file__).resolve() != ORACLES / f"{m.__name__}.py" for m in (analytic, section_fem)):
        raise ValueError("Unexpected finite-element reference implementation")

    stack = design["profile"]
    scale = design["units"]["nm_per_mm"]
    sections = {}
    for name, dims in design["revisions"].items():
        # Run the independent Q1 solver's original refinement, boundary and
        # residual checks without accepting a partial result.
        sections[name] = section_fem.converged_reference({
            "id": name, "kind": "microstrip",
            "width_mm": dims["s2_width_nm"] / scale, "gap_mm": dims["s2_gap_nm"] / scale,
            "trace_mm": stack["signal_copper_nm"] / scale, "coat_mm": stack["coat_nm"] / scale,
            "lower_mm": stack["dielectric_nm"] / scale, "upper_mm": "", "er": stack["er"],
        })

    limits = design["limits"]
    target = limits["target_ohm"]
    fixed = (design["fixed_width_nm"], design["fixed_gap_nm"])
    dims = design["revisions"]["B1"]
    if fixed != (dims["s2_width_nm"], dims["s2_gap_nm"]):
        raise ValueError("B1 is not the frozen uniform control")
    outer = sections["B1"]["reference"]["zdiff_ohm"]
    paths = {}
    for name, solution in sections.items():
        values = (outer, solution["reference"]["zdiff_ohm"], outer)
        errors = [abs(z - target) / target for z in values]
        paths[name] = {
            "segment_zdiff_ohm": values,
            "worst_error_fraction": max(errors),
            "worst_segments": [s["id"] for s, e in zip(design["segments"], errors, strict=True)
                               if e == max(errors)],
        }
    initial = paths["B0"]["worst_error_fraction"]
    if initial <= limits["max_impedance_rel_error"] or paths["B0"]["worst_segments"] != ["s2"]:
        raise ValueError("B0 does not exhibit the frozen out-of-limit neck")
    for name in ("Bwrong", "B1"):
        paths[name]["change_from_B0_fraction"] = (initial - paths[name]["worst_error_fraction"]) / initial
    if (paths["B1"]["worst_error_fraction"] > limits["max_impedance_rel_error"]
            or paths["B1"]["change_from_B0_fraction"] < design["expected"]["repair_min_predicted_improvement_fraction"]):
        raise ValueError("Uniform B1 does not meet the design-time electrical expectation")
    return {
        "scope": "B02 synthetic design only; independent Q1 calculation, not an observed revision",
        "design_sha256": DESIGN_SHA256, "oracle_sha256": ORACLE_SHA256, "target_ohm": target,
        "paths": paths, "sections": sections,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(reference(), allow_nan=False, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f"B02 reference unavailable: {error}\n")
