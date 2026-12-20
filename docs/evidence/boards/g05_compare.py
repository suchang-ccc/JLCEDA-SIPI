"""V03 G05 development control: in-memory D01 test double, never a site read."""

import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

JOINT_REQUIRED = "requires the installed K04/K05/R01 joint interpreter with the geometry extra"
try:
    from jlceda_sipi import cli
    from jlceda_sipi.contracts import Decision, Diff, Limits, RawBoard, Setup, Snapshot, SnapshotSource, loads, to_document
    from jlceda_sipi.storage import load_run

    replay = SimpleNamespace(**run_path(str(Path(__file__).with_name("replay.py"))))
except ImportError:
    if __name__ == "__main__":
        sys.exit(f"V03 G05: {JOINT_REQUIRED}")
    raise

CASES = ("B0", "Bwrong", "B1")
TEST_DOUBLE = "V03-G05-D01-IN-MEMORY-TEST-DOUBLE"
DISPLAY = {"snapshot.json", "setup.json", "mesh.json", "section-index.json", "response.json",
           "sdd.csv", "tdr.csv", "eye.csv"}
DIMENSION_CODE = "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN"
ROLE_ROWS = (
    ("原版", "before", "baseline_worst_rel_error", None),
    ("方案预测", "prediction", "predicted_worst_rel_error", "predicted_improvement_frac"),
    ("实改重读（非硬件测量）", "after", "actual_worst_rel_error", "actual_improvement_frac"),
)


def _joint_api():
    try:
        import_module("shapely")
        analysis = import_module("jlceda_sipi.pipeline.analysis")
        decisions = import_module("jlceda_sipi.pipeline.decisions")
        reconcile = import_module("jlceda_sipi.compare")
        project = import_module("jlceda_sipi.adapters.jlceda._project")
        replay.require(all(callable(task) for task in (
            analysis.capture_run, analysis.analyze_run, decisions.optimize_run, decisions.compare_run,
            decisions.report_run, reconcile.reconcile, project.Board, project.Document,
        )), JOINT_REQUIRED)
    except (ImportError, AttributeError):
        raise replay.ReplayError(JOINT_REQUIRED) from None
    return analysis, project


def frozen_b_inputs(fixtures):
    sources, data = replay.fixture_inputs(fixtures, CASES)
    limits = loads(Limits, data["B0/limits.json"])
    replay.check_frozen_b_limits(limits)
    setup = loads(Setup, data["setup.json"])
    boards = {case: loads(RawBoard, data[f"{case}/raw.json"]) for case in CASES}
    for case, raw in boards.items():
        replay.require((raw.kind, raw.board_id, raw.revision) == ("synthetic", "synthetic:B02-board-B", case)
                       and raw.selection == setup.selection
                       and json.loads(data[f"{case}/selection.json"]) == to_document(setup.selection)
                       and loads(Limits, data[f"{case}/limits.json"]) == limits,
                       f"{case}: not the frozen B02 synthetic board, Selection and Limits")
    return sources, data, boards, setup, limits


def _invoke(directory, command, code, status, **options):
    args = [arg for key, value in options.items() for arg in ("--" + key.replace("_", "-"), str(value))]
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            exit_code = cli.main([command, *args, "--out", str(directory)])
        except SystemExit:
            raise replay.ReplayError(f"{command}: joint CLI did not accept the required options") from None
    prefix = f"{directory.name}/{command}"
    summary = json.loads(stdout.getvalue())
    codes = [d["code"] for d in summary["diagnostics"]["items"] if d["blocking"]]
    replay.require(exit_code == code and bool(stderr.getvalue()) == bool(code),
                   f"{prefix}: exit {exit_code}, expected {code}; blocking codes: {codes}")
    run = load_run(directory, allow_incomplete=code != 0)
    replay.require((summary["id"], summary["manifest_sha256"], summary["status"], summary["comparison_key"],
                    summary["diagnostics"], run.run.status) ==
                   (run.run.id, run.manifest_sha256, status, run.run.comparison_key,
                    to_document(run.run.diagnostics), status), f"{prefix}: CLI summary and K03 publication differ")
    return run, summary


