"""V03 public offline development replay, not an engineering acceptance run."""

import argparse
from collections import defaultdict
import csv
from dataclasses import replace
from hashlib import sha256
from html.parser import HTMLParser
from io import StringIO
import itertools
import json
import math
from os.path import abspath
from pathlib import Path
from runpy import run_path
import subprocess
import sys

from jlceda_sipi.channel.eye import evaluate_eye
from jlceda_sipi.contracts import (
    Decision, Limits, MeshPolicy, RawBoard, Response, Section, SectionResult, Setup, Snapshot, Stack, loads, to_document,
)
from jlceda_sipi.storage import load_run


ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / "examples" / "contracts"
lossless_sdd = run_path(str(Path(__file__).with_name("waves.py")))["lossless_sdd"]
A_SHA256 = "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba"
INDEX_SHA256 = "6880c78230eecc1e3ed11109d31d950c8e591961f4c1fe3dfe37321257386cbf"
TEMPLATE_PINS = {
    "setup.json": ("setup.v1.json", "b42bfb046b78814ab3aece7a35ef8bb110e885af332ab2275e3c08e8cc780864"),
    "mesh.json": ("mesh-policy.v1.json", "9cd04abd236b017e2dc38a6b8f29d03e2558034d71ef54e81350d5448dbec457"),
}
A_OVERRIDES = {"reference_net": "GND", "return_margin_m": 0, "return_band_m": [0.004, 0.004, 0.066, 0.006]}
A_IDS = ("aaddcabf4ddb2e20", "b47df379c1f5d6b7", "8ae04fdd0c579834")
B_IDS = ("B-P-S2", "B-N-S2")
B_TRACE_IDS = tuple(f"B-{leg}-S{i}" for i in (1, 2, 3) for leg in ("P", "N"))
B_STACK = Stack("microstrip", "L1", "L2:GND", 0.0001016, 0.00003556, 3.4,
                "B02 frozen synthetic design", coat_m=0.00002032)
FIXED = (127000, 127000)
PROCESS_WIDTH_NM = (127000, 152400)
PROCESS_GAP_NM = (127000, 177800)
CENTER_NM = 254000
B_MAX_TOTAL_NM = 381000
C_MAX_TOTAL_NM = 290000
ACTIVE = {
    "B1": (FIXED, "KEEP"),
    "B0": ((76200, 177800), "CHANGE"),
    "Bwrong": ((101600, 152400), "CHANGE"),
    "C-no-room": ((76200, 177800), "INFEASIBLE"),
}
BLOCKED = ("A", "C-missing-thickness", "C-t-branch", "C-plane-slot")
GRID = set(itertools.product((76200, 101600, 127000), (127000, 152400, 177800)))
SUCCESS_FILES = {"snapshot.json", "response.json", "sdd.csv", "tdr.csv", "eye.csv",
                 "section-index.json", "conditions.json", "candidates.json", "diff.json"}


class ReplayError(ValueError):
    """A V03 preflight or evidence check failed."""


def require(condition, message):
    if not condition:
        raise ReplayError(message)


def digest(data):
    return sha256(data).hexdigest()


def pinned(path, expected, label):
    data = path.read_bytes()
    require(digest(data) == expected, f"{label}: unexpected input SHA-256")
    return data


def new_output(out, source_dirs):
    lexical = Path(abspath(out))
    require(not (lexical.exists() or lexical.is_symlink() or lexical.is_junction()),
            "--out must identify a new directory")
    resolved = lexical.resolve()
    for source in source_dirs:
        require(not lexical.is_relative_to(Path(abspath(source)))
                and not resolved.is_relative_to(source.resolve()),
                "--out must be outside all input directories")
    require(resolved.parent.is_dir(), "--out parent directory must already exist")
    return resolved


def fixture_inputs(fixtures, cases):
    """Check the allowlisted pinned B02 index, requested fixture bytes, and Setup/Mesh."""
    sources = {"fixture-inputs.json": fixtures / "fixture-inputs.json"}
    data = {"fixture-inputs.json": pinned(sources["fixture-inputs.json"], INDEX_SHA256, "fixture-inputs.json")}
    index = json.loads(data["fixture-inputs.json"])["file_sha256"]
    expected_names = {"overrides.json"} | {
        f"{case}/{file}.json" for case in (*ACTIVE, *BLOCKED[1:]) for file in ("raw", "selection", "limits")
    }
    require(index.keys() == expected_names, "B02 fixture index does not cover the expected seven cases")
    for name, expected_hash in index.items():
        if name != "overrides.json" and name.split("/", 1)[0] not in cases:
            continue
        path = fixtures / name
        require(path.resolve() == fixtures.resolve() / name, f"{name}: linked fixture input")
        sources[name] = path
        data[name] = pinned(path, expected_hash, name)
    for name, (filename, expected_hash) in TEMPLATE_PINS.items():
        sources[name] = TEMPLATES / filename
        data[name] = pinned(sources[name], expected_hash, name)
    return sources, data


