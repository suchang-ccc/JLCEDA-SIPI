"""K05 product-command evidence and synthetic-only reconciliation wiring."""

import csv
from dataclasses import dataclass, replace
from hashlib import sha256
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path

import pytest

from jlceda_sipi import channel, report
from jlceda_sipi.cli import main
from jlceda_sipi.contracts import (
    CandidateStatus, ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics, Diff, DiffStatus, FrequencySweep,
    Limits, Polygon, RawBoard, Response, RunRef, RunStatus, SectionResult, SegmentMatch, Setup, Snapshot, Stage,
    WorstPoint, copper, dumps, loads,
)
from jlceda_sipi.pipeline import analysis, decisions
from jlceda_sipi.report import render
from jlceda_sipi.storage import LoadedRun, RunWriter, StorageError, comparison_key, load_run


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
SNAPSHOT = EXAMPLES / "design/neck.snapshot.json"
SETUP = EXAMPLES / "contracts/setup.v1.json"
LIMITS = EXAMPLES / "contracts/limits.v1.json"
WITNESS = EXAMPLES / "contracts/synthetic-copper-witness.v1.json"
WITNESS_RAW = EXAMPLES / "contracts/synthetic-copper-witness.raw-board.v1.json"
needs_geometry = pytest.mark.skipif(find_spec("shapely") is None, reason="requires the geometry extra")


def _file(path, value):
    path.write_bytes(dumps(value).encode("utf-8"))
    return path


def _command(capsys, *args):
    code = main(list(map(str, args)))
    streams = capsys.readouterr()
    assert bool(streams.err) == bool(code)
    return code, json.loads(streams.out)


def _optimize(capsys, before, limits, out, *extra):
    return _command(capsys, "optimize", "--run", before.directory, "--limits", limits, "--out", out, *extra)


def _compare(capsys, before, plan, after, out, *extra):
    return _command(capsys, "compare", "--base", before.directory, "--plan", plan.directory,
                    "--actual", after.directory, "--out", out, *extra)


def _report(capsys, source, out, *extra):
    return _command(capsys, "report", "--run", source.directory, "--out", out, *extra)


def _codes(summary):
    return {item["code"] for item in summary["diagnostics"]["items"]}


def _never(*args, **kwargs):
    pytest.fail("An unverified input reached a later stage")


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    root = tmp_path_factory.mktemp("synthetic-baseline")
    setup = replace(loads(Setup, SETUP.read_bytes()), frequency=FrequencySweep(0, 3e9, 1e9))
    original = analysis.analyze_run(snapshot=SNAPSHOT, setup=_file(root / "setup.json", setup), out=root / "analyzed")
    assert original.exit_code == 0, original.diagnostics
    return load_run(original.run.directory)


def _indexed(run):
    return {
        row["segment_id"]: loads(SectionResult, run.read_bytes(row["section_path"]))
        for row in json.loads(run.read_bytes("section-index.json"))["segments"]
    }


@pytest.fixture(scope="module")
def plan(tmp_path_factory, baseline):
    out = tmp_path_factory.mktemp("synthetic-plan") / "optimization"
    result = decisions.optimize_run(run=baseline.directory, limits=LIMITS, out=out)
    assert result.exit_code == 0 and result.business_status == "CHANGE", result.diagnostics
    return load_run(out)


def test_change_uses_selected_path_and_preserves_original_bytes(tmp_path, capsys, baseline):
    limits_bytes = LIMITS.read_bytes() + b"\n\n"
    limits = tmp_path / "limits.json"
    limits.write_bytes(limits_bytes)
    out = tmp_path / "optimized"
    code, summary = _optimize(capsys, baseline, limits, out)
    run = load_run(out)
    assert (code, summary["status"], summary["decision"]) == (0, "COMPLETE", "CHANGE")
    assert summary["manifest_sha256"] == run.manifest_sha256
    assert run.run.parents == (baseline.ref,)
    assert load_run(baseline.directory, expected=run.run.parents[0]) == baseline
    assert run.read_bytes("inputs/limits.json") == limits_bytes == limits.read_bytes()
    status = json.loads(run.read_bytes("optimization.json"))
    assert status["path_role"] == "prediction" and status["selected_segment_ids"] == ["neck"]
    assert status["business_artifacts"] == {
        name: sha256(run.read_bytes(name)).hexdigest()
        for name in ("inputs/limits.json", "limits.json", "candidates.json")
    }
    decision = loads(Decision, run.read_bytes("candidates.json"))
    assert decision == run.run.decision and len(decision.candidates) == 9
    preferred = decision.candidates[decision.preferred_index]
    assert preferred.status == CandidateStatus.FEASIBLE
    original = loads(Snapshot, baseline.read_bytes("snapshot.json"))
    predicted = loads(Snapshot, run.read_bytes("snapshot.json"))
    assert (preferred.width_nm, preferred.gap_nm) == (127000, 127000)
    assert predicted == replace(original, segments=(
        original.segments[0], replace(original.segments[1], width_m=127e-6, gap_m=127e-6), original.segments[2],
    ))
    assert status["baseline"]["worst_point"]["segment_id"] == "neck"
    assert status["baseline"]["worst_point"]["deviation_rel"] == baseline.run.worst_point.deviation_rel
    assert run.run.worst_point.deviation_rel == preferred.score.worst_impedance_rel_error
    sections = _indexed(run)
    assert tuple(sections) == ("in", "neck", "out")
    assert sections["in"] == sections["neck"] == sections["out"]
    setup = loads(Setup, run.read_bytes("setup.json"))
    response = loads(Response, run.read_bytes("response.json"))
    assert channel.evaluate(predicted, sections, setup) == response
    assert response != loads(Response, baseline.read_bytes("response.json"))
    sdd = list(csv.DictReader(StringIO(run.read_bytes("sdd.csv").decode())))
    assert [complex(float(row["sdd11_re"]), float(row["sdd11_im"])) for row in sdd] == list(response.frequency.sdd11)
    assert run.read_bytes("tdr.csv").startswith(b"time_s,rho,impedance_ohm\n")
    assert run.read_bytes("eye.csv").startswith(b"ui_index,phase_s,differential_v\n")

    package = tmp_path / "report"
    code, summary = _report(capsys, run, package)
    assert code == 0 and summary["status"] == "COMPLETE"
    rendered = load_run(package)
    assert rendered.run.parents == (run.ref,)
    html = rendered.read_bytes("report.html").decode()
    assert "<html lang=\"zh-CN\">" in html and "首选方案的计算预测" in html
    assert "建议修改" in html and run.manifest_sha256 in html
    assert "原版最坏区段 neck" in html and "线宽 0.085 → 0.127 mm" in html
    assert not (out / "report.html").exists()
    assert load_run(out, expected=run.ref) == run


@pytest.mark.parametrize(("changes", "status", "code"), [
    ({"max_impedance_rel_error": 0.20}, "KEEP", 0),
    ({"max_total_width_nm": 290000}, "INFEASIBLE", 0),
    ({"max_candidates": 8}, "INSUFFICIENT", 2),
    ({"move_centerlines": True, "width_nm": (100000,), "gap_nm": (155000,)}, "INSUFFICIENT", 3),
])
def test_optimize_distinguishes_completed_decisions_and_unknowns(tmp_path, capsys, baseline, changes, status, code):
    original = loads(Limits, LIMITS.read_bytes())
    limits = _file(tmp_path / "limits.json", replace(original, **changes))
    out = tmp_path / "optimization"
    actual_code, summary = _optimize(capsys, baseline, limits, out)
    run = load_run(out, allow_incomplete=True)
    assert (actual_code, summary["decision"]) == (code, status)
    assert run.run.parents == (baseline.ref,)
    assert run.run.decision == loads(Decision, run.read_bytes("candidates.json"))
    assert run.read_bytes("inputs/limits.json") == limits.read_bytes()
    if code == 0:
        assert summary["status"] == "COMPLETE"
        assert run.read_bytes("response.json") == baseline.read_bytes("response.json")
        assert json.loads(run.read_bytes("optimization.json"))["path_role"] == "baseline"
        if status == "KEEP":
            assert not run.run.decision.candidates
        else:
            assert len(run.run.decision.candidates) == 9
            assert all(candidate.status == CandidateStatus.REJECTED for candidate in run.run.decision.candidates)
    else:
        assert summary["status"] == "PARTIAL"
        with pytest.raises(StorageError):
            load_run(out)
        if code == 2:
            assert "CANDIDATE_BUDGET_EXCEEDED" in _codes(summary) and not run.run.decision.candidates
        else:
            assert "SEARCH_HAS_UNKNOWN" in _codes(summary)
            assert [c.status for c in run.run.decision.candidates] == [CandidateStatus.UNKNOWN]

        package = tmp_path / "failure-report"
        report_code, report_summary = _report(capsys, run, package)
        assert (report_code, report_summary["status"]) == (3, "PARTIAL")
        wrapper = load_run(package, allow_incomplete=True)
        assert wrapper.run.parents == ()
        frozen = load_run(package / "evidence", allow_incomplete=True)
        assert frozen.run == run.run and frozen.manifest_sha256 == run.manifest_sha256
        assert "证据不足" in wrapper.read_bytes("report.html").decode()


