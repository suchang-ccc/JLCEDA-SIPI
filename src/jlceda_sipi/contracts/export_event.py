"""Opt-in, externally pinned source binding; not an authority or a copper reader."""

from dataclasses import dataclass, fields, replace
from functools import cache
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from struct import Struct, error as StructError
from typing import Literal, NoReturn
import unicodedata
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import crc32, decompressobj, error as DeflateError

from jsonschema import Draft202012Validator

from ._codec import ContractError, _ObjectPairs, _bind, _check_json, _pack, _schema_errors, _unpack_json
from ._validation import pointer, validate_business
from .copper import _layer_fill_key, raw_sha256
from .models import Diagnostic, Diagnostics, Hash, Id, RawBoard, SourceKind, Stage


_FORMAT = "export-event-binding/1"
_SHA = re.compile("[0-9a-f]{64}")
_MIB = 1024**2
_RECEIPT_LIMIT = 64 * 1024
_ZIP_LIMIT = 8 * _MIB
_MEMBER_LIMIT = 16 * _MIB
_TOTAL_LIMIT = 32 * _MIB
# PKWARE APPNOTE §§4.3.7, 4.3.12 and 4.3.16. This is not a general ZIP reader.
_LOCAL_HEADER = Struct("<4s5H3I2H")
_CENTRAL_HEADER = Struct("<4s6H3I5H2I")
_ZIP_END = Struct("<4s4H2IH")
_ZIP_UTF8 = 1 << 11
_DOS_NON_FILE = 0x18  # Volume label or directory.

Activity = Literal["NONE_ATTESTED", "OBSERVED", "UNKNOWN"]


@dataclass(frozen=True, slots=True, kw_only=True)
class RawSource:
    kind: SourceKind
    board_id: Id
    revision: Id
    editor_version: Id
    input_sha256: Hash
    raw_sha256: Hash


@dataclass(frozen=True, slots=True, kw_only=True)
class StateStamp:
    session_id: Id
    pcb_uuid: Id
    active_state_sha256: Hash
    index_sha256: Hash
    pcb_sha256: Hash


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceMember:
    signal_layer: Id
    layer: Id
    net: Id
    pour_id: Id
    parent_id: Id
    member: str
    member_sha256: Hash


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportEventBinding:
    source: RawSource
    capture_id: Id
    capture_state: StateStamp
    export_id: Id
    before: StateStamp
    after: StateStamp
    repour: Activity
    save: Activity
    settings_sha256: Hash
    archive_sha256: Hash
    reference: ReferenceMember
    format: Literal["export-event-binding/1"] = _FORMAT


@dataclass(frozen=True, slots=True, kw_only=True)
class CaptureInput:
    """Independent capture identity and exact instrumented active-state bytes."""

    event_id: Id
    session_id: Id
    pcb_uuid: Id
    active_state_bytes: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceTarget:
    """The caller's explicit selection, not defaults read from the receipt."""

    signal_layer: Id
    layer: Id
    net: Id
    pour_id: Id


def _fail(code, at, message, *, stage=Stage.BUSINESS) -> NoReturn:
    raise ContractError(Diagnostics((Diagnostic(stage, code, pointer(at), message),))) from None


@cache
def _validator() -> Draft202012Validator:
    name = "export-event-binding-v1.schema.json"
    bundled = files("jlceda_sipi").joinpath("_schemas", name)
    source = bundled if bundled.is_file() else Path(__file__).resolve().parents[3] / "schemas" / name
    return Draft202012Validator(json.loads(source.read_text(encoding="utf-8")))


def _validate_document(document: object) -> None:
    try:
        issues = list(_check_json(document))
    except RecursionError:
        _fail("INVALID_JSON", (), "JSON nesting is too deep", stage=Stage.STRUCTURE)
    if not issues:
        for err in _validator().iter_errors(document):
            if tuple(err.absolute_path) == ("format",) and err.validator == "const":
                issues.append(Diagnostic(Stage.STRUCTURE, "UNSUPPORTED_VERSION", "/format",
                                         f"Expected {_FORMAT}"))
            else:
                issues.extend(_schema_errors(err))
    if issues:
        raise ContractError(Diagnostics(tuple(
            sorted(set(issues), key=lambda item: (item.path, item.code, item.message))
        )))


def from_document(document: object) -> ExportEventBinding:
    """Decode a record without validating the declared event or any association."""
    _validate_document(document)
    return _bind(ExportEventBinding, document)


def _receipt_bytes(value: object) -> bytes:
    if type(value) is not bytes or not 0 < len(value) <= _RECEIPT_LIMIT:
        _fail("INVALID_RECEIPT", (), "Expected 1–65536 exact receipt bytes", stage=Stage.STRUCTURE)
    return value


