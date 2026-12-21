"""Narrow, offline saved-pad center evidence, never a replacement for capture."""

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from math import isfinite
from typing import NoReturn

from jlceda_sipi.contracts import ContractError, RawBoard, pad_centers, validate_business
from jlceda_sipi.contracts.copper import raw_sha256 as canonical_raw_sha256
from jlceda_sipi.contracts.pad_centers import PadCenterWitness

from ._project import decode, documents, reject
from ._source import NATIVE_SERIALIZER


_TOP = 1
_PCB_KINDS = frozenset({
    "META", "CANVAS", "LAYER", "LAYER_PHYS", "ACTIVE_LAYER", "NET", "POLY",
    "LINE", "ARC", "VIA", "COMPONENT", "ATTR", "PAD_NET", "PAD", "POUR", "POURED", "LAYER_FILL",
})
_FOOTPRINT_KINDS = frozenset({"META", "CANVAS", "LAYER", "ACTIVE_LAYER", "PAD"})
_HEAD_FIELDS = {"docType", "uuid", "version", "client", "user", "updateTime"}
_CANVAS_FIELDS = {
    "originX", "originY", "unit", "gridXSize", "gridYSize", "snapXSize", "snapYSize",
    "altSnapXSize", "altSnapYSize", "gridType", "multiGridType", "highlightValue", "layerBrightness",
}
_LAYER_FIELDS = {
    "layerId", "layerType", "layerName", "use", "show", "locked", "activeColor",
    "activateTransparency", "inactiveColor", "inactiveTransparency",
}
_PLACEMENT_FIELDS = {"groupId", "layerId", "locked", "zIndex", "x", "y", "angle", "attrs",
                     "footprintPrimitives"}
_PAD_FIELDS = {
    "groupId", "layerId", "locked", "zIndex", "netName", "num", "centerX", "centerY", "padAngle",
    "hole", "defaultPad", "specialPad", "padOffsetX", "padOffsetY", "relativeAngle", "plated",
    "padType", "topSolderExpansion", "bottomSolderExpansion", "topPasteExpansion",
    "bottomPasteExpansion", "connectMode", "spokeSpace", "spokeWidth", "spokeAngle",
    "padLen", "propagationDelay",
}
_PAD_ZERO = ("padAngle", "relativeAngle", "padOffsetX", "padOffsetY", "groupId")
_PAD_NULL = ("hole", "topSolderExpansion", "bottomSolderExpansion", "topPasteExpansion",
             "bottomPasteExpansion", "connectMode", "spokeSpace", "spokeWidth", "spokeAngle")
_ATTR_FIELDS = {
    "parentId", "layerId", "locked", "zIndex", "x", "y", "key", "value", "keyVisible",
    "valueVisible", "fontFamily", "fontSize", "strokeWidth", "bold", "italic", "origin",
    "angle", "reverse", "expansion", "mirror",
}
_COMPONENT_ATTRS = {"Designator", "Device", "Footprint"}


def _unsupported(message: str) -> NoReturn:
    reject("UNSUPPORTED_PAD_SOURCE", message, "/pads")


def _binding(message: str) -> NoReturn:
    reject("PAD_BINDING_MISMATCH", message, "/pads")


def _name(value):
    return type(value) is str and bool(value.strip())


def _top(value):
    return type(value) is int and value == _TOP


def _zero(value):
    return type(value) in (int, float, Decimal) and value == 0


def _fixed(value):
    # Read only ordinary finite native decimals. Bound the denominator before
    # conversion; this subset needs no sub-float or unbounded decimal scales.
    if type(value) is int:
        return Fraction(value)
    if type(value) is Decimal and (not value or value.as_tuple().exponent >= -32):
        return Fraction(value)
    _unsupported("Unsupported native pad coordinate or dimension")


def _nested(text, *, exact_decimals=False):
    try:
        if type(text) is str:
            return decode(text, exact_decimals=exact_decimals)
    except (ValueError, RecursionError):
        pass
    _unsupported("Malformed native pad record or reference")


@dataclass
class _SavedDocument:
    kind: str
    head: dict
    records: dict = field(default_factory=dict)


