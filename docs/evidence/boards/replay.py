"""V03 public offline development replay, not an engineering acceptance run."""

import argparse
import csv
from dataclasses import replace
from hashlib import sha256
import itertools
import json
import math
from os.path import abspath
from pathlib import Path
import subprocess
import sys

from jlceda_sipi.contracts import (
    Decision, Limits, RawBoard, Response, SectionResult, Setup, Snapshot, loads, to_document,
)
from jlceda_sipi.storage import load_run


ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / "examples" / "contracts"
A_SHA256 = "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba"
INDEX_SHA256 = "6880c78230eecc1e3ed11109d31d950c8e591961f4c1fe3dfe37321257386cbf"
A_OVERRIDES = {"reference_net": "GND", "return_margin_m": 0, "return_band_m": [0.004, 0.004, 0.066, 0.006]}
A_IDS = ("aaddcabf4ddb2e20", "b47df379c1f5d6b7", "8ae04fdd0c579834")
B_IDS = ("B-P-S2", "B-N-S2")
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


def public_inputs(fixtures, raw_a):
    """Preflight pinned bytes before creating anything; index entries are allowlisted."""
    sources = {
        "fixture-inputs.json": fixtures / "fixture-inputs.json",
        "A/raw.json": raw_a,
        "setup.json": TEMPLATES / "setup.v1.json",
        "mesh.json": TEMPLATES / "mesh-policy.v1.json",
    }
    pins = {
        "fixture-inputs.json": INDEX_SHA256,
        "A/raw.json": A_SHA256,
        "setup.json": "b42bfb046b78814ab3aece7a35ef8bb110e885af332ab2275e3c08e8cc780864",
        "mesh.json": "9cd04abd236b017e2dc38a6b8f29d03e2558034d71ef54e81350d5448dbec457",
    }
    data = {name: pinned(path, pins[name], name) for name, path in sources.items()}
    index = json.loads(data["fixture-inputs.json"])["file_sha256"]
    expected_names = {"overrides.json"} | {
        f"{case}/{file}.json" for case in (*ACTIVE, *BLOCKED[1:]) for file in ("raw", "selection", "limits")
    }
    require(index.keys() == expected_names, "B02 fixture index does not cover the expected seven cases")
    for name, expected_hash in index.items():
        path = fixtures / name
        require(path.resolve() == fixtures.resolve() / name, f"{name}: linked fixture input")
        sources[name] = path
        data[name] = pinned(path, expected_hash, name)
    expected_selection = loads(Setup, data["setup.json"]).selection
    limits = loads(Limits, data["B0/limits.json"])
    require(limits.segment_ids == ("s2",) and not limits.move_centerlines and limits.band is None
            and (limits.target_ohm, limits.max_impedance_rel_error, limits.max_candidates) == (100, 0.1, 9)
            and (limits.min_width_nm, limits.max_width_nm) == PROCESS_WIDTH_NM
            and (limits.min_gap_nm, limits.max_gap_nm) == PROCESS_GAP_NM and limits.max_total_width_nm == B_MAX_TOTAL_NM
            and set(itertools.product(limits.width_nm, limits.gap_nm)) == GRID,
            "B0: frozen process, search grid or electrical limits changed")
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


def check_snapshot(snapshot, selection, revision, middle):
    require(snapshot.source.kind == "synthetic" and snapshot.source.board_id == "synthetic:B02-board-B"
            and snapshot.source.revision == revision and snapshot.pair == selection.pair and not snapshot.issues
            and (snapshot.stack.signal, snapshot.stack.lower_plane) == ("L1", "L2:GND")
            and tuple(s.id for s in snapshot.segments) == ("s1", "s2", "s3"),
            f"{revision}: board identity, path or directed ports changed")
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


def _curves(run, setup):
    response = loads(Response, run.read_bytes("response.json"))
    require(response.tdr is not None and response.eye is not None and response.timebase is not None
            and not response.diagnostics.blocking, "expected all three raw curves")
    sdd = list(csv.DictReader(run.read_bytes("sdd.csv").decode().splitlines()))
    hz = tuple(float(r["frequency_hz"]) for r in sdd)
    s11 = tuple(complex(float(r["sdd11_re"]), float(r["sdd11_im"])) for r in sdd)
    s21 = tuple(complex(float(r["sdd21_re"]), float(r["sdd21_im"])) for r in sdd)
    require(hz == tuple(range(100000000, 12000000001, 10000000)) == response.frequency.frequency_hz
            and s11 == response.frequency.sdd11 and s21 == response.frequency.sdd21,
            "SDD CSV does not bind the frozen sweep and complex response")
    tdr = list(csv.DictReader(run.read_bytes("tdr.csv").decode().splitlines()))
    require(bool(tdr) and tuple((float(r["time_s"]), float(r["rho"]),
                                 None if r["impedance_ohm"] == "" else float(r["impedance_ohm"])) for r in tdr)
            == tuple(zip(response.tdr.time_s, response.tdr.rho, response.tdr.impedance_ohm, strict=True)),
            "TDR CSV is missing or stale")
    eye = list(csv.DictReader(run.read_bytes("eye.csv").decode().splitlines()))
    traces = response.eye.traces_v
    phase = response.eye.phase_s
    intervals = check_eye_phase(phase, response.timebase.step_s, 1 / setup.stimulus.bit_rate_bps,
                                setup.sampling.samples_per_ui)
    expected = ((i, t, v) for i, trace in enumerate(traces) for t, v in zip(phase, trace, strict=True))
    require(len(traces) >= setup.sampling.retained_ui and len(eye) == len(traces) * len(phase)
            and all((int(r["ui_index"]), float(r["phase_s"]), float(r["differential_v"])) == row
                    for r, row in zip(eye, expected, strict=True)), "eye CSV is missing or stale")
    return {"frequency_points": len(sdd), "max_sdd11_abs": max(map(abs, s11)), "tdr_points": len(tdr),
            "eye_rows": len(eye), "eye_samples_per_ui": intervals, "eye_phase_points": len(phase)}