def _republish(before, output, *, files=None, omit=(), **changes):
    """Create a new internally checksum-consistent negative or wiring fixture."""
    writer = RunWriter(output)
    files = files or {}
    for artifact in before.run.artifacts:
        name = artifact.path
        if name != "diagnostics.json" and name not in omit and name not in files:
            writer.write_bytes(name, before.read_bytes(name))
    for name, data in files.items():
        writer.write_bytes(name, data)
    return writer.finish(replace(before.run, id="synthetic-test-" + output.name, artifacts=(), **changes))


def _publication_bytes(run):
    paths = {"manifest.json", "run.json", *(artifact.path for artifact in run.run.artifacts)}
    return {name: (run.directory / name).read_bytes() for name in paths}


def test_analysis_report_checks_original_setup_without_replaying_physics_or_parents(
    tmp_path, capsys, baseline, monkeypatch,
):
    monkeypatch.setattr(analysis, "_response", _never)
    monkeypatch.setattr(analysis, "solve", _never)
    monkeypatch.setattr(analysis, "replay_normalization", _never)
    output = tmp_path / "report"
    code, summary = _report(capsys, baseline, output)
    assert (code, summary["status"]) == (0, "COMPLETE")
    wrapped = load_run(output)
    assert wrapped.run.parents == (baseline.ref,)
    assert "运行完成" in wrapped.read_bytes("report.html").decode()
    report_of_report = tmp_path / "report-of-report"
    code, summary = _report(capsys, wrapped, report_of_report)
    assert (code, summary["status"]) == (2, "FAILED") and _codes(summary) == {"REPORT_SOURCE_REQUIRED"}
    assert not any((report_of_report / name).exists() for name in ("report.html", "report.json", "evidence"))

    # Both setups are valid v1 and this is a freshly published K03 manifest.
    # Changing only the display setup cannot be allowed to relabel old curves.
    original_setup = loads(Setup, baseline.read_bytes("inputs/setup.json"))
    substituted = replace(original_setup, load_ohm=75)
    stale = _republish(baseline, tmp_path / "stale-analysis",
                       files={"setup.json": dumps(substituted).encode()})
    assert load_run(stale.directory, expected=stale.ref) == stale
    refused = tmp_path / "report-refused"
    code, summary = _report(capsys, stale, refused)
    assert (code, summary["status"]) == (3, "FAILED")
    assert "ANALYSIS_INPUT_MISMATCH" in _codes(summary)
    assert not (refused / "report.html").exists()


@pytest.mark.parametrize(("omit", "extra", "change_setup"), [
    (("analysis.json",), None, True),
    (("analysis.json",), None, False),
    (("conditions.json",), None, False),
    (("analysis.json", "conditions.json"), None, False),
    (("analysis.json",), "optimization.json", False),
    ((), "comparison.json", False),
    ((), "capture.json", False),
])
def test_report_requires_one_complete_product_source(tmp_path, capsys, baseline, omit, extra, change_setup):
    source = baseline
    changes = {}
    if change_setup:
        original = replace(loads(Setup, baseline.read_bytes("setup.json")), load_ohm=125)
        observed = analysis.analyze_run(snapshot=SNAPSHOT, setup=_file(tmp_path / "load-125.json", original),
                                        out=tmp_path / "analysis-125")
        assert observed.exit_code == 0, observed.diagnostics
        source = observed.run
        changes["setup.json"] = dumps(replace(original, load_ohm=75)).encode()
    if extra is not None:
        changes[extra] = b'{"version":"1.0"}'
    inconsistent = _republish(source, tmp_path / "reissued", files=changes, omit=omit)
    assert load_run(inconsistent.directory, expected=inconsistent.ref) == inconsistent
    output = tmp_path / "refused-report"
    code, summary = _report(capsys, inconsistent, output)
    assert (code, summary["status"]) == (3, "FAILED")
    assert "REPORT_EVIDENCE_MISMATCH" in _codes(summary)
    assert not (output / "report.html").exists()


def test_published_failed_analysis_can_show_diagnostics_but_stays_failed(tmp_path, capsys):
    result = analysis.analyze_run(snapshot=tmp_path / "missing.snapshot.json", setup=SETUP, out=tmp_path / "failed")
    assert result.exit_code == 3 and result.run.run.status == RunStatus.FAILED
    output = tmp_path / "failure-report"
    code, summary = _report(capsys, result.run, output)
    assert (code, summary["status"]) == (3, "FAILED")
    report = load_run(output, allow_incomplete=True)
    assert report.run.parents == ()
    assert "INPUT_IO" in report.read_bytes("report.html").decode()
    assert load_run(output / "evidence", allow_incomplete=True).manifest_sha256 == result.run.manifest_sha256


@pytest.mark.parametrize(("status", "path", "code", "reason"), [
    (RunStatus.FAILED, "report.json", 2, "REPORT_SOURCE_REQUIRED"),
    (RunStatus.FAILED, "REPORT.JSON", 3, "REPORT_EVIDENCE_MISMATCH"),
    (RunStatus.PARTIAL, "evidence/old/Report.Json", 3, "REPORT_EVIDENCE_MISMATCH"),
    (RunStatus.FAILED, "report.html", 3, "REPORT_EVIDENCE_MISMATCH"),
    (RunStatus.PARTIAL, "roles/after/Archive.HTML", 3, "REPORT_EVIDENCE_MISMATCH"),
    (RunStatus.PARTIAL, "notes/result.HtM", 3, "REPORT_EVIDENCE_MISMATCH"),
])
def test_report_refuses_previous_report_artifacts_in_resealed_failure(
    tmp_path, capsys, monkeypatch, status, path, code, reason,
):
    failed = analysis.analyze_run(snapshot=tmp_path / "missing.snapshot.json", setup=SETUP, out=tmp_path / "failed")
    stale = b'{"source_status":"COMPLETE"}' if path.casefold().endswith(".json") else b"<html>Old success</html>"
    repackaged = _republish(failed.run, tmp_path / "with-previous-report", status=status,
                           files={path: stale, "copper-witness.json": WITNESS.read_bytes()})
    assert load_run(repackaged.directory, allow_incomplete=True) == repackaged
    original = _publication_bytes(repackaged)
    monkeypatch.setattr(report, "render", _never)
    output = tmp_path / "no-report"
    actual_code, summary = _report(capsys, repackaged, output)
    assert (actual_code, summary["status"]) == (code, "FAILED") and _codes(summary) == {reason}
    assert not any((output / name).exists() for name in ("report.html", "report.json", "evidence"))
    assert _publication_bytes(repackaged) == original