def _d01_in_memory_test_double(invoke, root, analysis, project, case, frozen, data):
    def mark(purpose, raw_sha=""):
        return replay.digest(f"{TEST_DOUBLE}/{purpose}/{raw_sha}".encode())

    raw_sha = replay.digest(data[f"{case}/raw.json"])
    editor_result = replace(frozen, kind="jlceda-cli", editor_version=TEST_DOUBLE, board_id=mark("board-identity"),
                            revision=mark("revision", raw_sha), input_sha256=mark("projection", raw_sha))
    index = root / "nonexistent-test-project" / "test-double.eprj3"
    board_file = "pcb/test-double.epcb2"
    board = project.Board(index, board_file, project.Document(TEST_DOUBLE, TEST_DOUBLE, editor_result.revision, ()),
                          mark("index"), mark("board-bytes", raw_sha))
    calls = []

    def discover_in_memory_test_double(path):
        replay.require(path == index and not index.parent.exists(), "test double discovery was not isolated")
        calls.append("discover")
        return (board,)

    def read_in_memory_test_double(session, selection):
        replay.require(session.session_id == TEST_DOUBLE and session.board == board and selection == frozen.selection,
                       "test double received an unexpected session, board or directed selection")
        calls.append("read")
        return editor_result

    with (patch.object(analysis, "discover", discover_in_memory_test_double),
          patch.object(analysis, "read_editor", read_in_memory_test_double)):
        capture, _ = invoke(f"{case}-capture", "capture", session=TEST_DOUBLE, project=index, board_uuid=TEST_DOUBLE,
                            board_file=board_file, selection=root / "inputs" / case / "selection.json",
                            overrides=root / "inputs" / "overrides.json")

    source = SnapshotSource(editor_result.kind, editor_result.board_id, editor_result.revision,
                            editor_result.coordinates_unit, editor_result.editor_version, editor_result.input_sha256)
    hashes = {"index_sha256": board.index_sha256, "board_sha256": board.file_sha256}
    replay.require(calls == ["discover", "read", "discover"] and not index.parent.exists()
                   and not capture.run.parents and capture.run.selection == frozen.selection
                   and capture.run.adapter_version is not None
                   and capture.read_bytes("inputs/selection.json") == data[f"{case}/selection.json"]
                   and capture.read_bytes("inputs/overrides.json") == data["overrides.json"]
                   and capture.read_bytes("inputs/raw.json") == capture.read_bytes("raw.json")
                   and loads(RawBoard, capture.read_bytes("raw.json")) == editor_result
                   and json.loads(capture.read_bytes("capture.json")) == {
                       "version": "1.0", "mode": "live", "board_uuid": TEST_DOUBLE, "board_file": board_file,
                       "board_id": source.board_id, "revision": source.revision, "editor_version": TEST_DOUBLE,
                       "input_sha256": source.input_sha256, "before": hashes, "after": hashes,
                   }, f"{case}: capture did not preserve this exact test-double observation")
    return capture, source


def check_diff_metrics(diff, deviation):
    """Bind all three metrics and both gains to independently read section values."""
    d0, predicted, actual = deviation
    replay.require(d0 > 0 and (diff.baseline_worst_rel_error, diff.predicted_worst_rel_error,
                              diff.actual_worst_rel_error) == deviation
                   and (diff.predicted_improvement_frac, diff.actual_improvement_frac) ==
                   ((d0 - predicted) / d0, (d0 - actual) / d0),
                   "Diff metrics or gains are not from underlying section records in role order")


def check_no_improvement(diff):
    replay.require(diff.status == "INCOMPARABLE"
                   and all(getattr(diff, f) is None for _, _, metric, rate in ROLE_ROWS for f in (metric, rate) if f),
                   "rejected comparison provided metrics or improvement rates")


