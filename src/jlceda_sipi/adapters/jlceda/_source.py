"""Compare saved PCB records with the current editor's read-only serialization."""

from io import BytesIO
from math import isclose
import re

from ._project import decode, documents, reject, saved_state


MASK = frozenset({"TOP_SOLDER_MASK", "BOT_SOLDER_MASK"})
ARTWORK = frozenset({"TOP_SILK", "BOT_SILK", "TOP_PASTE_MASK", "BOT_PASTE_MASK"})
NATIVE_SERIALIZER = "4.1.128"
_DISPLAY_LAYERS = ARTWORK | {
    "TOP_ASSEMBLY", "BOT_ASSEMBLY", "MULTI", "DOCUMENT", "MECHANICAL", "HOLE",
    "COMPONENT_SHAPE", "COMPONENT_MARKING", "PIN_SOLDERING", "PIN_FLOATING",
    "COMPONENT_MODEL", "3D_SHELL_OUTLINE", "3D_SHELL_TOP", "3D_SHELL_BOTTOM", "DRILL_DRAWING",
}
_INACTIVE_LAYERS = frozenset({"SIGNAL", "TOP_STIFFENER", "BOTTOM_STIFFENER"})
_COPPER = frozenset({"TOP", "BOTTOM", "SIGNAL", "PLANE"})
_ROUTES = {"LINE": "lines", "ARC": "arcs", "VIA": "vias"}
_EXPORT_METADATA = {"client", "version", "updateTime"}
_ROUTE_COORDS = ("startX", "startY", "endX", "endY", "width")
_PRECISION_FIELDS = {
    "LINE": _ROUTE_COORDS, "ARC": _ROUTE_COORDS + ("angle",),
    "ATTR": ("x", "y"), "COMPONENT": ("x", "y"), "PAD": ("centerX", "centerY"),
}
_SERIALIZER_DEFAULTS = {
    "ATTR": {"groupID": (0,), "zIndex": (None, -1)},
    "PAD": {"relativeAngle": (0, None), "attrsMap": ({},), "unusedInnerLayers": ([],)},
    "PAD_NET": {"propagationDelay": (0, None), "attrsMap": ({},)},
}
_COLORED_TOGGLES = frozenset({"BACKGROUND", "BOLDGRID", "COORDINATEAXIS", "CURSOR", "GRID", "SELECTBOX"})
_OMITTED_OVERLAYS = frozenset({"BOARDSHAPE", "DRC", "PARTITION", "PROHIBITEDREGION"})
_OMITTED_TOGGLES = frozenset({0, 48, 49, 50, 51})
_DISPLAY_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


def _number(value):
    return type(value) in (int, float)


def _same(left, right):
    # JSON wire numbers may change 4.0 to 4; a boolean is not a number.
    if _number(left) and _number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(val, right[key]) for key, val in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def _head(source, uuid):
    first, newline, tail = source.partition("\n")
    header, delimiter, payload = first.removesuffix("\r").partition("||")
    if not newline or not delimiter:
        reject("INVALID_RESPONSE", "Expected an active PCB source")
    header, payload = decode(header), decode(payload.removesuffix("|"))
    if header.get("type") != "DOCHEAD" or payload.get("docType") != "PCB" or payload.get("uuid") != uuid:
        reject("WRONG_BOARD", "Active source does not identify the selected PCB")
    return header, {k: v for k, v in payload.items() if k not in _EXPORT_METADATA}, tail


def no_physical_material(row):
    """Only explicit zero thickness with absent/default material properties."""
    thickness = row.get("thickness")
    return (_number(thickness) and thickness == 0 and row.get("material") in (None, "")
            and all(row.get(key) is None or (_number(row[key]) and row[key] == 0)
                    for key in ("permittivity", "lossTangent")))


def _export_fields(kind, data):
    data = data.copy()
    # Absent optional fields and explicit empty defaults serialize differently.
    defaults = dict(_SERIALIZER_DEFAULTS.get(kind, {}))
    if kind in {"ATTR", "COMPONENT", "LINE", "PAD", "PAD_NET", "POLY", "POUR"}:
        defaults["partitionId"] = (None, "")
    if kind in {"ATTR", "COMPONENT", "POLY"}:
        defaults["specialColor"] = (None,)
    for key, values in defaults.items():
        if key in data and any(_same(value, data[key]) for value in values):
            del data[key]
    if kind == "ATTR":
        for key in ("bold", "italic"):
            if type(data.get(key)) is int and data[key] in (0, 1):
                data[key] = bool(data[key])
    elif kind == "CANVAS":
        # Grid snapping is an editing preference, not a coordinate transform.
        for key in ("snapXSize", "snapYSize", "multiGridRatio"):
            data.pop(key, None)
    elif kind == "LAYER":
        for key in ("activeColor", "inactiveColor"):
            if isinstance(data.get(key), str):
                data[key] = data[key].lower()
    elif kind == "COMPONENT":
        attrs = data.get("attrs")
        if isinstance(attrs, dict):
            data["attrs"] = {key: value for key, value in attrs.items()
                             if key not in ("Name", "Unique ID") or value != ""}
        swap = data.get("pinSwapInfo")
        if isinstance(swap, dict) and all(
            _same({"pinClass": "", "differentialPairClass": ""}, pin) for pin in swap.values()
        ):
            del data["pinSwapInfo"]
    return data


