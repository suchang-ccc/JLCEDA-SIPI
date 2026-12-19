"""Synthetic K04-shaped K03 runs; these are not real acquisition evidence."""

from dataclasses import dataclass, replace
from hashlib import sha256
from math import log10
from pathlib import Path

import pytest

from jlceda_sipi.channel.network import evaluate
from jlceda_sipi.compare import AnalysisEvidence, comparison_key
from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, Decision, DecisionStatus, Eye, FrequencySweep, Limits,
    MeshLevel, RawBoard, RawLayer, RawLine, RawPad, Run, RunStatus, Score, Section, SectionResult, SectionStatus,
    SectionValues, Selection, Setup, Snapshot, Tdr, Timebase, dumps, loads, to_document,
)
from jlceda_sipi.optimize import DEFAULT_MESH_POLICY
from jlceda_sipi.optimize.enumerate import enumerate_candidates
from jlceda_sipi.storage import LoadedRun, RunWriter, comparison_key as storage_key, load_run


_EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
_PROGRAM = "0.1.0-test"
_ADAPTER = "d01-read-v1"
_OPTIONS = b'{ "reference_net": "GND", "return_margin_m": 0.00001 }\n'


def digest(label):
    """Namespaced, fixture-only SHA for a simulated observation."""
    return sha256(f"synthetic fixture {label}".encode()).hexdigest()


def begin_revision(snapshot, label):
    return replace(snapshot, source=replace(
        snapshot.source, kind="jlceda-cli", board_id=digest("board"), revision=digest(label),
        input_sha256=digest(label + "-projection"), editor_version="4.1.128",
    ))


def _synthetic_raw_board(snapshot):
    selection = Selection(snapshot.pair)
    wire = to_document(snapshot)
    lines, pads = [], []
    for side in ("p", "n"):
        leg = getattr(selection.pair, side)
        pads.extend(
            RawPad(f"synthetic-{label}", label, leg.net, (snapshot.stack.signal,), tuple(point))
            for label, point in ((leg.from_pad, wire["segments"][0][side]["start_mm"]),
                                 (leg.to_pad, wire["segments"][-1][side]["end_mm"]))
        )
        for item in wire["segments"]:
            trace = item[side]
            lines.extend(RawLine(
                primitive, leg.net, snapshot.stack.signal, tuple(trace["start_mm"]), tuple(trace["end_mm"]),
                item["width_mm"], item["locked"],
            ) for primitive in trace["ids"])
    lower = snapshot.stack.lower_plane.partition(":")[0]
    return RawBoard(
        snapshot.source.kind, snapshot.source.board_id, snapshot.source.revision,
        snapshot.source.original_unit, "mm", "right", "up", selection,
        (
            RawLayer(snapshot.stack.signal, "copper", wire["stack"]["trace_mm"]),
            RawLayer("D1", "dielectric", wire["stack"]["lower_mm"], "fixture-epoxy", snapshot.stack.er, 0.0),
            RawLayer(lower, "copper", wire["stack"]["trace_mm"]),
        ),
        tuple(pads), tuple(lines), (), (), (), snapshot.source.editor_version, snapshot.source.input_sha256,
    )


def synthetic_section_results(snapshot, mesh=DEFAULT_MESH_POLICY, *, overrides=None):
    """Controlled impedances for test behavior only, not a physical field solution."""
    impedance = {85_000: 120.0, 100_000: 110.0, 125_000: 130.0, 127_000: 100.0}
    impedance.update(overrides or {})
    results = []
    for segment in snapshot.segments:
        stack = snapshot.stack
        section = Section(stack.kind, segment.width_m, segment.gap_m, stack.trace_m, stack.lower_m,
                          stack.er, stack.upper_m, stack.coat_m)
        z = impedance.get(round(segment.width_m * 1e9), 108.0)
        delay = 6e-9
        cap, ind = 2 * delay / z, z * delay / 2
        c = ((cap, 0.0), (0.0, cap))
        results.append(SectionResult(
            sha256(dumps(section, indent=None).encode()).hexdigest(),
            "synthetic-section-test-double", section, mesh, SectionStatus.CONVERGED,
            (MeshLevel(1, "base", 1e-6, 100, 1, 0, 0, z, delay),
             MeshLevel(2, "base", 5e-7, 200, 1, 0, 0, z, delay)),
            ("Synthetic R01 orchestration fixture; not a physical solution",),
            SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay),
        ))
    return tuple(results)