def check_size_diagnostics(diff, wrong_dims=None):
    items = diff.diagnostics.items
    if wrong_dims is None:
        replay.require(diff.status == "COMPARABLE" and not items, "on-plan revision had a mismatch or wrong status")
        return
    dims = {d.path: d for d in items}
    fields = {f"/after/segments/1/{field}_mm": nm for field, nm in zip(("width", "gap"), wrong_dims, strict=True)}
    replay.require(diff.status == "PLAN_MISMATCH" and dims.keys() == fields.keys() and len(items) == len(fields),
                   "off-plan revision must report exactly the s2 width and gap mismatches")
    for path, value_nm in fields.items():
        item = dims[path]
        replay.require((item.stage, item.code, item.blocking, item.primitive_ids) ==
                       ("compare", DIMENSION_CODE, False, replay.B_IDS) and item.message.startswith("s2 vs s2 ")
                       and f"expected 0.127 mm, read {value_nm / 1e6:g} mm" in item.message,
                       f"{path}: mismatch has wrong dimensions or directed s2 primitives")


def _display(run):
    actual = replay.files(run)
    replay.require(DISPLAY <= actual, "analysis is missing display evidence")
    return {name: replay.digest(run.read_bytes(name)) for name in actual
            if name in DISPLAY or name.startswith("sections/")}


def _comparison_diff(run, plan, before, after, *, comparable):
    diff = loads(Diff, run.read_bytes("diff.json"))
    replay.require(run.run.parents == (diff.before, plan.ref, diff.after) and diff.prediction == plan.ref
                   and (diff.before.comparison_key == plan.ref.comparison_key)
                   and (diff.after.comparison_key == diff.before.comparison_key) == comparable
                   and json.loads(run.read_bytes("comparison.json")) == {
                       "version": "1.0", "mode": "r01-reconciliation", "before_directory": "roles/before",
                       "after_directory": "roles/after", "prediction_argument": "--plan",
                       "path_role": "actual" if comparable else None,
                       "business_artifacts": {"diff.json": replay.digest(run.read_bytes("diff.json"))},
                   }, "comparison does not bind the exact three roles and aligned conditions")
    for label, ref, analysis in (("before", diff.before, before), ("after", diff.after, after)):
        role = load_run(run.directory / "roles" / label, expected=ref)
        replay.require(role.run.parents == (analysis.ref,)
                       and role.read_bytes("snapshot.json") == analysis.read_bytes("snapshot.json")
                       and json.loads(role.read_bytes("analysis-artifacts.json")) == _display(analysis),
                       f"{label}: embedded role is not bound to its own analysis")
    replay.require(tuple((m.before_ids, m.after_ids) for m in diff.matches) ==
                   tuple(((sid,), (sid,)) for sid in ("s1", "s2", "s3")), "wrong original-to-revised alignment")
    if comparable:
        replay.require(_display(run) == _display(after) and diff.actual_worst_rel_error == run.run.worst_point.deviation_rel,
                       "output displays stale prediction or another revision in place of the actual path")
    return diff


def check_diff_rows(html, diff):
    page = replay._ReportMarkup(html)
    replay.require(len(page.ids["comparison"]) == 1, "missing or duplicated comparison report panel")
    panel, = page.ids["comparison"]

    def in_panel(node):
        while node is not None and node is not panel:
            node = node.parent
        return node is panel

    for label, role, metric, rate in ROLE_ROWS:
        ref = getattr(diff, role)
        rows = [node.children for node in page.tags["tr"] if in_panel(node) and node.children
                and node.children[0].text == label]
        value = getattr(diff, metric)
        gain = getattr(diff, rate) if rate else None
        expected = [label, ref.id, ref.manifest_sha256, "未提供" if value is None else repr(value),
                    "—" if gain is None else repr(gain)]
        replay.require(len(rows) == 1 and len(rows[0]) == 6 and [td.text for td in rows[0][:5]] == expected
                       and [node.text for node in rows[0][5].children if node.tag == "code"] ==
                       [f"diff.json#/{name}" for name in (role, metric, rate) if name],
                       f"{role}: report row does not bind the corresponding Diff role, metrics or source")


