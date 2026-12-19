"""Verify the complete planar return band against v1 effective copper."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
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


def _prepare_plane(raw, layer_index, net, confirmation, axes, shp, issues):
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
                f"Confirmation for {layer}:{net} must match this raw board, revision, capture digest "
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


def _band(section, margin_m, shp):
    """Hull of both finite-width trace projections, expanded transverse to routing."""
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
            if outside[0] == outside[1] or not all(math.isfinite(v) for pt in outside for v in pt):
                raise ValueError("Trace copper width or return margin is not representable")
            corners.extend(outside)
    band = shp.MultiPoint(corners).convex_hull
    if not band.is_valid or not 0 < band.area < math.inf:
        raise ValueError("Return band requires a finite, valid positive-area footprint")
    return band


def _check_planes(section, planes, margin_m, line_paths, shp, issues):
    """Return per-plane evidence only if all planes cover this entire D03 interval."""
    legs = section.p.ids + section.n.ids
    path = line_paths[section.p.ids[0]]
    try:
        band = _band(section, margin_m, shp)
    except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
        issues.append(_issue("INVALID_RETURN_BAND", path, str(exc), *legs))
        return None

    evidence = []
    for plane in planes:
        try:
            result = _check_band(section.id, legs, path, plane, band, shp, issues)
        except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
            issues.append(_issue("INVALID_FILL_GEOMETRY", path,
                                 f"{section.id}: {plane.label} could not be checked: {exc}", *legs))
        else:
            if result is not None:
                evidence.append(result)
    if len(evidence) != len(planes):
        return None
    state = "user-confirmed" if any(plane.confirmed is not None for plane in planes) else "verified"
    return state, (f"D04 {section.id}: full P/N copper envelope plus {margin_m!r} m on each outer "
                   "side, over the routed segment projection; " + "; ".join(evidence))


def _check_band(segment_id, legs, path, plane, band, shp, issues):
    label = f"{segment_id}: {plane.label}"
    local = [plane.patches[i] for i in sorted(plane.index.query(band, predicate="intersects"))]
    foreign = [p for p in local if p.fill.pour.net != plane.net]
    if foreign:
        first = foreign[0].fill
        issues.append(_issue("REFERENCE_NET_MISMATCH", first.path + "/net",
                             f"{label}: copper on another net intersects the declared return band",
                             *legs, *(p.fill.pour.id for p in foreign)))
        return None
    cuts = [p for p in local if p.hole and p.shape.relate_pattern(band, "T********")]
    if cuts:
        first = cuts[0].fill
        issues.append(_issue("PLANE_GAP", first.path + "/fills",
                             f"{label}: an explicit copper hole crosses the declared return band",
                             *legs, *(p.fill.pour.id for p in cuts)))
        return None
    # Unresolved geometry (including negative artwork or stale cache) may
    # alter a purported positive fill. An outline does not bound that risk.
    if plane.capture_ids is not None or (plane.unresolved and plane.confirmed is None):
        unresolved = plane.unresolved
        issue_path = unresolved[0].path + "/fill_status" if unresolved else "/pours"
        kinds = "/".join(sorted({row.kind for row in unresolved})) or "fill"
        issues.append(_issue(
            "UNKNOWN_PLANE", issue_path,
            f"{label}: {kinds} polarity, effective copper or cache freshness remains unresolved",
            *legs, *(row.pour.id for row in unresolved), *(plane.capture_ids or ()),
        ))
        return None
    copper = [p for p in local if not p.hole]
    if copper and shp.union_all([p.shape for p in copper]).covers(band):
        details = tuple(dict.fromkeys(f"{p.fill.kind} {p.fill.pour.id!r} "
                                      f"(parent {p.fill.pour.parent_id!r})" for p in copper))
        provenance = "known effective copper" if plane.confirmed is None else (
            f"candidate copper confirmed by {plane.confirmed.source!r} "
            f"for {plane.confirmed.board_id!r}@{plane.confirmed.revision!r} "
            f"with capture SHA-256 {plane.confirmed.input_sha256}"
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
