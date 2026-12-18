"""Report projection from K02 records and a K03 published directory."""

from fractions import Fraction
from html import escape

from jlceda_sipi.contracts import (
    ContractError, Decision, DecisionStatus, Diff, DiffStatus, Limits, Response, RunStatus,
    Section, SectionResult, SectionStatus, Setup, Snapshot, loads, validate_business,
)
from jlceda_sipi.storage import LoadedRun, StorageError, load_run

from ._graphics import board, chart, section_sketch
from ._style import CSS


def _text(value):
    if isinstance(value, float):
        return repr(value)
    return "未提供" if value is None else escape(str(value))


def _src(path, pointer=""):
    return f"<code>{_text(path)}{_text('#' + pointer) if pointer else ''}</code>"


def _join(values):
    return "、".join(_text(value) for value in values) or "无"


def _facts(items):
    return '<dl class="summary">' + "".join(
        f"<div><dt>{title}</dt><dd>{value}</dd></div>" for title, value in items
    ) + "</dl>"


def _table(headers, rows):
    head = "".join(f'<th scope="col">{col}</th>' for col in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _panel(key, title, body):
    return f'<section id="{key}"><h2>{title}</h2>{body}</section>'


def _missing(message):
    return f'<p class="missing">{message}</p>'


class _Evidence:
    def __init__(self, loaded):
        self.run = loaded
        self.paths = {artifact.path for artifact in loaded.run.artifacts}
        self.notes = []
        self.blocked = False

    def note(self, source, message, *, blocking=True):
        self.blocked |= blocking
        self.notes.append((source, message, "阻断" if blocking else "提示"))

    def read(self, contract, path, *, keep_geometry=False):
        if path not in self.paths:
            return None
        try:
            value = loads(contract, self.run.read_bytes(path), check_business=not keep_geometry)
        except ContractError as exc:
            for item in exc.diagnostics.items:
                self.note(_src(path, item.path), f"{_text(item.code)}：{_text(item.message)}")
            return None
        if keep_geometry:
            for item in validate_business(value).items:
                self.note(_src(path, item.path), f"{_text(item.code)}：{_text(item.message)}",
                          blocking=item.blocking)
        return value


class _BoardLinks:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.segments = {}
        self.primitives = {}
        for i, segment in enumerate(snapshot.segments if snapshot else ()):
            self.segments.setdefault(segment.id, []).append((i, segment))
            for leg, trace in (("p", segment.p), ("n", segment.n)):
                for primitive_id in trace.ids:
                    self.primitives.setdefault(primitive_id, []).append((i, leg))

    def segment(self, segment_id):
        matches = self.segments.get(segment_id, ())
        if len(matches) != 1:
            return f"{_text(segment_id)}（无唯一图元映射）"
        return f'<a href="#segment-{matches[0][0]}">{_text(segment_id)} · 定位区段</a>'

    def primitive(self, primitive_id):
        matches = self.primitives.get(primitive_id, ())
        if not matches:
            return f"{_text(primitive_id)}（未绘制）"
        return "、".join(
            f'<a href="#trace-{i}-{leg}">{_text(primitive_id)} · {leg.upper()} / 区段 {i + 1}</a>'
            for i, leg in matches
        )

    def render(self):
        snapshot = self.snapshot
        if snapshot is None:
            return _missing("缺少可读取的快照；不从其他运行借用板图。")

        def coordinates(point):
            return f"({_text(point[0])}, {_text(point[1])})"

        data = []
        for i, segment in enumerate(snapshot.segments):
            for leg, trace in (("p", segment.p), ("n", segment.n)):
                fields = f"/segments/{i}"
                data.append((
                    f'<a href="#trace-{i}-{leg}">{_text(segment.id)} · {leg.upper()}</a>',
                    _join(trace.ids),
                    f"{coordinates(trace.start_m)} → {coordinates(trace.end_m)}",
                    f"线宽 {_text(segment.width_m)} m / 边距 {_text(segment.gap_m)} m",
                    f"{_text(segment.plane)} / {'锁定' if segment.locked else '可改'} · {_text(segment.evidence)}",
                    _src("snapshot.json", f"{fields}/{leg}") + " · " + _src("snapshot.json", fields),
                ))
        issues = [
            (_text(issue.code), _text(issue.message), "；".join(map(self.primitive, issue.primitive_ids)),
             _src("snapshot.json", f"/issues/{i}"))
            for i, issue in enumerate(snapshot.issues)
        ]
        return (
            f'<p>信号层：{_text(snapshot.stack.signal)}。中心线按同一比例绘制；'
            '橙色表示当前定位；图元跨多个区段时分别列出。坐标表为 m，原快照为 mm。</p>'
            + board(snapshot)
            + _table(("区段 / 导体", "图元 ID", "起点 → 终点 (m)", "几何", "参考面和锁定", "来源"), data)
            + (_table(("未覆盖结构", "说明", "图元", "来源"), issues) if issues else "")
        )


def _diagnostics(evidence, diagnostics, links, path, prefix=""):
    for i, item in enumerate(diagnostics.items):
        location = _src(path, f"{prefix}/items/{i}") + " · 字段 " + _src(item.path or "/")
        ids = "；".join(map(links.primitive, item.primitive_ids))
        message = f"{_text(item.stage)} / {_text(item.code)}：{_text(item.message)}"
        if item.hint:
            message += f"<br>下一步：{_text(item.hint)}"
        if ids:
            message += f"<br>图元：{ids}"
        evidence.note(location, message, blocking=item.blocking)


def _model(snapshot, setup):
    values = []
    if snapshot:
        stack = snapshot.stack
        values.extend((
            ("信号层及参考面", f"{_text(stack.signal)} / {_text(stack.lower_plane)} / {_text(stack.upper_plane)} · "
             + _src("snapshot.json", "/stack")),
            ("叠层设计值及来源", f"Dk {_text(stack.er)}；下距 {_text(stack.lower_m)} m；"
             f"上距 {_text(stack.upper_m)} m；铜厚 {_text(stack.trace_m)} m；{_text(stack.provenance)} · "
             + _src("snapshot.json", "/stack")),
        ))
    if setup:
        values.extend((
            ("差分参考 / 源 / 负载",
             f"{_text(setup.reference_ohm)} / {_text(setup.source_ohm)} / {_text(setup.load_ohm)} Ω "
             + " · ".join(_src("setup.json", "/" + k) for k in ("reference_ohm", "source_ohm", "load_ohm"))),
            ("激励", f"{_text(setup.stimulus.bit_rate_bps)} bit/s · {_text(setup.stimulus.pattern)} · "
             f"种子 {_text(setup.stimulus.seed)} · 全幅线性边沿 {_text(setup.stimulus.edge_s)} s · "
             f"开路峰值 {_text(setup.stimulus.open_peak_v)} V " + _src("setup.json", "/stimulus")),
            ("通道模型", f"{_text(setup.model.kind)} · {_text(setup.model.version)} "
             + _src("setup.json", "/model")),
        ))
    return (
        '<p>v1 模型边界：无损导体与介质，仅含失配引起的传输变化。'
        '差模二端口等效假设不支持模式转换；不证明实际宽频损耗、BER 或协议合规。</p>'
        + (_facts(values) if values else _missing("未提供已校验的叠层或工况。"))
    )


def _worst(point, links, blocked):
    if point is None:
        return _missing("本次运行未提供最坏点。")
    label = "最坏点记录（只作留证，不给结论）" if blocked else "最坏点（上游记录）"
    return (
        f"<h3>{label}</h3>"
        + _facts((
            ("区段", links.segment(point.segment_id) + " · " + _src("run.json", "/worst_point/segment_id")),
            ("图元", "；".join(map(links.primitive, point.primitive_ids)) + " · "
             + _src("run.json", "/worst_point/primitive_ids")),
            ("差分阻抗", _text(point.impedance_ohm) + " Ω · " + _src("run.json", "/worst_point/impedance_ohm")),
            ("相对目标偏差（比例）", _text(point.deviation_rel) + " · " + _src("run.json", "/worst_point/deviation_rel")),
        ))
    )


def _check_geometry(evidence, snapshot, records, limits):
    """Check SI input identity only. One section can cover several equal segments."""
    stack = snapshot.stack
    expected = {}
    for i, segment in enumerate(snapshot.segments):
        key = Section(kind=stack.kind, width_m=segment.width_m, gap_m=segment.gap_m,
                      trace_m=stack.trace_m, lower_m=stack.lower_m, upper_m=stack.upper_m,
                      coat_m=stack.coat_m, er=stack.er)
        expected.setdefault(key, []).append(i)
    seen = set()
    for path, result in records:
        if result.section not in expected:
            evidence.note(_src(path, "/section"), "截面的尺寸或叠层与本次快照不匹配。")
        seen.add(result.section)
    for key, indices in expected.items():
        if key not in seen:
            for i in indices:
                evidence.note(_src("snapshot.json", f"/segments/{i}"),
                              f"区段 {_text(snapshot.segments[i].id)} 缺少对应截面证据。")
    if limits:
        segment_ids = {s.id for s in snapshot.segments}
        for i, name in enumerate(limits.segment_ids):
            if name not in segment_ids:
                evidence.note(_src("limits.json", f"/segment_ids/{i}"),
                              f"约束区段 {_text(name)} 不在本次快照中。")


def _check_decision(evidence, decision, limits, links, worst):
    """Reject contradictory recorded claims; never enumerate or score candidates."""
    if decision.status == DecisionStatus.INSUFFICIENT:
        return
    if limits is None:
        evidence.note(_src("limits.json"), "缺少可读取的判据，不能显示合格、无解或推荐结论。")
        return
    if decision.status in (DecisionStatus.KEEP, DecisionStatus.CHANGE) and worst is None:
        evidence.note(_src("run.json", "/worst_point"), "缺少本次运行的最坏点证据。")
    if (decision.status == DecisionStatus.KEEP and worst is not None
            and worst.deviation_rel > limits.max_impedance_rel_error):
        evidence.note(_src("run.json", "/worst_point/deviation_rel"),
                      "本次最坏点偏差超出所列限值，不能确认保留设计。")
    if decision.status != DecisionStatus.CHANGE:
        return
    preferred = decision.candidates[decision.preferred_index]
    width, gap = preferred.width_nm, preferred.gap_nm
    checks = (
        (width in limits.width_nm, "width_nm"),
        (gap in limits.gap_nm, "gap_nm"),
        (width >= limits.min_width_nm, "min_width_nm"),
        (width <= limits.max_width_nm, "max_width_nm"),
        (gap >= limits.min_gap_nm, "min_gap_nm"),
        (gap <= limits.max_gap_nm, "max_gap_nm"),
        (2 * width + gap <= limits.max_total_width_nm, "max_total_width_nm"),
        (preferred.score.worst_impedance_rel_error <= limits.max_impedance_rel_error,
         "max_impedance_rel_error"),
    )
    for consistent, field in checks:
        if not consistent:
            evidence.note(_src("limits.json", "/" + field), "候选记录与本次约束矛盾，不能推荐。")
    for i, name in enumerate(limits.segment_ids):
        matches = links.segments.get(name, ())
        if len(matches) != 1:
            continue  # Missing or ambiguous segment already blocks the snapshot.
        _, segment = matches[0]
        original = tuple(Fraction(str(m)) * 10**9 for m in (segment.width_m, segment.gap_m))
        if ((segment.locked and original != (width, gap))
                or (not limits.move_centerlines and sum(original) != width + gap)):
            evidence.note(_src("limits.json", f"/segment_ids/{i}"),
                          "候选尺寸与锁定段或固定中心距不一致。")


def _sections(records):
    if not records:
        return _missing("未提供可读取的场截面。")
    content = []
    for path, result in records:
        section = result.section
        values = _facts((
            ("截面来源", _text(result.solver_version) + " · " + _src(path, "/section_key")),
            ("宽度 / 边距 / 铜厚", f"{_text(section.width_m)} / {_text(section.gap_m)} / {_text(section.trace_m)} m · "
             + _src(path, "/section")),
            ("Dk / 下距 / 上距", f"{_text(section.er)} / {_text(section.lower_m)} m / {_text(section.upper_m)} m · "
             + _src(path, "/section")),
            ("模型假设", _join(result.assumptions) + " · " + _src(path, "/assumptions")),
        ))
        metrics = _missing("未发布最终截面值；以下仅列本次已记录的网格级。")
        if result.status == SectionStatus.CONVERGED and result.values:
            metrics = _facts((
                ("差分阻抗", _text(result.values.zdiff_ohm) + " Ω · " + _src(path, "/values/zdiff_ohm")),
                ("奇模单位长度时延", _text(result.values.delay_s_per_m) + " s/m · "
                 + _src(path, "/values/delay_s_per_m")),
                ("P、N 矩阵证据", " · ".join(
                    _src(path, "/values/" + field) for field in ("c_f_per_m", "c0_f_per_m", "l_h_per_m"))),
            ))
        rows = [
            (_text(level.level), _text(level.boundary), _text(level.min_step_m), _text(level.dof),
             _text(level.residual), _text(level.zdiff_ohm), _text(level.delay_s_per_m), _src(path, f"/levels/{i}"))
            for i, level in enumerate(result.levels)
        ]
        status = {SectionStatus.NOT_CONVERGED: "未收敛", SectionStatus.FAILED: "求解失败",
                  SectionStatus.CONVERGED: "已收敛"}[result.status]
        content.append(
            f"<article><h3>{status} · {_text(result.status)} · {_src(path, '/status')}</h3>"
            + '<div class="grid"><div>' + values + "</div><figure><figcaption>层序示意（非比例）</figcaption>"
            + section_sketch(section) + "</figure></div>" + metrics
            + (_table(("网格级", "边界", "最小步长 (m)", "自由度", "残差", "阻抗 (Ω)",
                       "时延 (s/m)", "来源"), rows) if rows else "")
            + "</article>"
        )
    return "".join(content)


def _curves(response, links):
    if response is None:
        return _missing("本次没有可读取的 SDD、TDR 或眼图；不复用旧曲线。")
    f = response.frequency
    source = lambda pointer: _src("response.json", pointer)
    plots = [
        chart(label, source("/frequency/" + key), f.frequency_hz, "Hz",
              (("实部", tuple(z.real for z in values)), ("虚部", tuple(z.imag for z in values))), "无量纲")
        for label, key, values in (("SDD11", "sdd11", f.sdd11), ("SDD21", "sdd21", f.sdd21))
    ]
    plots.append(chart("插损", source("/frequency/insertion_loss_db"), f.frequency_hz, "Hz",
                       (("", f.insertion_loss_db),), "dB"))
    plots.append(chart("回损（仅有限样本）", source("/frequency/return_loss_db"), f.frequency_hz, "Hz",
                       (("", f.return_loss_db),), "dB"))
    exact = sum(f.infinite_return_loss)
    zero = (
        f"<p>{exact} 个频点为精确零反射；回损无限（原字段为 null，标志为 true），未代成有限 dB。"
        f"{source('/frequency/infinite_return_loss')}</p>"
        if exact else ""
    )
    first_row = _table(("首个频点 (Hz)", "SDD11 [实, 虚]", "SDD21 [实, 虚]", "回损 (dB)", "来源"), ((
        _text(f.frequency_hz[0]),
        f"[{_text(f.sdd11[0].real)}, {_text(f.sdd11[0].imag)}]",
        f"[{_text(f.sdd21[0].real)}, {_text(f.sdd21[0].imag)}]",
        "无限（null）" if f.infinite_return_loss[0] else _text(f.return_loss_db[0]),
        " · ".join(source("/frequency/" + key + "/0") for key in (
            "frequency_hz", "sdd11", "sdd21", "return_loss_db", "infinite_return_loss")),
    ),)) if f.frequency_hz else ""

    tdr = _missing("缺少 TDR 数据。")
    if response.tdr:
        t = response.tdr
        windows = [
            (f"{_text(item.start_s)} ～ {_text(item.end_s)}",
             "；".join(map(links.segment, item.segment_ids)), source(f"/tdr/windows/{i}"))
            for i, item in enumerate(t.windows)
        ]
        tdr = (
            '<div class="grid">'
            + chart("TDR 阻抗", source("/tdr/impedance_ohm"), t.time_s, "s", (("", t.impedance_ohm),), "Ω")
            + chart("TDR 反射比", source("/tdr/rho"), t.time_s, "s", (("", t.rho),), "无量纲") + "</div>"
            + ("<p>时间窗提供候选位置，不代表反射成因唯一。</p>"
               + _table(("时间窗 (s)", "候选区段", "来源"), windows) if windows else "")
        )

    eye = _missing("缺少眼图数据。")
    if response.eye:
        e = response.eye
        shown = e.traces_v[:8]
        eye = (
            _facts((
                ("眼高", _text(e.height_v) + " V · " + source("/eye/height_v")),
                ("眼宽", _text(e.width_s) + " s · " + source("/eye/width_s")),
                ("阈值和相位参考", f"±{_text(e.threshold_v)} V / {_text(e.phase_reference_s)} s · "
                 + source("/eye/threshold_v") + " · " + source("/eye/phase_reference_s")),
            ))
            + (f"<p>闭眼（宽度为零）：{_text(e.closed_reason) if e.closed_reason else '未提供闭眼原因'} · "
               + source("/eye/closed_reason") + "</p>" if e.width_s == 0 else "")
            + f"<p>预览前 {len(shown)} / {len(e.traces_v)} 条 UI 轨迹；上方指标直接引用完整运行记录。</p>"
            + chart("接收端眼图", source("/eye/traces_v"), e.phase_s, "s",
                    tuple(("", trace) for trace in shown), "V")
        )
    return (
        f"<p>模型：{_text(response.model.kind)} · {_text(response.model.version)} · {source('/model')}。"
        "曲线来自本次 Response；缺样处断开。图轴仅作显示，复核值从原字段读取。</p>"
        + '<div class="grid">' + "".join(plots) + "</div>" + zero + first_row
        + "<h3>TDR</h3>" + tdr + "<h3>确定性眼图</h3>" + eye
    )


_DECISIONS = {
    DecisionStatus.KEEP: "满足目标 · 保留设计",
    DecisionStatus.CHANGE: "建议修改",
    DecisionStatus.INFEASIBLE: "无可行解",
    DecisionStatus.INSUFFICIENT: "证据不足",
}


def _candidates(decision, path, prefix, limits, blocked):
    if decision is None:
        return _missing("本次未提供可读取的优化决策。")
    status = "仅列上游记录，不作为推荐" if blocked else _DECISIONS[decision.status]
    criteria = _missing("未提供独立工艺约束文件。")
    if limits:
        criteria = _facts((
            ("目标阻抗", _text(limits.target_ohm) + " Ω · " + _src("limits.json", "/target_ohm")),
            ("允许阻抗相对偏差（比例）", _text(limits.max_impedance_rel_error) + " · "
             + _src("limits.json", "/max_impedance_rel_error")),
            ("总宽上限", _text(limits.max_total_width_nm) + " nm · " + _src("limits.json", "/max_total_width_nm")),
        ))
    rows = []
    for i, item in enumerate(decision.candidates):
        score = item.score
        preferred = "（上游首选）" if i == decision.preferred_index and not blocked else ""
        rows.append((
            _text(i) + preferred, _text(item.width_nm), _text(item.gap_nm), _text(item.status), _join(item.reasons),
            _text(score.worst_impedance_rel_error) if score else "—",
            _text(score.worst_sdd11_abs) if score else "—",
            _text(score.changed_segments) if score else "—",
            _text(score.total_delta_nm) if score else "—",
            _src(path, f"{prefix}/candidates/{i}"),
        ))
    return (
        f"<p>{status} · 上游状态：{_text(decision.status)} · { _src(path, prefix + '/status')}。</p>"
        + ("<p>存在未知候选；未证明全局最优。</p>" if any(item.status == "unknown" for item in decision.candidates) else "")
        + ("<p>候选未遍历完毕。</p>" if not decision.complete else "")
        + criteria
        + (_table(("索引", "线宽 (nm)", "边距 (nm)", "记录状态", "理由", "最坏相对偏差",
                   "最大 |SDD11|", "改动段数", "尺寸改变量 (nm)", "来源"), rows) if rows
           else _missing("没有已记录的候选项。"))
    )


def _comparison(diff, blocked):
    if diff is None:
        return _missing("本次未提供可读取的复验记录。")
    status = {DiffStatus.COMPARABLE: "条件可比", DiffStatus.PLAN_MISMATCH: "实际改版偏离方案",
              DiffStatus.INCOMPARABLE: "条件不一致，不能直接比较"}[diff.status]
    rows = []
    for label, role, metric, rate in (
        ("原版", "before", "baseline_worst_rel_error", None),
        ("方案预测", "prediction", "predicted_worst_rel_error", "predicted_improvement_frac"),
        ("实改重读（非硬件测量）", "after", "actual_worst_rel_error", "actual_improvement_frac"),
    ):
        ref = getattr(diff, role)
        rows.append((
            label, _text(ref.id), _text(ref.manifest_sha256), _text(getattr(diff, metric)),
            _text(getattr(diff, rate)) if rate and not blocked else "—",
            " · ".join(_src("diff.json", "/" + field) for field in (role, metric, *((rate,) if rate else ()))),
        ))
    matches = _table(("原版区段", "实改区段", "来源"), (
        (_join(item.before_ids), _join(item.after_ids), _src("diff.json", f"/matches/{i}"))
        for i, item in enumerate(diff.matches)
    )) if diff.matches else ""
    return (
        f"<p>{status} · {_text(diff.status)} · {_src('diff.json', '/status')}。"
        "运行身份按本次证据记录列出，未读取其他目录。</p>"
        + (_missing("本报告证据不足，不给改善率结论。") if blocked else "")
        + (_missing(_text(diff.improvement_unavailable_reason)) if diff.improvement_unavailable_reason else "")
        + _table(("版本角色", "运行 ID", "清单 SHA-256", "最坏偏差（比例）", "改善率（比例）", "来源"), rows)
        + matches
    )


def render(run: LoadedRun) -> str:
    """Return UTF-8-encodable HTML without changing the run or resolving parents.

    Load the input with storage.load_run(..., allow_incomplete=True) to display
    published failures. Integrity changes raise StorageError; invalid domain
    artifacts are shown as blocking evidence gaps instead of being substituted.
    """
    verified = load_run(run.directory, allow_incomplete=True)
    if verified.manifest_sha256 != run.manifest_sha256 or verified.run != run.run:
        raise StorageError("Report input no longer matches the loaded run")
    record = verified.run
    evidence = _Evidence(verified)
    snapshot = evidence.read(Snapshot, "snapshot.json", keep_geometry=True)
    setup = evidence.read(Setup, "setup.json")
    response = evidence.read(Response, "response.json")
    limits = evidence.read(Limits, "limits.json")
    diff = evidence.read(Diff, "diff.json")
    candidate_file = evidence.read(Decision, "candidates.json")
    decision = record.decision or candidate_file
    decision_path, decision_prefix = ("run.json", "/decision") if record.decision else ("candidates.json", "")
    sections = []
    for path in sorted(evidence.paths):
        if path == "sections.json" or (path.startswith("sections/") and path.endswith(".json")
                                       and path.count("/") == 1):
            section = evidence.read(SectionResult, path)
            if section is not None:
                sections.append((path, section))

    links = _BoardLinks(snapshot)
    if snapshot:
        _check_geometry(evidence, snapshot, sections, limits)
    evidence.blocked |= record.status != RunStatus.COMPLETE
    _diagnostics(evidence, record.diagnostics, links, "diagnostics.json")
    if decision:
        _diagnostics(evidence, decision.diagnostics, links, decision_path, decision_prefix + "/diagnostics")
        evidence.blocked |= decision.status == DecisionStatus.INSUFFICIENT
        if record.decision and candidate_file and record.decision != candidate_file:
            evidence.note(_src("candidates.json"), "候选文件与 run.json 嵌入决策不一致。")
        _check_decision(evidence, decision, limits, links, record.worst_point)
    if diff:
        _diagnostics(evidence, diff.diagnostics, links, "diff.json", "/diagnostics")
        evidence.blocked |= diff.status == DiffStatus.INCOMPARABLE
    if response:
        _diagnostics(evidence, response.diagnostics, links, "response.json", "/diagnostics")
        if setup and response.model != setup.model:
            evidence.note(_src("response.json", "/model"), "响应与工况的模型标识不一致。")
        if response.tdr and snapshot:
            for i, window in enumerate(response.tdr.windows):
                for j, name in enumerate(window.segment_ids):
                    if len(links.segments.get(name, ())) != 1:
                        evidence.note(_src("response.json", f"/tdr/windows/{i}/segment_ids/{j}"),
                                      "反射窗口与本次快照的区段无法唯一对应。")
        for field, label in (("tdr", "TDR"), ("eye", "眼图")):
            if getattr(response, field) is None:
                evidence.note(_src("response.json", "/" + field), f"缺少{label}，不能给出整链结论。")
    for path, section in sections:
        _diagnostics(evidence, section.diagnostics, links, path, "/diagnostics")
        if section.status != SectionStatus.CONVERGED:
            evidence.note(_src(path, "/status"), "截面未收敛或失败，不作为合格结论的来源。")
    for value, path, label in (
        (snapshot, "snapshot.json", "快照"), (setup, "setup.json", "工况"),
        (response, "response.json", "响应"), (sections, "sections.json", "场截面"),
    ):
        if not value:
            evidence.note(_src(path), f"缺少可读取的{label}。")
    pair = record.selection.pair if record.selection else (snapshot.pair if snapshot else None)
    for other, path, pointer in (
        (snapshot.pair if snapshot else None, "snapshot.json", "/pair"),
        (setup.selection.pair if setup else None, "setup.json", "/selection/pair"),
    ):
        if pair and other and other != pair:
            evidence.note(_src(path, pointer), "P/N 网络或有向端口与运行记录不一致。")
    if record.worst_point:
        worst = record.worst_point
        matching = links.segments.get(worst.segment_id, ())
        if len(matching) != 1 or (worst.primitive_ids and not set(worst.primitive_ids).issubset(
            (*matching[0][1].p.ids, *matching[0][1].n.ids)
        )):
            evidence.note(_src("run.json", "/worst_point"), "最坏点图元与本次快照无法对应。")

    if evidence.blocked:
        headline = "证据不足 · 不给整链合格或改版结论"
    elif decision:
        headline = _DECISIONS[decision.status]
    else:
        headline = "运行完成 · 未提供优化决策"
    source = snapshot.source if snapshot else None
    identity = [
        ("运行 ID / 状态", f"{_text(record.id)} / {_text(record.status)} · " + _src("run.json", "/status")),
        ("记录范围", ({"local-segment": "局部区段", "selected-path": "所选路径"}[record.scope])
         + " · " + _src("run.json", "/scope")),
        ("板身份 / 版本", f"{_text(source.board_id)} / {_text(source.revision)} · "
         + _src("snapshot.json", "/source") if source else "未提供"),
        ("程序 / 适配器", f"{_text(record.program_version)} / {_text(record.adapter_version)}"),
    ]
    if pair:
        for name, leg in (("P", pair.p), ("N", pair.n)):
            identity.append((f"{name}：网络 / TX → RX",
                             f"{_text(leg.net)} · {_text(leg.from_pad)} → {_text(leg.to_pad)}"))
    summary = (
        '<header><h1>差分通道分析报告</h1>'
        f'<p class="tag{" blocked" if evidence.blocked else ""}">{headline}</p>'
        + ('<p class="tag blocked">合成夹具 · 不是物理解、实板验收或硬件测量。</p>'
           if source and source.kind == "synthetic" else "")
        + _facts(identity)
        + '<nav aria-label="报告章节">'
        + "".join(f'<a href="#{key}">{label}</a>' for key, label in (
            ("layout", "图元定位"), ("conditions", "条件与模型"), ("sections", "场截面"),
            ("curves", "SDD / TDR / 眼图"), ("candidates", "候选"), ("comparison", "复验"),
            ("diagnostics", "诊断"), ("evidence", "原始证据")))
        + "</nav></header>"
    )
    inventory = (
        f"<p>以下路径相对于本次运行。不链接外部资源或本机绝对路径。<br>"
        f"清单 SHA-256：<code>{_text(verified.manifest_sha256)}</code></p>"
        + _table(("本次产物", "SHA-256"),
                 ((_src(item.path), _text(item.sha256)) for item in record.artifacts))
        + ("<p>父运行引用仅供核对；报告未继承其文件。</p>" + _table(
            ("父运行 ID", "清单 SHA-256", "来源"),
            ((_text(parent.id), _text(parent.manifest_sha256), _src("run.json", f"/parents/{i}"))
             for i, parent in enumerate(record.parents)),
        ) if record.parents else "")
    )
    panels = (
        ("layout", "最坏点与图元定位", _worst(record.worst_point, links, evidence.blocked) + links.render()),
        ("conditions", "工况与模型边界", _model(snapshot, setup)),
        ("sections", "场截面与收敛", _sections(sections)),
        ("curves", "曲线与时间窗", _curves(response, links)),
        ("candidates", "候选与判据",
         _candidates(decision, decision_path, decision_prefix, limits, evidence.blocked)),
        ("comparison", "原版、预测与实改", _comparison(diff, evidence.blocked)),
        ("diagnostics", "诊断与后续处理", _table(("来源", "说明", "影响"), evidence.notes)
         if evidence.notes else "<p>没有已记录的诊断。</p>"),
        ("evidence", "原始证据索引", inventory),
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\';'
        ' base-uri \'none\'; form-action \'none\'">'
        f'<title>差分通道分析报告</title><style>{CSS}</style></head><body>{summary}<main>'
        + "".join(_panel(*panel) for panel in panels)
        + "</main></body></html>\n"
    )
