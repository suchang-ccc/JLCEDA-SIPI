"""Default V03 tests exercise the verifier, not an unmerged product CLI."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from itertools import product
from pathlib import Path

import pytest

from jlceda_sipi.channel.eye import evaluate_eye
from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, Decision, DecisionStatus, Diagnostic, Diagnostics, MeshLevel, MeshPolicy,
    Run, RunStatus, SectionResult, SectionStatus, SectionValues, Selection, Setup, Snapshot, Stage, WorstPoint, loads,
)
from jlceda_sipi.report import render
from jlceda_sipi.report._render import _BoardLinks
from jlceda_sipi.storage import RunWriter, comparison_key, load_run


_path = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "boards" / "replay.py"
_spec = spec_from_file_location("v03_board_replay", _path)
replay = module_from_spec(_spec)
_spec.loader.exec_module(replay)


def test_preflight_never_reserves_existing_or_input_directories(tmp_path):
    inputs = tmp_path / "source"
    inputs.mkdir()
    existing = tmp_path / "previous"
    existing.mkdir()
    sentinel = existing / "report.html"
    sentinel.write_bytes(b"old")
    for target, error in (
        (existing, "new directory"),
        (inputs / "child", "outside all input directories"),
        (tmp_path / "missing-parent" / "child", "parent directory"),
    ):
        with pytest.raises(replay.ReplayError, match=error):
            replay.new_output(target, (inputs,))
    proposed = tmp_path / "new"
    assert replay.new_output(proposed, (inputs,)) == proposed
    assert not proposed.exists() and sentinel.read_bytes() == b"old"


def test_pin_verifies_input_bytes_without_normalizing_newlines(tmp_path):
    source = tmp_path / "sample.json"
    frozen = b'{"shape": "v03 preflight test double"}\n'
    pin = sha256(frozen).hexdigest()
    source.write_bytes(frozen)
    assert replay.pinned(source, pin, "sample") == frozen
    source.write_bytes(frozen.replace(b"\n", b"\r\n"))
    with pytest.raises(replay.ReplayError, match="sample: unexpected input SHA-256"):
        replay.pinned(source, pin, "sample")


def test_wrong_manifest_fails_before_creating_any_output(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "fixture-inputs.json").write_bytes(b"{}")
    target = tmp_path / "new"
    assert replay.main(["--fixtures", str(source), "--raw-a", str(source / "raw.json"), "--out", str(target)]) == 1
    assert "fixture-inputs.json: unexpected input SHA-256" in capsys.readouterr().err
    assert not target.exists()


def diagnostic_test_double(code, path, message, ids=()):
    return Diagnostic(Stage.NORMALIZE, code, path, message, primitive_ids=ids)


def open_slot_test_double():
    all_traces = ("B-P-S1", "B-N-S1", "B-P-S2", "B-N-S2", "B-P-S3", "B-N-S3")
    slot = "B-SYNTHETIC-L2-FILL"
    return tuple(diagnostic_test_double("PLANE_GAP", "/pours/0/fills", message, ids) for message, ids in (
        ("declared board return rectangle has a hole", (*all_traces, slot)),
        ("s2: hole", ("B-P-S2", "B-N-S2", slot)),
    ))


def test_a_requires_two_distinct_blocked_return_checks():
    ids = ("aaddcabf4ddb2e20", "b47df379c1f5d6b7", "8ae04fdd0c579834")
    line = diagnostic_test_double("UNKNOWN_PLANE", "/pours/0/fill_status", "s1: unknown", ids)
    band = replace(line, message="declared board return rectangle is unknown")
    capture_notice = replace(line, stage=Stage.CAPTURE, path="/pours", blocking=False)
    replay.check_diagnostics("A", (capture_notice, line, band))
    for items in ((line, line), (line, replace(band, blocking=False)), (line, replace(band, primitive_ids=ids[:2]))):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics("A", items)


@pytest.mark.parametrize("case, items", (
    ("C-missing-thickness", (diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "layer 'D1'"),)),
    ("C-t-branch", (diagnostic_test_double("BRANCH", "/lines/0", "branch", ("B-P-S1", "B-P-S2", "C-P-T1")),)),
    ("C-plane-slot", open_slot_test_double()),
))
def test_c_requires_specific_field_or_primitive_diagnostics(case, items):
    replay.check_diagnostics(case, items)
    for fault in (replace(items[0], path="/wrong-field"), replace(items[0], code="UNKNOWN_PLANE")):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics(case, (fault, *items[1:]))


@pytest.mark.parametrize("index", (0, 1))
def test_slot_prohibits_spurious_or_out_of_scope_primitive(index):
    items = list(open_slot_test_double())
    items[index] = replace(items[index], primitive_ids=(*items[index].primitive_ids, "unrelated-primitive"))
    with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
        replay.check_diagnostics("C-plane-slot", items)


def decision_test_double(has_room):
    """Only the verifier is under test; not product scores or the choice algorithm."""
    codes = {"W": "WIDTH_OUT_OF_RANGE", "C": "FIXED_CENTERLINES:s2", "T": "TOTAL_WIDTH_EXCEEDED"}
    # Hand-tabulated reason keys in width/gap order, independent of the verifier formula.
    b = ("WC", "WC", "W", "WC", "W", "WC", "", "TC", "TC")
    c = ("WC", "WTC", "WT", "WTC", "WT", "WTC", "T", "TC", "TC")
    rows = tuple(Candidate(w * 25400, g * 25400, CandidateStatus.REJECTED if keys else CandidateStatus.FEASIBLE,
                           tuple(codes[k] for k in keys))
                 for (w, g), keys in zip(product((3, 4, 5), (5, 6, 7)), b if has_room else c, strict=True))
    return Decision(DecisionStatus.CHANGE if has_room else DecisionStatus.INFEASIBLE,
                    rows, True, 6 if has_room else None)


def test_b0_accepts_only_frozen_preferred_size_and_unique_grid():
    decision = decision_test_double(has_room=True)
    replay.check_decision("B0", decision)
    with pytest.raises(replay.ReplayError, match="preferred dimensions"):
        replay.check_decision("B0", replace(decision, preferred_index=4))
    with pytest.raises(replay.ReplayError, match="incomplete candidate grid"):
        replay.check_decision("B0", replace(decision, candidates=(*decision.candidates, decision.candidates[0])))


def test_b1_keep_does_not_claim_candidate_enumeration():
    keep = Decision(DecisionStatus.KEEP, (), False)
    replay.check_decision("B1", keep)
    with pytest.raises(replay.ReplayError, match="should not enumerate changes"):
        replay.check_decision("B1", replace(keep, complete=True))


def test_infeasible_does_not_mask_uncomputed_candidate():
    decision = decision_test_double(has_room=False)
    replay.check_decision("C-no-room", decision)
    row = replace(decision.candidates[0], status=CandidateStatus.UNKNOWN)
    with pytest.raises(replay.ReplayError, match="unexpected feasibility"):
        replay.check_decision("C-no-room", replace(decision, candidates=(row, *decision.candidates[1:])))


def test_infeasible_rejects_total_width_reasons_swapped_with_same_count():
    decision = decision_test_double(has_room=False)
    first, second, *others = decision.candidates
    mutated = (replace(first, reasons=second.reasons), replace(second, reasons=first.reasons), *others)
    assert sum("TOTAL_WIDTH_EXCEEDED" in c.reasons for c in mutated) == 8
    with pytest.raises(replay.ReplayError, match="76200/127000 nm: wrong rejection reasons"):
        replay.check_decision("C-no-room", replace(decision, candidates=mutated))


@pytest.mark.parametrize("case, has_room", (("B0", True), ("Bwrong", True), ("C-no-room", False)))
def test_candidate_cannot_omit_center_distance_even_if_other_reasons_are_unchanged(case, has_room):
    decision = decision_test_double(has_room)
    first, *others = decision.candidates
    mutated = replace(first, reasons=("WIDTH_OUT_OF_RANGE",))
    with pytest.raises(replay.ReplayError, match="76200/127000 nm: wrong rejection reasons"):
        replay.check_decision(case, replace(decision, candidates=(mutated, *others)))


def test_eye_counts_intervals_and_checks_published_phase_grid():
    ui = 125e-12
    step = ui / 128
    phase = tuple(i * step for i in range(129))
    assert replay.check_eye_phase(phase, step, ui, 128) == 128
    short_grid = tuple(i * (ui / 127) for i in range(128))
    for bad_phase, dt in ((short_grid, ui / 127), (phase, 0.99 * step),
                          ((*phase[:50], phase[50] + 0.1 * step, *phase[51:]), step)):
        with pytest.raises(replay.ReplayError, match="eye phase does not span one UI"):
            replay.check_eye_phase(bad_phase, dt, ui, 128)


def path_test_double(revision="B0", middle=(76200, 177800)):
    template = loads(Snapshot, (replay.ROOT / "examples/design/neck.snapshot.json").read_bytes())
    positions = (0.005, 0.025, 0.035, 0.065)
    segments = []
    for i, (old, (w, gap)) in enumerate(zip(
        template.segments, ((127000, 127000), middle, (127000, 127000)), strict=True,
    )):
        p = replace(old.p, ids=(f"B-P-S{i + 1}",), start_m=(positions[i], 0.005127), end_m=(positions[i + 1], 0.005127))
        n = replace(old.n, ids=(f"B-N-S{i + 1}",), start_m=(positions[i], 0.004873), end_m=(positions[i + 1], 0.004873))
        segments.append(replace(old, id=f"s{i + 1}", p=p, n=n, width_m=w / 1e9, gap_m=gap / 1e9))
    source = replace(template.source, board_id="synthetic:B02-board-B", revision=revision)
    stack = replace(template.stack, provenance="B02 frozen synthetic design (test double)")
    return replace(template, source=source, stack=stack, segments=tuple(segments))


def test_snapshot_rejects_sub_nm_dimension_change_or_other_stack():
    snapshot = path_test_double()
    segments = snapshot.segments
    selection = Selection(snapshot.pair)
    replay.check_snapshot(snapshot, selection, "B0", (76200, 177800))
    changed = replace(segments[1], width_m=segments[1].width_m + 0.25e-9, gap_m=segments[1].gap_m - 0.25e-9)
    with pytest.raises(replay.ReplayError, match="s2 has wrong dimensions"):
        replay.check_snapshot(replace(snapshot, segments=(segments[0], changed, segments[2])),
                              selection, "B0", (76200, 177800))
    with pytest.raises(replay.ReplayError, match="snapshot stack or coating source"):
        replay.check_snapshot(replace(snapshot, stack=replace(snapshot.stack, coat_m=0)),
                              selection, "B0", (76200, 177800))


@pytest.fixture(scope="module")
def path_evidence_test_doubles():
    staged = {name: (replay.TEMPLATES / template).read_bytes() for name, template in (
        ("setup.json", "setup.v1.json"), ("mesh.json", "mesh-policy.v1.json"),
    )}
    setup = loads(Setup, staged["setup.json"])
    mesh = loads(MeshPolicy, staged["mesh.json"])
    bundles = {}
    for label, revision, middle, mid_z in (
        ("base", "B0", (76200, 177800), 130),
        ("alternate", "Bwrong", (101600, 152400), 115),
        ("preferred", "B0", (127000, 127000), 100),
    ):
        snapshot = path_test_double(revision, middle)
        sections = {}
        for sid, seg in enumerate(snapshot.segments, start=1):
            section, key = replay.section_expectation(snapshot.stack, seg)
            z, delay = (mid_z if sid == 2 else 100), 6e-9
            cap, ind = 2 * delay / z, z * delay / 2
            c = ((cap, 0.0), (0.0, cap))
            sections[seg.id] = SectionResult(
                key, "fv2d-n04-v1", section, mesh, SectionStatus.CONVERGED,
                (MeshLevel(0, "base", 1e-6, 50, 1, 0, 0, z, delay),
                 MeshLevel(1, "base", 5e-7, 100, 1, 0, 0, z, delay)),
                ("Prescribed ideal line test double; not a field result",),
                SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay),
            )
        response = evaluate_eye(snapshot, sections, setup, include_tdr=True)
        bundles[label] = (snapshot, middle, sections, response)
    return staged, setup, bundles


def publish_path_test_double(directory, staged, setup, bundle, *, response=None, fault=None):
    snapshot, _, sections, original = bundle
    response = original if response is None else response
    writer = RunWriter(directory)
    for name, data in staged.items():
        writer.write_bytes(name, data)
        writer.write_bytes("inputs/" + name, data)
    writer.write_json("snapshot.json", snapshot)
    rows, written = [], set()
    for sid, record in sections.items():
        path = f"sections/{record.section_key}.json"
        rows.append({"segment_id": sid, "section_path": path})
        if path not in written:
            if fault == "wrong-stack" and sid == "s2":
                record = replace(record, section=replace(record.section, er=4.4, lower_m=0.0002032))
            if fault == "wrong-mesh" and sid == "s2":
                record = replace(record, mesh=replace(record.mesh, far_extent_factor=9))
            if fault == "wrong-section-key" and sid == "s2":
                record = replace(record, section_key="7" * 64)
            writer.write_json(path, record)
            written.add(path)
    writer.write_json("section-index.json", {"version": "1.0", "segments": rows})
    writer.write_json("response.json", response)
    for name, columns, rows in replay.curve_tables(response):
        if fault == "wrong-loaded-csv" and name == "sdd.csv":
            first, *rest = rows
            rows = [(*first[:5], 0.123, *first[6:]), *rest]  # change only load_over_open_re
        writer.write_bytes(name, replay.csv_bytes(columns, rows))
    z_by_segment = {sid: result.values.zdiff_ohm for sid, result in sections.items()}
    deviation = {sid: abs(z - 100) / 100 for sid, z in z_by_segment.items()}
    worst = max(deviation, key=deviation.get)
    seg = next(s for s in snapshot.segments if s.id == worst)
    point = WorstPoint(worst, seg.p.ids + seg.n.ids, z_by_segment[worst], deviation[worst])
    writer.finish(Run("path-evidence-test-double", RunStatus.COMPLETE, "selected-path", "v03-test-double", (),
                      selection=setup.selection, worst_point=point,
                      comparison_key=comparison_key({"scope": "v03-test-double", "revision": snapshot.source.revision})))
    return load_run(directory)  # Prove K03 accepts both the trusted and the misleading publication.


@pytest.mark.parametrize("fault, message", (
    ("stale-case", "independent waves do not match"),
    ("stale-time", "time-domain evidence does not match"),
    ("wrong-stack", "indexed section does not match"),
    ("wrong-mesh", "indexed section does not match"),
    ("wrong-section-key", "indexed section does not match"),
    ("wrong-loaded-csv", "sdd.csv: CSV differs"),
))
def test_checked_path_rejects_resealed_foreign_evidence(tmp_path, path_evidence_test_doubles, fault, message):
    staged, setup, bundles = path_evidence_test_doubles
    bundle = bundles["preferred" if fault == "stale-time" else "base"]
    snapshot, middle, _, response = bundle
    ok = publish_path_test_double(tmp_path / "valid", staged, setup, bundle)
    assert replay.path_evidence(ok, staged, snapshot.source.revision, middle)["frequency_points"] == 1191
    if fault == "stale-case":
        response = bundles["preferred"][-1]
    if fault == "stale-time":
        wrong = bundles["alternate"][-1]
        response = replace(response, timebase=wrong.timebase, tdr=wrong.tdr, eye=wrong.eye)  # frequency unchanged
    mixed = publish_path_test_double(tmp_path / "misleading", staged, setup, bundle, response=response, fault=fault)
    with pytest.raises(replay.ReplayError, match=message):
        replay.path_evidence(mixed, staged, snapshot.source.revision, middle)


def test_report_links_cannot_target_other_svg_segment():
    snapshot = path_test_double()
    html = f'<section id="layout">{_BoardLinks(snapshot).render()}</section>'
    replay.check_report_graphics(html, snapshot)
    for leg in ("p", "n"):
        source, target = f'id="trace-1-{leg}"', f'id="trace-0-{leg}"'
        html = html.replace(source, 'id="temporary"').replace(target, source).replace('id="temporary"', target)
    with pytest.raises(replay.ReplayError, match="wrong or duplicate SVG target"):
        replay.check_report_graphics(html, snapshot)


@pytest.mark.parametrize("graphic", (
    '<svg><g id="segment-0"><g id="trace-0-p"><line x1="0" y1="1" x2="2" y2="1"/></g></g></svg>',
    '<figure><svg><polyline points="0,0 1,1"/></svg></figure>',
))
def test_blocked_report_allows_no_reused_board_or_curve(graphic):
    html = '<body><section id="layout">缺少快照</section><section id="curves">无曲线</section></body>'
    replay.check_report_graphics(html)
    with pytest.raises(replay.ReplayError, match="blocked report contains a board graphic or result curve"):
        replay.check_report_graphics(html.replace("</body>", graphic + "</body>"))


def test_resealed_failure_report_requires_each_blocking_row(tmp_path):
    raw = Run("slot-diagnostic-test", RunStatus.PARTIAL, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics(open_slot_test_double()))
    analysis = RunWriter(tmp_path / "source").finish(raw)
    html = render(analysis)

    def publish(name, body):
        writer = RunWriter(tmp_path / name)
        writer.write_json("report.json", {
            "version": "1.0", "source_id": raw.id, "source_status": raw.status,
            "source_manifest_sha256": analysis.manifest_sha256, "source_evidence_directory": "evidence",
        })
        for name_in_source in ("diagnostics.json", "run.json", "manifest.json"):
            writer.write_bytes(f"evidence/{name_in_source}", (analysis.directory / name_in_source).read_bytes())
        writer.write_bytes("report.html", body.encode("utf-8"))
        writer.finish(replace(raw, id=f"report-{name}"))
        return load_run(writer.directory, allow_incomplete=True)

    replay.check_report(analysis, publish("valid", html))
    pointer = "diagnostics.json#/items/1"
    i = html.index(f"<code>{pointer}</code>")
    local_row = html[html.rindex("<tr>", 0, i):html.index("</tr>", i) + len("</tr>")]
    for name, changed in (
        ("missing", ""), ("duplicate", local_row * 2),
        ("wrong-field", local_row.replace("/pours/0/fills", "/pours/1/fills")),
        ("wrong-code", local_row.replace("PLANE_GAP", "UNKNOWN_PLANE")),
        ("wrong-ids", local_row.replace("B-P-S2（未绘制）", "B-P-S1（未绘制）")),
    ):
        report = publish(name, html.replace(local_row, changed, 1))
        with pytest.raises(replay.ReplayError, match=r"diagnostics\.json#/items/1:"):
            replay.check_report(analysis, report)


def test_published_failure_cannot_pass_with_stale_success_artifact(tmp_path):
    raw = Run("diagnostic-test", RunStatus.PARTIAL, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics((diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "D1"),)))
    clean = tmp_path / "clean"
    RunWriter(clean).finish(raw)
    replay.check_blocked_run(load_run(clean, allow_incomplete=True))
    mixed = tmp_path / "mixed"
    writer = RunWriter(mixed)
    writer.write_bytes("sdd.csv", b"stale-success-test-double")
    writer.finish(raw)
    with pytest.raises(replay.ReplayError, match="success artifact"):
        replay.check_blocked_run(load_run(mixed, allow_incomplete=True))
