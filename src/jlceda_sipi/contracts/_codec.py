"""Explicit JSON boundary. No IO other than reading the original local Snapshot schema."""

from dataclasses import fields, is_dataclass
from decimal import Decimal
from enum import StrEnum
from functools import cache
import json
import math
from types import UnionType
from typing import Annotated, Literal, TypeVar, Union, get_args, get_origin

from jsonschema import Draft202012Validator

from ._schema import DOCUMENT_TYPES, _schema_for, hints
from ._validation import pointer, validate_business
from .models import Diagnostic, Diagnostics, Snapshot, Stage


T = TypeVar("T")
_LENGTH_KEYS = frozenset({"lower", "upper", "trace", "coat", "width", "gap", "start", "end"})
_FLOAT_UNDERFLOW = object()


class ContractError(ValueError):
    """A rejected document, with machine-readable diagnostics on wire field paths."""

    def __init__(self, diagnostics: Diagnostics):
        self.diagnostics = diagnostics
        super().__init__("; ".join(
            f"{item.path or '/'} [{item.code}]: {item.message}"
            for item in diagnostics.items
        ))


def _issue(code, path, message):
    return Diagnostic(Stage.STRUCTURE, code, pointer(path), message)


class _ObjectPairs(list):
    pass


def _parse_float(literal):
    value = float(literal)
    # The stdlib decoder otherwise turns a nonzero JSON literal into a legal 0.0.
    if value == 0.0 and any(digit in "123456789" for digit in literal.lower().partition("e")[0]):
        return _FLOAT_UNDERFLOW
    return value


def _unpack_json(value, path, problems):
    """Unwrap object_pairs_hook without silently accepting duplicate members."""
    if isinstance(value, _ObjectPairs):
        result = {}
        for key, child in value:
            if key in result:
                problems.append(_issue("DUPLICATE_KEY", (*path, key), "Duplicate object member"))
            result[key] = _unpack_json(child, (*path, key), problems)
        return result
    if isinstance(value, list):
        return [_unpack_json(child, (*path, i), problems) for i, child in enumerate(value)]
    return value


def _utf8(value):
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _check_json(value, path=()):
    value_type = type(value)
    if value is _FLOAT_UNDERFLOW:
        yield _issue("UNREPRESENTABLE_NUMBER", path, "Nonzero number rounds to zero in float64")
    elif value_type is dict:
        for key, child in value.items():
            if not isinstance(key, str):
                yield _issue("INVALID_KEY", path, "JSON object keys must be strings")
            elif not _utf8(key):
                yield _issue("INVALID_UTF8", path, "JSON object member names must be UTF-8")
            else:
                yield from _check_json(child, (*path, key))
    elif value_type is list:
        for i, child in enumerate(value):
            yield from _check_json(child, (*path, i))
    elif value_type is float or value_type is int:
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            yield _issue("NON_FINITE", path, "Expected a finite number in float64 range")
    elif value_type is str:
        if not _utf8(value):
            yield _issue("INVALID_UTF8", path, "String cannot be represented in UTF-8")
    elif value is not None and value_type is not bool:
        yield _issue("INVALID_JSON_TYPE", path, "Use only decoded JSON types")


def _schema_errors(error):
    path = tuple(error.absolute_path)
    if error.validator == "required":
        for key in error.validator_value:
            if key not in error.instance:
                yield _issue("MISSING_FIELD", (*path, key), "Required field is missing")
        return
    if error.validator == "additionalProperties":
        for key in error.instance.keys() - error.schema["properties"].keys():
            yield _issue("UNKNOWN_FIELD", (*path, key), "Field is not defined in v1")
        return
    if error.validator == "not" and isinstance(error.instance, dict):
        # Snapshot v1's conditionals prohibit individually named fields.
        clauses = error.validator_value.get("anyOf", [error.validator_value])
        keys = [key for rule in clauses for key in rule.get("required", ()) if key in error.instance]
        if keys:
            for key in keys:
                yield _issue("ILLEGAL_FIELD", (*path, key), "Field not allowed for this record kind")
            return
    if error.validator == "uniqueItems" and all(isinstance(item, str) for item in error.instance):
        seen = set()
        for i, item in enumerate(error.instance):
            if item in seen:
                yield _issue("DUPLICATE_ID", (*path, i), f"Repeated ID: {item}")
            seen.add(item)
        return
    if error.validator == "anyOf" and error.context:
        # The generated schemas use anyOf for a nullable field. Report the actual value's branch.
        for child in error.context:
            if not (child.validator == "type" and child.validator_value == "null"):
                yield from _schema_errors(child)
        return
    version_error = path[-1:] == ("version",) and error.validator == "const"
    code = "UNSUPPORTED_VERSION" if version_error else "INVALID_FIELD"
    yield _issue(code, path, error.message)


@cache
def _validator(contract):
    return Draft202012Validator(_schema_for(contract))


