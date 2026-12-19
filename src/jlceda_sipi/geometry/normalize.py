"""Normalize the D03 route and D04 copper/stack evidence onto Snapshot v1."""

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import math

from jlceda_sipi.contracts import (
    ContractError, Diagnostics, RawBoard, Segment, Snapshot, SnapshotSource, Stack,
    dumps, to_document, validate_business, validate_normalization_dk,
)

from .pairing import pair_routes
from .planes import _check_planes, _Confirmation, _prepare_plane
from .topology import _issue, board_coordinates


_STACK_SCALE = {"mm": Fraction(1, 1_000), "mil": Fraction(127, 5_000_000)}


@dataclass(frozen=True, slots=True)
class _Material:
    source: str
    er: float | None
    thickness_m: float | None


@dataclass(frozen=True, slots=True)
class _Options:
    net: str
    margin_m: float
    return_band_m: tuple[float, float, float, float] | None
    materials: dict[str, _Material]
    coat: tuple[float, str] | None
    confirmations: dict[str, _Confirmation]


def _pointer(parent, key):
    return parent + "/" + key.replace("~", "~0").replace("/", "~1")


def _text(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _options(overrides, issues):
    def add(path, message):
        issues.append(_issue("INVALID_NORMALIZATION_OPTION", path, message))

    def mapping(value, path):
        if not isinstance(value, Mapping):
            add(path, "Expected a mapping")
            return {}
        return value

    def keys(value, path, allowed):
        for field in value:
            if field not in allowed:
                add(_pointer(path, field) if _text(field) else path, "Unknown normalization option")

    def number(value, path, *, minimum=None, strictly=False):
        if type(value) in (float, int):
            try:
                numeric = float(value)
            except OverflowError:
                pass
            else:
                if math.isfinite(numeric) and (
                        minimum is None or (numeric > minimum if strictly else numeric >= minimum)):
                    return numeric
        op = "greater than" if strictly else "at least"
        add(path, "Expected a finite number" if minimum is None else f"Expected a finite number {op} {minimum}")
        return None

    def text(value, path):
        if _text(value) is None:
            add(path, "Expected a nonblank UTF-8 identifier or evidence source")
            return None
        return value

    root = "/overrides"
    data = mapping({} if overrides is None else overrides, root)
    keys(data, root,
         {"reference_net", "return_margin_m", "return_band_m", "layer_overrides", "coat", "confirmed_planes"})
    net = text(data.get("reference_net"), root + "/reference_net")
    margin = number(data.get("return_margin_m"), root + "/return_margin_m", minimum=0)
    return_band = None
    if "return_band_m" in data:
        at = root + "/return_band_m"
        bounds = data["return_band_m"]
        if not isinstance(bounds, tuple) or len(bounds) != 4:
            add(at, "Expected (xmin, ymin, xmax, ymax) in D03-normalized board metres")
        else:
            corners = tuple(number(v, f"{at}/{i}") for i, v in enumerate(bounds))
            if all(v is not None for v in corners):
                xmin, ymin, xmax, ymax = corners
                if xmin < xmax and ymin < ymax:
                    return_band = corners
                else:
                    add(at, "The return rectangle requires xmin < xmax and ymin < ymax")

    materials = {}
    at = root + "/layer_overrides"
    for layer, value in mapping(data.get("layer_overrides", {}), at).items():
        if text(layer, at) is None:
            continue
        path = _pointer(at, layer)
        properties = mapping(value, path)
        keys(properties, path, {"source", "er", "thickness_m"})
        source = text(properties.get("source"), path + "/source")
        if "er" not in properties and "thickness_m" not in properties:
            add(path, "Supply a Dk and/or a thickness in metres")
        er = number(properties["er"], path + "/er", minimum=1) if "er" in properties else None
        z = (number(properties["thickness_m"], path + "/thickness_m", minimum=0, strictly=True)
             if "thickness_m" in properties else None)
        if source is not None:
            materials[layer] = _Material(source, er, z)

    coat = None
    if "coat" in data:
        at = root + "/coat"
        properties = mapping(data["coat"], at)
        keys(properties, at, {"source", "thickness_m"})
        thickness = number(properties.get("thickness_m"), at + "/thickness_m", minimum=0)
        source = text(properties.get("source"), at + "/source")
        if thickness is not None and source is not None:
            coat = thickness, source

    confirmations = {}
    at = root + "/confirmed_planes"
    fields = ("source", "board_id", "revision", "input_sha256", "raw_sha256", "net")
    for layer, value in mapping(data.get("confirmed_planes", {}), at).items():
        if text(layer, at) is None:
            continue
        path = _pointer(at, layer)
        properties = mapping(value, path)
        keys(properties, path, {*fields, "parent_ids"})
        info = {field: text(properties.get(field), path + "/" + field) for field in fields}
        for field in ("input_sha256", "raw_sha256"):
            digest = info[field]
            if digest is not None and (len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)):
                add(path + "/" + field, "Expected a lowercase SHA-256 digest")
        parents = properties.get("parent_ids")
        if (not isinstance(parents, tuple) or not parents or any(_text(item) is None for item in parents)
                or len(set(parents)) != len(parents)):
            add(path + "/parent_ids", "Expected a nonempty tuple of distinct captured parent IDs")
        elif all(item is not None for item in info.values()):
            confirmations[layer] = _Confirmation(**info, parent_ids=parents)

    if not issues:
        return _Options(net, margin, return_band, materials, coat, confirmations)
    return None