def check_frozen_b_limits(limits):
    require(limits.segment_ids == ("s2",) and not limits.move_centerlines and limits.band is None
            and (limits.target_ohm, limits.max_impedance_rel_error, limits.max_candidates) == (100, 0.1, 9)
            and (limits.min_width_nm, limits.max_width_nm) == PROCESS_WIDTH_NM
            and (limits.min_gap_nm, limits.max_gap_nm) == PROCESS_GAP_NM and limits.max_total_width_nm == B_MAX_TOTAL_NM
            and set(itertools.product(limits.width_nm, limits.gap_nm)) == GRID,
            "B0: frozen process, search grid or electrical limits changed")


def public_inputs(fixtures, raw_a):
    """Preflight pinned bytes before creating anything; index entries are allowlisted."""
    sources, data = fixture_inputs(fixtures, (*ACTIVE, *BLOCKED[1:]))
    sources["A/raw.json"], data["A/raw.json"] = raw_a, pinned(raw_a, A_SHA256, "A/raw.json")
    expected_selection = loads(Setup, data["setup.json"]).selection
    limits = loads(Limits, data["B0/limits.json"])
    check_frozen_b_limits(limits)
    require(data["C-no-room/raw.json"] == data["B0/raw.json"], "C-no-room must differ only in limits")
    for case in (*ACTIVE, *BLOCKED):
        raw = loads(RawBoard, data[f"{case}/raw.json"])
        require(raw.selection == expected_selection, f"{case}: directed P/N selection differs from Setup")
        if case == "A":
            require(raw.kind == "jlceda-cli" and (raw.coordinates_unit, raw.stack_unit) == ("mil", "mil")
                    and tuple(line.id for line in raw.lines) == A_IDS[:2]
                    and any(p.id == A_IDS[2] and p.fill_status == "unknown" and not p.fills for p in raw.pours),
                    "A: expected the public unknown-copper projection")
        else:
            require(raw.kind == "synthetic" and raw.board_id == "synthetic:B02-board-B"
                    and raw.revision == ("B0" if case == "C-no-room" else case)
                    and json.loads(data[f"{case}/selection.json"]) == to_document(expected_selection),
                    f"{case}: synthetic revision or selection mismatch")
            expected = replace(limits, max_total_width_nm=C_MAX_TOTAL_NM) if case == "C-no-room" else limits
            require(loads(Limits, data[f"{case}/limits.json"]) == expected, f"{case}: frozen limits changed")
    return sources, data


def check_diagnostics(case, items):
    blocking = [d for d in items if d.blocking]
    expected = {
        "A": ("UNKNOWN_PLANE", "/pours/0/fill_status", A_IDS, ("declared board return rectangle", "s1:")),
        "C-missing-thickness": ("MISSING_THICKNESS", "/layers/1/thickness", (), ("layer 'D1'",)),
        "C-t-branch": ("BRANCH", "/lines/0", ("B-P-S1", "B-P-S2", "C-P-T1"), ("",)),
        "C-plane-slot": ("PLANE_GAP", "/pours/0/fills", (*B_IDS, "B-SYNTHETIC-L2-FILL"),
                         ("declared board return rectangle", "s2:")),
    }
    code, path, ids, scopes = expected[case]
    matches = [d for d in blocking if d.code == code and d.path == path and d.stage == "normalize"
               and set(ids) <= set(d.primitive_ids)]
    allowed = {code}
    if case == "C-t-branch":
        allowed |= {"DANGLING", "ROUTE_BREAK"}
    require(len(matches) == len(scopes) == sum(d.code == code for d in blocking)
            and all(any(d.message.startswith(s) for d in matches) for s in scopes)
            and {d.code for d in blocking} <= allowed, f"{case}: wrong blocking diagnostics, fields or primitive IDs")
    if case == "C-plane-slot":
        slot = "B-SYNTHETIC-L2-FILL"
        by_scope = {scope: next(d.primitive_ids for d in matches if d.message.startswith(scope)) for scope in scopes}
        require(by_scope == {scopes[0]: (*B_TRACE_IDS, slot), scopes[1]: (*B_IDS, slot)},
                f"{case}: wrong blocking diagnostics, fields or primitive IDs")


