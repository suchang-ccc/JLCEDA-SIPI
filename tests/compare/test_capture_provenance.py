"""Exercise capture identity with freshly published, consistent K03 references."""

from dataclasses import replace
import json

import pytest

from jlceda_sipi.compare import reconcile
from jlceda_sipi.contracts import (
    ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics, DiffStatus,
    RawBoard, Stage, WorstPoint, dumps, loads,
)
from jlceda_sipi.storage import RunWriter, comparison_key as storage_key, load_run


def _republish(source, directory, *, files=None, **metadata):
    """Reseal test evidence; stale byte hashes or dangling parent refs aren't the test."""
    writer = RunWriter(directory)
    updates = dict(files or {})
    for item in source.run.artifacts:
        if item.path != "diagnostics.json" and item.path not in updates:
            writer.write_bytes(item.path, source.read_bytes(item.path))
    for path, data in updates.items():
        if data is not None:
            writer.write_bytes(path, data)
    published = writer.finish(replace(source.run, id=directory.name, artifacts=(), **metadata))
    return load_run(directory, expected=published.ref)


def _with_capture(fixture, source, **changes):
    capture = _republish(source.capture, fixture.root / "new-capture", **changes)
    analysis = _republish(
        source.analysis, fixture.root / "new-analysis", parents=(capture.ref,),
        scope=capture.run.scope, adapter_version=capture.run.adapter_version,
    )
    return replace(source, capture=capture, analysis=analysis)


def _sources(fixture, *, before_options=None, after_options=None):
    before = fixture.publish_analysis("B0", fixture.base, **(before_options or {}))
    edited = fixture.revision(fixture.set_neck_width(fixture.base, 127_000), "B1")
    after = fixture.publish_analysis("B1", edited, **(after_options or {}))
    return before, after, fixture.key(before)


def _reconcile(fixture, before, after, key):
    return reconcile(
        fixture.role("before-role", before, key), fixture.plan(before, key),
        fixture.role("after-role", after, key), normalize=fixture.normalize_synthetic_test_double,
    )


def _assert_refused(diff, code, path):
    assert diff.status == DiffStatus.INCOMPARABLE
    assert [(d.code, d.path, d.blocking) for d in diff.diagnostics.items] == [(code, path, True)]
    assert diff.baseline_worst_rel_error is diff.predicted_worst_rel_error is diff.actual_worst_rel_error is None
    assert diff.predicted_improvement_frac is diff.actual_improvement_frac is None


@pytest.mark.parametrize("side", ("before", "after"))
@pytest.mark.parametrize("extra", ("copper-witness.json", "COPPER-WITNESS.JSON", "report.json", None))
def test_capture_parents_require_the_exact_v1_manifest(synthetic_k04, side, extra):
    f = synthetic_k04
    before, after, key = _sources(f)
    assert f.key(after, baseline=f.base) == key
    files = {extra: b'{"TEST_ONLY":"not a capture artifact"}\n'} if extra else {"inputs/selection.json": None}
    target = _with_capture(f, before if side == "before" else after, files=files)
    code = "CAPTURE_ARTIFACTS_MISMATCH"
    f.replay_calls.clear()
    with pytest.raises(ContractError, match=code):
        f.key(target, baseline=f.base if side == "after" else None)
    assert not f.replay_calls
    if side == "before":
        before = target
    else:
        after = target
    _assert_refused(_reconcile(f, before, after, key), code, f"/{side}/capture")


_NOTICE = Diagnostic(Stage.CAPTURE, "TEST_CAPTURE_NOTICE", "/pours", "Test-only observation note", blocking=False)


