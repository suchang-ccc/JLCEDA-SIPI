"""Parser-only input for the V03 copper controls; no index or native route."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from typing import NamedTuple


TEST_DOUBLE = "V03-B02-G01-COPPER-CONTROLS-TEST_DOUBLE"


class FixtureError(ValueError):
    """A verifier-owned message, not an exception from a parser."""


class Fixture(NamedTuple):
    raw: object
    source: bytes
    witness: bytes | None


def regions():
    """Authored native tokens; not a polygon or an effective copper model."""
    return [
        dict(id="g01-copper-zone-z", fill=True, strokeWidth=0,
             path=[[-7, 2.5, "L", 17, 2.5, 17, 8, -7, 8, -7, 2.5],
                   [4, -3.0, "ARC", -90, 8, 1, "L", 4, -3.0]]),
        dict(id="g01-copper-stroke-a", fill=False, strokeWidth=1.5,
             path=[[-0.0, 5, "L", 9007199254740993, 5]]),
    ]


def mutate_paths(variant):
    fields = regions()
    if variant == "changed-arc":
        fields[0]["path"][1][3] = -75
    elif variant == "reversed-ring":
        # Same vertices and closed shape, opposite traversal.
        fields[0]["path"][0] = [-7, 2.5, "L", -7, 8, 17, 8, 17, 2.5, -7, 2.5]
    elif variant == "reordered-subpaths":
        fields[0]["path"].reverse()
    elif variant == "integer-to-float":
        fields[0]["path"][0][3] = 17.0
    elif variant == "signed-zero":
        fields[1]["path"][0][0] = 0.0
    return fields


_PATH_MUTATIONS = {"changed-arc", "reversed-ring", "reordered-subpaths", "integer-to-float", "signed-zero"}


def spell_stroke(bytes_, variant, *, compact=False):
    spellings = {"equivalent-decimal": b"1.500", "hidden-decimal": b"1.500000000000000001"}
    if variant not in spellings:
        return bytes_
    key = b'"strokeWidth":' if compact else b'"strokeWidth": '
    canonical = key + b"1.5,"
    if bytes_.count(canonical) != 1:
        raise FixtureError("fixture did not have one canonical stroke token")
    return bytes_.replace(canonical, key + spellings[variant] + b",", 1)


def journal(uuid, label, parent, net):
    """Minimal binary journal, deliberately lacking project, routing and pads."""
    def encode(value):
        return json.dumps(value, separators=(",", ":"), allow_nan=False)

    atoms = (
        ("DOCHEAD", None, {"docType": "PCB", "uuid": uuid, "version": "1"}),
        ("META", "META", {"title": f"{TEST_DOUBLE}:{label}"}),
        ("POUR", parent, {"layerId": 2, "netName": net}),
        ("POURED", encode(["POURED", parent]), {"pourFill": regions()}),
    )
    return "".join(
        f"{encode({'type': kind} if key is None else {'type': kind, 'id': key})}||{encode(body)}|\n"
        for kind, key, body in atoms
    ).encode("ascii")


def _verify(operation, rejection):
    from jlceda_sipi.contracts import ContractError

    try:
        result = operation()
    except ContractError as failure:
        if rejection and tuple(item.code for item in failure.diagnostics.items) == (rejection,):
            return None
        raise FixtureError("fixture hit an unrelated copper verification error") from None
    if rejection:
        raise FixtureError("fixture did not exercise its expected copper rejection")
    return result


def build(raw, label, variant, *, pcb_uuid):
    """Author a sidecar independently; establish which gate each variant reaches."""
    from jlceda_sipi.adapters.jlceda import verify_copper_source
    from jlceda_sipi.adapters.jlceda._project import documents
    from jlceda_sipi.contracts import Diagnostic, Diagnostics, RawBoard, Stage, copper, dumps, loads

    pour, = raw.pours
    if variant == "missing-reference-pour":
        pour = replace(pour, net="REF")
    actual_uuid = "7e650fe7df084fa1a58e02e1783576f6" if variant == "other-document-uuid" else pcb_uuid
    source = journal(actual_uuid, label, pour.parent_id, pour.net)
    selected, = documents(BytesIO(source), TEST_DOUBLE)
    if selected.uuid != actual_uuid or selected.layer_fill_ids:
        raise FixtureError("fixture did not select the intended ordinary pour")
    if variant in ("equivalent-source-decimal", "hidden-source-decimal"):
        # Actual source bytes differ; only the source's stroke literal
        # changes. Pin the new bytes, not the candidate's old byte digest.
        source = spell_stroke(source, variant.replace("-source", ""), compact=True)
    if variant == "other-logical-revision":
        # Change only the selected state after assigning its independent
        # revision pin; the file digest below still identifies the new bytes.
        source = journal(actual_uuid, label + "-changed-state", pour.parent_id, pour.net)
        after, = documents(BytesIO(source), TEST_DOUBLE)
        if after.state_sha256 == selected.state_sha256:
            raise FixtureError("fixture did not change the selected logical revision")
    warnings = (
        ("UNKNOWN_FRESHNESS", pour.id),
        *(("UNVERIFIED_FILL_GEOMETRY", info["id"]) for info in regions()),
    )
    diagnostics = Diagnostics(tuple(
        Diagnostic(Stage.CAPTURE, code, "/pours", TEST_DOUBLE, primitive_ids=(identity,), blocking=False)
        for code, identity in warnings
    ))
    # Pin the domain object obtained when K03's v1 artifact is re-read.
    raw = loads(RawBoard, dumps(replace(raw, revision=selected.state_sha256, pours=(pour,), diagnostics=diagnostics)))
    pins = dict(pcb_uuid=pcb_uuid, pcb_sha256=sha256(source).hexdigest(), raw_sha256=copper.raw_sha256(raw))

    def witness(fields):
        return copper.CopperWitness(
            **{key: getattr(raw, key) for key in ("kind", "board_id", "revision", "editor_version", "input_sha256")},
            **pins,
            pours=(copper.CopperPour(id=pour.id, parent_id=pour.parent_id, layer=pour.layer, net=pour.net, regions=tuple(
                copper.CopperRegion(row["id"], row["fill"], row["strokeWidth"], tuple(map(tuple, row["path"])))
                for row in fields
            )),),
        )

    pristine = witness(regions())
    claim = witness(mutate_paths(variant)) if variant in _PATH_MUTATIONS else pristine
    if variant == "wrong-witness-raw-pin":
        claim = replace(claim, raw_sha256="0" * 64)
    content = spell_stroke(copper.dumps(claim, indent=None).encode("utf-8"), variant)
    reloaded = copper.loads(content)
    _verify(lambda: copper.validate_binding(reloaded, raw, pcb_uuid=pcb_uuid, pcb_sha256=pins["pcb_sha256"]),
            "RAW_BINDING_MISMATCH" if variant == "wrong-witness-raw-pin" else None)
    if variant in ("hidden-decimal", "equivalent-decimal"):
        # K02 returns the same float for both spellings. Only the hidden
        # decimal changes the mathematical value; the B02 parser must tell.
        if copper.dumps(reloaded, indent=None) != copper.dumps(pristine, indent=None):
            raise FixtureError("fixture did not preserve the decoded K02 value")
    source_rejection = {
        "other-document-uuid": "PCB_BINDING_MISMATCH",
        "other-logical-revision": "SOURCE_CHANGED",
        "wrong-witness-raw-pin": None,  # Check source with the unmodified association.
    }.get(variant, "COPPER_WITNESS_MISMATCH" if variant in _PATH_MUTATIONS else None)
    probe = pristine if variant == "wrong-witness-raw-pin" else reloaded
    verified = _verify(lambda: verify_copper_source(source, raw, **pins, expected=probe), source_rejection)
    if source_rejection is None and verified is not probe:
        raise FixtureError("fixture did not verify its authored sidecar against the source")
    if variant == "invalid-sidecar":
        # Leave the reference valid and change only the artifact bytes.
        key = b'"coverage": "UNKNOWN"'
        if content.count(key) != 1:
            raise FixtureError("fixture did not find the UNKNOWN coverage marker")
        content = content.replace(key, b'"coverage": "KNOWN"', 1)
        _verify(lambda: copper.loads(content), "INVALID_FIELD")
    return Fixture(raw, source, None if variant == "missing-attachment" else content)