def check_decision(case, decision):
    expected = ACTIVE[case][1]
    require(decision.status == expected, f"{case}: expected {expected}")
    if expected == "KEEP":
        require(not decision.complete and not decision.candidates and decision.preferred_index is None,
                f"{case}: healthy case should not enumerate changes")
        return
    rows = {(c.width_nm, c.gap_nm): c for c in decision.candidates}
    require(decision.complete and rows.keys() == GRID and len(decision.candidates) == len(GRID),
            f"{case}: incomplete candidate grid")
    cap = C_MAX_TOTAL_NM if case == "C-no-room" else B_MAX_TOTAL_NM
    # Frozen fixture arithmetic, not a call to O01/O02 and not a count of their codes.
    for (width, gap), c in rows.items():
        reasons = {code for violated, code in (
            (not PROCESS_WIDTH_NM[0] <= width <= PROCESS_WIDTH_NM[1], "WIDTH_OUT_OF_RANGE"),
            (not PROCESS_GAP_NM[0] <= gap <= PROCESS_GAP_NM[1], "GAP_OUT_OF_RANGE"),
            (2 * width + gap > cap, "TOTAL_WIDTH_EXCEEDED"),
            (width + gap != CENTER_NM, "FIXED_CENTERLINES:s2"),
        ) if violated}
        label = f"{case}: {width}/{gap} nm"
        require(c.status == ("rejected" if reasons else "feasible"), f"{label}: unexpected feasibility")
        require(set(c.reasons) == reasons and len(c.reasons) == len(reasons),
                f"{label}: wrong rejection reasons; expected {sorted(reasons)}, got {list(c.reasons)}")
    if expected == "INFEASIBLE":
        require(decision.preferred_index is None, f"{case}: infeasible case gave a recommendation")
    else:
        require(decision.preferred_index is not None and decision.candidates[decision.preferred_index] == rows[FIXED],
                f"{case}: preferred dimensions are not the independently computed 5/5 mil")


def _within_two_ulps(actual, expected):
    return math.isclose(actual, expected, abs_tol=2 * math.ulp(expected), rel_tol=0)