def _frequency(snapshot, setup, results):
    return evaluate(snapshot, {s.id: r for s, r in zip(snapshot.segments, results, strict=True)}, setup)


def _synthetic_analysis_response(snapshot, setup, results):
    # Real C01 display sweep; C03/TDR remain explicit test doubles, since R01
    # does not claim time-domain verification.
    return replace(
        _frequency(snapshot, setup, results), timebase=Timebase(1e-12, 256),
        tdr=Tdr((0.0, 1e-12), (0.0, 0.0), (100.0, 100.0), ()),
        eye=Eye((0.0, 1e-12), ((-0.5, -0.5), (0.5, 0.5)), 0.25, 1.0, 1e-12, 0.0),
    )


def change_width(segment, width_nm):
    return replace(segment, width_m=width_nm / 1e9, gap_m=(254_000 - width_nm) / 1e9)


def set_neck_width(snapshot, width_nm):
    return replace(snapshot, segments=tuple(
        change_width(s, width_nm) if s.id.startswith("neck") else s for s in snapshot.segments
    ))


def new_cut(template, name, start_mm, end_mm):
    return replace(
        template, id=name,
        p=replace(template.p, ids=(name + "-p",), start_m=(start_mm / 1e3, template.p.start_m[1]),
                  end_m=(end_mm / 1e3, template.p.end_m[1])),
        n=replace(template.n, ids=(name + "-n",), start_m=(start_mm / 1e3, template.n.start_m[1]),
                  end_m=(end_mm / 1e3, template.n.end_m[1])),
    )


def _candidate_table(before, limits, preferred_pair, preferred_path, preferred_sections):
    """Synthetic electrical assessments on the complete real O01 screening grid."""
    original = before.snapshot
    selected = set(limits.segment_ids)
    candidates = []
    preferred_index = None
    for screened in enumerate_candidates(original, limits):
        pair = screened.width_nm, screened.gap_nm
        if screened.status == CandidateStatus.REJECTED:
            candidates.append(screened)
            continue
        if any(r.startswith("MANUAL_REVIEW:") for r in screened.reasons):
            candidates.append(replace(screened, reasons=("SYNTHETIC_UNMODELED_TRANSITION",)))
            continue
        if pair == preferred_pair:
            preferred_index = len(candidates)
            path, results = preferred_path, preferred_sections
        else:
            path = replace(original, segments=tuple(
                replace(s, width_m=pair[0] / 1e9, gap_m=pair[1] / 1e9) if s.id in selected else s
                for s in original.segments
            ))
            results = synthetic_section_results(path)
        response = _frequency(path, before.setup, results).frequency
        deviations = [abs(r.values.zdiff_ohm - limits.target_ohm) / limits.target_ohm for r in results]
        frequency = [i for i, x in enumerate(response.frequency_hz)
                     if limits.band is None or limits.band.start_hz <= x <= limits.band.stop_hz]
        reflection = max(abs(response.sdd11[i]) for i in frequency)
        transmission = min(abs(response.sdd21[i]) for i in frequency)
        band = limits.band
        violation = (max(deviations) > limits.max_impedance_rel_error
                     or (band is not None and band.min_return_loss_db is not None
                         and reflection > 0 and -20 * log10(reflection) < band.min_return_loss_db)
                     or (band is not None and band.max_insertion_loss_db is not None
                         and max(0.0, -20 * log10(transmission)) > band.max_insertion_loss_db))
        cost = [round(abs(a.width_m - b.width_m) * 1e9) + round(abs(a.gap_m - b.gap_m) * 1e9)
                for a, b in zip(original.segments, path.segments, strict=True)]
        if violation or not any(cost):
            candidates.append(Candidate(*pair, CandidateStatus.REJECTED, ("SYNTHETIC_CONSTRAINT_REJECTION",)))
        else:
            score = Score(max(deviations), reflection, sum(x > 0 for x in cost), sum(cost))
            candidates.append(Candidate(*pair, CandidateStatus.FEASIBLE, (), score))
    assert preferred_index is not None
    return Decision(DecisionStatus.CHANGE, tuple(candidates), True, preferred_index)


@dataclass(frozen=True)
class SyntheticAnalysis:
    snapshot: Snapshot
    setup: Setup
    results: tuple[SectionResult, ...]
    analysis: LoadedRun
    capture: LoadedRun