@pytest.fixture
def blocked_capture_at_d01_test_boundary(tmp_path, capsys, monkeypatch):
    """Use invented saved records and a named D01 substitute; run K04 and D04 unchanged."""
    projection = loads(RawBoard, WITNESS_RAW.read_bytes())
    attachment = copper.loads(WITNESS.read_bytes())
    project = tmp_path / "synthetic-project" / "fixture.eprj3"
    pcb_file = "pcb/witness.epcb2"
    pcb = project.parent / pcb_file
    pcb.parent.mkdir(parents=True)
    project.write_bytes(b"{}")
    records = (
        ({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": "synthetic-pcb-doc"}),
        ({"type": "META", "id": "META"}, {"title": "K05 test project"}),
        ({"type": "POUR", "id": "boundary-a"}, {"layerId": 2, "netName": "GND"}),
    )
    pcb.write_bytes("".join(f"{json.dumps(h)}||{json.dumps(r)}|\n" for h, r in records).encode())

    def with_pad_shape(pad):
        x, y = pad.center
        outline = ((x - 2, y - 2), (x + 2, y - 2), (x + 2, y + 2), (x - 2, y + 2))
        return replace(pad, copper=(Polygon(outline),))

    def projection_test_double(session, selection):
        assert session.session_id == "synthetic-d01-boundary" and selection == projection.selection
        assert session.board.document.uuid == "synthetic-pcb-doc"
        return replace(projection, kind="jlceda-cli", revision=session.board.document.state_sha256,
                       board_id=sha256(b"K05 test board").hexdigest(),
                       pads=tuple(map(with_pad_shape, projection.pads)))

    def witness_projection_test_double(session, selection):
        raw = projection_test_double(session, selection)
        return raw, replace(attachment, kind=raw.kind, board_id=raw.board_id, revision=raw.revision,
                            raw_sha256=copper.raw_sha256(raw), pcb_sha256=sha256(pcb.read_bytes()).hexdigest())

    selection = _file(tmp_path / "selection.json", projection.selection)
    overrides = tmp_path / "overrides.json"
    overrides.write_bytes(b'{"reference_net":"GND","return_margin_m":0,'
                          b'"coat":{"source":"synthetic example","thickness_m":0}}')
    monkeypatch.setattr(analysis, "solve", _never)
    monkeypatch.setattr(analysis, "_response", _never)

    def capture(*, with_witness):
        monkeypatch.setattr(analysis, "read_editor", _never if with_witness else projection_test_double)
        monkeypatch.setattr(analysis, "read_editor_with_copper",
                            witness_projection_test_double if with_witness else _never)
        out = tmp_path / "capture"
        flags = ("--with-copper-witness",) if with_witness else ()
        code, summary = _command(capsys, "capture", "--session", "synthetic-d01-boundary",
                                 "--project", project, "--board-uuid", "synthetic-pcb-doc",
                                 "--board-file", pcb_file, "--selection", selection, "--overrides", overrides,
                                 "--out", out, *flags)
        assert (code, summary["status"]) == (2, "PARTIAL")
        assert any(item["code"] == "UNKNOWN_PLANE" and item["blocking"]
                   for item in summary["diagnostics"]["items"])
        return load_run(out, allow_incomplete=True)

    return capture


@needs_geometry
@pytest.mark.parametrize("with_witness", [False, True], ids=["default", "opt-in"])
def test_capture_failure_report_preserves_exact_opaque_evidence(
    tmp_path, capsys, monkeypatch, blocked_capture_at_d01_test_boundary, with_witness,
):
    capture = blocked_capture_at_d01_test_boundary(with_witness=with_witness)
    names = {artifact.path for artifact in capture.run.artifacts}
    assert ("copper-witness.json" in names) == with_witness
    assert not {"snapshot.json", "response.json", "candidates.json", "diff.json"} & names
    assert not capture.run.parents and capture.run.comparison_key is None
    with pytest.raises(StorageError, match="Incomplete runs"):
        _ = capture.ref
    original = _publication_bytes(capture)

    for name in ("discover", "read_editor", "read_editor_with_copper", "normalize", "replay_normalization"):
        monkeypatch.setattr(analysis, name, _never)
    monkeypatch.setattr(decisions, "search_with_evidence", _never)
    monkeypatch.setattr(copper, "loads", _never)
    refused = tmp_path / "refused-analysis"
    code, summary = _command(capsys, "analyze", "--capture", capture.directory, "--setup", SETUP, "--out", refused)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"INVALID_CAPTURE_PARENT"}

    output = tmp_path / "failure-report"
    code, summary = _report(capsys, capture, output)
    assert (code, summary["status"]) == (3, "PARTIAL")
    wrapper = load_run(output, allow_incomplete=True)
    assert not wrapper.run.parents and wrapper.run.comparison_key is None
    assert wrapper.run.diagnostics == capture.run.diagnostics
    with pytest.raises(StorageError, match="Incomplete runs"):
        _ = wrapper.ref
    frozen = load_run(output / "evidence", allow_incomplete=True)
    assert frozen.run == capture.run and frozen.manifest_sha256 == capture.manifest_sha256
    assert {artifact.path for artifact in wrapper.run.artifacts} == {
        "report.html", "report.json", "diagnostics.json", *(f"evidence/{name}" for name in original),
    }
    for name, data in original.items():
        assert wrapper.read_bytes(f"evidence/{name}") == data == (capture.directory / name).read_bytes()
    assert json.loads(wrapper.read_bytes("report.json")) == {
        "version": "1.0", "source_id": capture.run.id, "source_status": "PARTIAL",
        "source_manifest_sha256": capture.manifest_sha256, "source_evidence_directory": "evidence",
    }
    html = wrapper.read_bytes("report.html").decode()
    assert "证据不足" in html and "UNKNOWN_PLANE" in html
    assert "9007199254740993" not in html and "strokeWidth" not in html and str(capture.directory) not in html

    damaged = "copper-witness.json" if with_witness else "raw.json"
    (capture.directory / damaged).write_bytes(original[damaged] + b"\n")
    rejected = tmp_path / "tampered-report"
    code, summary = _report(capsys, capture, rejected)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"INVALID_INPUT_RUN"}
    assert not any((rejected / name).exists() for name in ("report.html", "report.json", "evidence"))


@needs_geometry
def test_witness_changed_after_rendering_does_not_publish_a_report(
    tmp_path, capsys, monkeypatch, blocked_capture_at_d01_test_boundary,
):
    capture = blocked_capture_at_d01_test_boundary(with_witness=True)
    render_before_change = report.render

    def render_then_change_source_test_double(run):
        html = render_before_change(run)
        (run.directory / "copper-witness.json").write_bytes(run.read_bytes("copper-witness.json") + b"\n")
        return html

    monkeypatch.setattr(report, "render", render_then_change_source_test_double)
    output = tmp_path / "no-stale-report"
    code, summary = _report(capsys, capture, output)
    assert (code, summary["status"]) == (3, "FAILED")
    assert _codes(summary) == {"RUN_ARTIFACT_UNAVAILABLE"}
    assert not any((output / name).exists() for name in ("report.html", "report.json", "evidence/manifest.json"))


@needs_geometry
@pytest.mark.parametrize("conflict", [
    "snapshot.json", "setup.json", "response.json", "sections.json", "record/Sections/prior.JSON",
    "analysis.json", "optimization.json", "diff.json", "record/Roles/before/metadata.json",
    "parent", "comparison-key", "worst-point", "decision", "role-note",
])
def test_witness_failure_refuses_stale_display_or_derived_evidence(
    tmp_path, capsys, monkeypatch, blocked_capture_at_d01_test_boundary, conflict,
):
    capture = blocked_capture_at_d01_test_boundary(with_witness=True)
    files, changes = {}, {}
    if "/" in conflict or "." in conflict:
        files[conflict] = SNAPSHOT.read_bytes() if conflict == "snapshot.json" else b"{}"
    elif conflict == "parent":
        changes["parents"] = (RunRef("prior-analysis-test-double", "1" * 64, "2" * 64),)
    elif conflict == "comparison-key":
        changes["comparison_key"] = "2" * 64
    elif conflict == "worst-point":
        changes["worst_point"] = WorstPoint("neck", ("P2", "N2"), 125, 0.25)
    elif conflict == "decision":
        changes["decision"] = Decision(DecisionStatus.INSUFFICIENT, (), False, diagnostics=capture.run.diagnostics)
    else:
        changes["diagnostics"] = Diagnostics((*capture.run.diagnostics.items, decisions._ACTUAL_PATH_ONLY))

    mixed = _republish(capture, tmp_path / "mixed-failure", files=files, **changes)
    assert load_run(mixed.directory, allow_incomplete=True) == mixed
    original = _publication_bytes(mixed)
    monkeypatch.setattr(copper, "loads", _never)
    monkeypatch.setattr(report, "render", _never)
    output = tmp_path / "refused-report"
    code, summary = _report(capsys, mixed, output)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"REPORT_EVIDENCE_MISMATCH"}
    assert not any((output / name).exists() for name in ("report.html", "report.json", "evidence"))
    assert _publication_bytes(mixed) == original


@needs_geometry
def test_witness_failure_can_preserve_undisplayed_original_bytes(
    tmp_path, capsys, monkeypatch, blocked_capture_at_d01_test_boundary,
):
    capture = blocked_capture_at_d01_test_boundary(with_witness=True)
    name, opaque = "notes/projection.blob", b"\x00opaque-geometry-private-token\xff"
    packed = _republish(capture, tmp_path / "capture-with-opaque-local-attachment", files={name: opaque})
    monkeypatch.setattr(copper, "loads", _never)
    output = tmp_path / "failure-report"
    code, summary = _report(capsys, packed, output)
    assert (code, summary["status"]) == (3, "PARTIAL")
    wrapper = load_run(output, allow_incomplete=True)
    assert not wrapper.run.parents and wrapper.run.comparison_key is None
    embedded = load_run(output / "evidence", allow_incomplete=True)
    assert _publication_bytes(embedded) == _publication_bytes(packed)
    html = wrapper.read_bytes("report.html").decode()
    assert "UNKNOWN_PLANE" in html and "<svg" not in html and "opaque-geometry-private-token" not in html


