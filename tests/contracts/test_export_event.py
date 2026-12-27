"""TEST_DOUBLE only: no native PCB, live state or physical copper is produced."""

from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import stat
import warnings
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from jsonschema import Draft202012Validator
import pytest

from jlceda_sipi import contracts
from jlceda_sipi.contracts import ContractError, RawBoard, RawLayer, Stage
from jlceda_sipi.contracts import copper, export_event as event, pad_centers


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "contracts"
FIXTURE = EXAMPLES / "synthetic-export-event-binding.v1.json"
RAW = EXAMPLES / "synthetic-copper-witness.raw-board.v1.json"
MEMBER = "TEST_DOUBLE_reference.GBL"
LAYER = b"TEST_DOUBLE opaque copper layer bytes\n"
STATE = b"TEST_DOUBLE instrumented state including fill\n"
ZERO = "0" * 64


def digest(data):
    return sha256(data).hexdigest()


def archive(entries=((MEMBER, LAYER),), *, compression=0, mode=stat.S_IFREG | 0o644):
    buf = BytesIO()
    with warnings.catch_warnings(), ZipFile(buf, "w") as z:
        warnings.filterwarnings("ignore", message="Duplicate name:")
        for name, payload in entries:
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = mode << 16
            info.compress_type = compression
            z.writestr(info, payload)
    return buf.getvalue()


def rejects(fn, code, path, stage=Stage.BUSINESS):
    with pytest.raises(ContractError) as fault:
        fn()
    assert fault.value.diagnostics.blocking
    assert (code, path, stage) in {
        (item.code, item.path, item.stage) for item in fault.value.diagnostics.items
    }, fault.value


@pytest.fixture
def fixture():
    pinned = FIXTURE.read_bytes()
    return pinned, {
        "expected_receipt_sha256": digest(pinned),  # TEST_DOUBLE pin from the unchanged fixture
        "raw": contracts.loads(RawBoard, RAW.read_bytes()),
        "capture": event.CaptureInput(event_id="TEST_DOUBLE-capture-1",
                                      session_id="TEST_DOUBLE-session-1",
                                      pcb_uuid="TEST_DOUBLE-pcb-doc", active_state_bytes=STATE),
        "target": event.ReferenceTarget(signal_layer="L1", layer="L2", net="GND", pour_id="poured-a"),
        "index_bytes": b"TEST_DOUBLE project index bytes\n",
        "pcb_bytes": b"TEST_DOUBLE PCB document bytes\n",
        "settings_bytes": b"TEST_DOUBLE export settings bytes\n",
        "archive_bytes": archive(),
    }


def repin_test_double(document, arguments):
    """Simulate an independent instrument pinning a negative fixture, never real trust."""
    data = json.dumps(document, ensure_ascii=False).encode("utf-8")
    return data, arguments | {"expected_receipt_sha256": digest(data)}