def _archive(pcb_bytes, pcb_uuid, revision):
    by_uuid = {}
    active = None

    def observe(kind, header, row, payload):
        nonlocal active
        if kind == "DOCHEAD":
            active = None
            doc_kind, uuid = row["docType"], row.get("uuid")
            if _name(uuid):
                doc = _SavedDocument(doc_kind, row)
                by_uuid.setdefault(uuid, []).append(doc)
                if doc_kind in {"DEVICE", "FOOTPRINT"} or (doc_kind == "PCB" and uuid == pcb_uuid):
                    active = doc.records
        elif active is not None:
            key = header.get("id")
            if not _name(key) or (payload and not isinstance(row, dict)):
                _unsupported("Expected object records with an explicit native identity")
            if payload:
                active[kind, key] = row, payload
            else:
                active.pop((kind, key), None)

    # Same strict journal parser and last-live PCB revision as ordinary D01.
    # Its identity excludes library documents; pcb_sha256 binds those bytes.
    try:
        docs = documents(BytesIO(pcb_bytes), "PCB source", observe=observe)
    except ContractError as exc:
        issue = exc.diagnostics.items[0]
        code, message, path = issue.code, issue.message, issue.path
    else:
        selected = [doc for doc in docs if doc.uuid == pcb_uuid]
        if len(selected) != 1:
            reject("PCB_BINDING_MISMATCH", "Expected one selected PCB document", "/pcb_uuid")
        if selected[0].state_sha256 != revision:
            reject("SOURCE_CHANGED", "Selected PCB revision differs from the pinned RawBoard", "/raw/revision")
        return by_uuid
    reject(code, message, path)


def _document(by_uuid, uuid, kind):
    matches = by_uuid.get(uuid, ())
    if len(matches) != 1 or matches[0].kind != kind:
        _binding("Missing, ambiguous or cross-document native reference")
    head = matches[0].head
    if head.get("version") != "1" or head.keys() - _HEAD_FIELDS:
        _unsupported("Unsupported saved document version")
    return matches[0].records


def _identity(key, kind, size):
    value = _nested(key)
    if type(value) is not list or len(value) != size or value[0] != kind:
        _binding("Malformed native pad, layer or net identity")
    return value[1:]


def _top_canvas(records, allowed):
    if any(kind not in allowed for kind, _ in records):
        _unsupported("Unknown live records in the supported pad source document")
    canvas = records.get(("CANVAS", "CANVAS"), ({}, ""))[0]
    # Display unit, not the unit of the PCB/footprint coordinate fields.
    if (sum(kind == "CANVAS" for kind, _ in records) != 1 or canvas.get("unit") != "mm"
            or canvas.keys() - _CANVAS_FIELDS
            or not all(_zero(canvas.get(key)) for key in ("originX", "originY"))):
        _unsupported("Unsupported pad source canvas or coordinate origin")

    seen = set()
    for (kind, key), (row, _) in records.items():
        if kind != "LAYER":
            continue
        layer, = _identity(key, "LAYER", 2)
        body_id = row.get("layerId")
        if type(layer) is not int or type(body_id) is not int or layer != body_id or layer in seen:
            _binding("Native LAYER identities must be matching, unique integers")
        seen.add(layer)
        if layer == _TOP or row.get("layerType") == "TOP":
            if (layer != _TOP or row.get("layerType") != "TOP" or row.get("use") is not True
                    or row.keys() - _LAYER_FIELDS):
                _binding("Expected one enabled TOP layer at native ID 1")
    if _TOP not in seen:
        _binding("No explicit TOP layer for saved pad centers")


def _net_bindings(records, nets):
    declared, bound, instances = set(), {}, set()
    for (kind, key), (row, _) in records.items():
        if kind == "NET":
            net, = _identity(key, "NET", 2)
            if not _name(net) or net in declared:
                _binding("Missing or duplicate native NET name")
            declared.add(net)
        elif kind == "PAD_NET":
            parent, pin, local = _identity(key, "PAD_NET", 4)
            net = row.get("padNet")
            if (not all(_name(part) for part in (parent, pin, local))
                    or not _name(net) or ("COMPONENT", parent) not in records):
                _binding("Invalid component, pin or net binding in PAD_NET")
            if net in nets and (row.keys() != {"padNet", "padLen", "propagationDelay"}
                                or not _zero(row["padLen"]) or not _zero(row["propagationDelay"])):
                _unsupported("Unknown selected PAD_NET override")
            binding = (parent, pin)
            instance = parent + local
            if binding in bound or instance in instances:
                _binding("Ambiguous native component pin or instance pad identity")
            bound[binding] = local, net
            instances.add(instance)
    if not nets <= declared:
        _binding("Selected nets do not both exist in the saved PCB")
    selected = {binding: value for binding, value in bound.items() if value[1] in nets}
    parents = {parent for parent, _ in selected}
    if (len(selected) != 4 or len(parents) != 2
            or any(binding[0] in parents and binding not in selected for binding in bound)):
        _binding("Expected precisely four selected native pads on two two-pin components")
    for (kind, key), (row, _) in records.items():
        if key in instances or (kind == "PAD" and (
                type(row.get("netName")) is not str or row["netName"] in nets or "parentId" in row)):
            _binding("Direct board primitive conflicts with a component-pad binding")
    return selected, parents