def check_snapshot(snapshot, selection, revision, middle, *, captured_source=None):
    source = snapshot.source
    expected_source = (source.kind == "synthetic" and source.board_id == "synthetic:B02-board-B"
                       and source.revision == revision and source.original_unit == "mm"
                       and source.editor_version is None and source.input_sha256 is None
                       if captured_source is None else source == captured_source)
    require(expected_source and snapshot.pair == selection.pair and not snapshot.issues
            and tuple(s.id for s in snapshot.segments) == ("s1", "s2", "s3"),
            f"{revision}: board identity, path or directed ports changed")
    stack = snapshot.stack
    require(replace(stack, provenance=B_STACK.provenance) == B_STACK and B_STACK.provenance in stack.provenance,
            f"{revision}: snapshot stack or coating source differs from the frozen design")
    x_m = (0.005, 0.025, 0.035, 0.065)
    for i, s in enumerate(snapshot.segments):
        expected_m = tuple(nm / 1e9 for nm in (middle if i == 1 else FIXED))
        require((s.width_m, s.gap_m) == expected_m and s.locked == (i != 1) and s.plane == "verified",
                f"{revision}: {s.id} has wrong dimensions, lock or synthetic reference status")
        for leg, trace, y_m in (("P", s.p, 0.005127), ("N", s.n, 0.004873)):
            actual = (*trace.start_m, *trace.end_m)
            frozen = (x_m[i], y_m, x_m[i + 1], y_m)
            require(trace.ids == (f"B-{leg}-S{i + 1}",) and
                    all(_within_two_ulps(a, b) for a, b in zip(actual, frozen, strict=True)),
                    f"{revision}: {s.id} {leg} mapping or direction changed")


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def write_new(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("xb") as stream:
        stream.write(data)


def files(run):
    return {item.path for item in run.run.artifacts}


def check_blocked_run(run):
    require(run.run.status != "COMPLETE" and run.run.worst_point is None and run.run.decision is None
            and run.run.comparison_key is None and not (files(run) & SUCCESS_FILES)
            and not any(name.startswith("sections/") for name in files(run)),
            "blocked run retained a success artifact or conclusion")


def check_eye_phase(phase, step_s, ui_s, minimum_intervals):
    intervals = len(phase) - 1  # Both 0 and 1 UI are included.
    require(intervals >= minimum_intervals and phase[0] == 0 and _within_two_ulps(phase[-1], ui_s)
            and all(_within_two_ulps(t, i * step_s) for i, t in enumerate(phase)),
            "eye phase does not span one UI at the published timebase with enough sample intervals")
    return intervals


def curve_tables(response):
    """Project every documented K04 CSV column from the validated v1 record."""
    f, tdr, eye = response.frequency, response.tdr, response.eye
    yield "sdd.csv", ("frequency_hz", "sdd11_re", "sdd11_im", "sdd21_re", "sdd21_im",
                      "load_over_open_re", "load_over_open_im", "gamma_in_re", "gamma_in_im",
                      "insertion_loss_db", "return_loss_db", "infinite_return_loss"), (
        (hz, s11.real, s11.imag, s21.real, s21.imag, v.real, v.imag, g.real, g.imag, il, rl, infinite)
        for hz, s11, s21, v, g, il, rl, infinite in zip(
            f.frequency_hz, f.sdd11, f.sdd21, f.load_over_open, f.gamma_in,
            f.insertion_loss_db, f.return_loss_db, f.infinite_return_loss, strict=True,
        )
    )
    yield "tdr.csv", ("time_s", "rho", "impedance_ohm"), zip(tdr.time_s, tdr.rho, tdr.impedance_ohm, strict=True)
    yield "eye.csv", ("ui_index", "phase_s", "differential_v"), (
        (i, phase, v) for i, trace in enumerate(eye.traces_v) for phase, v in zip(eye.phase_s, trace, strict=True)
    )


def csv_bytes(columns, rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return stream.getvalue().encode()


def check_frequency(frequency, lines, setup):
    hz = frequency.frequency_hz
    require(hz == tuple(range(100000000, 12000000001, 10000000)) and
            setup.source_ohm == setup.load_ohm == setup.reference_ohm, "expected the frozen matched-port sweep")
    s11, s21 = lossless_sdd(hz, lines, setup.reference_ohm)
    # Equal source, load and reference: input reflection is S11, loaded voltage is S21/2.
    for label, actual, expected in (
        ("SDD11", frequency.sdd11, s11), ("SDD21", frequency.sdd21, s21),
        ("loaded transfer", frequency.load_over_open, s21 / 2), ("input reflection", frequency.gamma_in, s11),
    ):
        require(all(abs(a - b) <= 1e-12 for a, b in zip(actual, expected, strict=True)),
                f"{label}: independent waves do not match the indexed path")
    for a, b, il, rl, zero in zip(frequency.sdd11, frequency.sdd21, frequency.insertion_loss_db,
                                  frequency.return_loss_db, frequency.infinite_return_loss, strict=True):
        require(b != 0 and il is not None and abs(il - max(0, -20 * math.log10(abs(b)))) <= 1e-10
                and zero == (a == 0)
                and (rl is None if zero else rl is not None and abs(rl - max(0, -20 * math.log10(abs(a)))) <= 1e-10),
                "loss and zero-reflection indicators do not match the raw complex samples")


def _curves(run, snapshot, sections, setup):
    response = loads(Response, run.read_bytes("response.json"))
    require(response.model == setup.model and response.tdr is not None and response.eye is not None
            and response.timebase is not None and not response.diagnostics.blocking, "expected all three raw curves")
    lines = []
    for s in snapshot.segments:
        length = (math.dist(s.p.start_m, s.p.end_m) + math.dist(s.n.start_m, s.n.end_m)) / 2
        values = sections[s.id].values
        lines.append((values.zdiff_ohm, length * values.delay_s_per_m))
    check_frequency(response.frequency, lines, setup)
    # Reuse C02/C03 for orchestration verification, not as an independent time-domain reference.
    calculated = evaluate_eye(snapshot, sections, setup, include_tdr=True)
    require((response.timebase, response.tdr, response.eye, response.diagnostics) ==
            (calculated.timebase, calculated.tdr, calculated.eye, calculated.diagnostics),
            "time-domain evidence does not match recomputation from this path")
    flight_s = math.fsum(delay for _, delay in lines)
    require(_within_two_ulps(response.eye.phase_reference_s, flight_s), "eye phase reference is not the one-way flight time")
    require(all(-1 < rho < 1 and z is not None and
                _within_two_ulps(z, setup.reference_ohm * ((1 + rho) / (1 - rho)))
                for rho, z in zip(response.tdr.rho, response.tdr.impedance_ohm, strict=True)),
            "TDR impedance is inconsistent with the recorded reflection")
    phase, traces = response.eye.phase_s, response.eye.traces_v
    intervals = check_eye_phase(phase, response.timebase.step_s, 1 / setup.stimulus.bit_rate_bps,
                                setup.sampling.samples_per_ui)
    require(len(traces) >= setup.sampling.retained_ui, "not enough recorded eye traces")
    for name, columns, rows in curve_tables(response):
        require(run.read_bytes(name) == csv_bytes(columns, rows), f"{name}: CSV differs from the checked Response")
    return {"frequency_points": len(response.frequency.frequency_hz),
            "max_sdd11_abs": max(map(abs, response.frequency.sdd11)), "one_way_delay_s": flight_s,
            "tdr_points": len(response.tdr.time_s), "eye_rows": len(traces) * len(phase),
            "eye_samples_per_ui": intervals, "eye_phase_points": len(phase)}


def section_expectation(stack, segment):
    section = Section(stack.kind, segment.width_m, segment.gap_m, stack.trace_m, stack.lower_m,
                      stack.er, stack.upper_m, stack.coat_m)
    # N04 v1 section key: sorted compact UTF-8 JSON with real fields as floats (not a file hash).
    canonical = {k: float(v) if type(v) in (int, float) else v for k, v in to_document(section).items()}
    key = digest(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode())
    return section, key


def checked_sections(run, snapshot, mesh):
    expected = {s.id: section_expectation(snapshot.stack, s) for s in snapshot.segments}
    rows = [{"segment_id": sid, "section_path": f"sections/{key}.json"} for sid, (_, key) in expected.items()]
    paths = {r["section_path"] for r in rows}
    require(json.loads(run.read_bytes("section-index.json")) == {"version": "1.0", "segments": rows}
            and {p for p in files(run) if p.startswith("sections/")} == paths,
            "section index or artifact paths do not bind the directed segments and computed keys")
    records = {path: loads(SectionResult, run.read_bytes(path)) for path in paths}
    indexed = {}
    for sid, (section, key) in expected.items():
        record = records[f"sections/{key}.json"]
        require(record.section == section and record.mesh == mesh and record.section_key == key
                and record.solver_version == "fv2d-n04-v1" and record.status == "CONVERGED" and record.values is not None,
                f"{sid}: indexed section does not match the segment, frozen stack, mesh or key")
        indexed[sid] = record
    return indexed


def path_evidence(run, staged, revision, middle, *, captured_source=None):
    setup_bytes, mesh_bytes = staged["setup.json"], staged["mesh.json"]
    setup = loads(Setup, setup_bytes)
    require(run.run.selection == setup.selection
            and (run.run.adapter_version is not None) == (captured_source is not None)
            and json.loads(run.read_bytes("setup.json")) == json.loads(setup_bytes)
            and json.loads(run.read_bytes("mesh.json")) == json.loads(mesh_bytes), "Setup or Mesh changed")
    snapshot = loads(Snapshot, run.read_bytes("snapshot.json"))
    check_snapshot(snapshot, setup.selection, revision, middle, captured_source=captured_source)
    records = checked_sections(run, snapshot, loads(MeshPolicy, mesh_bytes))
    sections = []
    for s in snapshot.segments:
        section = records[s.id]
        sections.append({
            "segment_id": s.id, "primitive_ids": s.p.ids + s.n.ids, "dimensions_nm": middle if s.id == "s2" else FIXED,
            "section_path": f"sections/{section.section_key}.json", "zdiff_ohm": section.values.zdiff_ohm,
            "deviation_rel": abs(section.values.zdiff_ohm - setup.reference_ohm) / setup.reference_ohm,
        })
    worst = max(sections, key=lambda row: row["deviation_rel"])
    point = run.run.worst_point
    require(point is not None and
            (point.segment_id, point.primitive_ids, point.impedance_ohm, point.deviation_rel) ==
            (worst["segment_id"], worst["primitive_ids"], worst["zdiff_ohm"], worst["deviation_rel"]),
            "run's worst point does not match the indexed section results")
    return {"segments": sections, "worst_deviation_rel": point.deviation_rel,
            "worst_segment": point.segment_id, **_curves(run, snapshot, records, setup)}


class _Element:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children, self.contents = [], []
        if parent is not None:
            parent.children.append(self)
            parent.contents.append(self)

    @property
    def text(self):
        return "".join(part for part in self.contents if isinstance(part, str))


class _ReportMarkup(HTMLParser):
    void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, html):
        super().__init__()
        self.stack, self.tags, self.ids = [], defaultdict(list), defaultdict(list)
        self.roots = []
        self.feed(html)
        self.close()
        require(not self.stack, "unclosed report markup")

    def handle_starttag(self, tag, attrs):
        node = _Element(tag, attrs, self.stack[-1] if self.stack else None)
        if not self.stack:
            self.roots.append(node)
        require(len(node.attrs) == len(attrs), "duplicate report markup attribute")
        self.tags[tag].append(node)
        if "id" in node.attrs:
            self.ids[node.attrs["id"]].append(node)
        if tag not in self.void:
            self.stack.append(node)

    def handle_endtag(self, tag):
        require(self.stack and self.stack[-1].tag == tag, f"unbalanced report markup: {tag}")
        self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.void:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.stack:
            self.stack[-1].contents.append(data)
        elif data.strip():
            self.roots.append(data)


def _check_blocking_rows(page, diagnostics):
    for i, d in enumerate(diagnostics):
        if not d.blocking:
            continue
        pointer = f"diagnostics.json#/items/{i}"
        nodes = [n for n in page.tags["code"] if n.text == pointer]
        require(len(nodes) == 1, f"{pointer}: expected exactly one diagnostic row")
        source = nodes[0].parent
        row = None if source is None else source.parent
        panel = row
        while panel is not None and panel.tag != "section":
            panel = panel.parent
        require(row is not None and row.tag == "tr" and panel is not None and page.ids["diagnostics"] == [panel]
                and len(row.children) == 3 and all(cell.tag == "td" for cell in row.children)
                and row.children[0] is source, f"{pointer}: not a diagnostic table row")
        message = f"{d.stage} / {d.code}：{d.message}"
        if d.hint:
            message += f"下一步：{d.hint}"
        if d.primitive_ids:
            message += "图元：" + "；".join(f"{p}（未绘制）" for p in d.primitive_ids)
        require([n.text for n in source.children if n.tag == "code"] == [pointer, d.path or "/"]
                and row.children[1].text == message and row.children[2].text == "阻断",
                f"{pointer}: wrong diagnostic code, field or primitives in this row")


def check_report_graphics(html, snapshot=None, *, prediction=False, diagnostics=()):
    page = _ReportMarkup(html)
    target_prefixes = ("trace-", "segment-")
    links = defaultdict(list)
    for link in page.tags["a"]:
        href = link.attrs.get("href", "")
        if href.startswith(("#trace-", "#segment-")):
            links[href[1:]].append(link)
    if snapshot is None:
        require(not any(page.tags[tag] for tag in ("svg", "img", "canvas", "object", "iframe", "figure"))
                and not links and not any(i.startswith(target_prefixes) for i in page.ids)
                and "snapshot.json#" not in html and "response.json#" not in html,
                "blocked report contains a board graphic or result curve")
        _check_blocking_rows(page, diagnostics)
        return

    boards = [node for node in page.tags["svg"] if node.attrs.get("class") == "board"]
    require(len(boards) == 1 and boards[0].parent is not None and boards[0].parent.attrs.get("id") == "layout",
            "report board graphic is missing or outside the layout panel")
    board = boards[0]

    def group(identifier, classes, parent):
        nodes = page.ids[identifier]
        require(len(nodes) == 1 and nodes[0].tag == "g" and nodes[0].parent is parent
                and set(nodes[0].attrs.get("class", "").split()) == set(classes.split()),
                f"{identifier}: wrong or duplicate SVG target or parent group")
        return nodes[0]

    targets, coords = set(), []
    for i, segment in enumerate(snapshot.segments):
        segment_id = f"segment-{i}"
        targets.add(segment_id)
        segment_group = group(segment_id, "segment", board)
        require(all(a.text == f"{segment.id} · 定位区段" for a in links.get(segment_id, ())),
                f"{segment.id}: wrong segment anchor")
        for leg, trace in (("p", segment.p), ("n", segment.n)):
            leg_upper = leg.upper()
            identifier = f"trace-{i}-{leg}"
            targets.add(identifier)
            trace_group = group(identifier, f"trace {leg}", segment_group)
            title = f"{segment.id} · {leg_upper} · {', '.join(trace.ids)}"
            lines = [e for e in trace_group.children if e.tag == "line"]
            require([e.text for e in trace_group.children if e.tag == "title"] == [title] and len(lines) == 1,
                    f"{identifier}: wrong SVG title or missing trace line")
            coords.extend(((trace.start_m, tuple(float(lines[0].attrs[k]) for k in ("x1", "y1"))),
                           (trace.end_m, tuple(float(lines[0].attrs[k]) for k in ("x2", "y2")))))
            label = f"{segment.id} · {leg_upper}"
            primitive_links = {f"{primitive} · {leg_upper} / 区段 {i + 1}" for primitive in trace.ids}
            actual_links = links.get(identifier, ())
            require(all(a.text in primitive_links | {label} for a in actual_links)
                    and any(a.text == label and a.parent is not None and a.parent.tag == "td"
                            and a.parent.parent is not None and a.parent.parent.tag == "tr"
                            and any(td.tag == "td" and td.text == "、".join(trace.ids)
                                    for td in a.parent.parent.children) for a in actual_links)
                    and (not prediction or segment.id != "s2" or primitive_links <= {a.text for a in actual_links}),
                    f"{identifier}: links do not map to the expected segment and primitives")
    require({i for i in page.ids if i.startswith(target_prefixes)} == targets and set(links) <= targets,
            "report contains unrelated SVG or anchor targets")
    (x0, y0), (sx0, sy0) = coords[0]
    (x1, _), (sx1, _) = max(coords, key=lambda pair: pair[0][0])
    scale = (sx1 - sx0) / (x1 - x0)
    require(scale > 0 and all(abs(sx - (sx0 + scale * (x - x0))) <= 0.0003
                              and abs(sy - (sy0 - scale * (y - y0))) <= 0.0003
                              for (x, y), (sx, sy) in coords),
            "SVG line coordinates do not match the directed snapshot")


def report_binding(run, report):
    """Check source identity/copy for both offline and comparison reports."""
    complete = run.run.status == "COMPLETE"
    meta = json.loads(report.read_bytes("report.json"))
    require(meta["source_id"] == run.run.id and meta["source_manifest_sha256"] == run.manifest_sha256
            and meta["source_status"] == run.run.status
            and report.run.parents == ((run.ref,) if complete else ()), "report bound to the wrong source")
    html = report.read_bytes("report.html").decode("utf-8")
    require(run.run.id in html and run.manifest_sha256 in html, "report page does not identify its source run")
    if complete:
        load_run(run.directory, expected=report.run.parents[0])
        require(meta["source_evidence_directory"] is None and "证据不足 · 不给整链合格或改版结论" not in html,
                "success report showed a blocked result")
    else:
        check_blocked_run(report)
        embedded = load_run(report.directory / "evidence", allow_incomplete=True)
        embedded_files = {f"evidence/{p}" for p in files(run) | {"run.json", "manifest.json"}}
        require(meta["source_evidence_directory"] == "evidence" and embedded.manifest_sha256 == run.manifest_sha256
                and report.run.diagnostics == run.run.diagnostics and
                files(report) == embedded_files | {"report.json", "report.html", "diagnostics.json"} and
                "证据不足 · 不给整链合格或改版结论" in html, "blocked report did not preserve the original failure")
    return html


def check_report(run, report):
    html = report_binding(run, report)
    if run.run.status == "COMPLETE":
        heading = {"KEEP": "满足目标 · 保留设计", "CHANGE": "建议修改", "INFEASIBLE": "无可行解"}
        require(heading[run.run.decision.status] in html, "success report showed a wrong decision")
        check_report_graphics(html, loads(Snapshot, run.read_bytes("snapshot.json")),
                              prediction=run.run.decision.status == "CHANGE")
    else:
        check_report_graphics(html, diagnostics=run.run.diagnostics.items)


def replay(fixtures, raw_a, out):
    out = new_output(out, (fixtures, raw_a.absolute().parent, raw_a.resolve().parent, TEMPLATES))
    sources, staged = public_inputs(fixtures, raw_a)
    cli = [sys.executable, "-I", "-B", "-X", "utf8", "-m", "jlceda_sipi"]
    help_text = subprocess.run([*cli, "--help"], capture_output=True, encoding="utf-8", timeout=30)
    require(help_text.returncode == 0
            and all(cmd in help_text.stdout for cmd in ("analyze", "optimize", "compare", "report")),
            "K04/K05 CLI is unavailable; invoke this script with the installed joint interpreter")
    out.mkdir(exist_ok=False)
    staged["A/overrides.json"] = json_bytes(A_OVERRIDES)
    inputs = out / "inputs"
    for name, data in staged.items():
        write_new(inputs / name, data)
    index = {"kind": "V03_PUBLIC_OFFLINE_DEVELOPMENT_REPLAY", "engineering_acceptance": False,
             "python_version": sys.version.split()[0], "runs": {}, "cases": {},
             "input_sha256": {name: digest(data) for name, data in staged.items()}}
    seen = set()

    def invoke(case, name, code, status, **options):
        label = f"{case}/{name}"
        directory = out / label
        args = [arg for key, value in options.items() for arg in ("--" + key, str(value))]
        proc = subprocess.run([*cli, name, *args, "--out", str(directory)], capture_output=True,
                              encoding="utf-8", timeout=240)
        require(proc.returncode == code, f"{label}: exit {proc.returncode}, expected {code}: {proc.stderr.strip()}")
        summary = json.loads(proc.stdout)
        run = load_run(directory, allow_incomplete=(code != 0))
        require(run.run.id not in seen and
                (summary["id"], summary["manifest_sha256"], summary["status"], summary["comparison_key"],
                 summary["diagnostics"]) ==
                (run.run.id, run.manifest_sha256, status, run.run.comparison_key, to_document(run.run.diagnostics))
                and run.run.status == status, f"{label}: stdout, run status or identity does not match")
        seen.add(run.run.id)
        index["runs"][label] = {
            "exit": code, "status": status, "id": run.run.id, "manifest_sha256": run.manifest_sha256,
            "program_version": run.run.program_version, "parents": [p.id for p in run.run.parents],
        }
        return run, summary

    def analyze(case, code, status):
        options = "A/overrides.json" if case == "A" else "overrides.json"
        run, _ = invoke(case, "analyze", code, status, raw=inputs / case / "raw.json",
                        setup=inputs / "setup.json", mesh=inputs / "mesh.json", overrides=inputs / options)
        require(not run.run.parents and run.run.adapter_version is None and
                json.loads(run.read_bytes("analysis.json")) == {"version": "1.0", "mode": "raw", "mesh_source": "file"}
                and run.read_bytes("raw.json") == staged[f"{case}/raw.json"], f"{case}: raw analysis identity changed")
        for name, original in (("raw.json", f"{case}/raw.json"), ("overrides.json", options),
                               ("setup.json", "setup.json"), ("mesh.json", "mesh.json")):
            require(run.read_bytes("inputs/" + name) == staged[original], f"{case}: analysis input {name} changed")
        return run

    analyzed, planned = {}, {}
    for case, (middle, state) in ACTIVE.items():
        run = analyzed[case] = analyze(case, 0, "COMPLETE")
        revision = "B0" if case == "C-no-room" else case
        case_index = index["cases"][case] = {"analysis": path_evidence(run, staged, revision, middle)}
        plan, stdout = invoke(case, "optimize", 0, "COMPLETE", run=run.directory, limits=inputs / case / "limits.json")
        planned[case] = plan
        decision = loads(Decision, plan.read_bytes("candidates.json"))
        require(plan.run.parents == (run.ref,) and plan.run.decision == decision and stdout["decision"] == state
                and plan.read_bytes("inputs/limits.json") == staged[f"{case}/limits.json"],
                f"{case}: optimization does not bind this analysis, decision and limits")
        load_run(run.directory, expected=plan.run.parents[0])
        check_decision(case, decision)
        meta = json.loads(plan.read_bytes("optimization.json"))
        expected_role = "prediction" if state == "CHANGE" else "baseline"
        require(meta["path_role"] == expected_role and meta["input_mode"] == "raw", f"{case}: wrong plan role")
        if case in ("B0", "Bwrong"):
            require(meta["baseline"]["reasons"].count("WIDTH_OUT_OF_RANGE:s2") == 1,
                    f"{case}: nonmanufacturable original width hidden")
        result = path_evidence(plan, staged, revision, FIXED if state == "CHANGE" else middle)
        if state == "CHANGE":
            score = decision.candidates[decision.preferred_index].score
            require(score is not None and score.worst_impedance_rel_error == result["worst_deviation_rel"]
                    and math.isclose(score.worst_sdd11_abs, result["max_sdd11_abs"], rel_tol=1e-12),
                    f"{case}: preferred score does not match raw section/complex curve evidence")
        case_index.update({"decision": state, "plan_role": expected_role, "plan": result})
        report, _ = invoke(case, "report", 0, "COMPLETE", run=plan.directory)
        check_report(plan, report)

    b0, b1, wrong = (index["cases"][case] for case in ("B0", "B1", "Bwrong"))
    baseline = b0["analysis"]["worst_deviation_rel"]
    require(b0["analysis"]["worst_segment"] == "s2" and baseline > 0
            and b1["analysis"]["worst_deviation_rel"] <= 0.1 < baseline, "expected B0 defect and healthy B1 control")
    improvement = [(baseline - point["worst_deviation_rel"]) / baseline
                   for point in (b0["plan"], b1["analysis"], wrong["analysis"])]
    require(improvement[0] >= 0.30 and improvement[1] >= 0.30
            and all(math.isclose(improvement[0], i, rel_tol=1e-5, abs_tol=1e-8) for i in improvement[1:]),
            "B0 prediction and independent B1/Bwrong offline analyses did not give the expected improvement control")
    index["offline_improvement_frac"] = dict(zip(("B0_prediction", "B1_synthetic", "Bwrong_synthetic"), improvement))
    for case in ("B1", "Bwrong"):
        compare, stdout = invoke(case, "compare", 4, "FAILED", base=analyzed["B0"].directory,
                                 plan=planned["B0"].directory, actual=analyzed[case].directory)
        check_blocked_run(compare)
        require(stdout["diff"] == "INCOMPARABLE" and not compare.run.parents
                and [d.code for d in compare.run.diagnostics.items if d.blocking] == ["LIVE_CAPTURE_REQUIRED"],
                f"{case}: offline compare must not impersonate an independently captured revision")

    for case in BLOCKED:
        run = analyze(case, 2, "PARTIAL")
        check_blocked_run(run)
        check_diagnostics(case, run.run.diagnostics.items)
        report, _ = invoke(case, "report", 3, "PARTIAL", run=run.directory)
        check_report(run, report)
        index["cases"][case] = {"blocking_diagnostics": [
            {"code": d.code, "path": d.path, "primitive_ids": d.primitive_ids}
            for d in run.run.diagnostics.items if d.blocking
        ]}

    require(all(p.read_bytes() == staged[name] for name, p in sources.items())
            and all((inputs / name).read_bytes() == data for name, data in staged.items()),
            "original or staged input bytes changed during replay")
    write_new(out / "replay-index.json", json_bytes(index))
    return index


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--fixtures", required=True, type=Path, help="B02 generated directory")
    parser.add_argument("--raw-a", required=True, type=Path, help="Pinned D02 public RawBoard bytes")
    parser.add_argument("--out", required=True, type=Path, help="New output directory, outside both inputs")
    args = parser.parse_args(argv)
    try:
        result = replay(args.fixtures, args.raw_a, args.out)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, subprocess.SubprocessError) as exc:
        print(f"V03 replay: {exc}", file=sys.stderr)
        return 1
    print(f"V03 offline replay: {len(result['cases'])} cases, {len(result['runs'])} verified CLI runs; no engineering acceptance.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