@pytest.mark.parametrize("field,value,code,suffix", (
    ("adapter_version", "foreign-adapter", "LIVE_CAPTURE_REQUIRED", ""),
    ("scope", "local-segment", "LIVE_CAPTURE_REQUIRED", ""),
    ("worst_point", WorstPoint("neck", ("test-id",), 99.0, .01), "LIVE_CAPTURE_REQUIRED", ""),
    ("decision", Decision(DecisionStatus.KEEP, (), True), "LIVE_CAPTURE_REQUIRED", ""),
    ("diagnostics", Diagnostics((_NOTICE,)), "CAPTURE_DIAGNOSTICS_MISMATCH", "/diagnostics"),
))
def test_other_complete_run_metadata_does_not_establish_capture_identity(synthetic_k04, field, value, code, suffix):
    f = synthetic_k04
    before, after, key = _sources(f)
    after = _with_capture(f, after, **{field: value})
    _assert_refused(_reconcile(f, before, after, key), code, f"/after/capture{suffix}")


@pytest.mark.parametrize("change,code,suffix", (
    ("extra-marker", "LIVE_CAPTURE_REQUIRED", ""),
    ("extra-hashes", "CAPTURE_SOURCE_UNSTABLE", "/before"),
    ("non-pcb-file", "CAPTURE_BOARD_UNBOUND", ""),
))
def test_rekeyed_capture_marker_must_match_the_capture_format(synthetic_k04, change, code, suffix):
    f = synthetic_k04
    before, after, key = _sources(f)
    marker = json.loads(after.capture.read_bytes("capture.json"))
    if change == "extra-marker":
        marker["report"] = True
    elif change == "extra-hashes":
        marker["before"]["other_sha256"] = marker["after"]["other_sha256"] = "0" * 64
    else:
        # A portable-looking relative path is not necessarily a K04 PCB path.
        marker["board_file"] = "not-an-editor-board.json"
    capture_key = storage_key({
        "scope": "selected-path-capture-v1", "capture": marker,
        "snapshot": json.loads(after.capture.read_bytes("snapshot.json")),
    })
    after = _with_capture(f, after, files={"capture.json": json.dumps(marker).encode()}, comparison_key=capture_key)
    with pytest.raises(ContractError, match=code):
        f.key(after, baseline=f.base)
    _assert_refused(_reconcile(f, before, after, key), code, f"/after/capture{suffix}")


@pytest.mark.parametrize("change", ("value", "nested-key", "overflowing-integer"))
def test_capture_marker_rejects_nonportable_json_before_hashing(synthetic_k04, change):
    f = synthetic_k04
    before, after, key = _sources(f)
    marker = json.loads(after.capture.read_bytes("capture.json"))
    if change == "value":
        marker["board_uuid"] = "\ud800"
    elif change == "nested-key":
        marker["before"]["\udfff"] = "test-only"
    else:
        marker["board_uuid"] = 10**400
    after = _with_capture(f, after, files={"capture.json": json.dumps(marker, ensure_ascii=True).encode("utf-8")})
    code = "INVALID_EVIDENCE_DOCUMENT"
    with pytest.raises(ContractError, match=code):
        f.key(after, baseline=f.base)
    _assert_refused(_reconcile(f, before, after, key), code, "/after/capture")


def test_nonzero_override_underflow_does_not_compare_as_zero_margin(synthetic_k04):
    f = synthetic_k04
    before, after, key = _sources(
        f, before_options={"overrides": b'{"reference_net":"GND","return_margin_m":0e-9999}'},
        after_options={"overrides": b'{"reference_net":"GND","return_margin_m":1e-9999}'},
    )
    code = "INVALID_EVIDENCE_DOCUMENT"
    with pytest.raises(ContractError, match=code):
        f.key(after, baseline=f.base)
    _assert_refused(_reconcile(f, before, after, key), code, "/after/capture/inputs/overrides")
    assert after.snapshot.source.input_sha256 not in f.replay_calls


def test_non_ascii_capture_marker_utf8_and_paired_escapes_remain_comparable(synthetic_k04):
    f = synthetic_k04

    def local_names(marker):
        marker.update(board_uuid="复验-🧪", board_file="pcb/复验-🧪.epcb2")

    options = {"cap_mutation": local_names}
    before, after, key = _sources(f, before_options=options, after_options=options)
    marker = json.loads(after.capture.read_bytes("capture.json"))
    escaped_marker = json.dumps(marker, ensure_ascii=True).encode("utf-8")
    after = _with_capture(f, after, files={"capture.json": escaped_marker})
    assert f.key(after, baseline=f.base) == key
    diff = _reconcile(f, before, after, key)
    assert diff.status == DiffStatus.COMPARABLE
    assert diff.predicted_improvement_frac == diff.actual_improvement_frac == 1