def _attributes(records, parents):
    by_parent = {parent: {} for parent in parents}
    designators = []
    for (kind, _), (row, _) in records.items():
        if kind != "ATTR":
            continue
        parent, name, value = row.get("parentId"), row.get("key"), row.get("value")
        if not _name(parent) or not _name(name):
            _binding("Native attribute has no explicit owner or key")
        if name == "Designator":
            designators.append(value)
        if parent not in by_parent:
            continue
        attrs = by_parent[parent]
        if name not in _COMPONENT_ATTRS or row.keys() - _ATTR_FIELDS:
            _unsupported("Unknown attribute on a selected component")
        if name in attrs or not _name(value):
            _binding("Missing or repeated selected component attribute")
        # ATTR angle, origin and mirror are presentation of the text, not pose.
        attrs[name] = value
    for attrs in by_parent.values():
        if attrs.keys() != _COMPONENT_ATTRS or designators.count(attrs["Designator"]) != 1:
            _binding("Incomplete or ambiguous selected component attributes")
    return by_parent


def _placement(payload, attrs):
    row = _nested(payload, exact_decimals=True)
    if (row.keys() != _PLACEMENT_FIELDS or not _top(row["layerId"]) or not _zero(row["angle"])
            or not _zero(row["groupId"]) or row["footprintPrimitives"] is not True):
        _unsupported("Only the observed top-side, zero-angle component placement is supported")
    link = row["attrs"]
    if type(link) is not dict or link.keys() != {"DeviceName"}:
        _unsupported("Unknown component library link or override")
    device = _nested(link["DeviceName"])
    if (type(device) is not dict or device.keys() != {"name", "source", "uuid"}
            or device["source"] != "" or device["uuid"] != attrs["Device"] or not _name(device["name"])):
        _binding("Component's embedded device link differs from its explicit Device attribute")
    return (_fixed(row["x"]), _fixed(row["y"])), device["name"]


def _device(by_uuid, attrs, name):
    records = _document(by_uuid, attrs["Device"], "DEVICE")
    if records.keys() != {("META", "META")}:
        _unsupported("Unknown records in embedded device")
    meta = records["META", "META"][0]
    info = meta.get("attributes")
    if (meta.get("title") != name or meta.get("source") != "" or type(info) is not dict
            or info.get("Footprint") != attrs["Footprint"]):
        _binding("Embedded device does not identify the same local footprint as the instance")
    if (meta.keys() - {"title", "source", "tags", "images", "attributes"}
            or info.keys() != {"Designator", "Footprint", "Add into BOM", "Convert to PCB"}
            or info["Convert to PCB"] != "yes"):
        _unsupported("Unknown embedded device attribute or conversion mode")


