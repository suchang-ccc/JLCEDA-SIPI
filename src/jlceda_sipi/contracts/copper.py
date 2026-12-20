"""Opt-in native POURED evidence. This format never certifies effective copper."""

from dataclasses import dataclass, replace
from functools import cache
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
from typing import Literal, NoReturn

from jsonschema import Draft202012Validator

from ._codec import (
    ContractError, _ObjectPairs, _check_json, _pack, _parse_float, _schema_errors,
    _unpack_json, dumps as _dumps_raw,
)
from ._validation import pointer, validate_business
from .models import Diagnostic, Diagnostics, Hash, Id, RawBoard, SourceKind, Stage


NativeToken = int | float | Literal["L", "ARC"]


@dataclass(frozen=True, slots=True)
class CopperRegion:
    id: Id
    fill: bool
    strokeWidth: int | float
    path: tuple[tuple[NativeToken, ...], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CopperPour:
    kind: Literal["POURED"] = "POURED"
    id: Id
    parent_id: Id
    layer: Id
    net: Id
    regions: tuple[CopperRegion, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CopperWitness:
    format: Literal["copper-witness/1"] = "copper-witness/1"
    kind: SourceKind
    board_id: Id
    revision: Id
    editor_version: Id
    input_sha256: Hash
    raw_sha256: Hash
    pcb_uuid: Id
    pcb_sha256: Hash
    units: Literal["native"] = "native"
    scale: Literal["UNVERIFIED"] = "UNVERIFIED"
    axes: Literal["UNVERIFIED"] = "UNVERIFIED"
    polarity: Literal["UNVERIFIED"] = "UNVERIFIED"
    freshness: Literal["UNVERIFIED"] = "UNVERIFIED"
    coverage: Literal["UNKNOWN"] = "UNKNOWN"
    pours: tuple[CopperPour, ...]


def _fail(code, path, message, ids=(), *, stage=Stage.BUSINESS) -> NoReturn:
    raise ContractError(Diagnostics((
        Diagnostic(stage, code, pointer(path), message, primitive_ids=ids),
    ))) from None


@cache
def _validator() -> Draft202012Validator:
    # K01 already includes schemas/ in wheels; editable installs can use the same
    # published file at the source root. No schema resolution outside the file.
    name = "copper-witness-v1.schema.json"
    bundled = files("jlceda_sipi").joinpath("_schemas", name)
    source = bundled if bundled.is_file() else Path(__file__).resolve().parents[3] / "schemas" / name
    return Draft202012Validator(json.loads(source.read_text(encoding="utf-8")))


def _validate_document(document: object) -> None:
    try:
        issues = list(_check_json(document))
    except RecursionError:
        _fail("INVALID_JSON", (), "JSON nesting is too deep", stage=Stage.STRUCTURE)
    if not issues:
        for error in _validator().iter_errors(document):
            at = tuple(error.absolute_path)
            if at == ("format",) and error.validator == "const":
                issues.append(Diagnostic(Stage.STRUCTURE, "UNSUPPORTED_VERSION", "/format",
                                         "Expected copper-witness/1"))
            else:
                issues.extend(_schema_errors(error))
    if issues:
        raise ContractError(Diagnostics(tuple(
            sorted(set(issues), key=lambda item: (item.path, item.code, item.message))
        )))


def _layer_fill_key(text):
    if not text.lstrip().startswith("["):
        return False
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        # A malformed apparent native key must not be mistaken for POURED.
        return text.lstrip().removeprefix("[").lstrip().startswith('"LAYER_FILL"')
    return isinstance(value, list) and bool(value) and value[0] == "LAYER_FILL"


def _reject_layer_fill(id_, parent_id, at):
    for field, value in (("parent_id", parent_id), ("id", id_)):
        if _layer_fill_key(value):
            _fail("UNSUPPORTED_LAYER_FILL", (*at, field),
                  "copper-witness/1 only carries ordinary POURED, not LAYER_FILL",
                  (id_, parent_id))


def _validate_path(tokens, at, id_):
    # The schema checks the starting x,y, first command and leaf types. Validate
    # run boundaries without interpreting angles, closure or contour polarity.
    start = 2
    while start < len(tokens):
        command = tokens[start]
        end = start + 1
        while end < len(tokens) and type(tokens[end]) is not str:
            end += 1
        size = end - start - 1
        if not ((command == "L" and size >= 2 and size % 2 == 0)
                or (command == "ARC" and size == 3)):
            _fail("INVALID_NATIVE_PATH", (*at, start),
                  "L requires one or more x,y pairs; ARC requires one angle,x,y triple", (id_,))
        start = end


def _validate_content(document: dict) -> None:
    _validate_document(document)
    owners = {}
    for i, pour in enumerate(document["pours"]):
        at = ("pours", i)
        id_, parent_id = pour["id"], pour["parent_id"]
        _reject_layer_fill(id_, parent_id, at)
        for key, value in (("id", id_), ("parent_id", parent_id)):
            if owners.setdefault(value, i) != i:
                _fail("DUPLICATE_ID", (*at, key), "A native POURED ID cannot identify two cache rows", (value,))

    # Check every region against every cache identity, including later rows.
    occupied = set(owners)
    for i, pour in enumerate(document["pours"]):
        for j, region in enumerate(pour["regions"]):
            row = ("pours", i, "regions", j)
            region_id = region["id"]
            if region_id in occupied:
                _fail("DUPLICATE_ID", (*row, "id"),
                      "Region ID cannot match a POURED ID, parent ID or another region", (region_id,))
            occupied.add(region_id)
            for k, path in enumerate(region["path"]):
                _validate_path(path, (*row, "path", k), region_id)


def from_document(document: object) -> CopperWitness:
    """Read a decoded JSON sidecar. This does not verify its association or origin."""
    _validate_content(document)
    pours = []
    for pour in document["pours"]:
        regions = tuple(
            CopperRegion(row["id"], row["fill"], row["strokeWidth"], tuple(map(tuple, row["path"])))
            for row in pour["regions"]
        )
        pours.append(CopperPour(**(pour | {"regions": regions})))
    return CopperWitness(**(document | {"pours": tuple(pours)}))


def loads(text: str | bytes) -> CopperWitness:
    """Read strict UTF-8 JSON with no duplicate keys or nonrepresentable numbers."""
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


def _document(witness: CopperWitness) -> dict:
    if (type(witness) is not CopperWitness or type(witness.pours) is not tuple
            or any(type(pour) is not CopperPour or type(pour.regions) is not tuple
                   or any(type(row) is not CopperRegion for row in pour.regions)
                   for pour in witness.pours)):
        _fail("INVALID_WITNESS", (), "Expected immutable copper-witness/1 records", stage=Stage.STRUCTURE)
    try:
        data = _pack(witness)
    except (TypeError, RecursionError) as exc:
        _fail("INVALID_WITNESS", (), str(exc), stage=Stage.STRUCTURE)
    _validate_content(data)
    return data


def dumps(witness: CopperWitness, *, indent: int | None = 2) -> str:
    """Serialize a structurally and internally valid but not necessarily bound record."""
    return json.dumps(_document(witness), ensure_ascii=False, allow_nan=False, indent=indent)


def _raw_error(diagnostics):
    return ContractError(Diagnostics(tuple(
        replace(item, path="/raw" + item.path) for item in diagnostics.items
    )))


def raw_sha256(raw: RawBoard) -> str:
    """Hash the canonical RawBoard v1 serialization used by D04, not raw file bytes."""
    if type(raw) is not RawBoard:
        _fail("INVALID_RAW_BOARD", ("raw",), "Expected a RawBoard v1 record", stage=Stage.STRUCTURE)
    try:
        return sha256(_dumps_raw(raw, indent=None).encode("utf-8")).hexdigest()
    except ContractError as exc:
        raise _raw_error(exc.diagnostics) from None
    except (TypeError, RecursionError) as exc:
        _fail("INVALID_RAW_BOARD", ("raw",), str(exc), stage=Stage.STRUCTURE)


_FRESHNESS = "UNKNOWN_FRESHNESS"
_GEOMETRY = "UNVERIFIED_FILL_GEOMETRY"
_NO_LAYER_FILL = "No live LAYER_FILL evidence"
_POUR_CODES = {_FRESHNESS, _GEOMETRY, "UNKNOWN_PLANE", "AMBIGUOUS_FILL"}


def _bind_capture_diagnostics(witness, raw):
    pending = {}
    for i, pour in enumerate(witness.pours):
        pending[_FRESHNESS, pour.id] = ("pours", i, "id")
        for j, row in enumerate(pour.regions):
            pending[_GEOMETRY, row.id] = ("pours", i, "regions", j, "id")
    no_layer_fill = False
    for i, issue in enumerate(raw.diagnostics.items):
        if issue.code not in _POUR_CODES and not (
            issue.path == "/pours" or issue.path.startswith("/pours/")
        ):
            continue
        at = ("raw", "diagnostics", "items", i)
        if issue.stage != Stage.CAPTURE or issue.path != "/pours" or issue.blocking:
            _fail("CONFLICTING_CAPTURE", at, "Expected a nonblocking capture warning on /pours",
                  issue.primitive_ids)
        if issue.code == "UNKNOWN_PLANE":
            if not no_layer_fill and not issue.primitive_ids and issue.message == _NO_LAYER_FILL:
                no_layer_fill = True
                continue
            if issue.primitive_ids:
                _fail("UNSUPPORTED_LAYER_FILL", at, "Capture has inner-layer evidence", issue.primitive_ids)
        if len(issue.primitive_ids) == 1 and pending.pop((issue.code, issue.primitive_ids[0]), None):
            continue
        _fail("CONFLICTING_CAPTURE", at,
              "Unexpected, conflicting or duplicate capture warning for this POURED set",
              issue.primitive_ids)
    if pending:
        (code, id_), at = next(iter(pending.items()))
        _fail("MISSING_CAPTURE_EVIDENCE", at, f"Expected exactly one {code} capture warning", (id_,))


def validate_binding(
    witness: CopperWitness, raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str,
) -> None:
    """Require matching v1 identities, diagnostics and independently obtained PCB metadata.

    This checks association only. The caller must independently obtain the UUID
    and hash from the intended PCB and verify the complete native payload.
    Paths prefixed /raw address the v1 input; other paths address the sidecar.
    """
    _document(witness)
    digest = raw_sha256(raw)
    for field in ("kind", "board_id", "revision", "editor_version", "input_sha256"):
        if getattr(witness, field) != getattr(raw, field):
            _fail("RAW_BINDING_MISMATCH", (field,), "Value differs from the supplied RawBoard")
    if witness.raw_sha256 != digest:
        _fail("RAW_BINDING_MISMATCH", ("raw_sha256",), "Canonical RawBoard SHA-256 does not match")
    for field, observed in (("pcb_uuid", pcb_uuid), ("pcb_sha256", pcb_sha256)):
        if type(observed) is not str or getattr(witness, field) != observed:
            _fail("PCB_BINDING_MISMATCH", (field,), "Value differs from the independently supplied PCB identity")
    business = validate_business(raw)
    if business.blocking:
        raise _raw_error(business)
    originals = {}
    for i, pour in enumerate(raw.pours):
        at = ("raw", "pours", i)
        _reject_layer_fill(pour.id, pour.parent_id, at)
        for field, invalid in (("fill_status", pour.fill_status != "unknown"), ("fills", bool(pour.fills))):
            if invalid:
                _fail("CONFLICTING_RAW_COPPER", (*at, field),
                      "Witness can only accompany unknown v1 copper with no effective fills", (pour.id,))
        originals[pour.id] = pour
    for i, pour in enumerate(witness.pours):
        at = ("pours", i)
        original = originals.pop(pour.id, None)
        if original is None:
            _fail("POUR_BINDING_MISMATCH", (*at, "id"), "No such RawBoard POURED", (pour.id,))
        for field in ("parent_id", "layer", "net"):
            if getattr(pour, field) != getattr(original, field):
                _fail("POUR_BINDING_MISMATCH", (*at, field), "Value differs from the RawBoard POURED", (pour.id,))
    if originals:
        _fail("POUR_BINDING_MISMATCH", ("pours",), "Some RawBoard POURED records are missing", tuple(originals))
    _bind_capture_diagnostics(witness, raw)