def _wire_precision(disk, live, fields):
    for key in fields:
        before, after = disk.get(key), live.get(key)
        if _number(before) and _number(after) and round(before, 4) == after:
            disk[key] = after


def _closed_ring(path, rounded):
    if not isinstance(path, list) or len(path) < 9 or path[2] != "L":
        return None
    coords = path[:2] + path[3:]
    if len(coords) % 2 or not all(_number(p) for p in coords):
        return None
    ring = list(zip(coords[::2], coords[1::2]))
    if ring[-1] != ring[0]:
        return None
    ring.pop()
    if rounded:
        ring = [(round(x, 4), round(y, 4)) for x, y in ring]
    if len(ring) < 3 or len(ring) != len(set(ring)):
        return None
    first = ring.index(min(ring))
    return min(ring[first:] + ring[:first], [ring[first], *ring[:first][::-1], *ring[first+1:][::-1]])


def _same_ring(disk, live):
    target = _closed_ring(live, False)
    return target is not None and target in (_closed_ring(disk, False), _closed_ring(disk, True))


def _equivalent(kind, disk, live):
    if _same(disk, live):
        return True
    if not isinstance(disk, dict) or not isinstance(live, dict):
        return False
    # Normalize only observed format conversions, not arbitrary added properties.
    disk, live = _export_fields(kind, disk), _export_fields(kind, live)
    _wire_precision(disk, live, _PRECISION_FIELDS.get(kind, ()))
    if kind == "PAD" and isinstance(disk.get("defaultPad"), dict) and isinstance(live.get("defaultPad"), dict):
        disk["defaultPad"] = disk["defaultPad"].copy()
        _wire_precision(disk["defaultPad"], live["defaultPad"], ("width", "height", "radius"))
    if kind == "POLY" and _same_ring(disk.get("path"), live.get("path")):
        disk["path"] = live["path"]
    if kind == "POUR":
        a, b = disk.get("path"), live.get("path")
        if isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and all(
            _same(x, y) or _same_ring(x, y) for x, y in zip(a, b)
        ):
            disk["path"] = b
    return _same(disk, live)


def _primitive_key(key):
    try:
        return decode(key)
    except (ValueError, RecursionError):
        return None


def _display_color(data, fields):
    return (isinstance(data, dict) and data.keys() == fields
            and isinstance(data["color"], str) and _DISPLAY_COLOR.fullmatch(data["color"]) is not None)


def _saved_display_delta(key, data, live):
    # Only 4.1.128 saved-to-active differences; not a general PRIMITIVE rule.
    fields = {"color", "display"}
    parts = _primitive_key(key)
    match parts:
        case ["PRIMITIVE", str(name)] if name in _COLORED_TOGGLES:
            other = live.get(("PRIMITIVE", key))
            allowed = (
                _display_color(data, fields) and type(data["display"]) is bool
                and (_display_color(other, {"color"})
                     or (_display_color(other, fields) and type(other["display"]) is bool))
            )
        case ["PRIMITIVE", str(name), index] if type(index) is int and ("PRIMITIVE", key) not in live:
            allowed = (
                name in _OMITTED_OVERLAYS and index == 0 and _display_color(data, {"color"})
                or name == "ALL" and index in _OMITTED_TOGGLES
                and isinstance(data, dict) and data.keys() == fields
                and data["color"] is None and type(data["display"]) is bool
            )
        case _:
            return False
    # A differently encoded copy of the same key is not an omission or a
    # second independent record. Loose numeric equality here only rejects.
    return allowed and not any(
        kind == "PRIMITIVE" and other != key and _primitive_key(other) == parts
        for kind, other in live
    )