def _report(invoke, name, run, diff=None):
    blocked = run.run.status != "COMPLETE"
    report, _ = invoke(name, "report", code=3 if blocked else 0, status=run.run.status, run=run.directory)
    html = replay.report_binding(run, report)
    if blocked:
        replay.check_report_graphics(html, diagnostics=run.run.diagnostics.items)
    else:
        replay.check_report_graphics(html, loads(Snapshot, run.read_bytes("snapshot.json")))
    if diff is not None:
        check_diff_rows(html, diff)
        headings = {"PLAN_MISMATCH": ("实际改版偏离方案",), "COMPARABLE": ("条件可比",),
                    "INCOMPARABLE": ("条件不一致，不能直接比较", "本报告证据不足，不给改善率结论。")}
        replay.require(all(text in html for text in headings[diff.status]), "comparison report gave a wrong status")
        if diff.status == "PLAN_MISMATCH":
            page = replay._ReportMarkup(html)
            for i, item in enumerate(diff.diagnostics.items):
                nodes = [n for n in page.tags["code"] if n.text == f"diff.json#/diagnostics/items/{i}"]
                replay.require(len(nodes) == 1, "report did not locate this width/gap difference")
                cells = nodes[0].parent.parent.children
                replay.require([n.text for n in cells[0].children if n.tag == "code"] ==
                               [nodes[0].text, item.path] and item.message in cells[1].text
                               and [(n.attrs.get("href"), n.text) for n in cells[1].children if n.tag == "a"] ==
                               [(f"#trace-1-{leg}", f"{pid} · {leg.upper()} / 区段 2")
                                for leg, pid in zip(("p", "n"), replay.B_IDS, strict=True)],
                               "width/gap difference row did not point to the fields and both s2 trace legs")
    return 3 if blocked else 0


def check_refusal(run, code, field, *, has_diff):
    blocking = [(d.code, d.path) for d in run.run.diagnostics.items if d.blocking]
    replay.require(blocking == [(code, field)], f"expected only {code} at {field}; got {blocking}")
    expected = {"diagnostics.json"}
    if has_diff:
        expected |= {"diff.json", "comparison.json"} | {
            f"roles/{role}/{name}" for role in ("before", "after")
            for name in ("snapshot.json", "analysis-artifacts.json", "run.json", "manifest.json", "diagnostics.json")
        }
    replay.require(run.run.status == ("PARTIAL" if has_diff else "FAILED")
                   and run.run.worst_point is run.run.decision is run.run.comparison_key is None
                   and replay.files(run) == expected and (has_diff or not run.run.parents),
                   "refused comparison has the wrong status or retained unrelated success artifacts")
    if has_diff:
        check_no_improvement(loads(Diff, run.read_bytes("diff.json")))


