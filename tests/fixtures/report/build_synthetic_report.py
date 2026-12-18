"""Generate public synthetic H01 evidence. None of the values are solver output."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from jlceda_sipi.contracts import (
    Decision, Diagnostic, Diagnostics, Run, RunStatus, SectionResult, Selection, Stage, WorstPoint, loads,
)
from jlceda_sipi.report import render
from jlceda_sipi.storage import RunWriter, comparison_key


ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples"
UNTRUSTED_NAME = "长中文网络名称" * 12 + ''' </title><script>alert(1)</script><svg onload="alert(2)"> & '''
UNTRUSTED_ID = '''P2-"><img src="https://example.invalid/not-a-resource">'''


def sample_document(name):
    return json.loads((EXAMPLES / "contracts" / name).read_bytes())


def publish_synthetic(directory, *, failure=False, converged=True, with_time=True,
                      artifacts_override=None):
    """Publish a fresh checked manifest over synthetic fixture data only."""
    writer = RunWriter(directory)
    snapshot = json.loads((EXAMPLES / "design" / "neck.snapshot.json").read_bytes())
    snapshot["pair"]["p"]["net"] = UNTRUSTED_NAME
    snapshot["segments"][1]["p"]["ids"] = [UNTRUSTED_ID]
    snapshot["source"]["board_id"] = "合成缩颈图元定位样本"
    setup = sample_document("setup.v1.json")
    setup["selection"]["pair"] = snapshot["pair"]
    setup["model"]["version"] = "fixture-only"
    response = sample_document("response.v1.json")
    if with_time:
        response.update({
            "timebase": {"step_s": 1e-12, "fft_size": 1024},
            "tdr": {
                "time_s": [0, 5e-10, 6e-10, 8e-10], "rho": [0, 0.09, 0.09, 0.09],
                "impedance_ohm": [100, None, 119.8, 119.8],
                "windows": [{"start_s": 5e-10, "end_s": 6e-10, "segment_ids": ["neck", "out"]}],
            },
            "eye": {
                "phase_s": [0, 6.25e-11, 1.25e-10],
                "traces_v": [[0.5, 0.18, -0.5], [-0.5, -0.18, 0.5]],
                "threshold_v": 0.25, "height_v": 0.36, "width_s": 0, "phase_reference_s": 0,
                "closed_reason": "合成夹具：中心电压未达到阈值",
            },
        })
    section = sample_document("section-result.not-converged.v1.json")
    if converged:
        section.update({
            "status": "CONVERGED",
            "diagnostics": {"version": "1.0", "items": []},
            "levels": [
                {"level": index, "boundary": "base", "min_step_m": step, "dof": dof, "iterations": 1,
                 "elapsed_s": 0.1, "residual": 1e-10, "zdiff_ohm": z, "delay_s_per_m": 5e-9}
                for index, step, dof, z in ((0, 8e-6, 100, 119.5), (1, 4e-6, 400, 120))
            ],
            "values": {
                "c_f_per_m": [[2e-10, -1e-11], [-1e-11, 2e-10]],
                "c0_f_per_m": [[1e-10, -1e-11], [-1e-11, 1e-10]],
                "l_h_per_m": [[1e-7, 1e-8], [1e-8, 1e-7]],
                "zdiff_ohm": 120, "delay_s_per_m": 5e-9,
            },
        })
    limits = sample_document("limits.v1.json")
    decision_doc = {
        "version": "1.0", "status": "CHANGE", "complete": True, "preferred_index": 0,
        "candidates": [
            {"width_nm": 100000, "gap_nm": 154000, "status": "feasible", "reasons": [],
             "score": {"worst_impedance_rel_error": 0.1, "worst_sdd11_abs": 0.09,
                       "changed_segments": 1, "total_delta_nm": 30000}},
            {"width_nm": 127000, "gap_nm": 127000, "status": "unknown", "reasons": ["合成网格未收敛"]},
        ],
    }
    ready = {
        "snapshot.json": snapshot,
        "setup.json": setup,
        "sections.json": section,
        "response.json": response,
        "limits.json": limits,
        "candidates.json": decision_doc,
    }
    if failure:
        ready = {"sections.json": sample_document("section-result.not-converged.v1.json")}
        invalid = sample_document("snapshot.missing-dk.invalid.v1.json")
        writer.write_json("inputs/snapshot.json", invalid)
    else:
        # The two outer segments share sections.json; the neck has a distinct
        # cross-section. Both are synthetic display fixtures, not field solves.
        ready["sections/neck.json"] = {
            **section, "section_key": "1" * 64,
            "section": {**section["section"], "width_m": 0.000085, "gap_m": 0.000169},
        }
        writer.write_json("inputs/snapshot.json", snapshot)
        writer.write_csv("sdd.csv", ("frequency_hz", "sdd11_re", "sdd11_im"), ((0, 0, 0),))
    if artifacts_override:
        for path, value in artifacts_override.items():
            if value is None:
                ready.pop(path, None)
            else:
                ready[path] = value
    for path, value in ready.items():
        if isinstance(value, bytes):
            writer.write_bytes(path, value)
        else:
            writer.write_json(path, value)
    if failure:
        run = loads(Run, (EXAMPLES / "contracts" / "run.failed.v1.json").read_bytes())
        return writer.finish(replace(
            run, artifacts=(), diagnostics=Diagnostics((Diagnostic(
                Stage.NORMALIZE, "MISSING_DK", "/stack/er", "合成缺参：缺少介质 Dk。",
                hint="核对原始叠层，补充带来源的参数。",
            ),)),
        ))
    return writer.finish(Run(
        "report-synthetic", RunStatus.COMPLETE, "selected-path", "fixture-only", (),
        comparison_key=comparison_key({"fixture": True}), selection=loads(Selection, json.dumps(setup["selection"])),
        worst_point=WorstPoint("neck", (UNTRUSTED_ID, "N2"), 120, 0.2),
        decision=loads(Decision, json.dumps(decision_doc)),
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="A new directory")
    parser.add_argument("--failure", action="store_true")
    args = parser.parse_args()
    artifacts = None
    if not args.failure:
        doc = sample_document("diff.incomparable.v1.json")
        doc.update({
            "status": "PLAN_MISMATCH",
            "diagnostics": {"version": "1.0", "items": []},
            "matches": [{"before_ids": ["neck"], "after_ids": ["neck-A", "neck-B"]}],
            "baseline_worst_rel_error": 0.2, "predicted_worst_rel_error": 0.1,
            "actual_worst_rel_error": 0.12, "predicted_improvement_frac": 0.5,
            "actual_improvement_frac": 0.4000000000000001,
        })
        doc["after"]["comparison_key"] = doc["before"]["comparison_key"]
        artifacts = {"diff.json": doc}
    result = publish_synthetic(args.destination / "run", failure=args.failure, artifacts_override=artifacts)
    with (args.destination / "report.html").open("x", encoding="utf-8") as stream:
        stream.write(render(result))


if __name__ == "__main__":
    main()
