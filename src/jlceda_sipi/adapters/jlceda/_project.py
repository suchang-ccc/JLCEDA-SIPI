"""Read-only folder preflight. No editor data is synthesized from disk records."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
from typing import NoReturn

from jlceda_sipi.contracts import ContractError, Diagnostic, Diagnostics, Stage


_SURROGATE = re.compile(r"[\ud800-\udfff]")


def reject(code: str, message: str, path: str = "", ids: tuple[str, ...] = ()) -> NoReturn:
    item = Diagnostic(Stage.CAPTURE, code, path, message, primitive_ids=ids)
    raise ContractError(Diagnostics((item,))) from None


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate member")
        value[key] = item
    return value


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite value")
    if value == 0.0 and any(digit in "123456789" for digit in text.lower().partition("e")[0]):
        raise ValueError("nonzero value underflows to zero")
    return value


def _integer(text):
    value = int(text)
    try:
        if math.isfinite(value):
            return value  # Range check only; do not replace an exact integer with a float.
    except OverflowError:
        pass
    raise ValueError("integer outside finite float64 range")


def _check_strings(value):
    kind = type(value)
    if kind is str:
        # json.loads already joins well-formed escaped pairs. Check the decoded
        # string without re-encoding large sources held in CLI string fields.
        if not value.isascii() and _SURROGATE.search(value):
            raise ValueError("unpaired surrogate")
    elif kind is list:
        for item in value:
            _check_strings(item)
    elif kind is dict:
        for name, item in value.items():
            _check_strings(name)
            _check_strings(item)


def _decimal(text):
    _number(text)  # Keep the same lexical and float64 range checks.
    try:
        value = Decimal(text)
    except InvalidOperation:
        pass
    else:
        if value.is_finite():
            return value
    raise ValueError("decimal outside the supported range")


def decode(text, *, exact_decimals=False):
    value = json.loads(text, object_pairs_hook=_object, parse_int=_integer,
                       parse_float=_decimal if exact_decimals else _number, parse_constant=_number)
    _check_strings(value)
    return value


def digest(value) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(text.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class Document:
    uuid: str
    title: str
    state_sha256: str
    layer_fill_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Board:
    """Local selection token; the absolute index path must not go to the wire."""

    index: Path = field(repr=False)
    relative_path: str
    document: Document
    index_sha256: str
    file_sha256: str


def _required(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing identity")
    return value


def documents(records: Iterable[bytes], label: str, *, state_records=None,
              allow_missing_meta=False, single_document=False, observe=None) -> tuple[Document, ...]:
    # Logical state is keyed by (type, id), not by ticket or file position.
    # Only retain a digest per live atom, including objects unknown to v1.
    found = []
    atoms = {}
    payloads = {}
    uuid = title = None
    head_line = 0

    def finish():
        if uuid is None:
            return
        if not title and not allow_missing_meta:
            reject("MISSING_META", f"{label}:{head_line}: PCB has no live META")
        if not any(kind in {"LINE", "ARC", "VIA", "PAD", "COMPONENT", "POUR", "LAYER_FILL"}
                   for kind, _ in atoms):
            reject("EMPTY_BOARD", f"{label}:{head_line}: PCB has no layout primitives")
        state = digest(sorted(atoms.items()))
        fills = tuple(sorted(key for kind, key in atoms if kind == "LAYER_FILL"))
        found.append(Document(uuid, title or "", state, fills))
        if state_records is not None:
            if uuid in state_records:
                reject("AMBIGUOUS_BOARD", f"{label}:{head_line}: duplicate PCB identity")
            state_records[uuid] = payloads.copy()

    for number, line in enumerate(records, 1):
        try:
            text = line.decode("utf-8-sig" if number == 1 else "utf-8").rstrip("\r\n")
            if not text:
                continue
            header, separator, payload = text.partition("||")
            if not separator:
                raise ValueError("missing separator")
            header = decode(header)
            if not isinstance(header, dict):
                raise ValueError("invalid envelope")
            kind = _required(header, "type")
            payload = payload.removesuffix("|")
            data = decode(payload) if payload else None
            if kind == "DOCHEAD":
                if not isinstance(data, dict):
                    raise ValueError("invalid DOCHEAD")
                if single_document and head_line:
                    reject("WRONG_BOARD", f"{label}:{number}: expected a single document")
                finish()
                head_line = number
                uuid = _required(data, "uuid") if _required(data, "docType") == "PCB" else None
                title = None
                atoms.clear()
                payloads.clear()
            elif not head_line:
                raise ValueError("expected DOCHEAD")
            elif uuid is not None:
                key = _required(header, "id")
                if kind == "META":
                    if key != "META" or (payload and not isinstance(data, dict)):
                        raise ValueError("invalid META")
                    if single_document and not payload:
                        raise ValueError("deleted META in active source")
                    title = _required(data, "title") if payload else None
                if payload:
                    if data is None:
                        raise ValueError("null is not a deletion")
                    atoms[kind, key] = digest(data)
                    if state_records is not None:
                        payloads[kind, key] = data
                else:
                    atoms.pop((kind, key), None)
                    payloads.pop((kind, key), None)
        except ContractError:
            raise
        except (ValueError, RecursionError):
            pass
        else:
            if observe is not None:
                # Optional observer for embedded documents. It sees validated
                # record boundaries without participating in PCB identity.
                observe(kind, header, data, payload)
            continue
        # JSONDecodeError and Unicode errors can hold the original input.
        reject("BAD_RECORD", f"{label}:{number}: malformed record")
    finish()
    if not found:
        reject("NO_PCB", f"{label}: no PCB document")
    return tuple(found)


def _local(path: Path) -> Path:
    if path.is_symlink() or path.is_junction():
        reject("PROJECT_BOUNDARY", "Linked files and directories are not supported")
    return path


def saved_bytes(board: Board) -> bytes:
    """Reread the selected file under the same discovery token and byte hash."""
    pcb = _local(board.index.parent / "pcb")
    path = _local(pcb / Path(board.relative_path).name)
    content = path.read_bytes()
    if sha256(content).hexdigest() != board.file_sha256:
        reject("SOURCE_CHANGED", "Selected PCB file changed since discovery")
    return content


def saved_state(board: Board):
    """Read the selected disk records again, bound to the discovery byte hash."""
    state = {}
    documents(BytesIO(saved_bytes(board)), board.relative_path, state_records=state)
    return state[board.document.uuid]


def discover(project: Path) -> tuple[Board, ...]:
    """List PCB documents under one explicit index or its unambiguous parent."""
    try:
        project = Path(project).resolve(strict=True)
        if project.is_dir():
            indexes = list(project.glob("*.eprj3"))
            if len(indexes) != 1:
                reject("PROJECT_REQUIRED", "Expected exactly one .eprj3 index")
            project = _local(indexes[0])
        if project.suffix.lower() != ".eprj3" or not project.is_file():
            reject("PROJECT_REQUIRED", "Select a folder project or .eprj3 index")
        content = project.read_bytes()
        if not isinstance(decode(content.decode("utf-8-sig")), dict):
            reject("BAD_INDEX", "Expected a JSON project index")
        index_hash = sha256(content).hexdigest()
        boards = []
        titles, ids = set(), set()
        for path in sorted(_local(project.parent / "pcb").glob("*.epcb2")):
            label = path.relative_to(project.parent).as_posix()
            file_hash = sha256()
            with _local(path).open("rb") as stream:
                def lines():
                    for line in stream:
                        file_hash.update(line)
                        yield line

                for doc in documents(lines(), label):
                    if doc.uuid in ids or doc.title.casefold() in titles:
                        reject("AMBIGUOUS_BOARD", f"{label}: duplicate PCB identity or title")
                    ids.add(doc.uuid)
                    titles.add(doc.title.casefold())
                    boards.append(Board(project, label, doc, index_hash, file_hash.hexdigest()))
        if not boards:
            reject("NO_PCB", "No pcb/*.epcb2 under selected project")
        return tuple(boards)
    except ContractError:
        raise
    except (ValueError, RecursionError):
        code, message = "BAD_INDEX", "Invalid .eprj3 index"
    except OSError:
        code, message = "PROJECT_IO", "Cannot read selected project"
    reject(code, message)
