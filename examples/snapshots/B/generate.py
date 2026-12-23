"""Generate B02 synthetic K02 inputs. Never read or write native board data."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from jlceda_sipi.contracts import ContractError, Limits, RawBoard, Selection, from_document


ROOT = Path(__file__).resolve().parents[3]
FREEZE_COMMIT = "15ea7169f3e7c0121966b89a9b44fb018a3e98a8"
DESIGN_SHA256 = {
    "examples/boards/B/design.v1.json": "fddd1aeb8a33001f6e8d60f748479397fab101c9290585fc047ed398a863e56c",
    "examples/boards/C/design.v1.json": "3688af4069bdf5e051062611a523ee73260accaa901d028cbfe4284a70b11680",
}


def read_frozen(path, expected_sha256):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected_sha256:
        raise ValueError(f"Frozen design SHA-256 mismatch: {path.name}")
    return json.loads(data)


def _rectangle(bounds, scale):
    xmin, ymin, xmax, ymax = bounds
    return [[x / scale, y / scale] for x, y in
            ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax))]


def _raw_for_revision(design, revision):
    scale = design["units"]["nm_per_mm"]
    stack = design["profile"]
    signal = stack["signal_layer"]
    reference = stack["reference_layer"]
    net = stack["reference_net"]
    centerlines = design["centerlines"]
    x_positions = centerlines["x_breakpoints_nm"]
    reference_design = design["reference"]
    selection = {
        "version": "1.0",
        "pair": {
            side: {key: centerlines[side][key] for key in ("net", "from_pad", "to_pad")}
            for side in ("p", "n")
        },
    }
    lines, pads = [], []
    dx, dy = (length // 2 for length in design["pad_size_xy_nm"])
    fixed = design["fixed_width_nm"]
    middle = design["revisions"][revision]["s2_width_nm"]
    for side in ("p", "n"):
        leg = centerlines[side]
        y = leg["y_nm"]
        for end, x in (("from_pad", x_positions[0]), ("to_pad", x_positions[-1])):
            endpoint = leg[end]
            pads.append({
                "id": "B-PAD-" + endpoint,
                "endpoint": endpoint,
                "net": leg["net"],
                "layers": [signal],
                "center": [x / scale, y / scale],
                "copper": [{"outline": _rectangle((x - dx, y - dy, x + dx, y + dy), scale)}],
            })
        for i, segment in enumerate(design["segments"]):
            width = middle if segment["id"] == design["defect"]["segment_id"] else fixed
            lines.append({
                "id": segment[f"{side}_design_id"],
                "net": leg["net"],
                "layer": signal,
                "start": [x_positions[i] / scale, y / scale],
                "end": [x_positions[i + 1] / scale, y / scale],
                "width": width / scale,
                "locked": segment["locked"],
            })
    pads.append({
        "id": "B-GND-ANCHOR",
        "endpoint": "G1.1",
        "net": net,
        "layers": [reference],
        "center": [d / scale for d in reference_design["ground_pad_center_nm"]],
    })
    outline = _rectangle(reference_design["pour_design_rect_nm"], scale)
    return {
        "version": "1.0",
        "kind": "synthetic",
        "board_id": "synthetic:" + design["board_family"],
        "revision": revision,
        "coordinates_unit": "mm",
        "stack_unit": "mm",
        "x_positive": design["axes"]["x_positive"],
        "y_positive": design["axes"]["y_positive"],
        "selection": selection,
        "layers": [
            {"id": signal, "kind": "copper", "thickness": stack["signal_copper_nm"] / scale},
            {"id": stack["dielectric_layer"], "kind": "dielectric",
             "thickness": stack["dielectric_nm"] / scale, "er": stack["er"]},
            {"id": reference, "kind": "copper", "thickness": stack["reference_copper_nm"] / scale},
        ],
        "pads": pads,
        "lines": lines,
        "arcs": [],
        "vias": [],
        "pours": [{
            "id": "B-SYNTHETIC-L2-FILL",
            "parent_id": "B-SYNTHETIC-L2-POUR",
            "layer": reference,
            "net": net,
            # Explicit synthetic polygon, not an editor outline or copied cache.
            "fill_status": "known",
            "fills": [{"outline": outline, "holes": []}],
        }],
    }


def _variant(base, limits, name, variant, scale):
    raw = deepcopy(base)
    options = deepcopy(limits)
    change = variant["change"]
    if change == "width-cap-only":
        options["max_total_width_nm"] = variant["max_total_width_nm"]
        return raw, options  # Same RawBoard bytes as B0; only the cap changes.
    raw["revision"] = name
    if change == "remove-layer-thickness":
        layer, = (row for row in raw["layers"] if row["id"] == variant["layer_id"])
        del layer["thickness"]
    elif change == "add-t-branch":
        branch = variant["branch"]
        raw["lines"].append({
            "id": branch["design_id"], "net": branch["net"], "layer": branch["layer"],
            "start": [d / scale for d in branch["start_nm"]],
            "end": [d / scale for d in branch["end_nm"]],
            "width": branch["width_nm"] / scale, "locked": True,
        })
    elif change == "add-hole-to-known-fill":
        copper, = raw["pours"][0]["fills"]
        copper["holes"].append(_rectangle(variant["hole_rect_nm"], scale))
    else:
        raise ValueError(f"Unknown frozen change: {change}")
    return raw, options


def _as_json(document):
    return (json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def _inputs():
    design, controls = (read_frozen(ROOT / path, digest) for path, digest in DESIGN_SHA256.items())
    limits = design["limits"]
    scale = design["units"]["nm_per_mm"]
    cases = {name: (_raw_for_revision(design, name), limits) for name in design["revisions"]}
    baseline, _ = cases[controls["baseline"]["revision"]]
    for name, variant in controls["variants"].items():
        cases[name] = _variant(baseline, limits, name, variant, scale)

    overrides = {
        "reference_net": design["profile"]["reference_net"],
        "return_margin_m": 0,
        "return_band_m": [nm / (1000 * scale) for nm in design["reference"]["check_rect_nm"]],
        "coat": {
            "thickness_m": design["profile"]["coat_nm"] / (1000 * scale),
            "source": "B02 frozen synthetic design",
        },
    }
    files = {"overrides.json": _as_json(overrides)}
    for name, (raw, options) in cases.items():
        for filename, contract, document in (
            ("raw.json", RawBoard, raw),
            ("selection.json", Selection, raw["selection"]),
            ("limits.json", Limits, options),
        ):
            # Missing dielectric thickness is valid *raw evidence*. This check
            # only applies K02, not D03/D04 model support or any physical solver.
            from_document(contract, document)
            files[f"{name}/{filename}"] = _as_json(document)
    return files


def _write_exclusive(path, data):
    with path.open("xb") as stream:
        stream.write(data)


def generate(output):
    """Verify the frozen bytes, validate K02 inputs and emit a fresh directory."""
    files = _inputs()
    index = {
        "format": "B02.synthetic-inputs.v1",
        "kind": "synthetic",
        "freeze_commit": FREEZE_COMMIT,
        "design_sha256": DESIGN_SHA256,
        "file_sha256": {name: sha256(data).hexdigest() for name, data in files.items()},
    }
    # No parents=True, no overwrite and no deletion on failure. The portable
    # input index is deliberately last and is not a K03 run manifest.
    output.mkdir()
    for folder in sorted({Path(name).parent for name in files} - {Path(".")}):
        (output / folder).mkdir()
    for name, data in files.items():
        _write_exclusive(output / name, data)
    _write_exclusive(output / "fixture-inputs.json", _as_json(index))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New (nonexistent) directory with an existing parent")
    output = parser.parse_args().output
    try:
        generate(output)
    except (OSError, ValueError, ContractError) as exc:
        parser.exit(2, f"B02 synthetic input generation failed: {exc}\n")
    print("Generated B02 synthetic inputs; see fixture-inputs.json.")


if __name__ == "__main__":
    main()