def _extra_record(kind, key, data, live):
    if not isinstance(data, dict):
        return False
    if kind == "LAYER":
        role = data.get("layerType")
        if not _same(decode(key), ["LAYER", data.get("layerId")]) or type(data.get("layerId")) is not int:
            return False
        return (role in _DISPLAY_LAYERS or (role in _INACTIVE_LAYERS and data.get("use") is False)
                or (role == "OTHER" and data.get("layerId") == 57))  # Ratline layer
    if kind == "LAYER_PHYS":
        category, layer = decode(key)
        desc = live.get(("LAYER", f'["LAYER",{layer}]'), {})
        return category == "LAYER_PHYS" and desc.get("layerType") in ARTWORK and no_physical_material(data)
    if kind == "RULE":
        # Only editor-initialized built-ins may be absent from a saved design.
        return data.get("ruleState") == "DEFAULT"
    if kind == "RULE_SELECTOR":
        return _same(data, {"ruleOrder": 4, "ruleKeyValue": {}, "copperValue": {},
                            "innerPlaneValue": {}, "parent": None})
    if kind == "RULE_TEMPLATE":
        return _same(data, {"name": ""})
    if kind == "PANELIZE":
        return data.get("on") is False
    if kind == "D3_ATTRIBUTE":
        return _same(data.get("substrateHeight"), 0) and _same(data.get("layerExpose"), 0)
    # Read-time editor configuration, not primitives or physical layer data.
    return kind in {"PRIMITIVE", "SILK_OPTS", "PREFERENCE"}


def _matches_projection(kind, observed, saved):
    if kind == "VIA":
        if saved.get("viaType") != "NORMAL" or observed.get("type") != 0:
            return False
        pairs = zip(
            ("centerX", "centerY", "holeDiameter", "viaDiameter"),
            (*observed["center"], observed["drill"], observed["diameter"]), strict=True,
        )
    else:
        pairs = list(zip(_ROUTE_COORDS, (*observed["start"], *observed["end"], observed["width"]), strict=True))
        if kind == "ARC":
            if saved.get("arcType") != "DOT":
                return False
            pairs.append(("angle", observed["angle"]))
        if not _same(saved.get("layerId"), observed["layer"]):
            return False
    # API route values are not the rounded export coordinates. Allow only
    # arithmetic noise from pixel/mil conversion, not export-grid rounding.
    return (_same(saved.get("locked"), observed["locked"])
            and all(_number(saved.get(key)) and _number(value)
                    and isclose(saved[key], value, rel_tol=1e-13, abs_tol=1e-11) for key, value in pairs))


def _layer_rows(live):
    """Return physical records keyed by layer identity, independent of file order."""
    physical, descriptors = {}, {}
    for (kind, key), data in live.items():
        if kind in {"LAYER", "LAYER_PHYS"}:
            category, layer = decode(key)
            if category != kind or type(layer) is not int:
                reject("INVALID_LAYER", "Malformed source layer identity", "/layers")
            rows = descriptors if kind == "LAYER" else physical
            if layer in rows:
                reject("INVALID_LAYER", "Duplicate source layer identity", "/layers")
            rows[layer] = data
    return physical, descriptors


def _verify_stack(stack, live):
    physical, descriptors = _layer_rows(live)
    if stack.get("unit") != "mil":
        reject("UNKNOWN_UNITS", "Unexpected unit for the native PCB stack", "/stack_unit")
    observed = {}
    for row in stack["layers"]:
        layer = row["layerId"]
        if type(layer) is not int or layer in observed:
            reject("INVALID_LAYER", "Duplicate or invalid API stack layer", "/layers")
        observed[layer] = row
    if observed.keys() != physical.keys():
        reject("STACKUP_MISMATCH", "API stack layer identities differ from the source", "/layers")
    for layer, row in observed.items():
        fields = ("thickness", "permittivity", "lossTangent", "material", "zIndex")
        role = descriptors.get(layer, {}).get("layerType")
        if (row.get("layerType") != role
                or any(not _same(row.get(key), physical[layer].get(key)) for key in fields)):
            reject("STACKUP_MISMATCH", "API stack parameters differ from the source", "/layers", (str(layer),))
        kind = ("copper" if role in _COPPER else "dielectric" if role == "SUBSTRATE"
                else "other" if role in MASK | ARTWORK else None)
        if kind is None or kind != row.get("kind"):
            reject("UNKNOWN_LAYER", "Cannot classify a physical source layer", "/layers", (str(layer),))