def loads(text: str | bytes) -> ExportEventBinding:
    """Decode strict UTF-8 JSON; neither this nor dumps confers trust."""
    try:
        value = _receipt_bytes(text.encode("utf-8") if type(text) is str else text)
        pairs = json.loads(value.decode("utf-8"), object_pairs_hook=_ObjectPairs)
        issues = []
        decoded = _unpack_json(pairs, (), issues)
    except ContractError:
        raise
    except (ValueError, RecursionError):
        _fail("INVALID_JSON", (), "Expected bounded UTF-8 JSON", stage=Stage.STRUCTURE)
    if issues:
        raise ContractError(Diagnostics(tuple(issues)))
    return from_document(decoded)


def dumps(receipt: ExportEventBinding, *, indent: int | None = 2) -> str:
    if (type(receipt) is not ExportEventBinding or type(receipt.source) is not RawSource
            or type(receipt.reference) is not ReferenceMember
            or any(type(item) is not StateStamp
                   for item in (receipt.capture_state, receipt.before, receipt.after))):
        _fail("INVALID_RECEIPT", (), "Expected immutable export-event-binding/1 records",
              stage=Stage.STRUCTURE)
    try:
        document = _pack(receipt)
    except (TypeError, RecursionError):
        _fail("INVALID_RECEIPT", (), "Expected JSON scalar leaves", stage=Stage.STRUCTURE)
    _validate_document(document)
    text = json.dumps(document, ensure_ascii=False, allow_nan=False, indent=indent)
    _receipt_bytes(text.encode("utf-8"))
    return text


def _digest(data: bytes, at, *, limit=_MEMBER_LIMIT) -> str:
    if type(data) is not bytes or not 0 < len(data) <= limit:
        _fail("INVALID_ARTIFACT", at, f"Expected 1–{limit} immutable artifact bytes",
              stage=Stage.STRUCTURE)
    return sha256(data).hexdigest()


def _same(declared: str, actual: object, code, at, message) -> None:
    if type(actual) is not str or declared != actual:
        _fail(code, at, message)


def _bind_raw(receipt: ExportEventBinding, raw: RawBoard) -> None:
    digest = raw_sha256(raw)
    for field in fields(RawSource):
        actual = digest if field.name == "raw_sha256" else getattr(raw, field.name)
        _same(getattr(receipt.source, field.name), actual, "RAW_BINDING_MISMATCH",
              ("source", field.name), "Does not match the supplied v1 RawBoard")
    diagnostics = validate_business(raw)
    if diagnostics.blocking:
        raise ContractError(Diagnostics(tuple(
            replace(item, path="/raw" + item.path) for item in diagnostics.items
        )))


def _bind_event(receipt, capture, index_bytes, pcb_bytes):
    if type(capture) is not CaptureInput:
        _fail("CAPTURE_INPUT_REQUIRED", ("capture_state",), "Need independently captured state input")
    _same(receipt.capture_id, capture.event_id, "CAPTURE_EVENT_MISMATCH", ("capture_id",),
          "Expected the independently selected capture event")
    if receipt.export_id == receipt.capture_id:
        _fail("AMBIGUOUS_EVENT", ("export_id",), "Capture and export events have distinct identities")
    observed = {
        "session_id": capture.session_id,
        "pcb_uuid": capture.pcb_uuid,
        "active_state_sha256": _digest(capture.active_state_bytes, ("capture_state", "active_state_sha256")),
        "index_sha256": _digest(index_bytes, ("capture_state", "index_sha256")),
        "pcb_sha256": _digest(pcb_bytes, ("capture_state", "pcb_sha256")),
    }
    if observed["active_state_sha256"] in {
        observed["index_sha256"], observed["pcb_sha256"], receipt.source.raw_sha256,
        receipt.source.input_sha256,
    }:
        _fail("ACTIVE_STATE_SUBSTITUTION", ("capture_state", "active_state_sha256"),
              "Active state cannot be substituted with saved source or a v1 capture digest")
    for field, actual in observed.items():
        _same(getattr(receipt.capture_state, field), actual, "CAPTURE_STATE_MISMATCH",
              ("capture_state", field), "Does not match independently observed capture input")
        for role in ("before", "after"):
            _same(getattr(getattr(receipt, role), field), actual, "EXPORT_WINDOW_MISMATCH",
                  (role, field), "Export observation differs from the selected capture state")
    for field in ("repour", "save"):
        if getattr(receipt, field) != "NONE_ATTESTED":
            _fail("EXPORT_ACTIVITY_UNVERIFIED", (field,),
                  "This profile requires independent attestation of no such activity throughout the window")


