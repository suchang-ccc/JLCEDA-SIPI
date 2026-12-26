"""Verify the complete planar return band against v1 effective copper."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby
import json
import math
from typing import TYPE_CHECKING

from jlceda_sipi.contracts import RawPour, Stage

from .topology import _cross, _dot, _issue, _sub

if TYPE_CHECKING:
    from shapely import Geometry, STRtree


_UNRESOLVED_CAPTURE = {
    "AMBIGUOUS_FILL", "UNKNOWN_FRESHNESS", "UNKNOWN_PLANE", "UNVERIFIED_FILL_GEOMETRY", "PLANE_GAP",
}


@dataclass(frozen=True, slots=True)
class _Confirmation:
    source: str
    board_id: str
    revision: str
    input_sha256: str
    raw_sha256: str
    net: str
    parent_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Fill:
    index: int
    pour: RawPour
    kind: str

    @property
    def path(self):
        return f"/pours/{self.index}"


@dataclass(slots=True)
class _WarningIdentities:
    owners: dict[str, str | None]
    pour_ids: set[str]
    freshness_ids: set[str]
    native_parents: set[str]


@dataclass(frozen=True, slots=True)
class _Patch:
    fill: _Fill
    shape: Geometry
    hole: bool = False


@dataclass(frozen=True, slots=True)
class _Plane:
    layer_index: int
    layer: str
    net: str
    observed: tuple[_Fill, ...]
    unresolved: tuple[_Fill, ...]
    capture_ids: tuple[str, ...] | None
    confirmed: _Confirmation | None
    patches: tuple[_Patch, ...]
    index: STRtree

    @property
    def label(self):
        return f"{self.layer}:{self.net}"


def _layer_fill_layer(key):
    """Get the layer encoded by a native key, or None for an ordinary ID."""
    text = key.lstrip()
    if not text.startswith("["):
        return None
    try:
        fields = json.loads(text)
    except (ValueError, RecursionError):
        # Check the tag even if a later token is broken, including a JSON-
        # escaped spelling. If the first token cannot be read, the array-like
        # key is also not safe to use to exclude a warning.
        try:
            tag, _ = json.JSONDecoder().raw_decode(text[1:].lstrip())
        except (ValueError, RecursionError):
            raise ValueError("Unreadable array identity") from None
        if tag == "LAYER_FILL":
            raise ValueError("Malformed LAYER_FILL identity") from None
        return None
    if not fields or fields[0] != "LAYER_FILL":
        return None
    if len(fields) != 2 or type(fields[1]) not in (int, str):
        raise ValueError("Malformed LAYER_FILL identity")
    return str(fields[1])


def _kind(pour):
    # D01 preserves the native ["LAYER_FILL", <layer>] key as parent_id.
    # This distinguishes provenance only: the tag never proves fill polarity.
    layer = _layer_fill_layer(pour.parent_id)
    if layer is None:
        return "POURED"
    if layer != pour.layer:
        raise ValueError("LAYER_FILL parent does not identify this physical layer")
    return "LAYER_FILL"


def _other_layer_warning(raw, issue, layer, identities):
    """Exclude a copper warning only when its IDs and location agree on the scope."""
    ids = issue.primitive_ids
    owners = identities.owners
    # No ID, an unrecognized ID, or conflicting owners cannot prove scope.
    owner = owners.get(ids[0]) if ids else None
    if owner is None or owner == layer or any(owners.get(key) != owner for key in ids):
        return False
    # D01 may report a native layer key even when it produces no RawPour.
    # A row ID (or another alias) with that spelling is not a native parent.
    for key in ids:
        try:
            encoded_layer = _layer_fill_layer(key)
        except ValueError:
            return False
        if encoded_layer is not None and (encoded_layer != owner or key not in identities.native_parents):
            return False
    if issue.path == "/pours":
        # D01's collection pointer has no row. Freshness names the ordinary
        # pour itself; UNKNOWN_PLANE can name a retained native parent.
        # Geometry IDs can name unprojected regions (even if they match a
        # projected ID); AMBIGUOUS_FILL explicitly has no established owner.
        if issue.code == "UNKNOWN_FRESHNESS":
            return all(key in identities.freshness_ids for key in ids)
        if issue.code == "UNKNOWN_PLANE":
            return all(key in identities.native_parents for key in ids)
        return False

    # Check a row-level pointer as independent evidence. Never interpret a
    # negative, noncanonical or unbounded index as a Python array subscript.
    parts = issue.path.split("/", 3)
    if len(parts) < 3 or parts[1] not in ("pours", "layers"):
        return False
    group, token = parts[1:3]
    rows = raw.pours if group == "pours" else raw.layers
    if not token.isascii() or not token.isdecimal() or len(token) > len(str(len(rows))):
        return False
    index = int(token)
    if str(index) != token or index >= len(rows):
        return False
    row = rows[index]
    if group == "pours":
        return row.layer == owner and all(key in (row.id, row.parent_id) for key in ids)
    return (row.kind == "copper" and row.id == owner
            and all(key == owner or key in identities.pour_ids for key in ids))


def _capture_conflicts(raw, layer, identities):
    """Return IDs, or () for an unscoped warning; None means no conflict."""
    conflicts = []
    found = False
    for issue in raw.diagnostics.items:
        if (issue.stage == Stage.CAPTURE and issue.code in _UNRESOLVED_CAPTURE
                and not _other_layer_warning(raw, issue, layer, identities)):
            found = True
            conflicts.extend(issue.primitive_ids)
    return tuple(dict.fromkeys(conflicts)) if found else None


def _polygon(shp, axes, polygon):
    outline = [axes.point(point) for point in polygon.outline]
    rings = [[axes.point(point) for point in hole] for hole in polygon.holes]
    copper = shp.Polygon(outline, rings)
    if copper.is_empty or not copper.is_valid or not 0 < copper.area < math.inf:
        raise ValueError("Expected a finite, valid, positive-area copper polygon with explicit holes")
    return copper, tuple(shp.Polygon(ring) for ring in rings)


def _prepare_plane(raw, layer_index, net, confirmation, raw_sha256, axes, shp, issues):
    layer = raw.layers[layer_index].id
    rows = []
    parent_scopes = defaultdict(set)
    # v1 layer IDs, primitive IDs and parent IDs need not be disjoint. Only
    # /layers rows and valid pours can support a scope; other primitives can
    # contradict it. None records a conflict permanently, regardless of order.
    owners = {row.id: row.id for row in raw.layers}
    identities = _WarningIdentities(owners, set(), set(), set())

    def record_owner(key, owner):
        if owners.setdefault(key, owner) != owner:
            owners[key] = None

    for group in (raw.lines, raw.arcs):
        for item in group:
            record_owner(item.id, item.layer)
    for pad in raw.pads:
        record_owner(pad.id, pad.layers[0] if len(pad.layers) == 1 else None)
    for via in raw.vias:
        record_owner(via.id, None)  # A spanning via cannot attest to a single layer.

    for i, pour in enumerate(raw.pours):
        parent_scopes[pour.parent_id].add((pour.layer, pour.net))
        try:
            kind = _kind(pour)
        except ValueError as exc:
            # Even outside the current reference, a bad native identity
            # cannot be used to dismiss a relevant capture warning.
            record_owner(pour.id, None)
            record_owner(pour.parent_id, None)
            if pour.layer == layer:
                issues.append(_issue("INVALID_LAYER_FILL", f"/pours/{i}/parent_id", str(exc),
                                     pour.id, pour.parent_id))
            continue
        for key in (pour.id, pour.parent_id):
            record_owner(key, pour.layer)
            identities.pour_ids.add(key)
        if kind == "LAYER_FILL":
            identities.native_parents.add(pour.parent_id)
        else:
            identities.freshness_ids.add(pour.id)
        if pour.layer == layer:
            rows.append(_Fill(i, pour, kind))
    for row in rows:
        if row.kind == "POURED" and len(parent_scopes[row.pour.parent_id]) != 1:
            issues.append(_issue("AMBIGUOUS_FILL_PARENT", row.path + "/parent_id",
                                 "The same POURED parent is associated with different layers or nets",
                                 row.pour.id, row.pour.parent_id))

    capture_ids = _capture_conflicts(raw, layer, identities)
    observed = tuple(row for row in rows if row.pour.net == net and row.pour.fill_status == "known")
    unresolved = tuple(row for row in rows if row.pour.fill_status == "unknown" or not row.pour.fills)
    confirmed = None
    if confirmation is not None:
        parents = {row.pour.parent_id for row in unresolved}
        if (
            (confirmation.board_id, confirmation.revision, confirmation.input_sha256, confirmation.net)
            == (raw.board_id, raw.revision, raw.input_sha256, net)
            and confirmation.raw_sha256 == raw_sha256
            and set(confirmation.parent_ids) == parents
            and capture_ids is None
            and not observed
            and unresolved
            and all(row.pour.net == net and row.pour.fills for row in unresolved)
        ):
            confirmed = confirmation
        else:
            issues.append(_issue(
                "INVALID_PLANE_CONFIRMATION", f"/layers/{layer_index}/id",
                f"Confirmation for {layer}:{net} must match this raw board, revision, capture digest, "
                "normalized raw content digest "
                "and the exact parents of existing unambiguous candidate copper; it cannot supply "
                "missing geometry or supersede observed copper or unresolved capture warnings",
                *(row.pour.id for row in unresolved or observed),
            ))

    patches = []
    for row in rows:
        if row.pour.fill_status != "known" and confirmed is None:
            continue
        for i, polygon in enumerate(row.pour.fills):
            try:
                copper, holes = _polygon(shp, axes, polygon)
            except (OverflowError, ValueError, shp.errors.ShapelyError) as exc:
                issues.append(_issue("INVALID_FILL_GEOMETRY", f"{row.path}/fills/{i}", str(exc),
                                     row.pour.id, row.pour.parent_id))
                continue
            patches.append(_Patch(row, copper))
            if row.pour.net == net:
                patches.extend(_Patch(row, hole, True) for hole in holes)
    return _Plane(layer_index, layer, net, observed, unresolved, capture_ids, confirmed,
                  tuple(patches), shp.STRtree([p.shape for p in patches]))


def _captured_leg(sections, side, line_refs, axes):
    """Prove that this scope uses one exact uniform straight, not just near-coincident cuts."""
    traces = tuple(getattr(section, side) for section in sections)
    if any(len(trace.ids) != 1 for trace in traces):
        return None
    ids = tuple(id_ for id_, _ in groupby(trace.ids[0] for trace in traces))
    if len(set(ids)) != len(ids):
        return None

    cursor = first = direction = width = None
    for id_ in ids:
        _, line = line_refs[id_]
        a, b = line.start, line.end
        if cursor is None:
            start = traces[0].start_m
            if axes.point(b) == start:
                a, b = b, a
            elif axes.point(a) != start:
                # An interior projected endpoint isn't an exact raw anchor.
                return None
        elif b == cursor:
            a, b = b, a
        elif a != cursor:
            return None  # Do not bridge even a near-coincident raw seam.
        cursor = b
        start, end = (tuple(Fraction(str(c)) for c in point) for point in (a, b))
        step, w = _sub(end, start), Fraction(str(line.width))
        if direction is None:
            first, direction, width = start, step, w
        elif width != w or _cross(direction, step) != 0 or _dot(direction, step) <= 0:
            return None
    if axes.point(cursor) == traces[-1].end_m:
        return first, end, width
    return None


def _captured_corners(sections, margin_m, line_refs, axes):
    """When provable, transform exact captured-unit corners identically to fill vertices."""
    spans = tuple(_captured_leg(sections, side, line_refs, axes) for side in ("p", "n"))
    if any(span is None for span in spans):
        return None
    if len(sections) > 1:
        (a, b, pw), (c, d, nw) = spans
        axis = _sub(b, a)
        # The union of the original segment bands is this single band only
        # for equal widths and identical, transversely aligned leg spans.
        if pw != nw or axis != _sub(d, c) or _dot(axis, _sub(c, a)) != 0:
            return None

    scale = Fraction(str(axes.scale))
    margin = Fraction(str(margin_m)) / scale
    corners = []
    for a, b, width in spans:
        dx, dy = b[0] - a[0], b[1] - a[1]
        length2 = dx * dx + dy * dy
        num, den = math.isqrt(length2.numerator), math.isqrt(length2.denominator)
        if not num or num * num != length2.numerator or den * den != length2.denominator:
            return None
        radius = width / 2 + margin
        factor = radius / Fraction(num, den)
        ox, oy = -dy * factor, dx * factor
        for x, y in (a, b):
            corners.extend(((x + ox, y + oy), (x - ox, y - oy)))

    # The inner vertices of parallel, aligned trace strips lie on the two
    # segment caps. Discard exact collinearity before conversion: rounding
    # those points independently can put them just outside the real caps.
    points = sorted(set(corners))

    def chain(vertices):
        edge = []
        for point in vertices:
            while len(edge) >= 2:
                a, b = edge[-2:]
                cross = (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])
                if cross > 0:
                    break
                edge.pop()
            edge.append(point)
        return edge[:-1]

    vertices = []
    for corner in chain(points) + chain(reversed(points)):
        try:
            coords = tuple(float(c) for c in corner)
            if tuple(Fraction(str(c)) for c in coords) != corner:
                return None
            vertices.append(axes.point(coords))
        except (OverflowError, ValueError):
            return None
    return vertices


def _valid_band(band):
    if not band.is_valid or not 0 < band.area < math.inf:
        raise ValueError("Return band requires a finite, valid positive-area footprint")
    return band


def _band(section, margin_m, line_refs, axes, shp):
    """Hull of both finite-width trace projections, expanded transverse to routing."""
    corners = _captured_corners((section,), margin_m, line_refs, axes)
    return _valid_band(shp.MultiPoint(_projected_corners(section, margin_m)).convex_hull
                       if corners is None else shp.Polygon(corners))


def _projected_corners(section, margin_m):
    radius = section.width_m / 2 + margin_m
    corners = []
    for trace in (section.p, section.n):
        ax, ay = trace.start_m
        bx, by = trace.end_m
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        if not 0 < length < math.inf:
            raise ValueError("Return band requires finite nonzero routed projections")
        ox, oy = -dy / length * radius, dx / length * radius
        for x, y in (trace.start_m, trace.end_m):
            outside = (x + ox, y + oy), (x - ox, y - oy)
            if (x, y) in outside or not all(math.isfinite(v) for pt in outside for v in pt):
                raise ValueError("Trace copper width or return margin is not representable")
            corners.extend(outside)
    return corners


def _projected_groups(sections, margin_m, rectangle, line_refs, axes, shp, issues):
    """Prefer an exact common band only for a provably unchanged physical route."""
    groups = []
    for _, peers in groupby(sections, key=lambda s: (s.layer, s.width_m)):
        sections_at_width = tuple(peers)
        corners = bare_corners = None
        if len(sections_at_width) > 1:
            corners = _captured_corners(sections_at_width, margin_m, line_refs, axes)
            if rectangle is not None and corners is not None:
                bare_corners = (corners if margin_m == 0 else
                                _captured_corners(sections_at_width, 0, line_refs, axes))
        if corners is not None and (rectangle is None or bare_corners is not None):
            groups.append((sections_at_width, corners, bare_corners))
        else:
            groups.extend(((section,), None, None) for section in sections_at_width)

    projected = []
    for group, corners, bare_corners in groups:
        section = group[0]
        legs = tuple(dict.fromkeys(id_ for s in group for id_ in s.p.ids + s.n.ids))
        path = f"/lines/{line_refs[section.p.ids[0]][0]}"
        label = section.id if len(group) == 1 else f"exact same-width band {section.id}–{group[-1].id}"
        try:
            band = (_band(section, margin_m, line_refs, axes, shp) if corners is None
                    else _valid_band(shp.Polygon(corners)))
            if rectangle is not None:
                bare = (_valid_band(shp.Polygon(bare_corners)) if bare_corners is not None else
                        band if margin_m == 0 else _band(section, 0, line_refs, axes, shp))
                if not rectangle.covers(bare):
                    issues.append(_issue(
                        "INVALID_RETURN_BAND", "/overrides/return_band_m",
                        f"{label}: declared board rectangle must contain the complete projected P/N copper envelope",
                        *legs,
                    ))
                    continue
        except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
            issues.append(_issue("INVALID_RETURN_BAND", path, str(exc), *legs))
            continue
        projected.append((group, label, legs, path, band))
    return projected if len(projected) == len(groups) else None


def _check_planes(sections, planes, margin_m, rectangle_m, line_refs, axes, shp, issues):
    """Check every oriented segment and optional board rectangle on every plane."""
    rect_path = "/overrides/return_band_m"
    rectangle = None
    if rectangle_m is not None:
        route_ids = tuple(dict.fromkeys(id_ for s in sections for id_ in s.p.ids + s.n.ids))
        try:
            rectangle = shp.box(*rectangle_m)
            if not rectangle.is_valid or not 0 < rectangle.area < math.inf:
                raise ValueError("The declared board return rectangle has no finite positive footprint")
        except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
            issues.append(_issue("INVALID_RETURN_BAND", rect_path, str(exc), *route_ids))
            return None

    projected = _projected_groups(sections, margin_m, rectangle, line_refs, axes, shp, issues)
    if projected is None:
        return None

    rectangle_evidence = ""
    if rectangle is not None:
        label = f"declared board return rectangle {rectangle_m!r} m (x-right, y-up)"
        verified = _all_planes(label, route_ids, rect_path, rectangle, planes, shp, issues)
        if verified is None:
            rectangle_evidence = None
        else:
            rectangle_evidence = f"; {label}: {verified}"

    state = "user-confirmed" if any(plane.confirmed is not None for plane in planes) else "verified"
    results = []
    for group, label, legs, path, band in projected:
        group_issues = []
        verified = _all_planes(label, legs, path, band, planes, shp, group_issues)
        if verified is None:
            # A failing exact full-band check never passes, even if a
            # projected calculation misses the gap. The latter can still
            # localize a real failure to a specific D03 interval.
            localized = []
            if len(group) > 1:
                for section in group:
                    at = f"/lines/{line_refs[section.p.ids[0]][0]}"
                    ids = section.p.ids + section.n.ids
                    try:
                        local_band = _band(section, margin_m, line_refs, axes, shp)
                    except (ValueError, OverflowError, shp.errors.ShapelyError):
                        continue
                    _all_planes(section.id, ids, at, local_band, planes, shp, localized)
            # Match the issue after its group/segment label, preserving
            # separate causes on different reference layers at one raw path.
            def key(issue):
                return issue.code, issue.path, issue.message.partition(": ")[2]

            explained = {key(i) for i in localized}
            issues.extend(localized)
            issues.extend(i for i in group_issues if key(i) not in explained)
            continue
        if rectangle_evidence is not None:
            shared = f"; jointly covered by {label}" if len(group) > 1 else ""
            for section in group:
                results.append((state, f"D04 {section.id}: full P/N copper envelope plus {margin_m!r} m on each "
                                       f"outer side, over the routed segment projection{shared}; "
                                       f"{verified}{rectangle_evidence}"))
    return tuple(results) if len(results) == len(sections) else None


def _all_planes(label, legs, path, band, planes, shp, issues):
    evidence = []
    for plane in planes:
        try:
            result = _check_band(label, legs, path, plane, band, shp, issues)
        except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
            issues.append(_issue("INVALID_FILL_GEOMETRY", path,
                                 f"{label}: {plane.label} could not be checked: {exc}", *legs))
        else:
            if result is not None:
                evidence.append(result)
    return "; ".join(evidence) if len(evidence) == len(planes) else None


def _check_band(label, legs, path, plane, band, shp, issues):
    label = f"{label}: {plane.label}"
    local = [plane.patches[i] for i in sorted(plane.index.query(band, predicate="intersects"))]
    foreign = [p for p in local if p.fill.pour.net != plane.net]
    if foreign:
        first = foreign[0].fill
        issues.append(_issue("REFERENCE_NET_MISMATCH", first.path + "/net",
                             f"{label}: copper on another net intersects the declared return band",
                             *legs, *(p.fill.pour.id for p in foreign)))
        return None
    cuts = [p for p in local if p.hole and p.shape.relate_pattern(band, "T********")]
    unresolved_evidence = plane.capture_ids is not None or (bool(plane.unresolved) and plane.confirmed is None)
    copper = [p for p in local if not p.hole]
    # A hole in one verified polygon is not a global keepout if another
    # verified same-net polygon actually fills it. Untrusted/confirmed
    # candidates are never used to close an explicit hole.
    positive = (shp.union_all([p.shape for p in copper]) if copper and (cuts or not unresolved_evidence) else None)
    covers = positive is not None and positive.covers(band)
    open_cuts = cuts if plane.confirmed is not None else []
    if cuts and not covers and plane.confirmed is None:
        uncovered = band if positive is None else band.difference(positive)
        open_cuts = [p for p in cuts if p.shape.relate_pattern(uncovered, "T********")]
    if open_cuts:
        first = open_cuts[0].fill
        issues.append(_issue("PLANE_GAP", first.path + "/fills",
                             f"{label}: a copper hole lacks proven coverage in the declared return band",
                             *legs, *(p.fill.pour.id for p in open_cuts)))
    # Unresolved geometry (including negative artwork or stale cache) may
    # alter a purported positive fill. An outline does not bound that risk.
    if unresolved_evidence:
        unresolved = plane.unresolved
        issue_path = unresolved[0].path + "/fill_status" if unresolved else "/pours"
        kinds = "/".join(sorted({row.kind for row in unresolved})) or "fill"
        issues.append(_issue(
            "UNKNOWN_PLANE", issue_path,
            f"{label}: {kinds} polarity, effective copper or cache freshness remains unresolved",
            *legs, *(row.pour.id for row in unresolved or plane.observed), *(plane.capture_ids or ()),
        ))
        return None
    if open_cuts:
        return None
    if covers:
        details = tuple(dict.fromkeys(f"{p.fill.kind} {p.fill.pour.id!r} "
                                      f"(parent {p.fill.pour.parent_id!r})" for p in copper))
        provenance = "known effective copper" if plane.confirmed is None else (
            f"candidate copper confirmed by {plane.confirmed.source!r} "
            f"for {plane.confirmed.board_id!r}@{plane.confirmed.revision!r} "
            f"with capture SHA-256 {plane.confirmed.input_sha256} "
            f"and RawBoard content SHA-256 {plane.confirmed.raw_sha256}"
        )
        return f"{plane.label} {provenance}: " + ", ".join(details)
    if plane.observed or plane.confirmed is not None:
        issue_path = f"{plane.observed[0].path}/fills" if plane.observed else "/pours"
        issues.append(_issue(
            "PLANE_GAP", issue_path, f"{label}: effective copper does not cover the entire declared return band",
            *legs, *(row.pour.id for row in plane.observed), *(p.fill.pour.id for p in copper),
        ))
    else:
        issues.append(_issue("UNKNOWN_PLANE", f"/layers/{plane.layer_index}/id",
                             f"{label}: no effective fill evidence on the declared net", *legs))
    return None