def _footprint(by_uuid, uuid):
    records = _document(by_uuid, uuid, "FOOTPRINT")
    _top_canvas(records, _FOOTPRINT_KINDS)
    meta = records.get(("META", "META"), ({}, ""))[0]
    if (sum(kind == "META" for kind, _ in records) != 1 or meta.get("source") != ""
            or not _name(meta.get("title")) or meta.keys() - {"title", "description", "tags", "source"}):
        _unsupported("Expected a locally embedded footprint")
    pads = {}
    for (kind, local), (_, payload) in records.items():
        if kind != "PAD":
            continue
        row = _nested(payload, exact_decimals=True)
        shape = row.get("defaultPad")
        if (row.keys() != _PAD_FIELDS or not _top(row["layerId"]) or row["netName"] != ""
                or row["specialPad"] != [] or row["plated"] is not False or row["padType"] != "TEST"
                or any(not _zero(row[key]) for key in _PAD_ZERO) or any(row[key] is not None for key in _PAD_NULL)
                or not isinstance(shape, dict) or shape.keys() != {"padType", "width", "height", "radius"}
                or shape["padType"] != "RECT" or not _zero(shape["radius"])):
            _unsupported("Only untransformed, hole-free top rectangular lands are supported")
        pin = row["num"]
        if not _name(pin) or any(existing[0] == pin for existing in pads.values()):
            _binding("Missing or duplicate local footprint pin number")
        size = _fixed(shape["width"]), _fixed(shape["height"])
        if min(size) <= 0:
            _unsupported("Native rectangular land must have positive dimensions")
        pads[local] = pin, (_fixed(row["centerX"]), _fixed(row["centerY"])), size
    if len(pads) != 2:
        _unsupported("Expected a two-land embedded footprint")
    return pads


def _nearest_tenth(value):
    scaled = value * 10
    tick = round(scaled)
    if abs(tick - scaled) == Fraction(1, 2):
        reject("AMBIGUOUS_PAD_GRID", "Saved land geometry is on a half-grid boundary", "/pads")
    return Fraction(tick, 10)


def _projected_half_extent(value):
    # The source decimal can be finite in float64 yet round to a tenth just
    # outside that range. Preserve rejection, without the converter's context.
    quantized = _nearest_tenth(value)
    try:
        projected = float(quantized)
    except OverflowError:
        pass
    else:
        if isfinite(projected):
            return projected / 2
    _unsupported("Rounded pad dimension is outside the finite API projection range")


def _verify_projection(pad, center, size):
    # str(float) is the shortest round-trip representation. The observed
    # center must itself be on the exact grid; floats do not choose a tie.
    if tuple(Fraction(str(value)) for value in pad.center) != tuple(map(_nearest_tenth, center)):
        reject("PAD_PROJECTION_MISMATCH", "Observed center differs from the saved pad grid cell", "/raw/pads")
    if len(pad.copper) != 1 or pad.copper[0].holes:
        _unsupported("Expected one hole-free rectangle in the RawBoard pad projection")
    x, y = pad.center
    w, h = map(_projected_half_extent, size)
    x1, x2, y1, y2 = x - w, x + w, y - h, y + h
    if (not all(map(isfinite, (x1, x2, y1, y2))) or not x1 < x2 or not y1 < y2
            or pad.copper[0].outline != ((x1, y1), (x2, y1), (x2, y2), (x1, y2))):
        reject("PAD_PROJECTION_MISMATCH", "Observed rectangle differs from the saved pad's projection", "/raw/pads")


def _valid_raw_hash(raw):
    try:
        return canonical_raw_sha256(raw)
    except (ContractError, ValueError, RecursionError, TypeError):
        pass
    reject("INVALID_RAW_BOARD", "Expected a structurally valid RawBoard v1", "/raw")


