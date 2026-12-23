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
from typing import NamedTuple
from unittest.mock import patch

JOINT_REQUIRED = "requires the installed K04/K05/R01 joint interpreter with the geometry extra"
try:
    from jlceda_sipi import cli
    from jlceda_sipi.contracts import (
        Decision, Diff, Limits, RawBoard, Setup, Snapshot, SnapshotSource, from_document, loads, to_document,
    )
    from jlceda_sipi.storage import load_run

    replay = SimpleNamespace(**run_path(str(Path(__file__).with_name("replay.py"))))
except ImportError:
    if __name__ == "__main__":
        sys.exit(f"V03 G05: {JOINT_REQUIRED}")
    raise

CASES = ("B0", "Bwrong", "B1")
TEST_DOUBLE = "V03-G05-D01-IN-MEMORY-TEST-DOUBLE"
IDENTITY_TEST_DOUBLE = "V03-G05-D01-IDENTITY-IN-MEMORY-TEST-DOUBLE"
DISPLAY = {"snapshot.json", "setup.json", "mesh.json", "section-index.json", "response.json",
           "sdd.csv", "tdr.csv", "eye.csv"}
DIMENSION_CODE = "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN"
ROLE_ROWS = (
    ("原版", "before", "baseline_worst_rel_error", None),
    ("方案预测", "prediction", "predicted_worst_rel_error", "predicted_improvement_frac"),
    ("实改重读（非硬件测量）", "after", "actual_worst_rel_error", "actual_improvement_frac"),
)
ROLE_COLUMNS = ("版本角色", "运行 ID", "清单 SHA-256", "最坏偏差（比例）", "改善率（比例）", "来源")
MATCH_COLUMNS = ("原版区段", "实改区段", "来源")
DISPLAY_ATTRIBUTES = {"title", "aria-label", "alt", "value", "data-value"}
FAILED_PANELS = (
    ("layout", "图元定位", "最坏点与图元定位"), ("conditions", "条件与模型", "工况与模型边界"),
    ("sections", "场截面", "场截面与收敛"), ("curves", "SDD / TDR / 眼图", "曲线与时间窗"),
    ("candidates", "候选", "候选与判据"), ("comparison", "复验", "原版、预测与实改"),
    ("diagnostics", "诊断", "诊断与后续处理"), ("evidence", "原始证据", "原始证据索引"),
)
ABSENT_RESULTS = {
    "layout": ("本次运行未提供最坏点。", "缺少可读取的快照；不从其他运行借用板图。"),
    "conditions": ("v1 模型边界：无损导体与介质，仅含失配引起的传输变化。"
                   "差模二端口等效假设不支持模式转换；不证明实际宽频损耗、BER 或协议合规。",
                   "未提供已校验的叠层或工况。"),
    "sections": ("未提供可读取的场截面。",),
    "curves": ("本次没有可读取的 SDD、TDR 或眼图；不复用旧曲线。",),
    "candidates": ("本次未提供可读取的优化决策。",),
}
BR = ("br", "")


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


def frozen_b_inputs(fixtures, cases=CASES):
    sources, data = replay.fixture_inputs(fixtures, cases)
    limits = loads(Limits, data["B0/limits.json"])
    replay.check_frozen_b_limits(limits)
    setup = loads(Setup, data["setup.json"])
    boards = {case: loads(RawBoard, data[f"{case}/raw.json"]) for case in cases}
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
    return _capture_with_d01_test_double(invoke, root, analysis, case, data, case, TEST_DOUBLE, board, editor_result)