def test_public_schema_frozen_roundtrip_and_bound_test_double(fixture):
    pinned, args = fixture
    document = json.loads(pinned)
    schema = json.loads((ROOT / "schemas" / "export-event-binding-v1.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(document)
    parsed = event.loads(pinned)
    assert parsed.source.kind == "synthetic"
    assert parsed.capture_state == parsed.before == parsed.after
    assert event.loads(event.dumps(parsed, indent=None)) == parsed
    assert json.loads(event.dumps(parsed)) == document
    with pytest.raises(FrozenInstanceError):
        parsed.reference.layer = "L1"
    old = contracts.dumps(args["raw"], indent=None)
    assert event.validate_binding(pinned, **args) is None
    assert contracts.dumps(args["raw"], indent=None) == old
    assert args["raw"].pours[0].fill_status == "unknown" and args["raw"].pours[0].fills == ()
    assert "UNKNOWN_PLANE" in {item.code for item in args["raw"].diagnostics.items}


def test_old_codecs_do_not_register_or_read_event_format(fixture):
    pinned, args = fixture
    raw = contracts.loads(RawBoard, RAW.read_bytes())
    assert contracts.loads(RawBoard, contracts.dumps(raw)) == args["raw"]
    with pytest.raises(TypeError, match="Not a registered v1 document"):
        contracts.schema_for(event.ExportEventBinding)
    for reader in (lambda b: contracts.loads(RawBoard, b), copper.loads, pad_centers.loads):
        with pytest.raises(ContractError):
            reader(pinned)
    old_copper = (EXAMPLES / "synthetic-copper-witness.v1.json").read_bytes()
    with pytest.raises(ContractError):
        event.loads(old_copper)
    assert copper.loads(copper.dumps(copper.loads(old_copper))) == copper.loads(old_copper)


@pytest.mark.parametrize(
    ("field", "change", "code"),
    [
        ("format", "export-event-binding/2", "UNSUPPORTED_VERSION"),
        ("coverage", "verified", "UNKNOWN_FIELD"),
        ("approved", True, "UNKNOWN_FIELD"),
        ("repour", False, "INVALID_FIELD"),
    ],
)
def test_closed_structural_fields(fixture, field, change, code):
    document = json.loads(fixture[0]) | {field: change}
    rejects(lambda: event.from_document(document), code, f"/{field}", Stage.STRUCTURE)


@pytest.mark.parametrize("value", [None, "", "A" * 64, "1" * 64 + "\n", b"0" * 64])
def test_no_fallback_for_detached_pin(fixture, value):
    pinned, args = fixture
    rejects(lambda: event.validate_binding(pinned, **(args | {"expected_receipt_sha256": value})),
            "EXTERNAL_PIN_REQUIRED", "/expected_receipt_sha256")


def test_check_exact_bytes_before_decoding(fixture):
    pinned, args = fixture
    for unpinned in (pinned + b"\n", b"{not valid json"):
        rejects(lambda: event.validate_binding(unpinned, **args),
                "RECEIPT_PIN_MISMATCH", "/expected_receipt_sha256")
    bad = pinned.replace(b'"format": "export-event-binding/1",',
                         b'"format": "export-event-binding/1","format": "export-event-binding/1",', 1)
    rejects(lambda: event.validate_binding(bad, **(args | {"expected_receipt_sha256": digest(bad)})),
            "DUPLICATE_KEY", "/format", Stage.STRUCTURE)


@pytest.mark.parametrize(
    ("field", "code", "path"),
    [
        ("index_bytes", "CAPTURE_STATE_MISMATCH", "/capture_state/index_sha256"),
        ("pcb_bytes", "CAPTURE_STATE_MISMATCH", "/capture_state/pcb_sha256"),
        ("settings_bytes", "SETTINGS_BINDING_MISMATCH", "/settings_sha256"),
        ("archive_bytes", "ARCHIVE_BINDING_MISMATCH", "/archive_sha256"),
    ],
)
def test_rehash_actual_bytes_not_reported_strings(fixture, field, code, path):
    pinned, args = fixture
    changed = args[field] + b"\n"
    rejects(lambda: event.validate_binding(pinned, **(args | {field: changed})), code, path)


@pytest.mark.parametrize(
    ("field", "changed", "path"),
    [
        ("event_id", "TEST_DOUBLE-capture-other", "/capture_id"),
        ("pcb_uuid", "TEST_DOUBLE-same-name-other-document", "/capture_state/pcb_uuid"),
        ("session_id", "TEST_DOUBLE-other-tab-session", "/capture_state/session_id"),
        ("active_state_bytes", b"TEST_DOUBLE alternate live fill, same saved board", "/capture_state/active_state_sha256"),
    ],
)
def test_independent_capture_state_is_not_saved_revision_or_receipt_value(fixture, field, changed, path):
    pinned, args = fixture
    other = replace(args["capture"], **{field: changed})
    rejects(
        lambda: event.validate_binding(pinned, **(args | {"capture": other})),
        "CAPTURE_EVENT_MISMATCH" if field == "event_id" else "CAPTURE_STATE_MISMATCH", path,
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("board_id", "TEST_DOUBLE-other-board"),
        ("revision", "TEST_DOUBLE-other-revision"),
        ("input_sha256", ZERO),
        ("editor_version", "TEST_DOUBLE-other-version"),
        ("kind", "jlceda-cli"),
    ],
)
def test_raw_provenance_does_not_substitute_digest_or_source_kind(fixture, field, value):
    pinned, args = fixture
    rejects(lambda: event.validate_binding(pinned, **(args | {"raw": replace(args["raw"], **{field: value})})),
            "RAW_BINDING_MISMATCH", f"/source/{field}")


def test_same_metadata_with_reversed_pn_has_different_raw_digest(fixture):
    pinned, args = fixture
    raw = args["raw"]
    pair = raw.selection.pair
    other = replace(raw, selection=replace(raw.selection, pair=replace(pair, p=pair.n, n=pair.p)))
    assert other.revision == raw.revision and other.input_sha256 == raw.input_sha256
    rejects(lambda: event.validate_binding(pinned, **(args | {"raw": other})),
            "RAW_BINDING_MISMATCH", "/source/raw_sha256")


@pytest.mark.parametrize(("role", "field"), [
    ("before", "active_state_sha256"), ("after", "active_state_sha256"),
    ("before", "index_sha256"), ("after", "pcb_sha256"), ("before", "session_id"), ("after", "pcb_uuid"),
])
def test_pinned_event_with_inconsistent_window_still_blocks(fixture, role, field):
    pinned, args = fixture
    doc = json.loads(pinned)
    doc[role][field] = ZERO
    negative, negative_args = repin_test_double(doc, args)
    rejects(lambda: event.validate_binding(negative, **negative_args), "EXPORT_WINDOW_MISMATCH", f"/{role}/{field}")


@pytest.mark.parametrize("role", ["repour", "save"])
@pytest.mark.parametrize("value", ["OBSERVED", "UNKNOWN"])
def test_equal_before_and_after_does_not_establish_no_activity(fixture, role, value):
    pinned, args = fixture
    negative, negative_args = repin_test_double(json.loads(pinned) | {role: value}, args)
    rejects(lambda: event.validate_binding(negative, **negative_args), "EXPORT_ACTIVITY_UNVERIFIED", f"/{role}")


def test_rehashed_self_report_cannot_replace_the_old_pin(fixture):
    pinned, args = fixture
    substituted = b"TEST_DOUBLE another export with changed hidden state\n"
    new_archive = archive(((MEMBER, substituted),))
    doc = json.loads(pinned)
    doc["export_id"] = "TEST_DOUBLE-export-later"
    doc["archive_sha256"] = digest(new_archive)
    doc["reference"]["member_sha256"] = digest(substituted)
    self_report = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    assert event.loads(self_report).source == event.loads(pinned).source
    rejects(lambda: event.validate_binding(self_report, **(args | {"archive_bytes": new_archive})),
            "RECEIPT_PIN_MISMATCH", "/expected_receipt_sha256")


@pytest.mark.parametrize(("field", "value"), [
    ("signal_layer", "L2"), ("layer", "L1"), ("net", "REF"), ("pour_id", "poured-b"),
])
def test_explicit_target_is_independent_of_record(fixture, field, value):
    pinned, args = fixture
    target = replace(args["target"], **{field: value})
    rejects(lambda: event.validate_binding(pinned, **(args | {"target": target})),
            "REFERENCE_TARGET_MISMATCH", f"/reference/{field}")


def repin_with_raw(args, doc, raw):
    doc["source"]["raw_sha256"] = copper.raw_sha256(raw)
    return repin_test_double(doc, args | {"raw": raw})


def test_cannot_skip_an_intervening_copper_plane(fixture):
    pinned, args = fixture
    raw = args["raw"]
    wrong = replace(raw, layers=(*raw.layers[:2], RawLayer("INNER", "copper"), *raw.layers[2:]))
    data, negative = repin_with_raw(args, json.loads(pinned), wrong)
    rejects(lambda: event.validate_binding(data, **negative), "UNSUPPORTED_REFERENCE_STACK", "/reference/layer")


def test_inner_signal_even_with_valid_adjacent_layer_is_outside_profile(fixture):
    pinned, args = fixture
    raw = args["raw"]
    wrong = replace(raw, layers=(RawLayer("TOP", "copper"), *raw.layers))
    data, negative = repin_with_raw(args, json.loads(pinned), wrong)
    rejects(lambda: event.validate_binding(data, **negative), "UNSUPPORTED_REFERENCE_STACK", "/reference/layer")


def test_wrong_pour_or_net_cannot_be_hid_by_pinned_artifact(fixture):
    pinned, args = fixture
    doc = json.loads(pinned)
    doc["reference"]["pour_id"] = "poured-b"  # REF, not GND, on the same physical layer
    data, negative = repin_test_double(doc, args | {"target": replace(args["target"], pour_id="poured-b")})
    rejects(lambda: event.validate_binding(data, **negative), "POUR_BINDING_MISMATCH", "/reference/net")
    parent_only = json.loads(pinned)
    parent_only["reference"]["parent_id"] = "poured-b"
    data, negative = repin_test_double(parent_only, args)
    rejects(lambda: event.validate_binding(data, **negative), "POUR_BINDING_MISMATCH", "/reference/parent_id")


def test_ambiguous_native_parent_and_layer_fill_are_not_ordinary_poured(fixture):
    pinned, args = fixture
    raw = args["raw"]
    alias = replace(raw, pours=(raw.pours[0], replace(raw.pours[1], parent_id=raw.pours[0].parent_id)))
    data, negative = repin_with_raw(args, json.loads(pinned), alias)
    rejects(lambda: event.validate_binding(data, **negative), "AMBIGUOUS_POUR_IDENTITY", "/reference/parent_id")
    key = '["LAYER_FILL","L2","TEST_DOUBLE"]'
    doc = json.loads(pinned)
    doc["reference"]["parent_id"] = key
    native_plane = replace(raw, pours=(replace(raw.pours[0], parent_id=key), raw.pours[1]))
    data, negative = repin_with_raw(args, doc, native_plane)
    rejects(lambda: event.validate_binding(data, **negative), "UNSUPPORTED_LAYER_FILL", "/reference/pour_id")


def test_repin_archive_but_not_the_changed_selected_member(fixture):
    pinned, args = fixture
    changed = archive(((MEMBER, LAYER + b"changed"),))
    doc = json.loads(pinned) | {"archive_sha256": digest(changed)}
    data, negative = repin_test_double(doc, args | {"archive_bytes": changed})
    rejects(lambda: event.validate_binding(data, **negative), "MEMBER_BINDING_MISMATCH", "/reference/member_sha256")


@pytest.mark.parametrize(
    ("names", "code", "path"),
    [
        ((MEMBER, MEMBER), "AMBIGUOUS_ARCHIVE_MEMBER", "/reference/member"),
        ((MEMBER, MEMBER.lower()), "AMBIGUOUS_ARCHIVE_MEMBER", "/reference/member"),
        ((MEMBER, "é.txt", "e\u0301.txt"), "AMBIGUOUS_ARCHIVE_MEMBER", "/reference/member"),
        (("TEST_DOUBLE_other.GBL",), "MISSING_ARCHIVE_MEMBER", "/reference/member"),
        ((MEMBER.lower(),), "MISSING_ARCHIVE_MEMBER", "/reference/member"),
        ((MEMBER, "sub/notes.txt"), "INVALID_EXPORT_ARCHIVE", "/archive_sha256"),
        ((MEMBER, "trailing. "), "INVALID_EXPORT_ARCHIVE", "/archive_sha256"),
    ],
)
def test_member_roles_are_unique_flat_and_exact_even_under_external_pin(fixture, names, code, path):
    pinned, args = fixture
    changed = archive(tuple((name, LAYER) for name in names))
    doc = json.loads(pinned) | {"archive_sha256": digest(changed)}
    data, negative = repin_test_double(doc, args | {"archive_bytes": changed})
    rejects(lambda: event.validate_binding(data, **negative), code, path)


def test_locally_deflated_unicode_notes_ok_but_symbolic_members_block(fixture):
    pinned, args = fixture
    current = archive(((MEMBER, LAYER), ("TEST_DOUBLE_说明.txt", b"note")), compression=ZIP_DEFLATED)
    doc = json.loads(pinned) | {"archive_sha256": digest(current)}
    data, positive = repin_test_double(doc, args | {"archive_bytes": current})
    assert event.validate_binding(data, **positive) is None
    current = archive(mode=stat.S_IFLNK | 0o777)
    doc["archive_sha256"] = digest(current)
    data, negative = repin_test_double(doc, args | {"archive_bytes": current})
    rejects(lambda: event.validate_binding(data, **negative), "INVALID_EXPORT_ARCHIVE", "/archive_sha256")


@pytest.mark.parametrize("kind", ["empty-member", "invalid-zip", "selected-crc"])
def test_selected_bytes_not_just_header_or_digest(fixture, kind):
    pinned, args = fixture
    if kind == "empty-member":
        raw = archive(((MEMBER, b""),))
    elif kind == "invalid-zip":
        raw = b"PK\x03\x04TEST_DOUBLE truncated"
    else:
        raw = archive().replace(LAYER, b"X" + LAYER[1:], 1)
    doc = json.loads(pinned) | {"archive_sha256": digest(raw)}
    data, negative = repin_test_double(doc, args | {"archive_bytes": raw})
    path = "/reference/member" if kind == "empty-member" else "/archive_sha256"
    rejects(lambda: event.validate_binding(data, **negative), "INVALID_EXPORT_ARCHIVE", path)


def test_no_candidate_status_or_active_state_inferred_from_r42_shape(fixture):
    rejects(lambda: event.from_document({"format": "r42-local-candidate/0", "status": "CANDIDATE_ONLY"}),
            "UNSUPPORTED_VERSION", "/format", Stage.STRUCTURE)
    pinned, args = fixture
    rejects(lambda: event.validate_binding(pinned, **(args | {"capture": None})),
            "CAPTURE_INPUT_REQUIRED", "/capture_state")
    rejects(lambda: event.validate_binding(pinned, **(args | {"target": None})),
            "REFERENCE_TARGET_REQUIRED", "/reference")
