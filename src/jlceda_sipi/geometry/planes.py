"""Verify the complete planar return band against v1 effective copper."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from typing import TYPE_CHECKING

from jlceda_sipi.contracts import RawPour, Stage

from .topology import _issue

if TYPE_CHECKING:
    from shapely import Geometry, STRtree


_UNRESOLVED_CAPTURE = {
    "AMBIGUOUS_FILL", "UNKNOWN_FRESHNESS", "UNKNOWN_PLANE", "UNVERIFIED_FILL_GEOMETRY",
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


def _kind(pour):
    # D01 preserves the native ["LAYER_FILL", <layer>] key as parent_id.
    # This distinguishes provenance only: the tag never proves fill polarity.
    try:
        parent = json.loads(pour.parent_id) if pour.parent_id.lstrip().startswith("[") else None
    except (ValueError, RecursionError):
        parent = None
        if pour.parent_id.lstrip().removeprefix("[").lstrip().startswith('"LAYER_FILL"'):
            raise ValueError("Malformed LAYER_FILL parent identity") from None
    if isinstance(parent, list) and parent and parent[0] == "LAYER_FILL":
        if (len(parent) != 2 or type(parent[1]) not in (int, str)
                or str(parent[1]) != pour.layer):
            raise ValueError("LAYER_FILL parent does not identify this physical layer")
        return "LAYER_FILL"
    return "POURED"


def _capture_conflicts(raw, local_ids, all_ids):
    """Return IDs, or () for an unscoped warning; None means no conflict."""
    conflicts = []
    found = False
    for issue in raw.diagnostics.items:
        if (issue.stage == Stage.CAPTURE and issue.code in _UNRESOLVED_CAPTURE
                and (issue.path == "/pours" or issue.path.startswith("/pours/"))):
            # Native region IDs aren't always in RawPour. An unmatchable
            # warning cannot safely be assigned to some unrelated layer.
            ids = set(issue.primitive_ids)
            if not ids or ids & local_ids or ids - all_ids:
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
    all_ids = set()
    for i, pour in enumerate(raw.pours):
        parent_scopes[pour.parent_id].add((pour.layer, pour.net))
        all_ids.update((pour.id, pour.parent_id))
        if pour.layer != layer:
            continue
        try:
            kind = _kind(pour)
        except ValueError as exc:
            issues.append(_issue("INVALID_LAYER_FILL", f"/pours/{i}/parent_id", str(exc),
                                 pour.id, pour.parent_id))
            continue
        rows.append(_Fill(i, pour, kind))
    for row in rows:
        if row.kind == "POURED" and len(parent_scopes[row.pour.parent_id]) != 1:
            issues.append(_issue("AMBIGUOUS_FILL_PARENT", row.path + "/parent_id",
                                 "The same POURED parent is associated with different layers or nets",
                                 row.pour.id, row.pour.parent_id))

    local_ids = {id_ for row in rows for id_ in (row.pour.id, row.pour.parent_id)}
    capture_ids = _capture_conflicts(raw, local_ids, all_ids)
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


def _captured_corners(section, margin_m, line_refs, axes):
    """When provable, transform exact captured-unit corners identically to fill vertices."""
    scale = Fraction(str(axes.scale))
    margin = Fraction(str(margin_m)) / scale
    corners = []
    for trace in (section.p, section.n):
        if len(trace.ids) != 1:
            return None
        _, line = line_refs[trace.ids[0]]
        a, b = line.start, line.end
        endpoints = (trace.start_m, trace.end_m)
        anchors = (axes.point(a), axes.point(b))
        if endpoints != anchors and endpoints != anchors[::-1]:
            # A D03 projected cut is not necessarily an original raw vertex.
            return None
        a, b = (tuple(Fraction(str(c)) for c in point) for point in (a, b))
        dx, dy = b[0] - a[0], b[1] - a[1]
        length2 = dx * dx + dy * dy
        num, den = math.isqrt(length2.numerator), math.isqrt(length2.denominator)
        if not num or num * num != length2.numerator or den * den != length2.denominator:
            return None
        radius = Fraction(str(line.width)) / 2 + margin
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
        except OverflowError:
            return None
        if tuple(Fraction(str(c)) for c in coords) != corner:
            return None
        vertices.append(axes.point(coords))
    return vertices


def _band(section, margin_m, line_refs, axes, shp):
    """Hull of both finite-width trace projections, expanded transverse to routing."""
    corners = _captured_corners(section, margin_m, line_refs, axes)
    band = (shp.MultiPoint(_projected_corners(section, margin_m)).convex_hull
            if corners is None else shp.Polygon(corners))
    if not band.is_valid or not 0 < band.area < math.inf:
        raise ValueError("Return band requires a finite, valid positive-area footprint")
    return band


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

    projected = []
    for section in sections:
        legs = section.p.ids + section.n.ids
        path = f"/lines/{line_refs[section.p.ids[0]][0]}"
        try:
            band = _band(section, margin_m, line_refs, axes, shp)
            if rectangle is not None:
                bare = band if margin_m == 0 else _band(section, 0, line_refs, axes, shp)
                if not rectangle.covers(bare):
                    issues.append(_issue(
                        "INVALID_RETURN_BAND", rect_path,
                        f"{section.id}: declared board rectangle must contain the complete projected P/N copper envelope",
                        *legs,
                    ))
                    continue
        except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
            issues.append(_issue("INVALID_RETURN_BAND", path, str(exc), *legs))
            continue
        projected.append((section.id, legs, path, band))
    if len(projected) != len(sections):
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
    for section_id, legs, path, band in projected:
        verified = _all_planes(section_id, legs, path, band, planes, shp, issues)
        if verified is not None and rectangle_evidence is not None:
            results.append((state, f"D04 {section_id}: full P/N copper envelope plus {margin_m!r} m on each outer "
                                   f"side, over the routed segment projection; {verified}{rectangle_evidence}"))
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
            *legs, *(row.pour.id for row in unresolved), *(plane.capture_ids or ()),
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