def _bind_reference(ref: ReferenceMember, raw: RawBoard, target: ReferenceTarget) -> None:
    if type(target) is not ReferenceTarget:
        _fail("REFERENCE_TARGET_REQUIRED", ("reference",), "Explicit reference selection is required")
    for field in fields(target):
        _same(getattr(ref, field.name), getattr(target, field.name), "REFERENCE_TARGET_MISMATCH",
              ("reference", field.name), "Does not match the caller's selected reference")

    layers = tuple(layer.id for layer in raw.layers if layer.kind == "copper")
    adjacent = len(layers) >= 2 and (ref.signal_layer, ref.layer) in (
        (layers[0], layers[1]), (layers[-1], layers[-2]),
    )
    if not adjacent:
        _fail("UNSUPPORTED_REFERENCE_STACK", ("reference", "layer"),
              "Expected one immediately adjacent reference for an outer signal layer")
    pads = {pad.endpoint: pad for pad in raw.pads}
    p, n = raw.selection.pair.p, raw.selection.pair.n
    if any(pads[name].layers != (ref.signal_layer,) for name in (p.from_pad, p.to_pad, n.from_pad, n.to_pad)):
        _fail("SIGNAL_LAYER_MISMATCH", ("reference", "signal_layer"),
              "All four selected pads must be single-layer pads on the selected outer signal layer")
    if ref.net in (p.net, n.net):
        _fail("REFERENCE_NET_MISMATCH", ("reference", "net"), "Reference cannot be a selected signal net")

    selected = next((p for p in raw.pours if p.id == ref.pour_id), None)
    if selected is None:
        _fail("POUR_BINDING_MISMATCH", ("reference", "pour_id"), "No such captured pour ID")
    for field in ("layer", "net", "parent_id"):
        _same(getattr(ref, field), getattr(selected, field), "POUR_BINDING_MISMATCH",
              ("reference", field), "Does not match the selected v1 pour")
    if any(_layer_fill_key(value) for value in (selected.id, selected.parent_id)):
        _fail("UNSUPPORTED_LAYER_FILL", ("reference", "pour_id"), "This profile covers ordinary POURED only")
    if any(
        other != selected and {selected.id, selected.parent_id} & {other.id, other.parent_id}
        for other in raw.pours
    ) or any(
        p.id == selected.parent_id for group in (raw.pads, raw.lines, raw.arcs, raw.vias) for p in group
    ):
        _fail("AMBIGUOUS_POUR_IDENTITY", ("reference", "parent_id"), "Pour identity collides with another primitive")


def _archive_issue(message) -> NoReturn:
    _fail("INVALID_EXPORT_ARCHIVE", ("archive_sha256",), message)


