"""Project editor observations onto RawBoard v1, without asserting connectivity."""

import math

from jlceda_sipi.contracts import Diagnostic, Diagnostics, Stage, to_document

from ._project import decode, reject
from ._source import ARTWORK, MASK, no_physical_material


def _layer(value):
    if type(value) is not int:
        reject("INVALID_LAYER", "Missing or invalid editor layer ID")
    return str(value)


def _arc(item):
    angle = item.pop("angle")
    x, y = item["start"]
    u, v = item["end"]
    if not 0 < abs(angle) < 360 or (x, y) == (u, v):
        reject("INVALID_ARC", "Ambiguous sweep or zero chord", "/arcs", (item["id"],))
    offset = 0.5 / math.tan(math.radians(angle) / 2)
    item.update(center=[(x + u) / 2 - (v - y) * offset, (y + v) / 2 + (u - x) * offset],
                clockwise=angle < 0)


def _pad(pad, copper, warn):
    layer = pad.pop("layer")
    pad["layers"] = copper if layer == 12 else [_layer(layer)]
    shape = pad.pop("shape")
    rotation = pad.pop("rotation")
    special = pad.pop("special")
    hole = pad.pop("hole")
    if (shape[0] != "RECT" or len(shape) != 4 or shape[3] != 0 or special or hole is not None
            or shape[1] <= 0 or shape[2] <= 0 or layer == 12):
        warn("UNKNOWN_PAD_COPPER", "/pads", "No exact v1 copper outline; verify contact", pad["id"])
        return
    x, y = pad["center"]
    w, h = shape[1] / 2, shape[2] / 2
    c, s = math.cos(math.radians(rotation)), math.sin(math.radians(rotation))
    pad["copper"] = [{"outline": [[x + a*c - b*s, y + a*s + b*c]
                                  for a, b in ((-w, -h), (w, -h), (w, h), (-w, h))]}]


def _pours(pours, live_fills, warn):
    # Don't interpret native path arrays as calibrated polygons: they can use
    # different units/axes, contain curves and strokes, or have unknown polarity.
    # Preserve association and region IDs in v1 without implying coverage.
    for item in pours:
        item["layer"] = _layer(item["layer"])
        item["fill_status"] = "unknown"
        regions = item.pop("fills")
        item["fills"] = []
        for region in sorted(regions, key=lambda r: r["id"]):
            warn("UNVERIFIED_FILL_GEOMETRY", "/pours", "Native fill coordinates or polarity unverified",
                 region["id"])
        warn("UNKNOWN_FRESHNESS", "/pours", "Poured cache freshness unverified", item["id"])
    if not live_fills:
        warn("UNKNOWN_PLANE", "/pours", "No live LAYER_FILL evidence")
    for key, data in sorted(live_fills.items()):
        kind, layer = decode(key)
        if kind != "LAYER_FILL":
            reject("INVALID_LAYER_FILL", "Invalid layer-fill identity", "/pours", (key,))
        warn("UNKNOWN_PLANE", "/pours", "Inner layer polarity and freshness unverified", key)
        for part in data["fill"]:
            if part.get("layerId", layer) != layer or not part.get("netName"):
                warn("AMBIGUOUS_FILL", "/pours", "Cannot link inner layer to net", part["id"])
                continue
            pours.append(dict(id=part["id"], parent_id=key, net=part["netName"],
                              layer=_layer(layer), fill_status="unknown", fills=[]))
            warn("UNVERIFIED_FILL_GEOMETRY", "/pours", "Unresolved inner layer boundary", part["id"])


def project_geometry(result, live_fills):
    issues = []

    def warn(code, path, message, primitive_id=None):
        ids = (primitive_id,) if primitive_id else ()
        issues.append(Diagnostic(Stage.CAPTURE, code, path, message, False, ids))

    stack = result["stack"]
    layers = []
    masks = []
    prev_z = None
    seen_ids = set()
    for index, layer in enumerate(stack["layers"]):
        layer_id = _layer(layer["layerId"])
        z = layer.get("zIndex")
        if type(z) is not int or (prev_z is not None and z <= prev_z) or layer_id in seen_ids:
            reject("INVALID_STACK_ORDER", "Stack requires unique layers in increasing zIndex order", "/layers")
        prev_z = z
        seen_ids.add(layer_id)
        kind, role = layer["kind"], layer.get("layerType")
        if kind == "other":
            if role in ARTWORK and no_physical_material(layer):
                continue
            if role not in MASK:
                reject("UNKNOWN_LAYER", "Unclassified physical stack layer", f"/layers/{index}", (layer_id,))
            if no_physical_material(layer):
                continue
            masks.append((len(layers), role, layer_id))
            kind = "dielectric"
        elif kind not in {"copper", "dielectric"} or role in MASK | ARTWORK:
            reject("UNKNOWN_LAYER", "Unexpected kind for a physical stack layer", f"/layers/{index}", (layer_id,))
        path = f"/layers/{len(layers)}"
        thickness = layer.get("thickness")
        if thickness is None:
            warn("MISSING_THICKNESS", path + "/thickness", "No observed physical layer thickness", layer_id)
        elif thickness == 0 and role not in MASK:
            warn("INVALID_THICKNESS", path + "/thickness", "Zero physical layer thickness", layer_id)
        er = layer.get("permittivity")
        if kind == "dielectric" and (er is None or er < 1):
            warn("MISSING_DK" if er in (None, 0) else "INVALID_DK", path + "/er",
                 "No usable observed Dk for a dielectric", layer_id)
        layers.append(dict(id=layer_id, kind=kind,
                           thickness=thickness, material=layer.get("material") or None,
                           er=er, df=layer.get("lossTangent")))
    copper = [layer["id"] for layer in layers if layer["kind"] == "copper"]
    if not copper:
        reject("EMPTY_RESULT", "No copper layers", "/layers")
    for index, role, layer_id in masks:
        if (role == "TOP_SOLDER_MASK" and any(row["kind"] == "copper" for row in layers[:index])
                or role == "BOT_SOLDER_MASK" and any(row["kind"] == "copper" for row in layers[index + 1:])):
            reject("INVALID_STACK_ORDER", "Solder mask must be outside copper", "/layers", (layer_id,))
    groups = {}
    for name in ("pads", "lines", "arcs", "vias", "pours"):
        if not isinstance(result[name], list):
            reject("INVALID_RESPONSE", "Missing primitive collection", "/" + name)
        groups[name] = sorted((dict(item) for item in result[name]), key=lambda item: item["id"])
    nets = {leg["net"] for leg in result["pair"].values()}
    traces = groups["lines"] + groups["arcs"]
    if {item["net"] for item in traces} != nets:
        reject("INCOMPLETE_ROUTES", "Expected planar routing on both selected nets")
    if any(item["net"] not in nets for item in groups["vias"] + groups["pads"]):
        reject("UNEXPECTED_NET", "Capture contains an unrelated pad or via")
    for trace in traces:
        trace["layer"] = _layer(trace["layer"])
    for arc in groups["arcs"]:
        _arc(arc)
    for pad in groups["pads"]:
        _pad(pad, copper, warn)
    for via in groups["vias"]:
        if via.pop("type") != 0:
            reject("UNSUPPORTED_VIA", "Unverified via span", "/vias", (via["id"],))
        via.update(start_layer=copper[0], end_layer=copper[-1])
    _pours(groups["pours"], live_fills, warn)
    groups["pours"].sort(key=lambda item: item["id"])
    return dict(stack_unit=stack["unit"], layers=layers, **groups,
                diagnostics=to_document(Diagnostics(tuple(issues))))
