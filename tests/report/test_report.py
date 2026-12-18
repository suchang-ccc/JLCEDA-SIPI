from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import runpy

import pytest

from jlceda_sipi.report import render
from jlceda_sipi.storage import StorageError, load_run


FIXTURES = runpy.run_path(str(Path(__file__).resolve().parents[1] / "fixtures" / "report"
                              / "build_synthetic_report.py"))
PUBLISH = FIXTURES["publish_synthetic"]


class ParsedReport(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_static_report_safely_links_exact_trace_and_preserves_sources(tmp_path):
    run = PUBLISH(tmp_path / "run")
    html = render(load_run(run.directory))
    assert html == render(run)
    assert str(tmp_path) not in html
    assert "<html lang=\"zh-CN\">" in html and "合成夹具" in html
    assert "建议修改" in html and "未证明全局最优" in html
    assert escape(FIXTURES["UNTRUSTED_NAME"]) in html
    assert escape(FIXTURES["UNTRUSTED_ID"]) in html
    assert "href=\"#segment-1\"" in html
    assert "trace-1-p" in html and "trace-1-n" in html
    assert "run.json#/worst_point/impedance_ohm" in html and "120.0 Ω" in html
    assert "snapshot.json#/segments/1/p" in html
    assert "sections.json#/values/delay_s_per_m" in html
    assert "candidates.json" in html and "sdd.csv" in html
    assert "response.json#/frequency/sdd11/0" in html and "[0.0, 0.0]" in html
    assert "回损无限" in html and "未代成有限 dB" in html
    assert "response.json#/tdr/windows/0" in html and "不代表反射成因唯一" in html
    assert "闭眼（宽度为零）" in html and "response.json#/eye/width_s" in html
    parsed = ParsedReport(html)
    ids = {attrs["id"] for _, attrs in parsed.tags if "id" in attrs}
    hrefs = [attrs["href"] for tag, attrs in parsed.tags if tag == "a"]
    assert all(href.startswith("#") and href[1:] in ids for href in hrefs)
    assert {"#trace-1-p", "#trace-1-n"} <= set(hrefs)
    assert any(tag == "g" and attrs.get("id") == "trace-1-p" for tag, attrs in parsed.tags)
    assert not any(tag in {"script", "img", "iframe", "link"} or "src" in attrs
                   for tag, attrs in parsed.tags)
    assert not any(name.startswith("on") for _, attrs in parsed.tags for name in attrs)
    assert load_run(run.directory).manifest_sha256 == run.manifest_sha256


def test_failure_does_not_reuse_previous_run_or_publish_provisional_values(tmp_path):
    ready = PUBLISH(tmp_path / "sibling-success")
    assert "建议修改" in render(ready)
    failed = PUBLISH(tmp_path / "failed", failure=True)
    html = render(load_run(failed.directory, allow_incomplete=True))
    assert "FAILED" in html and "证据不足" in html
    assert "MISSING_DK" in html and "/stack/er" in html and "补充带来源" in html
    assert "NOT_CONVERGED" in html and "未发布最终截面值" in html
    assert "BUDGET_EXHAUSTED" in html
    assert "建议修改" not in html and "report-synthetic" not in html and "120.0 Ω" not in html
    assert "不复用旧曲线" in html and 'class="board"' not in html


@pytest.mark.parametrize("options, expected", [
    ({"with_time": False}, "缺少眼图"),
    ({"converged": False}, "截面未收敛或失败"),
    ({"artifacts_override": {"snapshot.json": None}}, "缺少可读取的快照"),
    ({"artifacts_override": {"setup.json": b'{"version":"1.0","version":"1.0"}'}}, "DUPLICATE_KEY"),
    ({"artifacts_override": {"limits.json": None}}, "缺少可读取的判据"),
])
def test_completed_storage_is_not_equivalent_to_qualified_report(tmp_path, options, expected):
    report = render(PUBLISH(tmp_path / "run", **options))
    assert "COMPLETE" in report and "证据不足" in report
    assert expected in report and "建议修改" not in report and "上游首选" not in report


@pytest.mark.parametrize(("case", "source"), [
    ("stack", "sections.json#/section"),
    ("missing_geometry", "snapshot.json#/segments/1"),
    ("unknown_segment", "limits.json#/segment_ids/0"),
])
def test_rejects_well_formed_evidence_for_other_geometry(tmp_path, case, source):
    baseline = PUBLISH(tmp_path / "baseline")
    if case == "stack":
        section = json.loads(baseline.read_bytes("sections.json"))
        section["section"]["er"] = 9.0
        overrides = {"sections.json": section}
    elif case == "missing_geometry":
        overrides = {"sections/neck.json": None}
    else:
        limits = json.loads(baseline.read_bytes("limits.json"))
        limits["segment_ids"] = ["missing-from-this-board"]
        overrides = {"limits.json": limits}

    html = render(PUBLISH(tmp_path / "mismatch", artifacts_override=overrides))
    assert "证据不足" in html and source in html
    assert "建议修改" not in html and "上游首选" not in html


def test_incomparable_diff_names_roles_without_improvement(tmp_path):
    run = PUBLISH(tmp_path / "run", artifacts_override={
        "diff.json": FIXTURES["sample_document"]("diff.incomparable.v1.json"),
    })
    report = render(run)
    assert "原版" in report and "方案预测" in report and "实改重读（非硬件测量）" in report
    assert "条件不一致，不能直接比较" in report and "不提供" not in report
    assert "不给改善率结论" in report and "建议修改" not in report


def test_report_refuses_changed_or_unpublished_evidence(tmp_path):
    original = PUBLISH(tmp_path / "run")
    original.directory.joinpath("response.json").write_text('{"changed":true}', encoding="utf-8")
    with pytest.raises(StorageError, match="changed evidence"):
        render(original)
    original.directory.joinpath("manifest.json").unlink()
    with pytest.raises(StorageError):
        render(original)