def _exercise(root, api, sources, data, boards, setup, limits):
    inputs = root / "inputs"
    for name, content in data.items():
        replay.write_new(inputs / name, content)
    count, identities = Counter(), set()

    def invoke(name, command, code=0, status="COMPLETE", **options):
        run, result = _invoke(root / name, command, code, status, **options)
        replay.require(run.run.id not in identities, "commands published duplicate run identities")
        identities.add(run.run.id)
        count[code] += 1
        return run, result

    caps, observations, paths, source_by_case = {}, {}, {}, {}

    def analyze(name, case, setup_file, setup_bytes):
        capture, source = caps[case], source_by_case[case]
        run, _ = invoke(name, "analyze", capture=capture.directory, setup=inputs / setup_file,
                        mesh=inputs / "mesh.json")
        replay.require(run.run.parents == (capture.ref,) and run.run.adapter_version == capture.run.adapter_version
                       and run.read_bytes("snapshot.json") == capture.read_bytes("snapshot.json")
                       and run.read_bytes("inputs/setup.json") == setup_bytes == (inputs / setup_file).read_bytes()
                       and run.read_bytes("inputs/mesh.json") == data["mesh.json"]
                       and json.loads(run.read_bytes("analysis.json")) ==
                       {"version": "1.0", "mode": "capture-parent", "mesh_source": "file"},
                       f"{name}: analysis is not bound to its exact capture, Setup and Mesh")
        measures = replay.path_evidence(run, {**data, "setup.json": setup_bytes}, name,
                                        replay.ACTIVE[case][0], captured_source=source)
        return run, measures

    for case in CASES:
        caps[case], source_by_case[case] = _d01_in_memory_test_double(invoke, root, *api, case, boards[case], data)
        observations[case], paths[case] = analyze(case, case, "setup.json", data["setup.json"])

    base = observations["B0"]
    plan, stdout = invoke("prediction", "optimize", run=base.directory, capture=caps["B0"].directory,
                          limits=inputs / "B0" / "limits.json")
    decision = loads(Decision, plan.read_bytes("candidates.json"))
    optimization = json.loads(plan.read_bytes("optimization.json"))
    replay.require(plan.run.parents == (base.ref,) and stdout["decision"] == "CHANGE" and plan.run.decision == decision
                   and plan.read_bytes("inputs/limits.json") == data["B0/limits.json"]
                   and optimization["path_role"] == "prediction" and optimization["input_mode"] == "capture-parent"
                   and optimization["baseline"]["reasons"] ==
                   ["WIDTH_OUT_OF_RANGE:s2", "IMPEDANCE_TOLERANCE_EXCEEDED:s2"],
                   "changed plan did not originate solely from B0 or did not preserve the frozen limits and original defect")
    replay.check_decision("B0", decision)
    paths["prediction"] = replay.path_evidence(plan, data, "B0-prediction", replay.FIXED,
                                               captured_source=source_by_case["B0"])
    preferred = decision.candidates[decision.preferred_index].score
    replay.require(preferred.worst_impedance_rel_error == paths["prediction"]["worst_deviation_rel"]
                   and preferred.worst_sdd11_abs == paths["prediction"]["max_sdd11_abs"],
                   "preferred score does not match the recomputed section deviation and complex response")

    d0, predicted = (paths[role]["worst_deviation_rel"] for role in ("B0", "prediction"))
    replay.require(paths["B0"]["worst_segment"] == "s2" and
                   0 < predicted <= limits.max_impedance_rel_error < d0, "B0 did not exhibit the frozen s2 defect")
    results = {}
    common = {"base": base.directory, "plan": plan.directory, "base_capture": caps["B0"].directory}
    for case, expected in (("Bwrong", "PLAN_MISMATCH"), ("B1", "COMPARABLE")):
        actual = observations[case]
        run, stdout = invoke(f"{case}-compare", "compare", **common, actual=actual.directory,
                             actual_capture=caps[case].directory)
        diff = _comparison_diff(run, plan, base, actual, comparable=True)
        s2 = paths[case]["segments"][1]
        width, gap = s2["dimensions_nm"]
        violations = [code for failed, code in (
            (not limits.min_width_nm <= width <= limits.max_width_nm, "WIDTH_OUT_OF_RANGE:s2"),
            (not limits.min_gap_nm <= gap <= limits.max_gap_nm, "GAP_OUT_OF_RANGE:s2"),
            (2 * width + gap > limits.max_total_width_nm, "TOTAL_WIDTH_EXCEEDED:s2"),
            (width + gap != replay.CENTER_NM, "FIXED_CENTERLINES:s2"),
        ) if failed]
        wrong = case == "Bwrong"
        same_response = run.read_bytes("response.json") == plan.read_bytes("response.json")
        replay.require(stdout["diff"] == diff.status == expected and
                       violations == (["WIDTH_OUT_OF_RANGE:s2"] if wrong else []) and same_response == (not wrong)
                       and actual.read_bytes("snapshot.json") != plan.read_bytes("snapshot.json"),
                       f"{case}: process or curve evidence does not distinguish actual revision from its plan")
        check_size_diagnostics(diff, s2["dimensions_nm"] if wrong else None)
        check_diff_metrics(diff, (d0, predicted, paths[case]["worst_deviation_rel"]))
        replay.require(diff.actual_improvement_frac == diff.predicted_improvement_frac >= 0.30,
                       f"{case}: expected equal modeled improvements; equality cannot prove plan compliance")
        results[case] = {"status": diff.status, "compare_exit": 0, "report_exit": _report(invoke, f"{case}-report", run, diff),
                         "s2_dimensions_nm": s2["dimensions_nm"], "s2_primitive_ids": s2["primitive_ids"],
                         "process_violations": violations, "aligned_segments": [m.after_ids[0] for m in diff.matches],
                         "actual_improvement_frac": diff.actual_improvement_frac,
                         "dimension_diagnostics": [{"code": d.code, "path": d.path, "primitive_ids": d.primitive_ids}
                                                   for d in diff.diagnostics.items]}

    # Only the PRBS7 seed changes. The board and its K04 capture remain B1.
    altered = replace(setup, stimulus=replace(setup.stimulus, seed=37))
    altered_bytes = replay.json_bytes(to_document(altered))
    replay.write_new(inputs / "changed-setup.json", altered_bytes)
    changed, measured = analyze("B1-changed-seed", "B1", "changed-setup.json", altered_bytes)
    replay.require(setup.stimulus.seed != altered.stimulus.seed and
                   changed.read_bytes("response.json") != observations["B1"].read_bytes("response.json")
                   and measured["worst_deviation_rel"] == paths["B1"]["worst_deviation_rel"],
                   "changed stimulus must generate new evidence without changing the cross-section")
    run, stdout = invoke("changed-seed-compare", "compare", code=4, status="PARTIAL", **common,
                         actual=changed.directory, actual_capture=caps["B1"].directory)
    diff = _comparison_diff(run, plan, base, changed, comparable=False)
    replay.require(stdout["diff"] == "INCOMPARABLE", "changed stimulus was not rejected")
    check_refusal(run, "SETUP_CHANGED", "/after/setup", has_diff=True)
    results["changed_prbs7_seed"] = {"from": setup.stimulus.seed, "to": altered.stimulus.seed, "status": diff.status,
                                    "compare_exit": 4, "report_exit": _report(invoke, "changed-seed-report", run, diff),
                                    "code": "SETUP_CHANGED", "path": "/after/setup"}

    run, stdout = invoke("wrong-parent-compare", "compare", code=3, status="FAILED", **common,
                         actual=observations["B1"].directory, actual_capture=caps["Bwrong"].directory)
    replay.require(stdout["diff"] is None, "wrong capture parent produced a business comparison status")
    check_refusal(run, "INVALID_PARENT_RUN", "/actual-capture", has_diff=False)
    results["wrong_capture_parent"] = {"compare_exit": 3, "status": run.run.status,
                                       "report_exit": _report(invoke, "wrong-parent-report", run),
                                       "code": "INVALID_PARENT_RUN", "path": "/actual-capture"}

    replay.require(all(p.read_bytes() == data[name] and (inputs / name).read_bytes() == data[name]
                       for name, p in sources.items()), "frozen or staged input bytes changed")
    return {"kind": TEST_DOUBLE, "engineering_acceptance": False, "native_project_created": False,
            "input_sha256": {name: replay.digest(payload) for name, payload in data.items()},
            "cli_exit_counts": dict(count), "cases": results,
            "s2_process_min_width_nm": limits.min_width_nm, "channel_model": setup.model.kind,
            "modeled_paths": {
                name: {"s2_dimensions_nm": row["segments"][1]["dimensions_nm"], "worst_segment": row["worst_segment"],
                       "worst_deviation_frac": row["worst_deviation_rel"], "max_sdd11_abs": row["max_sdd11_abs"]}
                for name, row in paths.items()
            },
            "predicted_improvement_frac": (d0 - predicted) / d0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--fixtures", required=True, type=Path, help="Pinned B02 generated directory, never a native project")
    args = parser.parse_args(argv)
    try:
        api = _joint_api()
        frozen = frozen_b_inputs(args.fixtures)
        with TemporaryDirectory(prefix="v03-g05-test-double-") as folder, patch(
            "subprocess.Popen", side_effect=replay.ReplayError("child processes are forbidden in this development control"),
        ):
            result = _exercise(Path(folder), api, *frozen)
    except replay.ReplayError as exc:
        print(f"V03 G05: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("V03 G05: missing a pinned input file or required run evidence", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"V03 G05: input or run evidence verification failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