def saved_pad_center_candidates_mil(
    pcb_bytes: bytes, raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str, raw_sha256: str,
) -> dict[str, tuple[Fraction, Fraction]]:
    """Return four exact decimal sums as fractions in mil, keyed by instance pad ID.

    All three pins must come from one independently trusted archive or capture.
    The observed 4.1.128 grid only checks the association. This does not
    replace observations, qualify the board, or assert effective copper.
    """
    if type(pcb_bytes) is not bytes:
        reject("INVALID_PCB_SOURCE", "Expected original PCB bytes")
    if not _name(pcb_uuid):
        reject("PCB_BINDING_MISMATCH", "Expected an independently selected PCB UUID", "/pcb_uuid")
    if type(pcb_sha256) is not str or pcb_sha256 != sha256(pcb_bytes).hexdigest():
        reject("PCB_BINDING_MISMATCH", "PCB byte digest differs from the independent pin", "/pcb_sha256")
    if type(raw_sha256) is not str or raw_sha256 != _valid_raw_hash(raw):
        reject("RAW_BINDING_MISMATCH", "Canonical RawBoard digest differs from the independent pin", "/raw_sha256")
    if validate_business(raw).blocking or raw.kind != "jlceda-cli":
        reject("INVALID_RAW_BOARD", "Expected a valid editor capture with four selected endpoints", "/raw")
    if raw.editor_version != NATIVE_SERIALIZER:
        reject("UNSUPPORTED_SERIALIZER", "Saved pad centers are supported only for 4.1.128", "/raw/editor_version")
    if (raw.coordinates_unit, raw.x_positive, raw.y_positive) != ("mil", "right", "up"):
        reject("UNKNOWN_UNITS", "Expected mil coordinates with right/up axes", "/raw/coordinates_unit")

    pair = raw.selection.pair
    legs = (pair.p, pair.n)
    expected = {endpoint: leg.net for leg in legs for endpoint in (leg.from_pad, leg.to_pad)}
    if (len(raw.pads) != 4 or {pad.endpoint: pad.net for pad in raw.pads} != expected
            or any(pad.layers != (str(_TOP),) for pad in raw.pads)):
        _binding("Expected exactly the four selected TOP pads in the pinned RawBoard")
    observed = {pad.endpoint: pad for pad in raw.pads}

    by_uuid = _archive(pcb_bytes, pcb_uuid, raw.revision)
    records = _document(by_uuid, pcb_uuid, "PCB")
    _top_canvas(records, _PCB_KINDS)
    bindings, parents = _net_bindings(records, {leg.net for leg in legs})
    attrs = _attributes(records, parents)
    footprint_ids = {a["Footprint"] for a in attrs.values()}
    if len(footprint_ids) != 1:
        _unsupported("Selected components must reference one shared embedded footprint")
    local_pads = _footprint(by_uuid, next(iter(footprint_ids)))

    candidates = {}
    for parent in sorted(parents):
        attr = attrs[parent]
        origin, device_name = _placement(records["COMPONENT", parent][1], attr)
        _device(by_uuid, attr, device_name)
        linked = {pin: (local, net) for (owner, pin), (local, net) in bindings.items() if owner == parent}
        if set(linked) != {pin for pin, _, _ in local_pads.values()}:
            _binding("Instance pins do not correspond to all lands in the bound footprint")
        for local, (pin, (dx, dy), size) in local_pads.items():
            endpoint = f'{attr["Designator"]}.{pin}'
            joined = parent + local
            pad = observed.get(endpoint)
            if pad is None or pad.id != joined or linked[pin] != (local, pad.net):
                _binding("Saved instance pad ID, endpoint or net differs from the RawBoard")
            x, y = origin
            center = (x + dx, y + dy)
            _verify_projection(pad, center, size)
            candidates[joined] = center
    if candidates.keys() != {pad.id for pad in raw.pads}:
        _binding("Saved pad candidates do not cover exactly the four selected instance pads")
    return candidates


def _checked_witness(operation, path, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except ContractError as exc:
        code = exc.diagnostics.items[0].code
    # Never forward contract text, primitive IDs or a user-controlled pointer,
    # even through the original exception's implicit context.
    reject(code, "Invalid pad center witness or binding", path)


def verify_pad_center_source(
    pcb_bytes: bytes, raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str, raw_sha256: str,
    expected: PadCenterWitness | None = None,
) -> PadCenterWitness:
    """Recompute candidate-only evidence or verify a previously loaded witness.

    The selected PCB UUID, complete PCB byte digest, and canonical RawBoard v1
    digest must be pinned independently as one association. Do not take them
    from ``expected``. This entry point neither opens project or archive files
    nor contacts an editor session.
    """
    candidates = saved_pad_center_candidates_mil(
        pcb_bytes, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256, raw_sha256=raw_sha256,
    )
    pcb_pins = dict(pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256)
    witness = _checked_witness(pad_centers.build, "/pads", raw, **pcb_pins, candidates_mil=candidates)
    _checked_witness(pad_centers.validate_binding, "", witness if expected is None else expected, raw, **pcb_pins)
    if expected is not None:
        # Matching the RawBoard, PCB pins and API grid is necessary, but does
        # not detect an in-cell edit, precision loss, or copying the API value.
        # Compare every serialized field, including the exact decimal strings.
        claimed = _checked_witness(pad_centers.dumps, "", expected, indent=None)
        rebuilt = _checked_witness(pad_centers.dumps, "/pads", witness, indent=None)
        if claimed != rebuilt:
            reject("PAD_CENTER_WITNESS_MISMATCH", "Witness differs from the independently rebuilt evidence", "/pads")
    return witness