def test_capture_notices_use_k04_deduplication_and_preserve_old_keys(synthetic_k04):
    f = synthetic_k04
    before, after, key = _sources(f)
    raw = loads(RawBoard, after.capture.read_bytes("raw.json"))
    data = dumps(replace(raw, diagnostics=Diagnostics((_NOTICE, _NOTICE)))).encode()
    after = _with_capture(
        f, after, files={"raw.json": data, "inputs/raw.json": data},
        diagnostics=Diagnostics((_NOTICE,)),
    )
    assert f.key(after, baseline=f.base) == key
    diff = _reconcile(f, before, after, key)
    assert diff.status == DiffStatus.COMPARABLE
    assert diff.predicted_improvement_frac == diff.actual_improvement_frac == 1


def test_valid_capture_from_another_revision_cannot_be_an_actual_parent(synthetic_k04):
    f = synthetic_k04
    before, after, key = _sources(f)
    wrong = f.publish_analysis("Bwrong", f.revision(after.snapshot, "Bwrong"))
    after = replace(after, capture=wrong.capture)
    with pytest.raises(ContractError, match="ANALYSIS_CAPTURE_REQUIRED"):
        f.key(after, baseline=f.base)
    _assert_refused(_reconcile(f, before, after, key), "ANALYSIS_CAPTURE_REQUIRED", "/after/analysis")


@pytest.mark.parametrize("location,path", (
    ("before-role", "/before"),
    ("after-role", "/after"),
    ("before-analysis", "/before/analysis"),
    ("after-analysis", "/after/analysis"),
    ("prediction", "/prediction"),
))
def test_reserved_witness_cannot_be_mixed_into_complete_comparison_inputs(synthetic_k04, location, path):
    f = synthetic_k04
    before, after, key = _sources(f)
    files = {"evidence/COPPER-WITNESS.JSON": b'{"TEST_ONLY":"unqualified attachment"}\n'}
    code = "COPPER_WITNESS_NOT_COMPARABLE"
    if location.endswith("-analysis"):
        source = before if location == "before-analysis" else after
        bad = replace(source, analysis=_republish(source.analysis, f.root / location, files=files))
        with pytest.raises(ContractError, match=code):
            f.key(bad, baseline=f.base if location == "after-analysis" else None)
        if location == "before-analysis":
            before = bad
        else:
            after = bad
    a = f.role("before-role", before, key)
    b = f.role("after-role", after, key)
    plan = f.plan(before, key)
    if location == "before-role":
        a = replace(a, role=_republish(a.role, f.root / "new-before-role", files=files))
    elif location == "after-role":
        b = replace(b, role=_republish(b.role, f.root / "new-after-role", files=files))
    elif location == "prediction":
        plan = _republish(plan, f.root / "new-plan", files=files)
    diff = reconcile(a, plan, b, normalize=f.normalize_synthetic_test_double)
    _assert_refused(diff, code, f"{path}/copper-witness")


def test_unrelated_comparison_role_files_remain_compatible(synthetic_k04):
    f = synthetic_k04
    before, after, key = _sources(f)
    a = f.role("before-role", before, key)
    b = f.role("after-role", after, key)
    b = replace(b, role=_republish(b.role, f.root / "new-after-role", files={
        "analysis-artifacts.json": b'{}\n',
        "metadata/copper-witness.json.note": b'Test-only unrelated metadata\n',
    }))
    diff = reconcile(a, f.plan(before, key), b, normalize=f.normalize_synthetic_test_double)
    assert diff.status == DiffStatus.COMPARABLE
    assert diff.predicted_improvement_frac == diff.actual_improvement_frac == 1
