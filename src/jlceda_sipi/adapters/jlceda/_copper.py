"""Verify optional POURED evidence against an independently pinned saved PCB."""

from hashlib import sha256
from io import BytesIO

from jlceda_sipi.contracts import ContractError, RawBoard, copper
from jlceda_sipi.contracts.copper import CopperWitness

from ._project import decode, documents, reject
from ._source import NATIVE_SERIALIZER


def _checked(operation, path, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except ContractError as exc:
        code = exc.diagnostics.items[0].code
    # Leave the handler before raising: a hidden context can still carry the
    # contract's input-controlled keys, IDs or values.
    reject(code, "Invalid native copper evidence or binding", path)


def _source_documents(pcb_bytes, states):
    try:
        return documents(BytesIO(pcb_bytes), "PCB source", state_records=states, strict_numbers=True)
    except ContractError as exc:
        # With this fixed label, documents reports only fixed text and a line
        # number. Its exception context may hold the undecoded bytes or JSON.
        issue = exc.diagnostics.items[0]
        code, message = issue.code, issue.message
    reject(code, message)


def _pours(records, raw):
    if any(kind == "LAYER_FILL" for kind, _ in records):
        reject("UNSUPPORTED_LAYER_FILL", "Native LAYER_FILL is outside copper-witness/1", "/pours")

    by_parent = {}
    for row in raw.pours:
        if row.parent_id in by_parent:
            reject("DUPLICATE_ID", "Multiple RawBoard POURED rows claim one parent", "/raw/pours")
        by_parent[row.parent_id] = row
    result = []
    seen = set()
    for (kind, key), data in records.items():
        if kind != "POURED":
            continue
        try:
            identity = decode(key)
        except (ValueError, RecursionError):
            identity = None
        if (not isinstance(identity, list) or len(identity) != 2 or identity[0] != "POURED"
                or not isinstance(identity[1], str) or not identity[1].strip()):
            reject("INVALID_PARENT", "Expected a native POURED key with one parent ID", "/pours")
        parent = identity[1]
        if parent in seen:
            reject("DUPLICATE_ID", "Multiple native POURED keys claim one parent", "/pours")
        seen.add(parent)
        boundary = records.get(("POUR", parent))
        if not isinstance(boundary, dict):
            reject("INVALID_PARENT", "Native POURED has no live parent boundary", "/pours")
        layer, net = boundary.get("layerId"), boundary.get("netName")
        if type(layer) is not int or not isinstance(net, str) or not net.strip():
            reject("INVALID_PARENT", "Native POURED parent has no valid layer or net", "/pours")
        if (not isinstance(data, dict) or data.keys() != {"pourFill"}
                or not isinstance(data["pourFill"], list)):
            reject("UNSUPPORTED_POURED", "Expected exactly one native pourFill array", "/pours")
        row = by_parent.pop(parent, None)
        if row is None:
            reject("POUR_BINDING_MISMATCH", "No RawBoard row matches the native parent", "/pours")
        # Native keys identify the parent, not the editor API's Poured object.
        # Its possibly different ID comes from the independently pinned RawBoard.
        result.append(dict(kind="POURED", id=row.id, parent_id=parent, layer=str(layer),
                           net=net, regions=data["pourFill"]))
    if by_parent:
        reject("POUR_BINDING_MISMATCH", "Some RawBoard POURED rows have no native parent match", "/raw/pours")
    if not result:
        reject("NO_POURED", "The selected PCB has no live POURED records", "/pours")
    return sorted(result, key=lambda row: row["id"])


def verify_copper_source(
    pcb_bytes: bytes, raw: RawBoard, *, pcb_uuid: str, pcb_sha256: str, raw_sha256: str,
    expected: CopperWitness | None = None,
) -> CopperWitness:
    """Extract or verify exact native evidence; never assert effective copper.

    The caller must independently pin the intended PCB UUID, source bytes,
    and canonical RawBoard as one association, not from the expected
    witness. This does not recreate or revalidate an editor capture from
    its lossy v1 projection.
    """
    if type(pcb_bytes) is not bytes:
        reject("INVALID_PCB_SOURCE", "Expected original PCB bytes")
    if type(pcb_uuid) is not str or not pcb_uuid.strip():
        reject("PCB_BINDING_MISMATCH", "Expected an independently selected PCB document UUID", "/pcb_uuid")
    if type(pcb_sha256) is not str or pcb_sha256 != sha256(pcb_bytes).hexdigest():
        reject("PCB_BINDING_MISMATCH", "PCB byte digest does not match the independent pin", "/pcb_sha256")
    if type(raw_sha256) is not str or raw_sha256 != _checked(copper.raw_sha256, "/raw", raw):
        reject("RAW_BINDING_MISMATCH", "Canonical RawBoard digest does not match the independent pin", "/raw_sha256")
    if raw.editor_version != NATIVE_SERIALIZER:
        reject("UNSUPPORTED_SERIALIZER", "Native POURED evidence is supported only for 4.1.128", "/editor_version")

    states = {}
    docs = _source_documents(pcb_bytes, states)
    doc = next((item for item in docs if item.uuid == pcb_uuid), None)
    if doc is None:
        reject("PCB_BINDING_MISMATCH", "Selected UUID does not identify a PCB document", "/pcb_uuid")
    if doc.state_sha256 != raw.revision:
        reject("SOURCE_CHANGED", "Selected PCB revision differs from the pinned RawBoard", "/raw/revision")

    witness = _checked(copper.from_document, "/pours", dict(
        format="copper-witness/1", kind=raw.kind, board_id=raw.board_id, revision=raw.revision,
        editor_version=raw.editor_version, input_sha256=raw.input_sha256, raw_sha256=raw_sha256,
        pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256, units="native", scale="UNVERIFIED", axes="UNVERIFIED",
        polarity="UNVERIFIED", freshness="UNVERIFIED", coverage="UNKNOWN", pours=_pours(states[doc.uuid], raw),
    ))
    _checked(copper.validate_binding, "/pours", witness, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256)
    if expected is not None:
        # Unlike Python equality or the editor-wire comparison, the K02
        # encoding differentiates int, float and signed float zero. Encoded
        # arrays also preserve region, subpath and command-token order.
        claimed = _checked(copper.dumps, "", expected, indent=None)
        if claimed != _checked(copper.dumps, "", witness, indent=None):
            reject("COPPER_WITNESS_MISMATCH", "Witness differs from the selected PCB evidence and its pins")
        return expected
    return witness