def validate_structure(contract: type[T], document: object) -> Diagnostics:
    """Validate JSON types, finite values, version, required fields and local shapes."""
    validator = _validator(contract)
    problems = list(_check_json(document))
    if not problems:
        for error in validator.iter_errors(document):
            problems.extend(_schema_errors(error))
    return Diagnostics(tuple(sorted(set(problems), key=lambda item: (item.path, item.code, item.message))))


def _snapshot_units(value, *, reading, path=()):
    """Rename only Snapshot's known dimensions, using decimal scaling at the float boundary."""
    if isinstance(value, list):
        return [_snapshot_units(child, reading=reading, path=(*path, i)) for i, child in enumerate(value)]
    if not isinstance(value, dict):
        return value
    source, dest, shift = ("_mm", "_m", -3) if reading else ("_m", "_mm", 3)
    result = {}
    for key, child in value.items():
        if child is None and not reading:  # optional fields are absent, not null, in Snapshot v1
            continue
        base = key.removesuffix(source)
        if base != key and base in _LENGTH_KEYS:
            target = base + dest
            field_path = (*path, key if reading else target)

            def scale(number, at):
                if type(number) not in (int, float):
                    return number  # report invalid input at the schema boundary
                length = Decimal(str(number))
                if length.is_finite():
                    sign, digits, exponent = length.as_tuple()
                    # Unlike Decimal.scaleb(), constructing the shifted decimal is
                    # independent of the caller's arithmetic precision and traps.
                    length = Decimal((sign, digits, exponent + shift))
                converted = float(length)
                if not math.isfinite(converted) or (converted == 0 and number != 0):
                    raise ContractError(Diagnostics((
                        _issue("UNREPRESENTABLE_UNIT", at, "Length cannot be represented after mm/SI conversion"),
                    )))
                return converted

            result[target] = (
                [scale(n, (*field_path, i)) for i, n in enumerate(child)]
                if isinstance(child, list) else scale(child, field_path)
            )
        else:
            result[key] = _snapshot_units(child, reading=reading, path=(*path, key))
    return result


def _bind(annotation, value):
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return _bind(args[0], value)
    if origin in (UnionType, Union):
        return None if value is None else _bind(next(a for a in args if a is not type(None)), value)
    if origin is Literal:
        return value
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_bind(args[0], child) for child in value)
        return tuple(_bind(ann, child) for ann, child in zip(args, value, strict=True))
    if annotation is complex:
        return complex(*value)
    if annotation in (float, int):
        return annotation(value)
    if issubclass(annotation, StrEnum):
        return annotation(value)
    if is_dataclass(annotation):
        field_hints = hints(annotation)
        return annotation(**{name: _bind(field_hints[name], child) for name, child in value.items()})
    return value


def _pack(value):
    if isinstance(value, StrEnum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _pack(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple):
        return [_pack(child) for child in value]
    if isinstance(value, complex):
        return [value.real, value.imag]
    # validate_structure checks the encoded leaves; lists in domain records are not accepted.
    if value is None or type(value) in (bool, str, float, int):
        return value
    raise TypeError(f"Use immutable v1 records, tuples, and scalars; got {type(value).__name__}")


def from_document(contract: type[T], document: object, *, check_business: bool = True) -> T:
    """Parse a wire document; by default reject business blockers as well as invalid shape."""
    structure = validate_structure(contract, document)
    if structure.blocking:
        raise ContractError(structure)
    data = _snapshot_units(document, reading=True) if contract is Snapshot else document
    record = _bind(contract, data)
    if check_business:
        business = validate_business(record)
        if business.blocking:
            raise ContractError(business)
    return record


def loads(contract: type[T], text: str | bytes, *, check_business: bool = True) -> T:
    """Read UTF-8 JSON, rejecting duplicate keys and nonfinite numbers with field paths."""
    try:
        decoded = json.loads(
            text.decode("utf-8") if isinstance(text, bytes) else text,
            object_pairs_hook=_ObjectPairs,
            parse_float=_parse_float,
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ContractError(Diagnostics((_issue("INVALID_JSON", (), str(exc)),))) from exc
    problems = []
    decoded = _unpack_json(decoded, (), problems)
    if problems:
        raise ContractError(Diagnostics(tuple(problems)))
    return from_document(contract, decoded, check_business=check_business)


def to_document(record: object) -> dict:
    """Serialize a record and enforce the wire shape; business failures can be archived."""
    contract = type(record)
    if contract not in DOCUMENT_TYPES:
        raise TypeError(f"Not a registered v1 document: {contract.__name__}")
    data = _pack(record)
    if contract is Snapshot:
        data = _snapshot_units(data, reading=False)
    structure = validate_structure(contract, data)
    if structure.blocking:
        raise ContractError(structure)
    return data


def dumps(record: object, *, indent: int | None = 2) -> str:
    """Serialize strict JSON. Use UTF-8 when writing the returned text to disk."""
    return json.dumps(to_document(record), ensure_ascii=False, allow_nan=False, indent=indent)