def _member_digest(data: bytes, name: str) -> str:
    """Verify a narrow contiguous ZIP32 container, then decode one exact member.

    ZipFile supplies the central entries; do not rely on ZipExtFile.read() for
    exact member size or stream consumption. No file is extracted.
    """
    if not data.startswith(b"PK\x03\x04"):
        _archive_issue("Expected a nonempty standalone ZIP")
    try:
        with ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            if not 1 <= len(infos) <= 128 or sum(i.file_size for i in infos) > _TOTAL_LIMIT:
                _archive_issue("ZIP member count or size exceeds limit")
            end = len(data) - _ZIP_END.size
            signature, disk, cd_disk, disk_count, count, cd_size, cd_offset, note = _ZIP_END.unpack_from(data, end)
            if (signature != b"PK\x05\x06" or (disk, cd_disk, note) != (0, 0, 0)
                    or disk_count != count or count != len(infos) or cd_offset + cd_size != end):
                _archive_issue("Expected a single-disk ZIP32 without archive comments or trailing data")

            seen = set()
            spans = []
            chosen = None
            cursor = cd_offset
            for info in infos:
                n = info.filename
                alias = unicodedata.normalize("NFC", unicodedata.normalize("NFC", n).casefold())
                if (n != info.orig_filename or not n or n.endswith((".", " "))
                        or any(ord(c) < 32 or c in '/\\:<>"|?*' for c in n)
                        or len(n) > 255 or info.is_dir() or info.flag_bits & ~_ZIP_UTF8
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or info.extra or info.comment or info.external_attr & _DOS_NON_FILE
                        or info.create_system not in (0, 3)  # MS-DOS/FAT or Unix
                        or not 0 <= info.file_size <= _MEMBER_LIMIT
                        or info.extract_version not in (10, 20) or info.volume != 0
                        or (info.compress_type == ZIP_STORED and info.compress_size != info.file_size)
                        or (info.create_system == 3
                            and stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG))):
                    _archive_issue("Unsupported ZIP member, flags, extra fields or sizes")
                if alias in seen:
                    _fail("AMBIGUOUS_ARCHIVE_MEMBER", ("reference", "member"), "Duplicate or aliased ZIP member name")
                seen.add(alias)

                encoding = "utf-8" if info.flag_bits & _ZIP_UTF8 else "cp437"
                filename = n.encode(encoding)
                central = _CENTRAL_HEADER.unpack_from(data, cursor)
                if (central[0] != b"PK\x01\x02" or central[10:14] != (len(filename), 0, 0, 0)
                        or central[-1] != info.header_offset):
                    _archive_issue("Unexpected central header or offset")
                cursor += _CENTRAL_HEADER.size
                if data[cursor:cursor + len(filename)] != filename:
                    _archive_issue("Central directory name is inconsistent")
                cursor += len(filename)

                offset = info.header_offset
                if not 0 <= offset <= cd_offset - _LOCAL_HEADER.size:
                    _archive_issue("Local member offset lies outside data")
                local = _LOCAL_HEADER.unpack_from(data, offset)
                # Needed version, flags, compression, DOS time/date, CRC, and both sizes.
                start = offset + _LOCAL_HEADER.size
                if (local[0] != b"PK\x03\x04" or local[1:9] != central[2:10]
                        or local[9:] != (len(filename), 0)
                        or data[start:start + len(filename)] != filename):
                    _archive_issue("Local ZIP header does not agree with the central member")
                start += len(filename)
                stop = start + info.compress_size
                if stop > cd_offset:
                    _archive_issue("Member data extends past the central directory")
                spans.append((offset, stop))
                if n == name:
                    chosen = (info, start, stop)

            span_end = 0
            for offset, stop in sorted(spans):
                if span_end != offset:
                    _archive_issue("Unindexed, overlapping or noncontiguous local members")
                span_end = stop
            if span_end != cd_offset or cursor != end:
                _archive_issue("ZIP local members or central entries do not cover the declared archive")
            if chosen is None:
                _fail("MISSING_ARCHIVE_MEMBER", ("reference", "member"), "Exact locked member name is absent")
            info, start, stop = chosen
            stored = data[start:stop]
            if info.compress_type == ZIP_STORED:
                value = stored
            else:
                stream = decompressobj(-15)  # ZIP's raw Deflate payload
                value = stream.decompress(stored, info.file_size + 1)
                if not stream.eof or stream.unconsumed_tail or stream.unused_data:
                    _archive_issue("Selected Deflate stream is unfinished, oversized or has trailing bytes")
            if len(value) != info.file_size or not value:
                _fail("INVALID_EXPORT_ARCHIVE", ("reference", "member"), "Selected member is empty or inconsistent")
            if crc32(value) != info.CRC:
                _archive_issue("Selected member CRC does not match the full decoded payload")
            return sha256(value).hexdigest()
    except (BadZipFile, UnicodeError, OSError, EOFError, RuntimeError, DeflateError, StructError):
        _archive_issue("Could not read the selected ZIP member")


def validate_binding(
    receipt_bytes: bytes, *,
    expected_receipt_sha256: str,
    raw: RawBoard,
    capture: CaptureInput,
    target: ReferenceTarget,
    index_bytes: bytes,
    pcb_bytes: bytes,
    settings_bytes: bytes,
    archive_bytes: bytes,
) -> None:
    """Check one explicitly selected source binding, assuming an external trusted pin.

    The bytes are pinned before decoding. The caller, not this contract, determines
    whether the pin came from an authoritative observer of this exact export. This
    function checks consistency, not observation authenticity, material interpretation,
    geometry, coverage or product admission. It never upgrades RawBoard diagnostics.
    """
    data = _receipt_bytes(receipt_bytes)
    if type(expected_receipt_sha256) is not str or not _SHA.fullmatch(expected_receipt_sha256):
        _fail("EXTERNAL_PIN_REQUIRED", ("expected_receipt_sha256",), "Expected a detached lowercase SHA-256")
    _same(expected_receipt_sha256, sha256(data).hexdigest(), "RECEIPT_PIN_MISMATCH",
          ("expected_receipt_sha256",), "Receipt bytes do not match the detached pin")
    receipt = loads(data)
    _bind_raw(receipt, raw)
    _bind_event(receipt, capture, index_bytes, pcb_bytes)
    _bind_reference(receipt.reference, raw, target)
    _same(receipt.settings_sha256, _digest(settings_bytes, ("settings_sha256",), limit=_MIB),
          "SETTINGS_BINDING_MISMATCH", ("settings_sha256",), "Export settings bytes differ")
    _same(receipt.archive_sha256, _digest(archive_bytes, ("archive_sha256",), limit=_ZIP_LIMIT),
          "ARCHIVE_BINDING_MISMATCH", ("archive_sha256",), "Export ZIP bytes differ")
    _same(receipt.reference.member_sha256, _member_digest(archive_bytes, receipt.reference.member),
          "MEMBER_BINDING_MISMATCH", ("reference", "member_sha256"), "Exact ZIP member bytes differ")