def test_non_witness_analysis_failure_can_show_its_current_partial_snapshot(tmp_path, capsys, monkeypatch):
    setup = loads(Setup, SETUP.read_bytes())
    changed = replace(setup.selection.pair, p=replace(setup.selection.pair.p, net="wrong-P-test-port"))
    settings = _file(tmp_path / "setup.json", replace(setup, selection=replace(setup.selection, pair=changed)))
    monkeypatch.setattr(analysis, "solve", _never)
    failure = analysis.analyze_run(snapshot=SNAPSHOT, setup=settings, out=tmp_path / "analysis")
    assert (failure.exit_code, failure.run.run.status) == (2, RunStatus.PARTIAL)
    output = tmp_path / "failure-report"
    code, summary = _report(capsys, failure.run, output)
    assert (code, summary["status"]) == (3, "PARTIAL") and _codes(summary) == {"CHANNEL_PORT_MISMATCH"}
    wrapper = load_run(output, allow_incomplete=True)
    html = wrapper.read_bytes("report.html").decode()
    assert "证据不足" in html and "<svg" in html
    assert wrapper.read_bytes("evidence/snapshot.json") == SNAPSHOT.read_bytes()


@pytest.mark.parametrize("role", ["analysis", "plan"])
def test_complete_witness_is_not_accepted_as_analysis_or_plan(tmp_path, capsys, baseline, plan, monkeypatch, role):
    source = baseline if role == "analysis" else plan
    contaminated = _republish(source, tmp_path / "sealed-with-capture-evidence",
                              files={"copper-witness.json": WITNESS.read_bytes()})
    assert load_run(contaminated.directory, expected=contaminated.ref) == contaminated
    monkeypatch.setattr(analysis, "_response", _never)
    monkeypatch.setattr(decisions, "search_with_evidence", _never)
    monkeypatch.setattr(copper, "loads", _never)
    if role == "analysis":
        out = tmp_path / "no-new-plan"
        code, summary = _optimize(capsys, contaminated, LIMITS, out)
        assert (code, summary["status"], summary["decision"]) == (2, "FAILED", None)
        assert _codes(summary) == {"K04_ANALYSIS_REQUIRED"} and not (out / "candidates.json").exists()
    out = tmp_path / "no-complete-report"
    code, summary = _report(capsys, contaminated, out)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"REPORT_EVIDENCE_MISMATCH"}
    assert not any((out / name).exists() for name in ("report.html", "report.json", "evidence"))


@pytest.mark.parametrize(("kind", "reason"), [
    ("setup", "ANALYSIS_INPUT_MISMATCH"),
    ("conditions", "ANALYSIS_CONDITIONS_MISMATCH"),
    ("response", "ANALYSIS_RESPONSE_MISMATCH"),
    ("snapshot", "ANALYSIS_INPUT_MISMATCH"),
    ("csv", "CURVE_CSV_MISMATCH"),
])
def test_manifest_valid_but_inconsistent_analysis_cannot_enter_search(tmp_path, capsys, baseline, monkeypatch, kind, reason):
    monkeypatch.setattr(decisions, "search_with_evidence", _never)
    if kind == "setup":
        setup = loads(Setup, baseline.read_bytes("setup.json"))
        name, data = "inputs/setup.json", dumps(replace(setup, load_ohm=123)).encode()
    elif kind == "conditions":
        changed = json.loads(baseline.read_bytes("conditions.json"))
        changed["algorithms"]["channel"] = "inconsistent-test-double"
        name, data = "conditions.json", json.dumps(changed).encode()
    elif kind == "response":
        response = loads(Response, baseline.read_bytes("response.json"))
        changed = replace(response.eye, height_v=response.eye.height_v + 0.25)
        name, data = "response.json", dumps(replace(response, eye=changed)).encode()
    elif kind == "csv":
        name, data = "eye.csv", baseline.read_bytes("eye.csv") + b"\n"
    else:
        name, data = "inputs/snapshot.json", baseline.read_bytes("snapshot.json") + b"\n"
    stale = _republish(baseline, tmp_path / "negative", files={name: data})
    assert load_run(stale.directory, expected=stale.ref) == stale
    code, summary = _optimize(capsys, stale, LIMITS, tmp_path / "refused")
    assert (code, summary["status"], summary["decision"]) == (3, "FAILED", None)
    assert reason in _codes(summary)


@pytest.mark.parametrize(("kind", "reason"), [
    ("limits", "PLAN_INPUT_MISMATCH"), ("decision", "PLAN_INPUT_MISMATCH"),
    ("response", "REPORT_EVIDENCE_MISMATCH"), ("mixed-role", "REPORT_EVIDENCE_MISMATCH"),
    ("missing-marker", "REPORT_EVIDENCE_MISMATCH"),
    ("business-bytes", "REPORT_EVIDENCE_MISMATCH"), ("missing-note", "REPORT_EVIDENCE_MISMATCH"),
    ("replaced-note", "REPORT_EVIDENCE_MISMATCH"), ("conflicting-note", "REPORT_EVIDENCE_MISMATCH"),
])
def test_report_refuses_mixed_optimization_evidence_without_recomputation(
    tmp_path, capsys, baseline, plan, monkeypatch, kind, reason,
):
    monkeypatch.setattr(analysis, "_response", _never)
    omit = ()
    metadata = {}
    if kind == "limits":
        restrictions = loads(Limits, plan.read_bytes("limits.json"))
        changes = {"limits.json": dumps(replace(restrictions, target_ohm=111)).encode()}
    elif kind == "decision":
        recorded = plan.run.decision
        note = Diagnostic(Stage.OPTIMIZE, "SYNTHETIC_CONFLICT", "", "Test double", blocking=False)
        changes = {"candidates.json": dumps(replace(recorded, diagnostics=Diagnostics((note,)))).encode()}
    elif kind == "mixed-role":
        changes = {"diff.json": b"{}"}
    elif kind == "missing-marker":
        changes, omit = {}, ("optimization.json",)
    elif kind == "business-bytes":
        changes = {"inputs/limits.json": plan.read_bytes("inputs/limits.json") + b"\n"}
    elif kind.endswith("-note"):
        changes = {}
        metadata["diagnostics"] = _alter_role_diagnostics(plan, "PREDICTION_ONLY", kind)
    else:
        changes = {"response.json": baseline.read_bytes("response.json")}
    mixed = _republish(plan, tmp_path / "wrong-view", files=changes, omit=omit, **metadata)
    output = tmp_path / "report-refused"
    code, summary = _report(capsys, mixed, output)
    assert (code, summary["status"]) == (3, "FAILED")
    assert reason in _codes(summary)
    assert not (output / "report.html").exists()


def _alter_role_diagnostics(run, code, alteration):
    note, = (item for item in run.run.diagnostics.items if item.code == code)
    remaining = tuple(item for item in run.run.diagnostics.items if item != note)
    if alteration == "replaced-note":
        remaining += (replace(note, message="This induced wrong role label is not the standard statement"),)
    elif alteration == "conflicting-note":
        remaining += (
            note,
            Diagnostic(Stage.COMPARE, "ACTUAL_PATH_ONLY", "/comparison.json/path_role",
                       "Conflicting provenance test injection", blocking=False),
        )
    return Diagnostics(remaining)


