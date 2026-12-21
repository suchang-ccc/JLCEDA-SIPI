"""Opt-in pad center evidence, never a replacement for observed RawBoard pads."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
from importlib.resources import files
import json
from pathlib import Path
from typing import Literal, NoReturn, get_args

from jsonschema import Draft202012Validator

from ._codec import (
    ContractError, _ObjectPairs, _bind, _check_json, _pack, _parse_float, _schema_errors,
    _unpack_json,
)
from ._validation import pointer, validate_business
from .copper import raw_sha256
from .models import Diagnostic, Diagnostics, Hash, Id, RawBoard, RawPad, SourceKind, Stage


PadRole = Literal["p.from_pad", "p.to_pad", "n.from_pad", "n.to_pad"]
_ROLES = get_args(PadRole)
_FORMAT = "pad-center-witness/1"
_EDITOR = "4.1.128"
_TOP = "1"
_RAW_IDENTITIES = ("kind", "board_id", "revision", "editor_version", "input_sha256")


@dataclass(frozen=True, slots=True, kw_only=True)
class PadCenter:
    role: PadRole
    id: Id
    endpoint: Id
    net: Id
    layer: Literal["1"] = _TOP
    api_center_mil: tuple[str, str]
    saved_center_mil: tuple[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class PadCenterWitness:
    format: Literal["pad-center-witness/1"] = _FORMAT
    kind: SourceKind
    board_id: Id
    revision: Id
    editor_version: Literal["4.1.128"]
    input_sha256: Hash
    raw_sha256: Hash
    pcb_uuid: Id
    pcb_sha256: Hash
    status: Literal["CANDIDATE_ONLY"] = "CANDIDATE_ONLY"
    units: Literal["mil"] = "mil"
    x_positive: Literal["right"] = "right"
    y_positive: Literal["up"] = "up"
    pads: tuple[PadCenter, ...]


def _fail(code, path, message, *, stage=Stage.BUSINESS) -> NoReturn:
    raise ContractError(Diagnostics((Diagnostic(stage, code, pointer(path), message),))) from None


@cache
def _validator() -> Draft202012Validator:
    name = "pad-center-witness-v1.schema.json"
    bundled = files("jlceda_sipi").joinpath("_schemas", name)
    source = bundled if bundled.is_file() else Path(__file__).resolve().parents[3] / "schemas" / name
    return Draft202012Validator(json.loads(source.read_text(encoding="utf-8")))


def _validate_content(document: object) -> None:
    try:
        issues = list(_check_json(document))
    except RecursionError:
        _fail("INVALID_JSON", (), "JSON nesting is too deep", stage=Stage.STRUCTURE)
    if not issues:
        for error in _validator().iter_errors(document):
            if tuple(error.absolute_path) == ("format",) and error.validator == "const":
                issues.append(Diagnostic(Stage.STRUCTURE, "UNSUPPORTED_VERSION", "/format", f"Expected {_FORMAT}"))
            else:
                issues.extend(_schema_errors(error))
    if issues:
        raise ContractError(Diagnostics(tuple(
            sorted(set(issues), key=lambda item: (item.path, item.code, item.message))
        )))

    rows = document["pads"]
    seen = {"id": set(), "endpoint": set()}
    for i, row in enumerate(rows):
        at = ("pads", i)
        for field, values in seen.items():
            if row[field] in values:
                _fail("DUPLICATE_ID", (*at, field), "Pad instance IDs and stable endpoints must be unique")
            values.add(row[field])
        if i % 2 and row["net"] != rows[i - 1]["net"]:
            _fail("PAD_BINDING_MISMATCH", (*at, "net"), "Both endpoints on a leg must use the same net")
        if i == 2 and row["net"] == rows[0]["net"]:
            _fail("SAME_NET", (*at, "net"), "P and N must use different nets")
        for axis, (observed, saved) in enumerate(zip(row["api_center_mil"], row["saved_center_mil"], strict=True)):
            grid = Fraction(saved) * 10
            tick = round(grid)
            if abs(grid - tick) == Fraction(1, 2):
                _fail("AMBIGUOUS_PAD_GRID", (*at, "saved_center_mil", axis),
                      "Saved center is on a half-grid boundary")
            if Fraction(observed) != Fraction(tick, 10):
                _fail("PAD_PROJECTION_MISMATCH", (*at, "saved_center_mil", axis),
                      "Saved center does not round to the observed 0.1 mil grid value")


def from_document(document: object) -> PadCenterWitness:
    """Read a decoded JSON sidecar, without validating its origin or binding."""
    _validate_content(document)
    return _bind(PadCenterWitness, document)


def loads(text: str | bytes) -> PadCenterWitness:
    """Read strict UTF-8 JSON with no duplicate object members."""
    if not isinstance(text, (str, bytes)):
        _fail("INVALID_JSON", (), "Expected JSON text or UTF-8 bytes", stage=Stage.STRUCTURE)
    try:
        decoded = json.loads(text.decode("utf-8") if isinstance(text, bytes) else text,
                             object_pairs_hook=_ObjectPairs, parse_float=_parse_float)
        issues = []
        decoded = _unpack_json(decoded, (), issues)
    except (ValueError, TypeError, RecursionError) as exc:
        _fail("INVALID_JSON", (), str(exc), stage=Stage.STRUCTURE)
    if issues:
        raise ContractError(Diagnostics(tuple(issues)))
    return from_document(decoded)


def _document(witness: PadCenterWitness) -> dict:
    if (type(witness) is not PadCenterWitness or type(witness.pads) is not tuple
            or any(type(row) is not PadCenter or type(row.api_center_mil) is not tuple
                   or type(row.saved_center_mil) is not tuple for row in witness.pads)):
        _fail("INVALID_WITNESS", (), "Expected immutable pad-center-witness/1 records", stage=Stage.STRUCTURE)
    try:
        data = _pack(witness)
    except (TypeError, RecursionError) as exc:
        _fail("INVALID_WITNESS", (), str(exc), stage=Stage.STRUCTURE)
    _validate_content(data)
    return data


def dumps(witness: PadCenterWitness, *, indent: int | None = 2) -> str:
    """Serialize an internally valid candidate record, without verifying its source."""
    return json.dumps(_document(witness), ensure_ascii=False, allow_nan=False, indent=indent)


def _raw_context(raw: RawBoard) -> tuple[str, tuple[tuple[int, RawPad], ...]]:
    digest = raw_sha256(raw)
    business = validate_business(raw)
    if business.blocking:
        raise ContractError(Diagnostics(tuple(
            replace(item, path="/raw" + item.path) for item in business.items
        )))
    if raw.input_sha256 is None:
        _fail("MISSING_PROVENANCE", ("raw", "input_sha256"), "Expected the input projection SHA-256")
    if raw.editor_version != _EDITOR:
        _fail("UNSUPPORTED_SERIALIZER", ("raw", "editor_version"), f"Expected editor {_EDITOR}")
    for field, expected in (("coordinates_unit", "mil"), ("x_positive", "right"), ("y_positive", "up")):
        if getattr(raw, field) != expected:
            _fail("UNKNOWN_UNITS", ("raw", field), "Expected mil coordinates with right/up axes")
    if len(raw.pads) != len(_ROLES):
        _fail("PAD_BINDING_MISMATCH", ("raw", "pads"), "Expected exactly the four selected pads")
    by_endpoint = {}
    for i, pad in enumerate(raw.pads):
        if pad.layers != (_TOP,):
            _fail("PAD_BINDING_MISMATCH", ("raw", "pads", i, "layers"), "Expected only the TOP copper layer")
        by_endpoint[pad.endpoint] = (i, pad)
    ordered = []
    for role in _ROLES:
        side, field = role.split(".")
        ordered.append(by_endpoint[getattr(getattr(raw.selection.pair, side), field)])
    return digest, tuple(ordered)


def _decimal_text(value: Fraction, places: int, at, code: str) -> str:
    # All operations are exact and independent of the caller's Decimal context.
    scaled = value * 10**places
    if scaled.denominator != 1 or abs(scaled.numerator) >= 10**(309 + places):
        _fail(code, at, f"Expected an exact decimal with at most {places} fractional digits")
    digits = str(abs(scaled.numerator)).zfill(places + 1)
    return ("-" if scaled < 0 else "") + (digits[:-places] + "." + digits[-places:]).rstrip("0").rstrip(".")


def _observed_center(pad: RawPad, index: int) -> tuple[str, str]:
    # The shortest round-trip decimal of the *already decoded* API float is
    # the observation D01 compares. Never convert a saved candidate to float.
    return tuple(_decimal_text(Fraction(str(value)), 1, ("raw", "pads", index, "center", axis),
                               "PAD_PROJECTION_MISMATCH") for axis, value in enumerate(pad.center))


def build(
    raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str,
    candidates_mil: Mapping[str, tuple[Fraction, Fraction]],
) -> PadCenterWitness:
    """Bind exact D01 candidates by instance ID without modifying RawBoard."""
    digest, ordered = _raw_context(raw)
    if (not isinstance(candidates_mil, Mapping) or any(type(id_) is not str for id_ in candidates_mil)
            or candidates_mil.keys() != {pad.id for _, pad in ordered}):
        _fail("PAD_BINDING_MISMATCH", ("pads",), "Expected a candidate for exactly each selected instance ID")
    rows = []
    for i, (role, (index, pad)) in enumerate(zip(_ROLES, ordered, strict=True)):
        saved = candidates_mil[pad.id]
        at = ("pads", i, "saved_center_mil")
        if type(saved) is not tuple or len(saved) != 2 or any(type(item) is not Fraction for item in saved):
            _fail("INVALID_CANDIDATES", at, "Expected a pair of exact Fraction values")
        rows.append(PadCenter(
            role=role, id=pad.id, endpoint=pad.endpoint, net=pad.net,
            api_center_mil=_observed_center(pad, index),
            saved_center_mil=tuple(_decimal_text(value, 32, (*at, axis), "UNREPRESENTABLE_PAD_CENTER")
                                   for axis, value in enumerate(saved)),
        ))
    witness = PadCenterWitness(
        kind=raw.kind, board_id=raw.board_id, revision=raw.revision, editor_version=_EDITOR,
        input_sha256=raw.input_sha256, raw_sha256=digest, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256,
        pads=tuple(rows),
    )
    _document(witness)
    return witness


def validate_binding(
    witness: PadCenterWitness, raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str,
) -> None:
    """Check RawBoard and independently supplied PCB identities, not candidate origin.

    In-cell substitutions can pass these checks. Recompute against independently
    pinned complete PCB bytes in D01 before using candidates as source evidence.
    """
    _document(witness)
    digest, ordered = _raw_context(raw)
    for field in _RAW_IDENTITIES:
        if getattr(witness, field) != getattr(raw, field):
            _fail("RAW_BINDING_MISMATCH", (field,), "Value differs from the supplied RawBoard")
    if witness.raw_sha256 != digest:
        _fail("RAW_BINDING_MISMATCH", ("raw_sha256",), "Canonical RawBoard SHA-256 does not match")
    for field, observed in (("pcb_uuid", pcb_uuid), ("pcb_sha256", pcb_sha256)):
        if type(observed) is not str or getattr(witness, field) != observed:
            _fail("PCB_BINDING_MISMATCH", (field,), "Value differs from the independently supplied PCB identity")
    for i, (row, (index, pad)) in enumerate(zip(witness.pads, ordered, strict=True)):
        at = ("pads", i)
        for field in ("id", "endpoint", "net"):
            if getattr(row, field) != getattr(pad, field):
                _fail("PAD_BINDING_MISMATCH", (*at, field), "Value differs from the selected RawBoard pad")
        for axis, (actual, expected) in enumerate(zip(row.api_center_mil, _observed_center(pad, index), strict=True)):
            if actual != expected:
                _fail("PAD_PROJECTION_MISMATCH", (*at, "api_center_mil", axis),
                      "Observed center differs from the selected RawBoard pad")
