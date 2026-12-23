"""Check B01 design arithmetic only; this cannot grade any observed PCB result."""

import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path


class SpecError(ValueError):
    def __init__(self, field, message):
        self.field = field
        super().__init__(f"{field}: {message}")


def require(condition, field, message):
    if not condition:
        raise SpecError(field, message)


def check_spec(rows):
    by_id = {}
    for row in rows:
        key = row["id"]
        require(key not in by_id, key, "duplicate specification item")
        require(not any(row[k] for k in ("editor_observed", "raw_value", "raw_unit")),
                key + ".editor_observed", "tracked specification must not contain claimed observations")
        by_id[key] = row

    def value(key, unit):
        require(key in by_id and by_id[key]["unit"] == unit, key, f"missing item or wrong unit ({unit})")
        nominal = by_id[key]["design_nominal"]
        require(bool(nominal.strip()), key, "empty design value")
        return nominal

    def dimension(key, unit="mm"):
        try:
            result = Decimal(value(key, unit))
        except InvalidOperation:
            raise SpecError(key, "expected a numeric design dimension") from None
        require(result.is_finite(), key, "a finite design dimension is required")
        return result

    pads = [value(f"{leg}_{port}_PAD", "pad") for leg in "PN" for port in ("TX", "RX")]
    require(len(set(pads)) == 4, "pads", "need four distinct named endpoint pads")
    require(value("P_NET", "net") != value("N_NET", "net"), "N_NET", "P and N networks must differ")
    require(value("SIGNAL_LAYER", "layer") != value("REFERENCE_LAYER", "layer"),
            "REFERENCE_LAYER", "need a distinct reference layer")
    require(value("REFERENCE_NET", "net") not in {value("P_NET", "net"), value("N_NET", "net")},
            "REFERENCE_NET", "reference network cannot be a signal network")
    for leg in "PN":
        length = dimension(f"{leg}_RX_X") - dimension(f"{leg}_TX_X")
        require(length > 0 and length == dimension(f"{leg}_LENGTH"),
                f"{leg}_LENGTH", "needs a uniform segment directed toward +X")
        require(dimension(f"{leg}_TX_Y") == dimension(f"{leg}_RX_Y"),
                f"{leg}_RX_Y", "expected a constant Y along each leg")
        require(dimension(f"{leg}_LINES", "count") == 1, f"{leg}_LINES", "one design trace per leg")
    for port in ("TX", "RX"):
        require(dimension(f"P_{port}_X") == dimension(f"N_{port}_X"),
                f"N_{port}_X", "P/N endpoint stations must align")

    pitch = dimension("P_TX_Y") - dimension("N_TX_Y")
    trace = dimension("P_WIDTH")
    require(pitch > 0 and pitch == dimension("PITCH"), "PITCH", "expected the distance between centerlines")
    require(trace > 0 and trace == dimension("N_WIDTH"), "N_WIDTH", "symmetrical positive widths required")
    require(pitch - trace > 0 and pitch - trace == dimension("GAP"),
            "GAP", "edge clearance is center pitch minus a trace width")
    require(pitch + trace == dimension("PAIR_WIDTH"), "PAIR_WIDTH", "outer width is center pitch plus a trace width")
    require(0 < dimension("PAD_Y") < pitch, "PAD_Y", "endpoint pads cannot touch across P/N")
    require(dimension("PAD_X") > 0, "PAD_X", "endpoint pads must have positive length")

    for axis in "XY":
        check_min, check_max = (dimension(f"CHECK_{axis}_{end}") for end in ("MIN", "MAX"))
        fill_min, fill_max = (dimension(f"FILL_{axis}_{end}") for end in ("MIN", "MAX"))
        coordinates = [dimension(f"{leg}_{port}_{axis}") for leg in "PN" for port in ("TX", "RX")]
        envelope = dimension(f"PAD_{axis}")
        if axis == "Y":
            envelope = max(envelope, trace)
        extent = envelope / 2
        require(0 <= fill_min <= check_min <= min(coordinates) - extent
                and max(coordinates) + extent <= check_max <= fill_max <= dimension("BOARD_" + axis),
                f"FILL_{axis}", "designed fill and check band must contain the trace copper and pads")
    for layer in ("L1_COPPER", "LOWER_DIELECTRIC", "L2_COPPER"):
        require(dimension(layer) > 0, layer, "positive layer thickness required")
    require(dimension("COAT") >= 0, "COAT", "coat thickness cannot be negative")
    require(dimension("ER", "ratio") >= 1, "ER", "relative permittivity must be at least 1")
    require(value("FILL_CONTINUITY", "state") == "continuous",
            "FILL_CONTINUITY", "A requires a designed continuous reference plane")


def reject_mutation(rows, field, column, invalid, expected):
    copy = [dict(row, **{column: invalid}) if row["id"] == field else row for row in rows]
    try:
        check_spec(copy)
    except SpecError as error:
        if error.field == expected:
            return
        raise
    raise SpecError(field, f"negative test for {column} did not fail")


def main():
    template = Path(__file__).with_name("manual-observation-v1.csv")
    with template.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    check_spec(rows)
    reject_mutation(rows, "GAP", "design_nominal", "0.254", "GAP")
    reject_mutation(rows, "FILL_X_MIN", "design_nominal", "4.5", "FILL_X")
    reject_mutation(rows, "N_TX_PAD", "design_nominal", "J1.1", "pads")
    reject_mutation(rows, "P_WIDTH", "editor_observed", "0.127", "P_WIDTH.editor_observed")
    # With narrower pads, the check band must still contain the wider trace.
    narrow_pads = [dict(row, design_nominal="0.050") if row["id"] == "PAD_Y" else row
                   for row in rows]
    check_spec(narrow_pads)
    reject_mutation(narrow_pads, "CHECK_Y_MAX", "design_nominal", "5.170", "FILL_Y")
    reject_mutation(narrow_pads, "CHECK_Y_MIN", "design_nominal", "4.830", "FILL_Y")
    print("PASS: B01 design dimensions and blank observation template; six negative checks. No EDA acceptance.")


if __name__ == "__main__":
    main()