@dataclass(frozen=True, slots=True)
class _Layout:
    signal: int
    lower: int
    upper: int | None
    coat: tuple[int, ...]
    mirrored: bool

    def between(self, plane):
        return tuple(range(min(self.signal, plane) + 1, max(self.signal, plane)))

    @property
    def reference_indices(self):
        return (self.lower,) if self.upper is None else (self.lower, self.upper)


def _layout(raw, signal, issues):
    # RawBoard index order is the calibrated physical stack top to bottom
    # (D01 preserves increasing stackup zIndex, excluding nonphysical artwork).
    copper = [i for i, layer in enumerate(raw.layers) if layer.kind == "copper"]
    at = next(i for i, k in enumerate(copper) if raw.layers[k].id == signal)
    index = copper[at]
    above = copper[at - 1] if at > 0 else None
    below = copper[at + 1] if at + 1 < len(copper) else None
    if above is None and below is None:
        issues.append(_issue("MISSING_REFERENCE_LAYER", f"/layers/{index}/id",
                             "The signal has no adjacent physical copper layer for a reference"))
        return None
    if above is None:  # Top-facing microstrip
        return _Layout(index, below, None, tuple(range(index)), False)
    if below is None:  # Bottom-facing microstrip; mirror the cross-section, not board XY
        return _Layout(index, above, None, tuple(range(index + 1, len(raw.layers))), True)
    return _Layout(index, below, above, (), False)


