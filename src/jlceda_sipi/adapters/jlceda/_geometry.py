"""Project editor observations onto RawBoard v1, without asserting connectivity."""

import math

from jlceda_sipi.contracts import Diagnostic, Diagnostics, Stage, to_document

from ._project import decode, reject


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


def _ring(path):
    # TPCB_PolygonSourceArray is SVG (down), unlike PCB primitive coordinates.
    if len(path) == 7 and path[0] == "R" and path[5:] == [0, 0]:
        _, x, y, w, h, _, _ = path
        if w > 0 and h > 0:
            return [[x, -y], [x+w, -y], [x+w, -y-h], [x, -y-h]]
    if len(path) < 7 or path[2] != "L":
        return None
    values = [v for v in path if v != "L"]
    if len(values) % 2 or len(values) < 6 or not all(type(v) in (int, float) for v in values):
        return None  # Never reduce curves to chords.
    return [[x, -y] for x, y in zip(values[::2], values[1::2], strict=True)]


def _polygon(paths):
    rings = [_ring(path) for path in paths]
    if not rings or not all(rings):
        return None
    outer, *holes = rings
    # Parallel paths are not automatically holes. Only infer nesting for
    # strictly contained rings in a rectangular outer path, never by count.
    if holes:
        if paths[0][0] != "R":
            return None
        (left, top), _, (right, bottom), _ = outer
        if not all(left < x < right and bottom < y < top for hole in holes for x, y in hole):
            return None
    return {"outline": outer, "holes": holes}


def _pours(pours, live_fills, warn):
    for item in pours:
        item["layer"] = _layer(item["layer"])
        item["fill_status"] = "unknown"
        regions = item.pop("fills")
        item["fills"] = []
        for region in sorted(regions, key=lambda r: r["id"]):
            polygon = _polygon(region["paths"]) if region["solid"] is True else None
            if polygon is not None:
                item["fills"].append(polygon)
            if polygon is None or region["width"] != 0:
                warn("UNSUPPORTED_FILL", "/pours", "Curve, stroke or ambiguous fill", region["id"])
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
            polygon = _polygon(part["path"])
            pours.append(dict(id=part["id"], parent_id=key, net=part["netName"],
                              layer=_layer(layer), fill_status="unknown",
                              fills=[polygon] if polygon else []))
            if not polygon or part.get("width") != 0:
                warn("UNSUPPORTED_FILL", "/pours", "Unresolved inner layer boundary", part["id"])


def project_geometry(result, live_fills):
    issues = []

    def warn(code, path, message, primitive_id=None):
        ids = (primitive_id,) if primitive_id else ()
        issues.append(Diagnostic(Stage.CAPTURE, code, path, message, False, ids))

    stack = result["stack"]
    layers = []
    for layer in stack["layers"]:
        if layer["kind"] == "other":
            reject("UNKNOWN_LAYER", "Unclassified physical stack layer", "/layers")
        layers.append(dict(id=_layer(layer["layerId"]), kind=layer["kind"],
                           thickness=layer.get("thickness"), material=layer.get("material") or None,
                           er=layer.get("permittivity"), df=layer.get("lossTangent")))
    copper = [layer["id"] for layer in layers if layer["kind"] == "copper"]
    if not copper:
        reject("EMPTY_RESULT", "No copper layers", "/layers")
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