def test_interruption_half_written_tampered_and_output_protection(tmp_path, capsys, baseline, monkeypatch):
    output = tmp_path / "interrupted"

    def interrupted_search(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(decisions, "search_with_evidence", interrupted_search)
    code, summary = _optimize(capsys, baseline, LIMITS, output)
    assert (code, summary["manifest_sha256"]) == (3, None) and "INTERRUPTED" in _codes(summary)
    assert not (output / "manifest.json").exists()
    code, summary = _optimize(capsys, baseline, LIMITS, output)
    assert code == 2 and "OUTPUT_EXISTS" in _codes(summary)
    with pytest.raises(StorageError):
        load_run(output, allow_incomplete=True)
    code, summary = _report(capsys, LoadedRun(output, baseline.run, baseline.manifest_sha256), tmp_path / "no-preview")
    assert code == 3 and not (tmp_path / "no-preview/report.html").exists()

    for target, flags in (
        (baseline.directory / "embedded", ()),
        (tmp_path / "source" / "inside", ("--source-root", tmp_path / "source")),
    ):
        code, summary = _optimize(capsys, baseline, LIMITS, target, *flags)
        assert code == 2 and "UNSAFE_OUTPUT" in _codes(summary)
        assert not target.exists()
    assert load_run(baseline.directory, expected=baseline.ref) == baseline

    altered = _republish(baseline, tmp_path / "tampered")
    (altered.directory / "sdd.csv").write_bytes(b"modified after publication")
    code, summary = _optimize(capsys, altered, LIMITS, tmp_path / "tamper-refused")
    assert code == 3 and "INVALID_INPUT_RUN" in _codes(summary)
    code, summary = _report(capsys, altered, tmp_path / "tamper-report")
    assert code == 3 and not (tmp_path / "tamper-report/report.html").exists()


def test_compare_never_treats_an_offline_analysis_as_actual(tmp_path, capsys, baseline, plan, monkeypatch):
    monkeypatch.setattr(decisions, "_r01", _never)
    code, summary = _compare(capsys, baseline, plan, baseline, tmp_path / "no-observation")
    assert (code, summary["status"], summary["diff"]) == (4, "FAILED", "INCOMPARABLE")
    assert "LIVE_CAPTURE_REQUIRED" in _codes(summary)
    assert not (tmp_path / "no-observation/diff.json").exists()


def _synthetic_capture_chain(tmp_path, name, evidence):
    # A deliberately ineligible capture stand-in for wiring, not a RawBoard or
    # live capture marker. Production R01 must reject it, not grant provenance.
    writer = RunWriter(tmp_path / f"{name}-capture-double")
    writer.write_json("inputs/synthetic.json", {"mode": "explicit-synthetic-test-double"})
    writer.write_bytes("snapshot.json", evidence.read_bytes("snapshot.json"))
    capture = writer.finish(replace(
        evidence.run, id=f"synthetic-capture-double-{name}", artifacts=(), worst_point=None,
        adapter_version="synthetic-adapter-test-double", diagnostics=Diagnostics(),
    ))
    marker = json.loads(evidence.read_bytes("analysis.json"))
    marker["mode"] = "capture-parent"
    computed = _republish(
        evidence, tmp_path / f"{name}-analysis-double", files={"analysis.json": json.dumps(marker).encode()},
        omit=("inputs/snapshot.json",), adapter_version=capture.run.adapter_version, parents=(capture.ref,),
    )
    return computed, capture


@dataclass(frozen=True)
class SyntheticAnalysisEvidenceTestDouble:
    role: LoadedRun
    analysis: LoadedRun
    capture: LoadedRun


class SyntheticReconciliationTestDouble:
    AnalysisEvidence = SyntheticAnalysisEvidenceTestDouble

    def __init__(self, status, *, matches=None):
        self.status = status
        self.key = comparison_key({"synthetic-test-double": "no capture provenance"})
        self.calls = []
        self.matches = matches

    def comparison_key(self, computed, capture, limits, *, normalize, baseline=None):
        assert normalize is analysis.replay_normalization
        assert computed.run.parents == (capture.ref,)
        assert "inputs/synthetic.json" in {artifact.path for artifact in capture.run.artifacts}
        self.calls.append(("key", computed.ref))
        if baseline is not None and self.status == DiffStatus.INCOMPARABLE:
            raise ContractError(Diagnostics((Diagnostic(Stage.COMPARE, "SYNTHETIC_UNALIGNED", "", "Test double"),)))
        return self.key

    def reconcile(self, before, prediction, actual, *, normalize):
        assert normalize is analysis.replay_normalization
        assert before.role.run.parents == (before.analysis.ref,)
        assert actual.role.run.parents == (actual.analysis.ref,)
        assert prediction.run.parents == (before.analysis.ref,)
        assert before.role.ref.comparison_key == prediction.ref.comparison_key == self.key
        self.calls.append(("reconcile", actual.analysis.ref))
        refs = before.role.ref, prediction.ref, actual.role.ref
        if self.status == DiffStatus.INCOMPARABLE:
            assert actual.role.ref.comparison_key == actual.analysis.ref.comparison_key != self.key
            reason = Diagnostic(Stage.COMPARE, "SYNTHETIC_UNALIGNED", "/after", "Induced mismatch test double")
            return Diff(self.status, *refs, (), diagnostics=Diagnostics((reason,)))
        assert actual.role.ref.comparison_key == self.key
        d0, want, found = (run.run.worst_point.deviation_rel for run in (before.analysis, prediction, actual.analysis))
        snapshots = tuple(loads(Snapshot, run.read_bytes("snapshot.json"))
                          for run in (before.analysis, prediction, actual.analysis))
        original, planned, observed = (snap.segments for snap in snapshots)
        matches = self.matches or tuple(SegmentMatch((a.id,), (b.id,)) for a, b in zip(original, observed, strict=True))
        notes = ()
        if self.status == DiffStatus.PLAN_MISMATCH:
            position = next(i for i, seg in enumerate(observed) if seg.id in ("neck", "neck-head"))
            read = observed[position]
            expected = next(seg for seg in planned if seg.id == "neck")
            assert read.width_m != expected.width_m
            mismatch = Diagnostic(
                Stage.COMPARE, "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN", f"/after/segments/{position}/width_mm",
                "Induced wrong width in the synthetic comparison wiring", blocking=False,
                primitive_ids=tuple(dict.fromkeys(expected.p.ids + expected.n.ids + read.p.ids + read.n.ids)),
            )
            # Exercise the writer's ordered deduplication without changing
            # the archived Diff.
            notes = (mismatch, mismatch)
        return Diff(self.status, *refs, matches, d0, want, found, (d0 - want) / d0, (d0 - found) / d0,
                    diagnostics=Diagnostics(notes))


def _synthetic_comparison_chain(tmp_path, baseline, plan, *, different_observation=None):
    before, capture = _synthetic_capture_chain(tmp_path, "original", baseline)
    # Distinct but still explicitly synthetic; no claims about an editor or board.
    actual, actual_capture = _synthetic_capture_chain(tmp_path, "modified", different_observation or baseline)
    key = comparison_key({"synthetic-test-double": "no capture provenance"})
    marker = json.loads(plan.read_bytes("optimization.json"))
    marker["input_mode"] = "capture-parent"  # Wiring only; synthetic snapshot and missing live evidence remain ineligible.
    prediction = _republish(plan, tmp_path / "prediction-double", parents=(before.ref,),
                            files={"optimization.json": json.dumps(marker).encode()},
                            adapter_version=capture.run.adapter_version, comparison_key=key)
    return before, capture, prediction, actual, actual_capture


@pytest.fixture
def synthetic_comparison_chain(tmp_path, baseline, plan):
    return _synthetic_comparison_chain(tmp_path, baseline, plan)


@pytest.mark.parametrize("case", [
    "offline-mode", "wrong-role", "stale-display", "business-bytes", "missing-note", "replaced-note",
    "conflicting-note", "copper-witness",
])
def test_compare_refuses_republished_plan_with_conflicting_role_or_evidence(
    tmp_path, capsys, synthetic_comparison_chain, monkeypatch, case,
):
    before, capture, prediction, actual, actual_capture = synthetic_comparison_chain
    marker = json.loads(prediction.read_bytes("optimization.json"))
    changes, metadata = {}, {}
    if case == "offline-mode":
        marker["input_mode"] = "snapshot"
        metadata["adapter_version"] = None
    elif case == "wrong-role":
        marker["path_role"] = "actual"
    elif case == "stale-display":
        marker["display_artifacts"]["response.json"] = "0" * 64
    elif case == "business-bytes":
        changes["inputs/limits.json"] = prediction.read_bytes("inputs/limits.json") + b"\n"
    elif case == "copper-witness":
        changes["copper-witness.json"] = WITNESS.read_bytes()
    else:
        metadata["diagnostics"] = _alter_role_diagnostics(prediction, "PREDICTION_ONLY", case)
    changes["optimization.json"] = json.dumps(marker).encode()
    invalid = _republish(prediction, tmp_path / "republished-plan", files=changes, **metadata)
    assert load_run(invalid.directory, expected=invalid.ref) == invalid
    monkeypatch.setattr(decisions, "_r01", _never)
    output = tmp_path / "inconsistent-plan"
    code, summary = _compare(capsys, before, invalid, actual, output,
                             "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert (code, summary["status"], summary["diff"]) == (4, "FAILED", "INCOMPARABLE")
    assert "PLAN_EVIDENCE_MISMATCH" in _codes(summary)
    assert not (output / "diff.json").exists()


@pytest.mark.parametrize("role", ["optimize", "base", "actual"])
def test_explicit_capture_parent_cannot_carry_witness_even_if_resealed(
    tmp_path, capsys, synthetic_comparison_chain, monkeypatch, role,
):
    before, capture, prediction, actual, actual_capture = synthetic_comparison_chain
    observed = actual_capture if role == "actual" else capture
    contaminated = _republish(observed, tmp_path / "resealed-capture",
                              files={"copper-witness.json": WITNESS.read_bytes()})
    assert load_run(contaminated.directory, expected=contaminated.ref) == contaminated
    monkeypatch.setattr(decisions, "_r01", _never)
    out = tmp_path / "no-new-result"
    if role == "actual":
        actual = _republish(actual, tmp_path / "actual-bound-to-resealed", parents=(contaminated.ref,))
        actual_capture = contaminated
    else:
        before = _republish(before, tmp_path / "base-bound-to-resealed", parents=(contaminated.ref,))
        capture = contaminated
        prediction = _republish(prediction, tmp_path / "plan-with-resealed-base", parents=(before.ref,))
    if role == "optimize":
        code, summary = _optimize(capsys, before, LIMITS, out, "--capture", capture.directory)
    else:
        code, summary = _compare(capsys, before, prediction, actual, out,
                                 "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert (code, summary["status"]) == (3, "FAILED")
    assert _codes(summary) == {"INVALID_CAPTURE_PARENT"}
    assert summary["diagnostics"]["items"][0]["path"] == ("/capture" if role == "optimize" else f"/{role}-capture")
    assert not any((out / name).exists() for name in ("candidates.json", "diff.json", "roles"))


def _split_fixture_segment(segment):
    p_mid, n_mid = ((leg.start_m[0] + (leg.end_m[0] - leg.start_m[0]) / 2, leg.start_m[1])
                    for leg in (segment.p, segment.n))
    return (
        replace(segment, id=segment.id + "-head", p=replace(segment.p, end_m=p_mid),
                n=replace(segment.n, end_m=n_mid)),
        replace(segment, id=segment.id + "-tail", p=replace(segment.p, start_m=p_mid),
                n=replace(segment.n, start_m=n_mid)),
    )


@pytest.fixture(scope="module")
def report_structure_comparison_test_double(tmp_path_factory):
    """Produce archived roles with one real geometric split and merge on invented data."""
    root = tmp_path_factory.mktemp("synthetic-comparison-report")
    setup = replace(loads(Setup, SETUP.read_bytes()), frequency=FrequencySweep(0, 3e9, 1e9))
    setup_path = _file(root / "setup.json", setup)
    alternate_setup = json.loads(setup_path.read_bytes())
    alternate_setup["reference_ohm"] = int(setup.reference_ohm)
    alternate_setup["frequency"]["start_hz"] = -0.0
    alternate_path = root / "alternate-setup.json"
    alternate_path.write_bytes(json.dumps(alternate_setup, sort_keys=True, separators=(",", ":")).encode())
    explicit_mesh = EXAMPLES / "contracts/mesh-policy.v1.json"  # Equivalent to K04's in-code default.
    snapshot = loads(Snapshot, SNAPSHOT.read_bytes())

    def split_test_snapshot(label, split_index, *, setup_file, mesh_file=None):
        # The live-shaped metadata exercises reporting only; these are
        # offline calculations with an explicitly fake capture and R01.
        head, tail = _split_fixture_segment(snapshot.segments[split_index])
        supplied = replace(snapshot, source=replace(
            snapshot.source, kind="jlceda-cli", revision=label + "-test-double",
            editor_version="synthetic-report-structure-test-double", input_sha256=sha256(label.encode()).hexdigest(),
        ), segments=(*snapshot.segments[:split_index], head, tail, *snapshot.segments[split_index + 1:]))
        result = analysis.analyze_run(snapshot=_file(root / f"{label}.json", supplied), setup=setup_file,
                                      mesh=mesh_file, out=root / label)
        assert result.exit_code == 0, result.diagnostics
        return result.run

    original = split_test_snapshot("original", 2, setup_file=setup_path)
    observed = split_test_snapshot("observed", 1, setup_file=alternate_path, mesh_file=explicit_mesh)
    assert original.read_bytes("inputs/setup.json") != observed.read_bytes("inputs/setup.json")
    original_setup, observed_setup = (item.read_bytes("setup.json") for item in (original, observed))
    assert original_setup.replace(b'"start_hz": 0.0', b'"start_hz": -0.0') == observed_setup != original_setup
    assert original.read_bytes("mesh.json") != observed.read_bytes("mesh.json")
    optimization = decisions.optimize_run(run=original.directory, limits=LIMITS, out=root / "optimization")
    assert optimization.exit_code == 0 and optimization.business_status == "CHANGE", optimization.diagnostics
    before, capture, prediction, actual, actual_capture = _synthetic_comparison_chain(
        root, original, optimization.run, different_observation=observed,
    )
    double = SyntheticReconciliationTestDouble(DiffStatus.PLAN_MISMATCH, matches=(
        SegmentMatch(("in",), ("in",)),
        SegmentMatch(("neck",), ("neck-head", "neck-tail")),
        SegmentMatch(("out-head", "out-tail"), ("out",)),
    ))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(decisions, "_r01", lambda: double)
        result = decisions.compare_run(base=before.directory, plan=prediction.directory, actual=actual.directory,
                                       base_capture=capture.directory, actual_capture=actual_capture.directory,
                                       out=root / "comparison")
    assert (result.exit_code, result.run.run.status) == (0, RunStatus.COMPLETE), result.diagnostics
    return result.run


def _reseal_diff(source, diff, target, *, files=None, **changes):
    diff_bytes = dumps(diff).encode()
    marker = json.loads(source.read_bytes("comparison.json"))
    marker["business_artifacts"]["diff.json"] = sha256(diff_bytes).hexdigest()
    updated = {**(files or {}), "diff.json": diff_bytes, "comparison.json": json.dumps(marker).encode()}
    altered = _republish(source, target, files=updated, **changes)
    assert load_run(altered.directory, expected=altered.ref) == altered
    return altered


@pytest.mark.parametrize("placement", ["top-level", "nested-role-case-variant"])
def test_complete_comparison_report_rejects_witness_role_contamination(
    tmp_path, capsys, report_structure_comparison_test_double, monkeypatch, placement,
):
    source = report_structure_comparison_test_double
    monkeypatch.setattr(report, "render", _never)
    if placement == "top-level":
        altered = _republish(source, tmp_path / "sealed-with-witness",
                             files={"copper-witness.json": WITNESS.read_bytes()})
    else:
        # Re-seal the nested actual role as well as the outer comparison so
        # neither K03 identity check can explain the expected refusal.
        diff = loads(Diff, source.read_bytes("diff.json"))
        after = load_run(source.directory / "roles/after", expected=diff.after)
        altered_role = _republish(after, tmp_path / "sealed-comparison-role",
                                  files={"COPPER-WITNESS.JSON": WITNESS.read_bytes()})
        assert load_run(altered_role.directory, expected=altered_role.ref) == altered_role
        diff = replace(diff, after=altered_role.ref)
        diff_bytes = dumps(diff).encode()
        marker = json.loads(source.read_bytes("comparison.json"))
        marker["business_artifacts"]["diff.json"] = sha256(diff_bytes).hexdigest()
        files = {f"roles/after/{name}": data for name, data in _publication_bytes(altered_role).items()}
        files.update({"diff.json": diff_bytes, "comparison.json": json.dumps(marker).encode()})
        altered = _republish(source, tmp_path / "sealed-with-witness", files=files,
                             parents=(diff.before, diff.prediction, diff.after))
        assert load_run(altered.directory / "roles/after", expected=diff.after).run == altered_role.run
    assert load_run(altered.directory, expected=altered.ref) == altered
    refused = tmp_path / "no-comparison-report"
    code, summary = _report(capsys, altered, refused)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"REPORT_EVIDENCE_MISMATCH"}
    assert not any((refused / name).exists() for name in ("report.html", "report.json", "evidence"))


@pytest.mark.parametrize(("change", "field"), [
    ("status", "/diff.json/diagnostics"),
    ("drop-diff-diagnostics", "/diff.json"),
    ("drop-all-mismatch-evidence", "/diff.json/diagnostics"),
    ("mislocated-diagnostic", "/diff.json/diagnostics"),
    ("drop-match", "/diff.json/matches"),
    ("reverse-split", "/diff.json/matches"),
    ("foreign-id", "/diff.json/matches"),
    ("misplaced-split", "/diff.json/matches"),
])
def test_report_rejects_inconsistent_resealed_comparison(
    tmp_path, capsys, report_structure_comparison_test_double, monkeypatch, change, field,
):
    source = report_structure_comparison_test_double
    diff = loads(Diff, source.read_bytes("diff.json"))
    updates = {}
    if change == "status":
        diff = replace(diff, status=DiffStatus.COMPARABLE)
    elif change == "drop-diff-diagnostics":
        diff = replace(diff, diagnostics=Diagnostics())
    elif change in ("drop-all-mismatch-evidence", "mislocated-diagnostic"):
        notes = () if change == "drop-all-mismatch-evidence" else tuple(
            replace(item, path="/after/segments/99/width_mm") for item in diff.diagnostics.items
        )
        diff = replace(diff, diagnostics=Diagnostics(notes))
        role_note = next(item for item in source.run.diagnostics.items if item.code == "ACTUAL_PATH_ONLY")
        updates["diagnostics"] = Diagnostics(tuple(dict.fromkeys((*notes, role_note))))
    elif change == "drop-match":
        diff = replace(diff, matches=diff.matches[:-1])
    elif change == "reverse-split":
        split = diff.matches[1]
        diff = replace(diff, matches=(diff.matches[0], replace(split, after_ids=split.after_ids[::-1]), diff.matches[2]))
    elif change == "misplaced-split":
        lead, split, merge = diff.matches
        diff = replace(diff, matches=(lead, replace(split, after_ids=split.after_ids[:1]),
                                      replace(merge, after_ids=split.after_ids[1:] + merge.after_ids)))
    else:
        diff = replace(diff, matches=(replace(diff.matches[0], after_ids=("nonexistent",)), *diff.matches[1:]))
    altered = _reseal_diff(source, diff, tmp_path / "altered", **updates)
    monkeypatch.setattr(report, "render", _never)
    rejected = tmp_path / "no-comparison-report"
    code, summary = _report(capsys, altered, rejected)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"REPORT_EVIDENCE_MISMATCH"}
    assert summary["diagnostics"]["items"][0]["path"] == field
    assert not any((rejected / name).exists() for name in ("report.html", "report.json", "evidence"))


@pytest.mark.parametrize("conflict", [
    "stale-snapshot-index", "board", "directed-ports", "stack", "malformed-index-digest", "missing-mesh-index",
    "same-revision", "same-projection", "same-analysis-id",
])
def test_report_rejects_inconsistent_resealed_before_role(
    tmp_path, capsys, report_structure_comparison_test_double, monkeypatch, conflict,
):
    source = report_structure_comparison_test_double
    diff = loads(Diff, source.read_bytes("diff.json"))
    before = load_run(source.directory / "roles/before", expected=diff.before)
    after = load_run(source.directory / "roles/after", expected=diff.after)
    original = loads(Snapshot, before.read_bytes("snapshot.json"))
    actual = loads(Snapshot, after.read_bytes("snapshot.json"))
    indexed = json.loads(before.read_bytes("analysis-artifacts.json"))
    metadata = {}
    if conflict == "stale-snapshot-index":
        original = replace(original, source=replace(original.source, revision="another-synthetic-revision"))
    elif conflict == "board":
        original = replace(original, source=replace(original.source, board_id="another-synthetic-board"))
    elif conflict == "directed-ports":
        pair = replace(original.pair, p=replace(original.pair.p, net="different-synthetic-P"))
        original = replace(original, pair=pair)
        metadata["selection"] = replace(before.run.selection, pair=pair)
    elif conflict == "stack":
        original = replace(original, stack=replace(original.stack, er=original.stack.er + 0.5))
    elif conflict == "malformed-index-digest":
        indexed["setup.json"] = "not-a-sha256"
    elif conflict == "missing-mesh-index":
        del indexed["mesh.json"]
    elif conflict == "same-revision":
        original = replace(original, source=replace(original.source, revision=actual.source.revision))
    elif conflict == "same-projection":
        original = replace(original, source=replace(original.source, input_sha256=actual.source.input_sha256))
    else:
        # Same analysis ID under different K03 manifest bytes is still not an
        # independently identified analysis.
        metadata["parents"] = (replace(before.run.parents[0], id=after.run.parents[0].id),)

    snapshot = dumps(original).encode() if conflict != "same-analysis-id" else before.read_bytes("snapshot.json")
    if conflict != "stale-snapshot-index":
        indexed["snapshot.json"] = sha256(snapshot).hexdigest()
    role = _republish(before, tmp_path / "altered-before-role",
                      files={"snapshot.json": snapshot, "analysis-artifacts.json": json.dumps(indexed).encode()},
                      **metadata)
    diff = replace(diff, before=role.ref)
    files = {f"roles/before/{name}": body for name, body in _publication_bytes(role).items()}
    altered = _reseal_diff(source, diff, tmp_path / "altered", files=files,
                           parents=(diff.before, diff.prediction, diff.after))
    assert load_run(altered.directory / "roles/before", expected=diff.before).run == role.run
    monkeypatch.setattr(report, "render", _never)
    output = tmp_path / "no-comparison-report"
    code, summary = _report(capsys, altered, output)
    assert (code, summary["status"]) == (3, "FAILED") and _codes(summary) == {"REPORT_EVIDENCE_MISMATCH"}
    assert summary["diagnostics"]["items"][0]["path"] == "/roles"
    assert not any((output / name).exists() for name in ("report.html", "report.json", "evidence"))


@pytest.mark.parametrize(("source_ids", "observed_ids", "valid"), [
    (("P2", "N2"), ("read-p", "read-n"), True),
    (("tail-p", "tail-n"), ("read-p", "read-n"), True),
    (("P2", "N2"), ("P2", "read-n"), True),  # P ID retained in the new revision.
    ((), ("read-p", "read-n"), False),
    (("P1", "N1"), ("read-p", "read-n"), False),  # outside the matched group
    (("P2", "tail-n"), ("read-p", "read-n"), False),  # not from one original segment
    (("N2", "P2"), ("read-p", "read-n"), False),
    (("P2", "N2"), ("read-n", "read-p"), False),
    (("P2", "N2", "foreign-p"), ("read-p", "read-n"), False),
])
def test_report_dimension_note_binds_ordered_remapped_primitives(source_ids, observed_ids, valid):
    """Exercise structural signatures only, with a merged pair of invented original segments."""
    snapshot = loads(Snapshot, SNAPSHOT.read_bytes())
    lead, neck, exit_segment = snapshot.segments
    head, tail = _split_fixture_segment(neck)
    tail = replace(tail, p=replace(tail.p, ids=("tail-p",)), n=replace(tail.n, ids=("tail-n",)))
    before = replace(snapshot, segments=(lead, head, tail, exit_segment))
    actual_p = "P2" if "P2" in observed_ids else "read-p"
    actual = replace(neck, id="read-neck", p=replace(neck.p, ids=(actual_p,)), n=replace(neck.n, ids=("read-n",)))
    after = replace(snapshot, segments=(lead, actual, exit_segment))
    matches = (SegmentMatch((lead.id,), (lead.id,)), SegmentMatch((head.id, tail.id), (actual.id,)),
               SegmentMatch((exit_segment.id,), (exit_segment.id,)))
    note = Diagnostic(Stage.COMPARE, "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN", "/after/segments/1/width_mm",
                      "Synthetic note signature", blocking=False,
                      primitive_ids=tuple(dict.fromkeys(source_ids + observed_ids)))
    fixture = loads(Diff, (EXAMPLES / "contracts/diff.incomparable.v1.json").read_bytes())
    comparable = replace(
        fixture, status=DiffStatus.PLAN_MISMATCH, matches=matches, diagnostics=Diagnostics((note,)),
        prediction=replace(fixture.prediction, comparison_key=fixture.before.comparison_key),
        after=replace(fixture.after, comparison_key=fixture.before.comparison_key),
        baseline_worst_rel_error=0, predicted_worst_rel_error=0, actual_worst_rel_error=0,
        improvement_unavailable_reason="Synthetic zero baseline",
    )
    comparable = loads(Diff, dumps(comparable))
    if valid:
        decisions._verify_report_diff(comparable, before, after)
    else:
        with pytest.raises(analysis._Failure) as rejected:
            decisions._verify_report_diff(comparable, before, after)
        assert rejected.value.exit_code == 3
        assert [(d.code, d.path) for d in rejected.value.diagnostics.items] == [
            ("REPORT_EVIDENCE_MISMATCH", "/diff.json/diagnostics"),
        ]


@pytest.mark.parametrize("zero_baseline", [False, True])
def test_report_preserves_checked_splits_merges_and_undefined_zero_baseline_improvement(
    tmp_path, capsys, report_structure_comparison_test_double, monkeypatch, zero_baseline,
):
    source = report_structure_comparison_test_double
    diff = loads(Diff, source.read_bytes("diff.json"))
    if zero_baseline:
        diff = replace(diff, baseline_worst_rel_error=0, predicted_improvement_frac=None, actual_improvement_frac=None,
                       improvement_unavailable_reason="Test-only zero baseline: improvement is undefined.")
        source = _reseal_diff(source, diff, tmp_path / "zero-baseline-test-double")
    assert len(diff.diagnostics.items) == 2 and diff.diagnostics.items[0] == diff.diagnostics.items[1]
    assert len(source.run.diagnostics.items) == 2  # one dimension mismatch plus the role note
    for stage in ("_response", "solve", "normalize", "replay_normalization", "discover"):
        monkeypatch.setattr(analysis, stage, _never)
    monkeypatch.setattr(decisions, "_r01", _never)
    output = tmp_path / "comparison-report"
    code, summary = _report(capsys, source, output)
    assert (code, summary["status"]) == (0, "COMPLETE")
    html = load_run(output).read_bytes("report.html").decode()
    for text in ("实际改版偏离方案", "neck-head", "neck-tail", "out-head", "out-tail"):
        assert text in html
    if zero_baseline:
        assert "Test-only zero baseline: improvement is undefined." in html


@pytest.mark.parametrize(("status", "expected_code"), [(DiffStatus.PLAN_MISMATCH, 0), (DiffStatus.INCOMPARABLE, 4)])
def test_compare_publishes_distinct_roles_and_html(tmp_path, capsys, synthetic_comparison_chain,
                                                monkeypatch, status, expected_code):
    before, capture, prediction, actual, actual_capture = synthetic_comparison_chain
    test_double = SyntheticReconciliationTestDouble(status)
    monkeypatch.setattr(decisions, "_r01", lambda: test_double)
    output = tmp_path / "comparison"
    code, summary = _compare(capsys, before, prediction, actual, output,
                             "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert (code, summary["diff"]) == (expected_code, status)
    assert len(test_double.calls) == 3
    outer = load_run(output, allow_incomplete=True)
    diff = loads(Diff, outer.read_bytes("diff.json"))
    published = json.loads(outer.read_bytes("comparison.json"))
    assert published["business_artifacts"] == {"diff.json": sha256(outer.read_bytes("diff.json")).hexdigest()}
    assert outer.run.parents == (diff.before, diff.prediction, diff.after)
    roles = tuple(load_run(output / "roles" / role, expected=ref)
                  for role, ref in (("before", diff.before), ("after", diff.after)))
    assert tuple(role.run.parents for role in roles) == ((before.ref,), (actual.ref,))
    assert diff.prediction == prediction.ref
    assert len({role.id for role in (*outer.run.parents, before.ref, actual.ref, capture.ref, actual_capture.ref)}) == 7
    assert not any((item.directory / "report.html").exists() for item in synthetic_comparison_chain)
    html_dir = tmp_path / "compare-report"
    code, report_summary = _report(capsys, outer, html_dir)
    if expected_code == 0:
        # The wiring double exercises a comparable R01 return, but it cannot
        # be packaged as a verified actual-revision report by the product.
        assert (code, report_summary["status"]) == (3, "FAILED")
        assert "REPORT_EVIDENCE_MISMATCH" in _codes(report_summary)
        assert "/roles" in {item["path"] for item in report_summary["diagnostics"]["items"]}
        assert not (html_dir / "report.html").exists()
        html = render(outer)
        assert outer.read_bytes("response.json") == actual.read_bytes("response.json")
        assert json.loads(roles[-1].read_bytes("analysis-artifacts.json"))["response.json"] == next(
            art.sha256 for art in outer.run.artifacts if art.path == "response.json"
        )
        assert loads(Snapshot, outer.read_bytes("snapshot.json")) == loads(Snapshot, actual.read_bytes("snapshot.json"))
        assert "实际改版偏离方案" in html and "方案预测" in html and "均非硬件测量" in html
        assert diff.predicted_improvement_frac != diff.actual_improvement_frac
        for tag, replacements, metadata in (
            ("unmarked", {}, {"diagnostics": _alter_role_diagnostics(outer, "ACTUAL_PATH_ONLY", "missing-note")}),
            ("replaced", {}, {"diagnostics": _alter_role_diagnostics(outer, "ACTUAL_PATH_ONLY", "replaced-note")}),
            ("changed-diff", {"diff.json": dumps(replace(diff, status=DiffStatus.COMPARABLE)).encode()}, {}),
        ):
            republished = _republish(outer, tmp_path / tag, files=replacements, **metadata)
            refused = tmp_path / (tag + "-report")
            rc, info = _report(capsys, republished, refused)
            assert rc == 3 and "REPORT_EVIDENCE_MISMATCH" in _codes(info)
            assert "/diff.json" in {item["path"] for item in info["diagnostics"]["items"]}
            assert not (refused / "report.html").exists()
    else:
        assert (code, report_summary["status"]) == (3, "PARTIAL")
        html = load_run(html_dir, allow_incomplete=True).read_bytes("report.html").decode()
        assert "证据不足" in html and diff.predicted_improvement_frac is diff.actual_improvement_frac is None


def test_invalid_plan_curve_cannot_publish_comparable_diff(tmp_path, capsys, synthetic_comparison_chain, monkeypatch):
    before, capture, prediction, actual, actual_capture = synthetic_comparison_chain
    csv_bytes = before.read_bytes("eye.csv")
    marker = json.loads(prediction.read_bytes("optimization.json"))
    marker["display_artifacts"]["eye.csv"] = sha256(csv_bytes).hexdigest()
    invalid = _republish(prediction, tmp_path / "stale-csv",
                         files={"eye.csv": csv_bytes, "optimization.json": json.dumps(marker).encode()})
    test_double = SyntheticReconciliationTestDouble(DiffStatus.PLAN_MISMATCH)
    monkeypatch.setattr(decisions, "_r01", lambda: test_double)
    output = tmp_path / "compare-refused"
    code, summary = _compare(capsys, before, invalid, actual, output,
                             "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert (code, summary["status"], summary["diff"]) == (3, "FAILED", None)
    assert "CURVE_CSV_MISMATCH" in _codes(summary) and len(test_double.calls) == 3
    assert not (output / "diff.json").exists()


def test_capture_arguments_pin_exact_parents_and_missing_r01_is_explicit(tmp_path, capsys,
                                                                    synthetic_comparison_chain, monkeypatch):
    before, capture, prediction, actual, actual_capture = synthetic_comparison_chain
    monkeypatch.setattr(decisions, "_r01", _never)
    code, summary = _optimize(capsys, before, LIMITS, tmp_path / "no-cap")
    assert code == 2 and "CAPTURE_PARENT_REQUIRED" in _codes(summary)
    code, summary = _optimize(capsys, before, LIMITS, tmp_path / "other-cap", "--capture", actual_capture.directory)
    assert code == 3 and "INVALID_PARENT_RUN" in _codes(summary)
    mixed = _republish(prediction, tmp_path / "ambiguous-plan", files={"diff.json": b"{}"})
    code, summary = _compare(capsys, before, mixed, actual, tmp_path / "wrong-plan-role",
                             "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert code == 4 and "PLAN_NOT_COMPARABLE" in _codes(summary)
    code, summary = _compare(capsys, before, prediction, actual, tmp_path / "swapped-capture",
                             "--base-capture", actual_capture.directory, "--actual-capture", capture.directory)
    assert code == 3 and "INVALID_PARENT_RUN" in _codes(summary)
    code, summary = _compare(capsys, actual, prediction, before, tmp_path / "wrong-plan-parent",
                             "--base-capture", actual_capture.directory, "--actual-capture", capture.directory)
    assert code == 3 and "INVALID_PARENT_RUN" in _codes(summary)
    with pytest.raises(SystemExit) as error:
        main(list(map(str, ("compare", "--base", before.directory, "--plan", prediction.directory,
                            "--actual", actual.directory, "--out", tmp_path / "half-flags",
                            "--base-capture", capture.directory))))
    assert error.value.code == 2 and not (tmp_path / "half-flags").exists()
    assert not capsys.readouterr().out

    def absent_r01(name, package):
        assert (name, package) == ("..compare", "jlceda_sipi.pipeline")
        raise ModuleNotFoundError(name="jlceda_sipi.compare")

    monkeypatch.undo()
    monkeypatch.setattr(decisions, "import_module", absent_r01)
    code, summary = _compare(capsys, before, prediction, actual, tmp_path / "r01-unavailable",
                             "--base-capture", capture.directory, "--actual-capture", actual_capture.directory)
    assert (code, summary["status"], summary["diff"]) == (3, "FAILED", None)
    assert "R01_UNAVAILABLE" in _codes(summary)
    code, summary = _optimize(capsys, before, LIMITS, tmp_path / "r01-optimize", "--capture", capture.directory)
    assert (code, summary["status"], summary["decision"]) == (3, "FAILED", None)
    assert "R01_UNAVAILABLE" in _codes(summary)


def test_capture_proof_precedes_new_search_and_invalid_budget_remains_input_error(
    tmp_path, capsys, baseline, monkeypatch,
):
    before, capture = _synthetic_capture_chain(tmp_path, "unverified", baseline)
    monkeypatch.setattr(decisions, "search_with_evidence", _never)
    marker = Diagnostic(Stage.COMPARE, "TEST_DOUBLE_NOT_LIVE", "/capture", "Synthetic parent is not a live capture")

    class RejectedCaptureEvidenceTestDouble:
        def comparison_key(self, computed, parent, limits, *, normalize):
            assert normalize is analysis.replay_normalization
            assert computed == before and parent == capture
            raise ContractError(Diagnostics((marker,)))

    monkeypatch.setattr(decisions, "_r01", RejectedCaptureEvidenceTestDouble)
    output = tmp_path / "unverified-refused"
    code, summary = _optimize(capsys, before, LIMITS, output, "--capture", capture.directory)
    assert (code, summary["status"], summary["decision"]) == (3, "FAILED", None)
    assert "TEST_DOUBLE_NOT_LIVE" in _codes(summary)
    assert not (output / "candidates.json").exists()

    monkeypatch.setattr(decisions, "_r01", _never)
    limits = _file(tmp_path / "over-budget.json", replace(loads(Limits, LIMITS.read_bytes()), max_candidates=8))
    code, summary = _optimize(capsys, before, limits, tmp_path / "domain-refused", "--capture", capture.directory)
    assert (code, summary["decision"]) == (2, "INSUFFICIENT")
    assert "CANDIDATE_BUDGET_EXCEEDED" in _codes(summary)