class SyntheticK04:
    """Round-trip v1 artifacts and manifests without a live editor or D04."""

    revision = staticmethod(begin_revision)
    digest = staticmethod(digest)
    set_neck_width = staticmethod(set_neck_width)
    change_width = staticmethod(change_width)
    new_cut = staticmethod(new_cut)
    sections = staticmethod(synthetic_section_results)

    def __init__(self, root):
        self.root = root
        self.base = begin_revision(loads(Snapshot, (_EXAMPLES / "design/neck.snapshot.json").read_bytes()), "B0")
        self.setup = replace(loads(Setup, (_EXAMPLES / "contracts/setup.v1.json").read_bytes()),
                             frequency=FrequencySweep(0, 3e9, 1e9))
        self.limits = loads(Limits, (_EXAMPLES / "contracts/limits.v1.json").read_bytes())
        self.replayed = {}
        self.replay_calls = []
        self.option_inputs = {}

    def normalize_synthetic_test_double(self, raw, override_bytes):
        self.replay_calls.append(raw.input_sha256)
        assert override_bytes == self.option_inputs[raw.input_sha256]
        return self.replayed[raw.input_sha256]

    def _writer(self, label):
        return RunWriter(self.root / label)

    @staticmethod
    def _finish(writer, label, snapshot, key, *, parents=(), decision=None):
        run = writer.finish(Run(
            label, RunStatus.COMPLETE, "selected-path", _PROGRAM, (),
            parents=parents, comparison_key=key, adapter_version=_ADAPTER,
            selection=Selection(snapshot.pair), decision=decision,
        ))
        return load_run(run.directory, expected=run.ref)

    @staticmethod
    def _write_sections(writer, snapshot, results, mutate_index=None):
        entries, written = [], set()
        for segment, result in zip(snapshot.segments, results, strict=True):
            name = f"sections/{result.section_key}.json"
            if name not in written:
                writer.write_json(name, result)
                written.add(name)
            entries.append({"segment_id": segment.id, "section_path": name})
        if mutate_index:
            mutate_index(entries)
        writer.write_json("section-index.json", {"version": "1.0", "segments": entries})

    def publish_analysis(
        self, label, snapshot, *, setup=None, mesh=DEFAULT_MESH_POLICY, results=None,
        source_label=None, cap_mutation=None, mode="capture-parent", condition_mutation=None,
        mutate_index=None, raw_mutation=None, overrides=_OPTIONS, original_setup=None, original_mesh=None,
        sweep_sections=None, response_mutation=None,
    ):
        setup = setup or replace(self.setup, selection=Selection(snapshot.pair))
        results = results if results is not None else synthetic_section_results(snapshot, mesh)
        raw = _synthetic_raw_board(snapshot)
        if raw_mutation:
            raw = raw_mutation(raw)
        self.replayed[raw.input_sha256] = snapshot
        self.option_inputs[raw.input_sha256] = overrides
        proof = {"index_sha256": digest("index"), "board_sha256": digest(source_label or snapshot.source.revision)}
        marker = {
            "version": "1.0", "mode": "live", "board_uuid": "synthetic-board",
            "board_file": "pcb/synthetic.epcb2", "board_id": raw.board_id,
            "revision": raw.revision, "editor_version": raw.editor_version, "input_sha256": raw.input_sha256,
            "before": proof.copy(), "after": proof.copy(),
        }
        if cap_mutation:
            cap_mutation(marker)
        snap_doc = to_document(snapshot)
        cap_key = storage_key({"scope": "selected-path-capture-v1", "capture": marker, "snapshot": snap_doc})
        cap_label = label + "-capture"
        writer = self._writer(cap_label)
        writer.write_json("capture.json", marker)
        raw_bytes = dumps(raw).encode()
        writer.write_bytes("inputs/raw.json", raw_bytes)
        writer.write_bytes("raw.json", raw_bytes)
        writer.write_json("snapshot.json", snapshot)
        writer.write_bytes("inputs/overrides.json", overrides)
        writer.write_json("inputs/selection.json", raw.selection)
        capture = self._finish(writer, cap_label, snapshot, cap_key)

        # K04 reads the capture artifact before computing instead of using
        # an SI object that has not yet undergone v1 mm encoding.
        model_snapshot = loads(Snapshot, capture.read_bytes("snapshot.json"))
        source_results = sweep_sections if sweep_sections is not None else results
        if any(result.status != SectionStatus.CONVERGED for result in source_results):
            source_results = synthetic_section_results(model_snapshot, mesh)
        # Respect the actual v1 C01 implementation only where Setup supports
        # it; don't pretend the test fixture can solve a future model.
        model_setup = replace(setup, model=replace(setup.model, version="v1"))
        response = replace(_synthetic_analysis_response(model_snapshot, model_setup, source_results), model=setup.model)
        if response_mutation:
            response = response_mutation(response)
        geometry = [
            {
                "p": {"start_mm": s["p"]["start_mm"], "end_mm": s["p"]["end_mm"]},
                "n": {"start_mm": s["n"]["start_mm"], "end_mm": s["n"]["end_mm"]},
                "width_mm": s["width_mm"], "gap_mm": s["gap_mm"], "locked": s["locked"], "plane": s["plane"],
            }
            for s in snap_doc["segments"]
        ]
        conditions = {
            "scope": "selected-path-analysis-v1", "board_id": snapshot.source.board_id,
            "setup": to_document(setup), "mesh": to_document(mesh), "stack": snap_doc["stack"],
            "algorithms": {"program": _PROGRAM, "analysis": "k04-full-channel-v1",
                           "section_solver": results[0].solver_version, "channel": "c01-c03-v1"},
            "criteria": {"impedance_reference_ohm": setup.reference_ohm, "eye_threshold_v": 0.25},
            "geometry": geometry,
        }
        if condition_mutation:
            condition_mutation(conditions)
        writer = self._writer(label)
        explicit_mesh = mesh != DEFAULT_MESH_POLICY or original_mesh is not None
        writer.write_json("analysis.json", {
            "version": "1.0", "mode": mode, "mesh_source": "file" if explicit_mesh else "default",
        })
        writer.write_bytes("snapshot.json", capture.read_bytes("snapshot.json"))
        writer.write_json("inputs/setup.json", original_setup or setup)
        if explicit_mesh:
            writer.write_json("inputs/mesh.json", original_mesh or mesh)
        writer.write_json("setup.json", setup)
        writer.write_json("mesh.json", mesh)
        writer.write_json("response.json", response)
        writer.write_json("conditions.json", conditions)
        self._write_sections(writer, snapshot, results, mutate_index)
        run = self._finish(writer, label, snapshot, storage_key(conditions), parents=(capture.ref,))
        return SyntheticAnalysis(snapshot, setup, results, run, capture)

    def key(self, analysis, *, limits=None, baseline=None):
        return comparison_key(
            analysis.analysis, analysis.capture, limits or self.limits,
            baseline=baseline, normalize=self.normalize_synthetic_test_double,
        )

    def role(self, label, analysis, key, *, parent=None):
        writer = self._writer(label)
        writer.write_json("snapshot.json", analysis.snapshot)
        role = self._finish(writer, label, analysis.snapshot, key, parents=(parent or analysis.analysis.ref,))
        return AnalysisEvidence(role, analysis.analysis, analysis.capture)

    def plan(
        self, before, key, *, predicted=None, results=None, decision=None, limits=None, parent=None,
        label="prediction", mutate_decision=None, overwrite_candidate_file=None, width=127_000,
    ):
        limits = limits or self.limits
        intended = replace(before.snapshot, segments=tuple(
            change_width(s, width) if s.id in limits.segment_ids else s for s in before.snapshot.segments
        ))
        predicted = predicted or intended
        results = results or synthetic_section_results(predicted)
        if decision is None:
            modeled = results if predicted == intended else synthetic_section_results(intended)
            decision = _candidate_table(before, limits, (width, 254_000 - width), intended, modeled)
        if mutate_decision:
            decision = mutate_decision(decision)
        writer = self._writer(label)
        writer.write_json("inputs/limits.json", limits)
        writer.write_json("limits.json", limits)
        writer.write_json("candidates.json", overwrite_candidate_file or decision)
        writer.write_json("snapshot.json", predicted)
        writer.write_json("setup.json", before.setup)
        self._write_sections(writer, predicted, results)
        return self._finish(writer, label, predicted, key, parents=(parent or before.analysis.ref,), decision=decision)


@pytest.fixture
def synthetic_k04(tmp_path):
    return SyntheticK04(tmp_path)
