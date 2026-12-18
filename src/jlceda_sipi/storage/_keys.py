"""File identity is independent of the two versioned semantic key domains."""

import hashlib
import json
from pathlib import Path


def file_sha256(path: str | Path) -> str:
    """Hash the original bytes, including whitespace, BOM and line endings."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _normalize(value):
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("JSON object keys must be strings")
        return {key: _normalize(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(child) for child in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)  # 100 and 100.0; also collapses signed zero
    return value


def _key(domain: str, parameters: dict) -> str:
    if not isinstance(parameters, dict) or not parameters:
        raise ValueError("Expected a nonempty configuration object")
    data = json.dumps(
        _normalize(parameters), ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(f"jlcsipi:{domain}:v1\0{data}".encode()).hexdigest()


def cache_key(parameters: dict) -> str:
    """Pass SI section, mesh, boundaries and solver version; omit length and path."""
    return _key("cache", parameters)


def comparison_key(conditions: dict) -> str:
    """Hash TDD §6 invariants, preserving ordered ports and explicit nulls.

    Callers supply normalized stack/planes, setup, algorithms, criteria, fixed
    process and locked geometry. Only the comparison layer knows which aligned
    geometry may change; no field is implicitly dropped here.
    """
    return _key("comparison", conditions)