def path_evidence(run, staged, revision, middle):
    setup_bytes, mesh_bytes = staged["setup.json"], staged["mesh.json"]
    setup = loads(Setup, setup_bytes)
    require(run.run.selection == setup.selection and run.run.adapter_version is None
            and json.loads(run.read_bytes("setup.json")) == json.loads(setup_bytes)
            and json.loads(run.read_bytes("mesh.json")) == json.loads(mesh_bytes), "Setup or Mesh changed")
    snapshot = loads(Snapshot, run.read_bytes("snapshot.json"))
    check_snapshot(snapshot, setup.selection, revision, middle)
    rows = json.loads(run.read_bytes("section-index.json"))["segments"]
    require([r["segment_id"] for r in rows] == ["s1", "s2", "s3"], "section index not in directed path order")
    sections = []
    for s, row in zip(snapshot.segments, rows, strict=True):
        section = loads(SectionResult, run.read_bytes(row["section_path"]))
        require(section.status == "CONVERGED" and section.values is not None
                and (section.section.width_m, section.section.gap_m) == (s.width_m, s.gap_m),
                "indexed section does not match the segment")
        sections.append({
            "segment_id": s.id, "primitive_ids": s.p.ids + s.n.ids, "dimensions_nm": middle if s.id == "s2" else FIXED,
            "section_path": row["section_path"], "zdiff_ohm": section.values.zdiff_ohm,
            "deviation_rel": abs(section.values.zdiff_ohm - setup.reference_ohm) / setup.reference_ohm,
        })
    worst = max(sections, key=lambda row: row["deviation_rel"])
    point = run.run.worst_point
    require(point is not None and
            (point.segment_id, point.primitive_ids, point.impedance_ohm, point.deviation_rel) ==
            (worst["segment_id"], worst["primitive_ids"], worst["zdiff_ohm"], worst["deviation_rel"]),
            "run's worst point does not match the indexed section results")
    return {"segments": sections, "worst_deviation_rel": point.deviation_rel,
            "worst_segment": point.segment_id, **_curves(run, setup)}


def check_report(run, report):
    complete = run.run.status == "COMPLETE"
    meta = json.loads(report.read_bytes("report.json"))
    require(meta["source_id"] == run.run.id and meta["source_manifest_sha256"] == run.manifest_sha256
            and meta["source_status"] == run.run.status
            and report.run.parents == ((run.ref,) if complete else ()), "report bound to the wrong source")
    html = report.read_bytes("report.html").decode("utf-8")
    require(run.run.id in html and run.manifest_sha256 in html, "report page does not identify its source run")
    if complete:
        load_run(run.directory, expected=report.run.parents[0])
        heading = {"KEEP": "满足目标 · 保留设计", "CHANGE": "建议修改", "INFEASIBLE": "无可行解"}
        require(heading[run.run.decision.status] in html and "证据不足 · 不给整链合格或改版结论" not in html,
                "success report showed a wrong decision")
        if run.run.decision.status == "CHANGE":
            for leg, primitive in zip(("p", "n"), B_IDS, strict=True):
                require(f'href="#trace-1-{leg}">{primitive}' in html and f'id="trace-1-{leg}"' in html,
                        "prediction report did not link the s2 primitive to its SVG trace")
    else:
        check_blocked_run(report)
        embedded = load_run(report.directory / "evidence", allow_incomplete=True)
        embedded_files = {f"evidence/{p}" for p in files(run) | {"run.json", "manifest.json"}}
        require(meta["source_evidence_directory"] == "evidence" and embedded.manifest_sha256 == run.manifest_sha256
                and report.run.diagnostics == run.run.diagnostics and
                files(report) == embedded_files | {"report.json", "report.html", "diagnostics.json"} and
                "证据不足 · 不给整链合格或改版结论" in html and 'id="trace-1-p"' not in html,
                "blocked report did not preserve the original failure or showed an old successful trace")
        require(all(d.code in html and d.path in html and all(p in html for p in d.primitive_ids)
                    for d in run.run.diagnostics.items if d.blocking), "diagnostics missing from blocked report")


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