def _effective_stack(raw, layout, options, issues):
    start = len(issues)
    lower_indices = layout.between(layout.lower)
    upper_indices = layout.between(layout.upper) if layout.upper is not None else ()
    dielectric = lower_indices + upper_indices + layout.coat
    used_indices = (layout.signal, *sorted(dielectric))
    used = {raw.layers[i].id for i in used_indices}
    reference_ids = {raw.layers[i].id for i in layout.reference_indices}
    for layer in sorted(options.materials.keys() - used):
        issues.append(_issue("UNUSED_LAYER_OVERRIDE", _pointer("/overrides/layer_overrides", layer),
                             "Material supplement does not apply to this selected cross-section"))
    for layer in sorted(options.confirmations.keys() - reference_ids):
        issues.append(_issue("UNUSED_PLANE_CONFIRMATION", _pointer("/overrides/confirmed_planes", layer),
                             "Confirmation does not identify an adjacent reference layer"))
    for i in (layout.signal, *layout.reference_indices):
        if ":" in raw.layers[i].id:
            issues.append(_issue("UNREPRESENTABLE_LAYER_ID", f"/layers/{i}/id",
                                 "Snapshot v1 uses ':' as the layer/net separator"))
    for plane in layout.reference_indices:
        if not layout.between(plane):
            issues.append(_issue("MISSING_DIELECTRIC", f"/layers/{plane}/id",
                                 "No physical dielectric layers between signal and adjacent reference copper"))

    if layout.upper is not None:
        face = "inner signal; physical lower and upper references"
    elif layout.mirrored:
        face = "bottom-face microstrip; cross-section mirrored to place the reference below signal (board XY unchanged)"
    else:
        face = "top-face microstrip"
    provenance = [f"D04 {face}; RawBoard stack unit {raw.stack_unit}, top-to-bottom order"]
    thicknesses, dks, raw_dk = {}, {}, []
    scale = _STACK_SCALE[raw.stack_unit]
    for i in used_indices:
        layer = raw.layers[i]
        at = f"/layers/{i}"
        layer_label = f"layer {layer.id!r}"
        if layer.material is not None:
            layer_label += f" ({layer.material!r})"
        supplement = options.materials.get(layer.id)
        if i in layout.coat and layer.thickness == 0:
            # Explicitly zero exterior coating contributes no physical span
            # or dielectric. Missing thickness and zero interior thickness
            # are different observations, and still require evidence.
            thicknesses[i] = Fraction(0)
            provenance.append(f"{layer_label} has observed zero exterior thickness; no modeled span or Dk")
            if supplement is not None:
                issues.append(_issue("OVERRIDE_CONFLICT", at + "/thickness",
                                     f"{layer_label} already declares zero exterior thickness"))
            continue
        # As with D03 dimensions, sum captured decimals in their exact unit
        # ratio and only round to float64 at the SI boundary.
        z = Fraction(str(layer.thickness)) * scale if layer.thickness is not None else None
        if z is not None and float(z) > 0:
            thicknesses[i] = z
            if supplement is not None and supplement.thickness_m is not None:
                issues.append(_issue("OVERRIDE_CONFLICT", at + "/thickness",
                                     f"{layer_label} already has a valid observed thickness"))
            z_source = "RawBoard"
        elif supplement is not None and supplement.thickness_m is not None:
            thicknesses[i] = Fraction(str(supplement.thickness_m))
            z_source = f"supplement {supplement.source!r}"
        else:
            code = "MISSING_THICKNESS" if layer.thickness in (None, 0) else "INVALID_THICKNESS"
            issues.append(_issue(code, at + "/thickness",
                                 f"{layer_label} requires positive thickness with source evidence"))
            z_source = None
        if z_source is not None:
            provenance.append(f"{layer_label} thickness={float(thicknesses[i])!r} m from {z_source}")

        # Copper Dk/Df are not dielectric material data.
        raw_er = layer.er
        if layer.kind == "copper":
            if supplement is not None and supplement.er is not None:
                issues.append(_issue("OVERRIDE_CONFLICT", at + "/er",
                                     f"{layer_label} is copper, not a dielectric"))
            continue
        raw_valid = raw_er is not None and raw_er >= 1
        er_source = None
        if supplement is None or supplement.er is None or raw_valid:
            raw_dk.append(i)
            if raw_valid:
                dks[i] = raw_er
                er_source = "RawBoard"
                if supplement is not None and supplement.er is not None:
                    issues.append(_issue("OVERRIDE_CONFLICT", at + "/er",
                                         f"{layer_label} already has a valid observed Dk"))
        else:
            dks[i] = supplement.er
            er_source = f"supplement {supplement.source!r}"
        if er_source is not None:
            provenance.append(f"{layer_label} Dk={dks[i]!r} from {er_source}")
        df_note = " (uncalibrated; not proof of zero loss)" if layer.df in (None, 0) else ""
        provenance.append(f"{layer_label} Df(raw)={layer.df!r}{df_note}")
    issues.extend(validate_normalization_dk(raw, layer_indices=raw_dk).items)
    provenance.append("v1 lossless-mismatch model; no physical dielectric attenuation inferred from Df")

    if options.coat is not None and (layout.upper is not None or layout.coat):
        issues.append(_issue("OVERRIDE_CONFLICT", "/overrides/coat",
                             "An equivalent coat can only supplement a microstrip with no exterior material rows"))
    coat_m = None
    if layout.upper is None and not layout.coat:
        if options.coat is not None:
            coat_m, source = options.coat
            provenance.append(f"externally specified same-Dk equivalent coat={coat_m!r} m from {source!r}")
        elif raw.kind == "synthetic":
            coat_m = 0.0
            provenance.append("synthetic physical stack has no exterior dielectric rows; modeled bare")
        else:
            issues.append(_issue("MISSING_COATING", f"/layers/{layout.signal}/id",
                                 "No exterior material rows; a sourced equivalent coating (zero only if justified) is required"))

    if dks and len(set(dks.values())) > 1:
        first = next(iter(dks.values()))
        disagreement = next(i for i, value in dks.items() if value != first)
        details = ", ".join(f"{raw.layers[i].id}={er!r}" for i, er in dks.items())
        issues.append(_issue("UNSUPPORTED_DK_STACK", f"/layers/{disagreement}/er",
                             f"Snapshot v1 supports one Dk across all modeled dielectric and coat layers; {details}"))
    if any(issue.blocking for issue in issues[start:]):
        return None

    def sum_span(indices):
        return float(sum(thicknesses[i] for i in indices))

    def reference(i):
        return f"{raw.layers[i].id}:{options.net}"

    try:
        lower_m = sum_span(lower_indices)
        upper_m = sum_span(upper_indices) if layout.upper is not None else None
        if layout.coat:
            coat_m = sum_span(layout.coat)
    except OverflowError:
        issues.append(_issue("INVALID_THICKNESS", "/layers", "Combined physical thickness is not finite"))
        return None
    return Stack(
        "stripline" if layout.upper is not None else "microstrip",
        raw.layers[layout.signal].id, reference(layout.lower), lower_m,
        float(thicknesses[layout.signal]), next(iter(dks.values())), "; ".join(provenance),
        upper_plane=reference(layout.upper) if layout.upper is not None else None,
        upper_m=upper_m, coat_m=coat_m,
    )


