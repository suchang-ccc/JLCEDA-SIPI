"""Generate the original B01 native source in a new directory, without a pour cache."""

import argparse
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from check_spec import check_spec


NAME = "SIPI_A_Uniform"
TOP, BOTTOM, TOP_SILK, MASK, BOTTOM_MASK, OUTLINE, CORE = 1, 2, 3, 5, 6, 11, 361
MM_PER_MIL = Decimal("0.0254")
FOOTPRINT = "SIPI_Pair_Lands"
DEVICE = "SIPI_Pair_Terminals"


def original_id(label):
    return sha256(f"JLCEDA-SIPI/B01/{label}".encode()).hexdigest()[:16]


BOARD, PCB, FP, DEV = (original_id(label) for label in ("board", "pcb", "footprint", "device"))


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def mil(mm):
    return round(float(mm / MM_PER_MIL), 7)


def rect(x0, y0, x1, y1):
    return [mil(x0), mil(y0), "L", mil(x1), mil(y0), mil(x1), mil(y1),
            mil(x0), mil(y1), mil(x0), mil(y0)]


def load_spec():
    with Path(__file__).with_name("manual-observation-v1.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    check_spec(rows)
    return {row["id"]: row["design_nominal"] for row in rows}


def native_records(spec):
    records = []

    def atom(kind, data, identity=None):
        header = {"type": kind, "ticket": len(records) + 1}
        if identity is not None:
            header["id"] = encode(identity) if isinstance(identity, list) else identity
        records.append(encode(header) + "||" + encode(data) + "|")

    def document(kind, uuid):
        atom("DOCHEAD", {"docType": kind, "uuid": uuid, "client": original_id("authoring"),
                         "version": "1", "user": {}})

    def d(key):
        return Decimal(spec[key])

    def primitive(layer):
        return {"groupId": 0, "layerId": layer, "locked": False, "zIndex": -1}

    def canvas():
        atom("CANVAS", {
            "originX": 0, "originY": 0, "unit": "mm", "gridXSize": 10, "gridYSize": 10,
            "snapXSize": 1, "snapYSize": 1, "altSnapXSize": 0.0254, "altSnapYSize": 0.0254,
            "gridType": "GRID", "multiGridType": "NONE", "highlightValue": 0.5,
            "layerBrightness": "NORMAL",
        }, "CANVAS")

    def layer(number, kind, name, color):
        atom("LAYER", {
            "layerId": number, "layerType": kind, "layerName": name, "use": True,
            "show": True, "locked": False, "activeColor": color, "activateTransparency": 1,
            "inactiveColor": color, "inactiveTransparency": 1,
        }, ["LAYER", number])

    def phys(number, z_index, material, thickness, er=0):
        # Calibrated on 4.1.128: getStackup() reports these same values with unit "mil".
        atom("LAYER_PHYS", {
            "material": material, "thickness": mil(thickness), "permittivity": er,
            "lossTangent": 0, "isKeepIsland": False, "zIndex": z_index,
        }, ["LAYER_PHYS", number])

    def pad(identity, layer_id, number, x, y, w, h, net=""):
        atom("PAD", {
            **primitive(layer_id), "netName": net, "num": number, "centerX": mil(x),
            "centerY": mil(y), "padAngle": 0, "hole": None,
            "defaultPad": {"padType": "RECT", "width": mil(w), "height": mil(h), "radius": 0},
            "specialPad": [], "padOffsetX": 0, "padOffsetY": 0, "relativeAngle": 0,
            "plated": False, "padType": "TEST", "topSolderExpansion": None,
            "bottomSolderExpansion": None, "topPasteExpansion": None, "bottomPasteExpansion": None,
            "connectMode": None, "spokeSpace": None, "spokeWidth": None, "spokeAngle": None,
            "padLen": 0, "propagationDelay": 0,
        }, identity)

    zero = Decimal(0)
    midpoint = (d("P_TX_Y") + d("N_TX_Y")) / 2
    pad_ids = {leg: original_id(f"footprint.pad.{leg}") for leg in "PN"}

    document("FOOTPRINT", FP)
    atom("META", {"title": FOOTPRINT, "description": "Original B01 rectangular test lands",
                  "tags": [], "source": ""}, "META")
    canvas()
    layer(TOP, "TOP", "L1", "#FF3030")
    atom("ACTIVE_LAYER", {"layerId": TOP}, "ACTIVE_LAYER")
    for number, leg in enumerate("PN", 1):
        pad(pad_ids[leg], TOP, str(number), zero, d(f"{leg}_TX_Y") - midpoint,
            d("PAD_X"), d("PAD_Y"))

    document("DEVICE", DEV)
    atom("META", {"title": DEVICE, "source": "", "tags": [], "images": [],
                  "attributes": {"Designator": "J?", "Footprint": FP, "Add into BOM": "no",
                                 "Convert to PCB": "yes"}}, "META")

    document("PCB", PCB)
    atom("META", {"title": NAME, "parent": "", "source": "", "board": BOARD, "zIndex": None}, "META")
    canvas()
    layer(TOP, "TOP", "L1", "#FF3030")
    layer(BOTTOM, "BOTTOM", "L2", "#3070FF")
    layer(TOP_SILK, "TOP_SILK", "Top Silkscreen", "#F0D958")
    layer(MASK, "TOP_SOLDER_MASK", "Top Solder Mask", "#288044")
    layer(BOTTOM_MASK, "BOT_SOLDER_MASK", "Bottom Solder Mask", "#286044")
    layer(OUTLINE, "OUTLINE", "Board Outline", "#FF80FF")
    layer(CORE, "SUBSTRATE", "SIPI Model Core", "#C4A56A")
    er = float(d("ER"))
    phys(MASK, 3, "SIPI equivalent coating", d("COAT"), er)
    phys(TOP, 1000, "Copper", d("L1_COPPER"))
    phys(CORE, 1001, "SIPI model dielectric", d("LOWER_DIELECTRIC"), er)
    phys(BOTTOM, 9000, "Copper", d("L2_COPPER"))
    phys(BOTTOM_MASK, 10000, "", zero)
    atom("ACTIVE_LAYER", {"layerId": TOP}, "ACTIVE_LAYER")
    atom("POLY", {
        **primitive(OUTLINE), "netName": "", "width": 5,
        "path": rect(zero, zero, d("BOARD_X"), d("BOARD_Y")), "polyType": "BOARD_OUTLINE",
    }, original_id("outline"))
    for name in (spec["P_NET"], spec["N_NET"], spec["REFERENCE_NET"]):
        atom("NET", {
            "netType": None, "specialColor": None, "retLine": True, "differentialName": None,
            "isPositiveNet": False, "equalLengthGroupName": None,
        }, ["NET", name])
    for leg in "PN":
        atom("LINE", {
            **primitive(TOP), "netName": spec[f"{leg}_NET"], "width": mil(d(f"{leg}_WIDTH")),
            "startX": mil(d(f"{leg}_TX_X")), "startY": mil(d(f"{leg}_TX_Y")),
            "endX": mil(d(f"{leg}_RX_X")), "endY": mil(d(f"{leg}_RX_Y")),
        }, original_id(f"line.{leg}"))

    for port in ("TX", "RX"):
        designator = spec[f"P_{port}_PAD"].split(".")[0]
        component = original_id(f"component.{designator}")
        x = d(f"P_{port}_X")
        atom("COMPONENT", {
            **primitive(TOP), "x": mil(x), "y": mil(midpoint), "angle": 0,
            "attrs": {"DeviceName": encode({"name": DEVICE, "source": "", "uuid": DEV})},
            "footprintPrimitives": True,
        }, component)
        for key, value in (("Footprint", FP), ("Device", DEV), ("Designator", designator)):
            visible = key == "Designator"
            atom("ATTR", {
                "parentId": component, "layerId": TOP_SILK, "locked": False, "zIndex": None,
                "x": mil(x) if visible else None,
                "y": mil(midpoint + Decimal("0.6")) if visible else None,
                "key": key, "value": value, "keyVisible": False, "valueVisible": visible,
                "fontFamily": "default", "fontSize": 24, "strokeWidth": 3, "bold": False,
                "italic": False, "origin": "CENTER_BOTTOM", "angle": 0, "reverse": False,
                "expansion": 0, "mirror": False,
            }, component + original_id(f"attr.{key}"))
        for number, leg in enumerate("PN", 1):
            atom("PAD_NET", {"padNet": spec[f"{leg}_NET"], "padLen": 0, "propagationDelay": 0},
                 ["PAD_NET", component, str(number), pad_ids[leg]])

    pad(original_id("ground.pad"), BOTTOM, "GND", Decimal(2), Decimal(2),
        Decimal("0.5"), Decimal("0.5"), spec["REFERENCE_NET"])
    atom("POUR", {
        **primitive(BOTTOM), "netName": spec["REFERENCE_NET"], "width": 0.2,
        "name": "A_L2_GND", "order": 0, "path": [rect(d("FILL_X_MIN"), d("FILL_Y_MIN"),
                                                 d("FILL_X_MAX"), d("FILL_Y_MAX"))],
        "pourType": {"pourType": "SOLID", "fineness": 5}, "keepIsland": False,
    }, original_id("ground.pour"))
    # Do not emit POURED: the real editor must compute and save it.
    return records


def project_index(ticket):
    profile = {
        "boards": {BOARD: {"uuid": BOARD, "title": "A", "zIndex": 1}},
        "schematics": {}, "sheets": {},
        "pcbs": {PCB: {"uuid": PCB, "title": NAME, "board": BOARD, "parent_uuid": "",
                       "source": "", "version": "1", "updateTime": 0}},
        "panels": {}, "blockSymbols": {}, "simSchematics": {}, "simulations": {}, "owner": {},
    }
    return {
        "name": NAME, "owner_uuid": "", "creator_uuid": "", "modifier_uuid": "",
        "created_at": "", "updated_at": "", "content": "B01 public layout test fixture",
        "archive": False, "cbb_project": 0, "thumb": "", "ticket": ticket,
        "g_ticket": ticket, "boards": [], "block_symbol_attrs_groups": {},
        "default_sheet": "", "branch_uuid": "", "pcb_count": 0, "format": "folder",
        "profile": profile, "config": {},
    }


def generate(root):
    if root.name != NAME:
        raise ValueError(f"new project directory must be named {NAME}")
    records = native_records(load_spec())
    root.mkdir()  # Refuse to overwrite even an empty or existing project directory.
    (root / "pcb").mkdir()
    index = project_index(len(records))
    (root / f"{NAME}.eprj3").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8", newline="\n")
    (root / "pcb" / f"{NAME}.epcb2").write_text("\n".join(records) + "\n", encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    generate(args.directory.resolve())
    print(f"Generated {NAME} (no poured cache; open and rebuild in EasyEDA Pro). PCB UUID: {PCB}")


if __name__ == "__main__":
    main()