def _capture_with_d01_test_double(invoke, root, analysis, case, data, label, marker, board, editor_result):
    index = board.index
    calls = []

    def discover_in_memory_test_double(path):
        replay.require(path == index and not index.parent.exists(), "test double discovery was not isolated")
        calls.append("discover")
        return (board,)

    def read_in_memory_test_double(session, selection):
        replay.require(session.session_id == marker and session.board == board and selection == editor_result.selection,
                       "test double received an unexpected session, board or directed selection")
        calls.append("read")
        return editor_result

    with (patch.object(analysis, "discover", discover_in_memory_test_double),
          patch.object(analysis, "read_editor", read_in_memory_test_double)):
        capture, _ = invoke(f"{label}-capture", "capture", session=marker, project=index, board_uuid=board.document.uuid,
                            board_file=board.relative_path, selection=root / "inputs" / case / "selection.json",
                            overrides=root / "inputs" / "overrides.json")

    source = SnapshotSource(editor_result.kind, editor_result.board_id, editor_result.revision,
                            editor_result.coordinates_unit, editor_result.editor_version, editor_result.input_sha256)
    hashes = {"index_sha256": board.index_sha256, "board_sha256": board.file_sha256}
    replay.require(calls == ["discover", "read", "discover"] and not index.parent.exists()
                   and not capture.run.parents and capture.run.selection == editor_result.selection
                   and capture.run.adapter_version is not None
                   and capture.read_bytes("inputs/selection.json") == data[f"{case}/selection.json"]
                   and capture.read_bytes("inputs/overrides.json") == data["overrides.json"]
                   and capture.read_bytes("inputs/raw.json") == capture.read_bytes("raw.json")
                   and loads(RawBoard, capture.read_bytes("raw.json")) == editor_result
                   and json.loads(capture.read_bytes("capture.json")) == {
                       "version": "1.0", "mode": "live", "board_uuid": board.document.uuid,
                       "board_file": board.relative_path, "board_id": source.board_id, "revision": source.revision,
                       "editor_version": marker,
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
                   and diff.improvement_unavailable_reason is None
                   and all(getattr(diff, f) is None for _, _, metric, rate in ROLE_ROWS for f in (metric, rate) if f),
                   "rejected comparison provided metrics, improvement rates or an unsupported reason")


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


def _comparison_diff(run, plan, before, after, *, comparable, identity_refusal=False, same_key=None):
    diff = loads(Diff, run.read_bytes("diff.json"))
    same_key = comparable if same_key is None else same_key
    replay.require(run.run.parents == (diff.before, plan.ref, diff.after) and diff.prediction == plan.ref
                   and (diff.before.comparison_key == plan.ref.comparison_key)
                   and (diff.after.comparison_key == diff.before.comparison_key) == same_key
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
    expected = () if identity_refusal else tuple(((sid,), (sid,)) for sid in ("s1", "s2", "s3"))
    replay.require(tuple((m.before_ids, m.after_ids) for m in diff.matches) == expected,
                   "wrong original-to-revised alignment or identity gate allowed alignment")
    if comparable:
        replay.require(_display(run) == _display(after) and diff.actual_worst_rel_error == run.run.worst_point.deviation_rel,
                       "output displays stale prediction or another revision in place of the actual path")
    return diff


def _line(node, tag):
    if node.tag != tag or DISPLAY_ATTRIBUTES.intersection(node.attrs):
        return None
    parts = []
    for part in node.contents:
        if isinstance(part, str):
            if part.strip():
                parts.append(part.strip())
        elif part.tag in {"code", "br"} and not part.children and not DISPLAY_ATTRIBUTES.intersection(part.attrs):
            parts.append((part.tag, part.text.strip()))
        else:
            return None
    return tuple(parts)


def _src(path, pointer=""):
    return ("code", path + ("#" + pointer if pointer else ""))


def _pointer(field):
    return _src("diff.json", f"/{field}")


def _container(node, tag, children, *, attrs=None):
    return (node.tag == tag and not node.text.strip() and tuple(element.tag for element in node.children) == children
            and (node.attrs == attrs if attrs is not None else not DISPLAY_ATTRIBUTES.intersection(node.attrs)))


def _check_table(wrapped, columns, expected_rows):
    message = f"{columns[0]}: report table has wrong columns, extra content or incorrect row count"
    if wrapped.tag == "div":
        replay.require(_container(wrapped, "div", ("table",)), message)
        wrapped, = wrapped.children
    replay.require(_container(wrapped, "table", ("thead", "tbody")), message)
    head, body = wrapped.children
    replay.require(_container(head, "thead", ("tr",))
                   and _container(head.children[0], "tr", ("th",) * len(columns))
                   and tuple(_line(cell, "th") for cell in head.children[0].children) ==
                   tuple((label,) for label in columns)
                   and _container(body, "tbody", ("tr",) * len(expected_rows)), message)
    for row, (key, values) in zip(body.children, expected_rows, strict=True):
        replay.require(_container(row, "tr", ("td",) * len(columns))
                       and tuple(_line(cell, "td") for cell in row.children) == values,
                       f"{key}: report row does not bind the expected values and source pointers")


def _check_failed_header(header, record):
    replay.require(_container(header, "header", ("h1", "p", "dl", "nav")), "unexpected failed report header")
    title, headline, facts, nav = header.children
    replay.require(_line(title, "h1") == ("差分通道分析报告",)
                   and _line(headline, "p") == ("证据不足 · 不给整链合格或改版结论",),
                   "failed report header did not preserve the blocked conclusion")
    expected = [
        ("运行 ID / 状态", (f"{record.id} / {record.status} ·", _src("run.json", "/status"))),
        ("记录范围", ("所选路径 ·", _src("run.json", "/scope"))),
        ("板身份 / 版本", ("未提供",)),
        ("程序 / 适配器", (f"{record.program_version} / {record.adapter_version or '未提供'}",)),
    ]
    if record.selection:
        pair = record.selection.pair
        expected.extend((f"{label}：网络 / TX → RX", (f"{leg.net} · {leg.from_pad} → {leg.to_pad}",))
                        for label, leg in (("P", pair.p), ("N", pair.n)))
    replay.require(record.scope == "selected-path" and _container(facts, "dl", ("div",) * len(expected)),
                   "failed report identity has unexpected fields")
    for fact, (name, value) in zip(facts.children, expected, strict=True):
        replay.require(_container(fact, "div", ("dt", "dd")) and _line(fact.children[0], "dt") == (name,)
                       and _line(fact.children[1], "dd") == value, "failed report identity differs from its source Run")
    replay.require(_container(nav, "nav", ("a",) * len(FAILED_PANELS), attrs={"aria-label": "报告章节"})
                   and all(link.attrs == {"href": f"#{key}"} and _line(link, "a") == (label,)
                           for link, (key, label, _) in zip(nav.children, FAILED_PANELS, strict=True)),
                   "failed report navigation does not identify its fixed panels")


def _check_failed_diagnostics(panel, record, diff):
    replay.require(_container(panel, "section", ("h2", "div")), "diagnostics: unexpected failed report content")
    groups = [("diagnostics.json", "", record.diagnostics)]
    if diff is not None:
        groups.append(("diff.json", "/diagnostics", diff.diagnostics))
    rows = []
    for path, prefix, diagnostics in groups:
        for i, item in enumerate(diagnostics.items):
            source = _src(path, f"{prefix}/items/{i}")
            message = (f"{item.stage} / {item.code}：{item.message}",)
            if item.hint:
                message += (BR, f"下一步：{item.hint}")
            if item.primitive_ids:
                message += (BR, "图元：" + "；".join(f"{p}（未绘制）" for p in item.primitive_ids))
            rows.append((source[1], ((source, "· 字段", _src(item.path or "/")), message,
                                     ("阻断" if item.blocking else "提示",))))
    for path, label in (("snapshot.json", "快照"), ("setup.json", "工况"),
                        ("response.json", "响应"), ("sections.json", "场截面")):
        rows.append((path, ((_src(path),), (f"缺少可读取的{label}。",), ("阻断",))))
    _check_table(panel.children[1], ("来源", "说明", "影响"), rows)


def _check_failed_inventory(panel, run):
    record = run.run
    expected = ("h2", "p", "div") + (("p", "div") if record.parents else ())
    replay.require(_container(panel, "section", expected)
                   and _line(panel.children[1], "p") == (
                       "以下路径相对于本次运行。不链接外部资源或本机绝对路径。", BR,
                       "清单 SHA-256：", _src(run.manifest_sha256),
                   ), "evidence: unexpected content or manifest identity in failed report")
    _check_table(panel.children[2], ("本次产物", "SHA-256"), [
        (item.path, ((_src(item.path),), (item.sha256,))) for item in record.artifacts
    ])
    if record.parents:
        replay.require(_line(panel.children[3], "p") == ("父运行引用仅供核对；报告未继承其文件。",),
                       "evidence: unexpected parent identity note")
        _check_table(panel.children[4], ("父运行 ID", "清单 SHA-256", "来源"), [
            (f"parent/{i}", ((ref.id,), (ref.manifest_sha256,), (_src("run.json", f"/parents/{i}"),)))
            for i, ref in enumerate(record.parents)
        ])


def _check_failed_document(page, run, diff):
    """Fixed G05 failures only: empty result sections and source-bound metadata, not a general HTML validator."""
    replay.require(len(page.roots) == 1 and not isinstance(page.roots[0], str)
                   and _container(page.roots[0], "html", ("head", "body")),
                   "expected a single failed report document with no outside content")
    head, body = page.roots[0].children
    replay.require(_container(head, "head", ("meta", "meta", "meta", "title", "style"))
                   and _line(head.children[3], "title") == ("差分通道分析报告",),
                   "unexpected document title or extra head content in failed report")
    replay.require(_container(body, "body", ("header", "main"))
                   and _container(body.children[1], "main", ("section",) * len(FAILED_PANELS)),
                   "blocked report contains an unsupported comparison conclusion outside its verified panels")
    header, main = body.children
    _check_failed_header(header, run.run)
    for panel, (key, _, title) in zip(main.children, FAILED_PANELS, strict=True):
        replay.require(page.ids[key] == [panel] and panel.children
                       and _line(panel.children[0], "h2") == (title,), f"{key}: invalid failed report panel")
        if key in ABSENT_RESULTS:
            text = ABSENT_RESULTS[key]
            replay.require(_container(panel, "section", ("h2",) + ("p",) * len(text))
                           and tuple(_line(node, "p") for node in panel.children[1:]) == tuple((s,) for s in text),
                           f"{key}: expected only missing-evidence text in failed report")
        elif key == "diagnostics":
            _check_failed_diagnostics(panel, run.run, diff)
        elif key == "evidence":
            _check_failed_inventory(panel, run)
        # The comparison panel was already checked against this exact Diff (or its absence).


def check_comparison_panel(html, diff):
    """Check H01's comparison semantics without snapshotting the full HTML."""
    page = replay._ReportMarkup(html)
    replay.require(len(page.ids["comparison"]) == 1, "missing or duplicated comparison report panel")
    panel, = page.ids["comparison"]
    replay.require(panel.tag == "section" and not panel.text.strip()
                   and not DISPLAY_ATTRIBUTES.intersection(panel.attrs) and len(panel.children) >= 2
                   and _line(panel.children[0], "h2") == ("原版、预测与实改",),
                   "wrong comparison panel heading or extra content")
    content = panel.children[1:]
    if diff is None:
        replay.require(len(content) == 1 and _line(content[0], "p") == ("本次未提供可读取的复验记录。",),
                       "report without a Diff must not display comparison conclusions or roles")
        return page

    blocked = diff.status == "INCOMPARABLE"
    title = {"PLAN_MISMATCH": "实际改版偏离方案", "COMPARABLE": "条件可比", "INCOMPARABLE": "条件不一致，不能直接比较"}
    notes = [(f"{title[diff.status]} · {diff.status} ·", _pointer("status"),
              "。运行身份按本次证据记录列出，未读取其他目录。")]
    if blocked:
        check_no_improvement(diff)
        notes.append(("本报告证据不足，不给改善率结论。",))
    if diff.improvement_unavailable_reason:
        notes.append((diff.improvement_unavailable_reason,))
    replay.require(len(content) == len(notes) + 1 + bool(diff.matches)
                   and [_line(node, "p") for node in content[:len(notes)]] == notes,
                   "comparison panel has wrong status or unsupported extra conclusions")

    roles = []
    for label, role, metric, rate in ROLE_ROWS:
        ref = getattr(diff, role)
        value = getattr(diff, metric)
        gain = getattr(diff, rate) if rate else None
        fields = (_pointer(role), "·", _pointer(metric), *(("·", _pointer(rate)) if rate else ()))
        roles.append((role, ((label,), (ref.id,), (ref.manifest_sha256,), ("未提供" if value is None else repr(value),),
                             ("—" if gain is None else repr(gain),), fields)))
    _check_table(content[len(notes)], ROLE_COLUMNS, roles)
    if diff.matches:
        matches = [(f"matches/{i}", (("、".join(match.before_ids) or "无",), ("、".join(match.after_ids) or "无",),
                                    (_pointer(f"matches/{i}"),))) for i, match in enumerate(diff.matches)]
        _check_table(content[-1], MATCH_COLUMNS, matches)
    return page


def _report(invoke, name, run, diff=None):
    blocked = run.run.status != "COMPLETE"
    published = loads(Diff, run.read_bytes("diff.json")) if "diff.json" in replay.files(run) else None
    replay.require(diff == published and (published is None or (published.status == "INCOMPARABLE") == blocked)
                   and (blocked or published is not None), "comparison report is not bound to the published Diff or refusal")
    report, _ = invoke(name, "report", code=3 if blocked else 0, status=run.run.status, run=run.directory)
    html = replay.report_binding(run, report)
    if blocked:
        replay.check_report_graphics(html, diagnostics=run.run.diagnostics.items)
    else:
        replay.check_report_graphics(html, loads(Snapshot, run.read_bytes("snapshot.json")))
    page = check_comparison_panel(html, published)
    if blocked:
        _check_failed_document(page, run, published)
    if published is not None and published.status == "PLAN_MISMATCH":
        for i, item in enumerate(published.diagnostics.items):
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


def _staged_invoker(root, data):
    inputs = root / "inputs"
    for name, content in data.items():
        replay.write_new(inputs / name, content)
    count, ids, manifests = Counter(), set(), set()

    def invoke(name, command, code=0, status="COMPLETE", **options):
        run, result = _invoke(root / name, command, code, status, **options)
        replay.require(run.run.id not in ids and run.manifest_sha256 not in manifests,
                       "commands published duplicate run identities or manifests")
        ids.add(run.run.id)
        manifests.add(run.manifest_sha256)
        count[code] += 1
        return run, result

    return invoke, count


def _analyze_capture(invoke, inputs, data, *, name, case, capture, source, setup_file="setup.json", setup_bytes=None):
    setup_bytes = data["setup.json"] if setup_bytes is None else setup_bytes
    run, _ = invoke(name, "analyze", capture=capture.directory, setup=inputs / setup_file, mesh=inputs / "mesh.json")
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


def _plan_b0(invoke, inputs, data, base, base_capture, source):
    plan, stdout = invoke("prediction", "optimize", run=base.directory, capture=base_capture.directory,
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
    measures = replay.path_evidence(plan, data, "B0-prediction", replay.FIXED, captured_source=source)
    preferred = decision.candidates[decision.preferred_index].score
    replay.require(preferred.worst_impedance_rel_error == measures["worst_deviation_rel"]
                   and preferred.worst_sdd11_abs == measures["max_sdd11_abs"],
                   "preferred score does not match the recomputed section deviation and complex response")
    return plan, measures


def _unchanged_inputs(root, sources, data):
    replay.require(all(p.read_bytes() == data[name] and (root / "inputs" / name).read_bytes() == data[name]
                       for name, p in sources.items()), "frozen or staged input bytes changed")


def _exercise(root, api, sources, data, boards, setup, limits):
    inputs = root / "inputs"
    invoke, count = _staged_invoker(root, data)
    caps, observations, paths, source_by_case = {}, {}, {}, {}

    for case in CASES:
        caps[case], source_by_case[case] = _d01_in_memory_test_double(invoke, root, *api, case, boards[case], data)
        observations[case], paths[case] = _analyze_capture(
            invoke, inputs, data, name=case, case=case, capture=caps[case], source=source_by_case[case],
        )

    base = observations["B0"]
    plan, paths["prediction"] = _plan_b0(invoke, inputs, data, base, caps["B0"], source_by_case["B0"])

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
    changed, measured = _analyze_capture(
        invoke, inputs, data, name="B1-changed-seed", case="B1", capture=caps["B1"], source=source_by_case["B1"],
        setup_file="changed-setup.json", setup_bytes=altered_bytes,
    )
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

    _unchanged_inputs(root, sources, data)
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


class _BoardIdentity(NamedTuple):
    project_uuid: str
    relative_pcb_path: str
    pcb_document_uuid: str


_IDENTITY = _BoardIdentity("v03-b02-project", "pcb/identity-test-double.epcb2", "v03-b02-document")
_IDENTITY_EDITS = {
    "project_uuid": "v03-b02-other-project",
    "relative_pcb_path": "pcb/other-identity-test-double.epcb2",
    "pcb_document_uuid": "v03-b02-other-document",
}
_STABLE_IDENTITY = frozenset({"board_id", "relative_pcb_path", "pcb_document_uuid"})
_STABLE_REVISION = frozenset({"logical_revision", "pcb_bytes", "projection", "raw_bytes"})


def _d01_projection_digest(value):
    # Independent of the installed adapter's digest implementation; mirrors its
    # sorted, compact JSON with ASCII escapes (not K03's hash of a written file).
    return replay.digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                                    allow_nan=False).encode("ascii"))


def _identity_observation(project, index, identity, frozen_bytes, *, reused_revision=None):
    """Construct only the D01 test-double return values, never native sources."""
    def marker(domain, data=b""):
        return replay.digest(f"{IDENTITY_TEST_DOUBLE}/{domain}/".encode("ascii") + data)

    projection = json.loads(frozen_bytes)
    # These are surrogates, not D01 logical-record or native PCB byte hashes.
    # Hold them fixed across identity-only mutations to isolate the gate.
    revision = marker("logical-revision", frozen_bytes) if reused_revision is None else reused_revision
    projection.update(kind="jlceda-cli", editor_version=IDENTITY_TEST_DOUBLE,
                      board_id=_d01_projection_digest(list(identity)), revision=revision)
    projection["input_sha256"] = _d01_projection_digest(projection)
    raw = from_document(RawBoard, projection)
    board = project.Board(index, identity.relative_pcb_path,
                          project.Document(identity.pcb_document_uuid, "V03 B02 same display name", revision, ()),
                          marker("index"), marker("pcb-bytes", frozen_bytes))
    return board, raw


def _unchanged_capture_evidence(base, actual):
    before, after = (json.loads(run.read_bytes("capture.json")) for run in (base, actual))
    unchanged = {label for label, name in (
        ("board_id", "board_id"), ("relative_pcb_path", "board_file"), ("pcb_document_uuid", "board_uuid"),
        ("logical_revision", "revision"), ("projection", "input_sha256"),
    ) if before[name] == after[name]}
    if before["before"]["board_sha256"] == after["before"]["board_sha256"]:
        unchanged.add("pcb_bytes")
    if base.read_bytes("raw.json") == actual.read_bytes("raw.json"):
        unchanged.add("raw_bytes")
    return unchanged


def _check_identity_refusal(run, diff, code):
    check_refusal(run, code, "/after/capture", has_diff=True)
    replay.require(not diff.matches and diff.diagnostics == run.run.diagnostics
                   and [(item.stage, item.blocking) for item in diff.diagnostics.items] == [("compare", True)],
                   "R01 identity refusal must precede alignment and bind the exact blocking Diff and Run diagnostic")


def _exercise_identity(root, api, sources, data):
    analysis, project = api
    invoke, counts = _staged_invoker(root, data)
    inputs = root / "inputs"
    index = root / "nonexistent-test-project" / "identity-test-double.eprj3"

    def observe(label, case, identity, reused_revision):
        board, raw = _identity_observation(project, index, identity, data[f"{case}/raw.json"],
                                           reused_revision=reused_revision)
        cap, source = _capture_with_d01_test_double(
            invoke, root, analysis, case, data, label, IDENTITY_TEST_DOUBLE, board, raw,
        )
        run, measures = _analyze_capture(invoke, inputs, data, name=label, case=case, capture=cap, source=source)
        return board, cap, source, run, measures["worst_deviation_rel"]

    base_board, base_capture, base_source, base, d0 = observe("B0", "B0", _IDENTITY, None)
    plan, measures = _plan_b0(invoke, inputs, data, base, base_capture, base_source)
    predicted = measures["worst_deviation_rel"]
    common = {"base": base.directory, "plan": plan.directory, "base_capture": base_capture.directory}
    cases = (
        ("same_board_new_revision", "B1", _IDENTITY, None, None, _STABLE_IDENTITY),
        *((f"changed_{field}", "B1", _IDENTITY._replace(**{field: value}), None, "BOARD_IDENTITY_CHANGED",
           _STABLE_IDENTITY - ({"board_id"} if field == "project_uuid" else {"board_id", field}))
          for field, value in _IDENTITY_EDITS.items()),
        ("same_revision_changed_projection", "B1", _IDENTITY, base_source.revision, "ACTUAL_NOT_INDEPENDENT",
         _STABLE_IDENTITY | {"logical_revision"}),
        ("repeat_same_observation", "B0", _IDENTITY, None, "ACTUAL_NOT_INDEPENDENT",
         _STABLE_IDENTITY | _STABLE_REVISION),
    )
    results = {}
    b1 = None
    for label, case, identity, reused_revision, code, expected_unchanged in cases:
        board, capture, _, actual, deviation = observe(label, case, identity, reused_revision)
        unchanged = _unchanged_capture_evidence(base_capture, capture)
        replay.require(unchanged == expected_unchanged and board.document.title == base_board.document.title,
                       f"{label}: this control does not isolate the expected identity and revision evidence")
        snapshot = loads(Snapshot, actual.read_bytes("snapshot.json"))
        if code is None:
            b1 = snapshot
        elif case == "B1":
            replay.require(replace(snapshot, source=b1.source) == b1,
                           f"{label}: identity/revision control changed the B1 geometry or conditions")
        exit_code = 0 if code is None else 4
        run, stdout = invoke(f"{label}-compare", "compare", code=exit_code,
                             status="COMPLETE" if code is None else "PARTIAL",
                             **common, actual=actual.directory, actual_capture=capture.directory)
        diff = _comparison_diff(run, plan, base, actual, comparable=code is None, identity_refusal=code is not None,
                                same_key=identity == _IDENTITY)
        expected_status = "COMPARABLE" if code is None else "INCOMPARABLE"
        replay.require(stdout["diff"] == diff.status == expected_status, f"{label}: wrong real R01 comparison status")
        result = {"compare_exit": exit_code, "status": diff.status, "unchanged_vs_base": sorted(unchanged)}
        if code is None:
            check_size_diagnostics(diff)
            check_diff_metrics(diff, (d0, predicted, deviation))
            replay.require(diff.actual_improvement_frac == diff.predicted_improvement_frac >= 0.30,
                           "same-board revision did not reproduce the on-plan improvement")
            result["modeled_improvement_frac"] = diff.actual_improvement_frac
        else:
            _check_identity_refusal(run, diff, code)
            result["blocking_diagnostic"] = {"code": code, "path": "/after/capture"}
        results[label] = result

    _unchanged_inputs(root, sources, data)
    return {"kind": IDENTITY_TEST_DOUBLE, "engineering_acceptance": False, "live_capture": False,
            "native_project_created": False, "input_sha256": {name: replay.digest(payload) for name, payload in data.items()},
            "cli_exit_counts": dict(counts), "cases": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--fixtures", required=True, type=Path, help="Pinned B02 generated directory, never a native project")
    parser.add_argument("--identity-controls", action="store_true",
                        help="Run same-board and independent-revision controls instead of the default G05 controls")
    args = parser.parse_args(argv)
    try:
        api = _joint_api()
        frozen = frozen_b_inputs(args.fixtures, ("B0", "B1") if args.identity_controls else CASES)
        with TemporaryDirectory(prefix="v03-g05-test-double-") as folder, patch(
            "subprocess.Popen", side_effect=replay.ReplayError("child processes are forbidden in this development control"),
        ):
            result = (_exercise_identity(Path(folder), api, *frozen[:2]) if args.identity_controls
                      else _exercise(Path(folder), api, *frozen))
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