def normalize(raw: RawBoard, overrides: Mapping[str, object] | None = None) -> Snapshot | Diagnostics:
    """Return a v1 Snapshot only for the entire, evidenced four-pad selection.

    ``overrides`` is an in-process options mapping, not a new v1 wire record.
    It requires ``reference_net`` (exact net name, distinct from the signals)
    and ``return_margin_m`` (nonnegative extra width on each *outer* edge of
    the P/N copper envelope, over each routed segment's projected length).
    Zero explicitly checks the entire copper-to-copper envelope with no extra
    width. Optional ``return_band_m=(xmin,ymin,xmax,ymax)`` declares an
    additional closed rectangle in D03-normalized board coordinates (metres,
    x-right and y-up, independent of the input unit or cross-section mirror).
    It must contain every selected segment's full P/N copper envelope. Both
    the rectangle and all margin-expanded envelopes require actual copper;
    neither substitutes for the other. These checks do not establish ground
    connections outside the checked region. An exactly equivalent, continuous
    same-width footprint can be checked jointly without merging snapshot
    segments. Coverage is not buffered or snapped to hide a gap; if exact
    equivalence is unavailable, a numerically unresolved coincident edge may
    still be conservatively rejected.

    Optional ``layer_overrides`` maps a used layer ID to ``{"source": label,
    "er": Dk, "thickness_m": metres}``: at least one numeric field, only for
    missing/invalid fields. Optional ``coat={"source": label, "thickness_m":
    metres}`` declares a same-Dk equivalent coat when no exterior layer rows
    exist. A real capture needs an explicit sourced value in that case.

    Optional ``confirmed_planes`` maps an adjacent physical layer ID to
    ``{"source": label, "board_id": ..., "revision": ..., "input_sha256":
    ..., "raw_sha256": ..., "net": ..., "parent_ids": (...,)}``. The editor's
    source digest is ``input_sha256``. To bind the actual candidate geometry
    and diagnostics, ``raw_sha256`` is
    ``sha256(contracts.dumps(raw, indent=None).encode("utf-8")).hexdigest()``,
    not a digest of arbitrary raw JSON file bytes. This attests that existing
    candidate RawPour.fills on that layer/net are fresh positive final copper,
    with holes/clearances. It cannot add polygons or override any known gap,
    conflicting evidence or unresolved D01 capture warning. Sources are
    portable evidence labels, not local paths or credentials.

    Diagnostics refer to raw paths, except caller option faults under
    ``/overrides`` and any final v1 Snapshot validation errors.
    """
    if type(raw) is not RawBoard:
        return Diagnostics((_issue("INVALID_RAW_BOARD", "", "Expected an immutable RawBoard v1"),))
    try:
        to_document(raw)
    except ContractError as exc:
        return exc.diagnostics
    except TypeError as exc:
        return Diagnostics((_issue("INVALID_RAW_BOARD", "", str(exc)),))

    issues = []
    options = _options(overrides, issues)
    if options is None:
        return Diagnostics(tuple(issues))
    if options.net in (raw.selection.pair.p.net, raw.selection.pair.n.net):
        return Diagnostics((_issue("INVALID_REFERENCE_NET", "/overrides/reference_net",
                                   "An explicit reference net must differ from both selected signal nets"),))

    paired = pair_routes(raw)
    issues.extend(paired.diagnostics.items)
    if not paired.full_geometry_supported:
        if not paired.diagnostics.blocking:
            issues.append(_issue("NO_SUPPORTED_ROUTE", "/selection/pair",
                                 "The selected TX/RX pads do not yield one continuous modeled route"))
        return Diagnostics(tuple(dict.fromkeys(issues)))
    sections, = paired.runs
    layout = _layout(raw, sections[0].layer, issues)
    if layout is None:
        return Diagnostics(tuple(issues))
    stack = _effective_stack(raw, layout, options, issues)
    import shapely as shp  # D03 has already verified availability of the optional extra.

    axes = board_coordinates(raw)
    raw_sha256 = sha256(dumps(raw, indent=None).encode("utf-8")).hexdigest() if options.confirmations else None
    planes = tuple(_prepare_plane(raw, i, options.net, options.confirmations.get(raw.layers[i].id),
                                  raw_sha256, axes, shp, issues) for i in layout.reference_indices)
    line_refs = {line.id: (i, line) for i, line in enumerate(raw.lines)}
    coverage = _check_planes(sections, planes, options.margin_m, options.return_band_m, line_refs, axes, shp, issues)
    if any(issue.blocking for issue in issues):
        return Diagnostics(tuple(dict.fromkeys(issues)))
    segments = tuple(
        Segment(section.id, section.p, section.n, section.width_m, section.gap_m, section.locked, state, evidence)
        for section, (state, evidence) in zip(sections, coverage, strict=True)
    )

    snapshot = Snapshot(
        SnapshotSource(raw.kind, raw.board_id, raw.revision, raw.coordinates_unit,
                       raw.editor_version, raw.input_sha256),
        paired.pair, stack, segments, (),
    )
    try:
        to_document(snapshot)
    except ContractError as exc:
        return Diagnostics(tuple(dict.fromkeys((*issues, *exc.diagnostics.items))))
    business = validate_business(snapshot)
    if business.blocking:
        return Diagnostics(tuple(dict.fromkeys((*issues, *business.items))))
    return snapshot
