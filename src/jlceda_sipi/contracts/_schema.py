"""Generate wire shapes for new records; use the original v1 schema for Snapshot."""

from copy import deepcopy
from dataclasses import MISSING, fields, is_dataclass
from enum import StrEnum
from functools import cache
from importlib.resources import files
import json
from pathlib import Path
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin, get_type_hints

from .models import (
    Decision, Diagnostics, Diff, Limits, MeshPolicy, RawBoard, Response, Run,
    Section, SectionResult, Selection, Setup, Snapshot, _V1,
)


DRAFT = "https://json-schema.org/draft/2020-12/schema"
DOCUMENT_TYPES = (
    RawBoard, Selection, Snapshot, Section, MeshPolicy, SectionResult, Setup,
    Limits, Response, Decision, Diff, Diagnostics, Run,
)
SCALAR_TYPES = {
    str: "string", int: "integer", float: "number", bool: "boolean", type(None): "null"
}


@cache
def hints(record):
    return get_type_hints(record, include_extras=True)


def _shape(annotation, defs):
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return {**_shape(args[0], defs), **dict(args[1:])}
    if origin is Literal:
        return {"const": args[0]} if len(args) == 1 else {"enum": list(args)}
    if origin in (UnionType, Union):
        return {"anyOf": [_shape(part, defs) for part in args]}
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return {"type": "array", "items": _shape(args[0], defs)}
        return {
            "type": "array", "minItems": len(args), "maxItems": len(args),
            "prefixItems": [_shape(part, defs) for part in args], "items": False,
        }
    if annotation is complex:
        return _shape(tuple[float, float], defs)
    if annotation in SCALAR_TYPES:
        return {"type": SCALAR_TYPES[annotation]}
    if issubclass(annotation, StrEnum):
        return {"enum": [member.value for member in annotation]}
    if is_dataclass(annotation):
        name = annotation.__name__
        if name not in defs:
            properties = {
                field.name: _shape(hints(annotation)[field.name], defs)
                for field in fields(annotation)
            }
            defs[name] = {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    field.name for field in fields(annotation)
                    if (field.default is MISSING and field.default_factory is MISSING)
                    or (field.name == "version" and issubclass(annotation, _V1))
                ],
                "properties": properties,
            }
        return {"$ref": f"#/$defs/{name}"}
    raise TypeError(f"Unsupported wire annotation: {annotation!r}")


def schema_bundle() -> dict:
    """Export the v1 wire shapes for non-Snapshot documents."""
    defs = {}
    alternatives = [
        _shape(contract, defs) for contract in DOCUMENT_TYPES if contract is not Snapshot
    ]
    return {
        "$schema": DRAFT,
        "title": "JLCEDA-SIPI cross-module documents v1 (Snapshot has its own schema)",
        "oneOf": alternatives,
        "$defs": defs,
    }


def _snapshot_schema() -> dict:
    name = "snapshot-v1.schema.json"
    # Wheels ship the authoritative top-level resource; source/ editable installs use it in place.
    bundled = files("jlceda_sipi").joinpath("_schemas", name)
    if bundled.is_file():
        return json.loads(bundled.read_text(encoding="utf-8"))
    source = Path(__file__).resolve().parents[3] / "schemas" / name
    return json.loads(source.read_text(encoding="utf-8"))


@cache
def _schema_for(contract: type) -> dict:
    if contract not in DOCUMENT_TYPES:
        raise TypeError(f"Not a registered v1 document: {contract!r}")
    if contract is Snapshot:
        return _snapshot_schema()
    defs = {}
    return {"$schema": DRAFT, **_shape(contract, defs), "$defs": defs}


def schema_for(contract: type) -> dict:
    """Return an independent JSON Schema 2020-12 for one document type."""
    return deepcopy(_schema_for(contract))