def _verify_native_pads(pads, saved, nets):
    designators = {}
    for (kind, _), row in saved.items():
        if kind == "ATTR" and row.get("key") == "Designator":
            parent = row["parentId"]
            if parent in designators:
                reject("AMBIGUOUS_PAD", "Multiple saved designators for a component", "/pads", (parent,))
            designators[parent] = row["value"]
    expected = set()
    for (kind, key), row in saved.items():
        if kind != "PAD_NET" or row["padNet"] not in nets:
            continue
        category, parent, number, local_id = decode(key)
        if (category != "PAD_NET" or not all(isinstance(x, str) and x for x in (parent, number, local_id))
                or ("COMPONENT", parent) not in saved or not designators.get(parent)):
            reject("INVALID_ENDPOINT", "Cannot bind saved pad to its component and designator", "/pads", (key,))
        expected.add((parent + local_id, f"{designators[parent]}.{number}", row["padNet"]))
    observed = {(pad["id"], pad["endpoint"], pad["net"]) for pad in pads}
    if observed != expected or len(pads) != len(expected):
        reject("INVALID_ENDPOINT", "Pad IDs, endpoint names or nets differ from the saved PCB", "/pads")


def _verify_native_pours(pours, live):
    expected = {}
    for (kind, key), data in live.items():
        if kind != "POURED":
            continue
        category, parent = decode(key)
        boundary = live.get(("POUR", parent))
        if category != "POURED" or not boundary or parent in expected:
            reject("INVALID_PARENT", "Cannot associate saved poured cache with its boundary", "/pours", (key,))
        regions = sorted(
            ({"id": part["id"], "solid": part["fill"], "width": part["strokeWidth"], "paths": part["path"]}
             for part in data["pourFill"]), key=lambda part: part["id"],
        )
        expected[parent] = (boundary["netName"], boundary["layerId"], regions)
    observed = {}
    for pour in pours:
        parent = pour["parent_id"]
        if parent in observed:
            reject("INVALID_PARENT", "Duplicate API poured cache for a boundary", "/pours", (parent,))
        observed[parent] = (pour["net"], pour["layer"], sorted(pour["fills"], key=lambda part: part["id"]))
    if not _same(observed, expected):
        reject("FILL_MISMATCH", "Poured cache returned by the API differs from the active source", "/pours")


def verify_sources(result, board, pair):
    uuid = board.document.uuid
    source = result["source"]
    if not _same(_head(source, uuid), _head(result["source_after"], uuid)):
        reject("SOURCE_CHANGED", "Active PCB source changed during capture")
    # Omitted META and hydrated defaults are observed only for this serializer.
    native = result["version"] == NATIVE_SERIALIZER
    states = {}
    live_docs = documents(BytesIO(source.encode("utf-8")), "session",
                          state_records=states, allow_missing_meta=native, single_document=True)
    if len(live_docs) != 1 or live_docs[0].uuid != uuid:
        reject("WRONG_BOARD", "Expected exactly one selected PCB in the current source")
    live, saved = states[uuid], saved_state(board)
    if live_docs[0] != board.document:
        if not native:
            reject("SOURCE_CHANGED", "Editor and selected PCB differ; verify unsaved edits")
        for (kind, key), data in saved.items():
            if kind == "META" and (kind, key) not in live:
                continue
            if (kind, key) in live and _equivalent(kind, data, live[kind, key]):
                continue
            if kind == "PRIMITIVE" and _saved_display_delta(key, data, live):
                continue
            reject("SOURCE_CHANGED", f"Saved {kind} record differs from the active PCB", ids=(key,))
        for kind, key in live.keys() - saved.keys():
            if not _extra_record(kind, key, live[kind, key], live):
                reject("SOURCE_CHANGED", f"Unexpected active {kind} record", ids=(key,))

    nets = {leg["net"] for leg in pair.values()}
    for kind, group in _ROUTES.items():
        records = {key: row for (record, key), row in saved.items() if record == kind}
        if any(not isinstance(row.get("netName"), str) for row in records.values()):
            reject("BAD_RECORD", f"Expected {kind} net in the saved PCB", "/" + group)
        expected = {(key, row["netName"]) for key, row in records.items() if row["netName"] in nets}
        observed = {(row["id"], row["net"]) for row in result[group]}
        if expected != observed or len(expected) != len(result[group]):
            reject("INCOMPLETE_ROUTES", "Primitive IDs or nets differ from saved PCB", "/" + group)
        for row in result[group]:
            if not _matches_projection(kind, row, records[row["id"]]):
                reject("SOURCE_CHANGED", "Route API geometry or lock differs from saved PCB",
                       "/" + group, (row["id"],))
    if native:
        _verify_stack(result["stack"], live)
        _verify_native_pads(result["pads"], saved, nets)
        _verify_native_pours(result["pours"], live)
    return {key: data for (kind, key), data in live.items() if kind == "LAYER_FILL"}
