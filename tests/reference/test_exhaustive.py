"""V03 independent B02 design-grid verification; no B02/K05 checkout required."""

from collections import Counter
from dataclasses import replace
from functools import cache
from importlib import import_module
from itertools import product
import json
from math import dist, log10
from pathlib import Path
import runpy

import numpy as np
import pytest

from jlceda_sipi.contracts import (
    BandLimit, CandidateStatus, DecisionStatus, FrequencySweep, Limits, SectionStatus, Setup, Snapshot,
    from_document, loads,
)
from jlceda_sipi.field.cache import SectionCache
from jlceda_sipi.optimize import BandEvidence, search_with_evidence
from jlceda_sipi.optimize.enumerate import enumerate_candidates

ROOT = Path(__file__).resolve().parents[2]
# 15ea716:examples/boards/{B,C}/design.v1.json. Use integers and name the
# deliberately nonmanufacturable revisions instead of fitting to solver output.
MIL_NM = 25_400
WIDTHS = (3, 4, 5)
GAPS = (5, 6, 7)
DIMENSIONS = {"B0": (3, 7), "Bwrong": (4, 6), "B1": (5, 5)}
X_MM = (5, 25, 35, 65)
SEGMENT_IDS = ("s1", "s2", "s3")
TARGET, MAX_ERROR = 100, 0.10
PORT_OHM = 100.0
CAP_NM, NO_ROOM_NM = 381_000, 290_000
MIN_IMPROVEMENT = 0.30
SWEEP = FrequencySweep(100_000_000, 12_000_000_000, 10_000_000)
FREQUENCIES = np.arange(SWEEP.start_hz, SWEEP.stop_hz + 1, SWEEP.step_hz)
lossless_sdd = runpy.run_path(str(ROOT / "docs/evidence/boards/waves.py"))["lossless_sdd"]
MAG_ATOL, DB_ATOL = 1e-12, 1e-10  # floating-point cross-check, not an acceptance limit

# Independent Q1, printed at six decimals in f3d6a75:examples/boards/B/reference.md:
# Zdiff in ohms and odd-mode delay in ps/mm. Uniform 5/5 mil is also both outer pieces.
Q1 = {"B0": (119.381146, 5.589138), "Bwrong": (105.339849, 5.583493), "B1": (93.242590, 5.586904)}
# Borrowed regression tolerance, not a G02 test.
Q1_DRIFT_SCREEN = json.loads(
    (ROOT / "benchmarks/protocol/tolerances-v1.json").read_text(encoding="utf-8")
)["G02"]


def _synthetic_design(revision):
    """Construct *each* nominal revision separately; no prediction or editor input."""
    legs = {"p": ("P", "TX_P", "1", 5.127), "n": ("N", "TX_N", "2", 4.873)}
    segments = []
    for i, sid in enumerate(SEGMENT_IDS):
        locked = sid != "s2"
        w, g = DIMENSIONS["B1" if locked else revision]
        segments.append({
            "id": sid, "width_mm": w * MIL_NM / 1_000_000, "gap_mm": g * MIL_NM / 1_000_000,
            "locked": locked, "plane": "verified", "evidence": "Nominal synthetic solid L2:GND",
            **{
                key: {"ids": [f"B-{label}-S{i + 1}"], "start_mm": [X_MM[i], y], "end_mm": [X_MM[i + 1], y]}
                for key, (label, _, _, y) in legs.items()
            },
        })
    return from_document(Snapshot, {
        "version": "1.0",
        "source": {"kind": "synthetic", "board_id": "B02-board-B", "revision": revision, "original_unit": "mm"},
        "pair": {
            key: {"net": net, "from_pad": f"J1.{pin}", "to_pad": f"J2.{pin}"}
            for key, (_, net, pin, _) in legs.items()
        },
        "stack": {"kind": "microstrip", "signal": "L1", "lower_plane": "L2:GND", "trace_mm": 0.03556,
                  "lower_mm": 0.1016, "coat_mm": 0.02032, "er": 3.4, "provenance": "B02 synthetic design"},
        "segments": segments, "issues": [],
    })


def _integer_mil_grid(min_width_mil, cap_nm):
    """List each violation on the 3×3 grid directly from the stated inequalities."""
    grid = set(product(WIDTHS, GAPS))
    reasons = {pair: set() for pair in grid}
    rules = {
        "WIDTH_OUT_OF_RANGE": {(w, g) for w, g in grid if min_width_mil <= w <= 6},
        "GAP_OUT_OF_RANGE": {(w, g) for w, g in grid if 5 <= g <= 7},
        "TOTAL_WIDTH_EXCEEDED": {(w, g) for w, g in grid if (2 * w + g) * MIL_NM <= cap_nm},
        "FIXED_CENTERLINES:s2": set(DIMENSIONS.values()),  # all declared 10-mil-pitch possibilities
    }
    for reason, allowed in rules.items():
        for pair in grid - allowed:
            reasons[pair].add(reason)
    return reasons


@cache
def _q1_path(revision):
    """Independent reflection transport from the right load, not C01's ABCD."""
    pieces = (Q1["B1"], Q1[revision], Q1["B1"])
    z_by_segment, delay_ps_per_mm_by_segment = zip(*pieces)
    inputs = [(z, delay * length_mm * 1e-12) for (z, delay), length_mm in zip(pieces, np.diff(X_MM), strict=True)]
    input_reflection, _ = lossless_sdd(FREQUENCIES, inputs, PORT_OHM)
    errors = tuple(abs(z / TARGET - 1) for z in z_by_segment)
    return z_by_segment, delay_ps_per_mm_by_segment, errors, float(np.max(np.abs(input_reflection)))


def _q1_failures(revision, min_return_loss_db):
    _, _, errors, worst_sdd11 = _q1_path(revision)
    reasons = {
        f"IMPEDANCE_TOLERANCE_EXCEEDED:{sid}" for sid, e in zip(SEGMENT_IDS, errors, strict=True) if e > MAX_ERROR
    }
    if min_return_loss_db is not None and worst_sdd11 > 10 ** (-min_return_loss_db / 20):
        reasons.add("RETURN_LOSS_BELOW_MINIMUM")
    return reasons


def _cost(before, after):
    return int(before != after), sum(abs(a - b) for a, b in zip(before, after, strict=True)) * MIL_NM


def _check_band(band, axis, sdd11, sdd21):
    assert (band.start_hz, band.stop_hz, band.sample_count) == (axis[0], axis[-1], len(axis))
    reflected, transmitted = np.abs(sdd11), np.abs(sdd21)
    peak, minimum = float(reflected.max()), float(transmitted.min())
    assert band.worst_sdd11_abs == pytest.approx(peak, rel=0, abs=MAG_ATOL), "O02 SDD11 peak magnitude"
    assert band.worst_sdd21_abs == pytest.approx(minimum, rel=0, abs=MAG_ATOL), "O02 SDD21 minimum magnitude"
    # Frequencies must be exact samples; different roundoff at tied extrema
    # can legitimately select different samples in the two implementations.
    peak_samples = axis[np.abs(reflected - peak) <= MAG_ATOL]
    minimum_samples = axis[np.abs(transmitted - minimum) <= MAG_ATOL]
    assert band.worst_sdd11_hz in peak_samples, "O02 SDD11 peak frequency"
    assert band.worst_sdd21_hz in minimum_samples, "O02 SDD21 minimum frequency"
    if peak == 0:
        assert band.min_return_loss_db is None, "O02 return loss at zero reflection"
    else:
        return_loss_db = -20 * log10(peak)
        assert band.min_return_loss_db == pytest.approx(return_loss_db, rel=0, abs=DB_ATOL), "O02 return loss"
    insertion_loss_db = max(0, -20 * log10(minimum))
    assert band.max_insertion_loss_db == pytest.approx(insertion_loss_db, rel=0, abs=DB_ATOL), "O02 insertion loss"


def _check_modeled_path(path, revision):
    expected_z, expected_delay, q1_errors, q1_reflection = _q1_path(revision)
    reference_errors = dict(zip(SEGMENT_IDS, q1_errors, strict=True))
    assert path is not None and not path.diagnostics.blocking
    assert tuple(item.segment for item in path.segments) == _synthetic_design(revision).segments
    z_rtol = Q1_DRIFT_SCREEN["per_case_zdiff_relative_error_max"]
    delay_rtol = Q1_DRIFT_SCREEN["per_case_odd_delay_relative_error_max"]
    measured_errors, inputs = {}, []
    for item, z, delay in zip(path.segments, expected_z, expected_delay, strict=True):
        assert item.section.status == SectionStatus.CONVERGED
        values = item.section.values
        assert values.zdiff_ohm == pytest.approx(z, rel=z_rtol, abs=0)
        assert values.delay_s_per_m * 1e9 == pytest.approx(delay, rel=delay_rtol, abs=0)
        err = abs(values.zdiff_ohm / TARGET - 1)
        measured_errors[item.segment.id] = err
        assert item.impedance_rel_error == pytest.approx(err, abs=1e-14)
        p, n = item.segment.p, item.segment.n
        length_m = (dist(p.start_m, p.end_m) + dist(n.start_m, n.end_m)) / 2
        inputs.append((values.zdiff_ohm, length_m * values.delay_s_per_m))
    worst_id = path.worst_segment.segment.id
    assert reference_errors[worst_id] == max(q1_errors)
    assert measured_errors[worst_id] == max(measured_errors.values())
    worst = path.worst_segment.impedance_rel_error
    # A relative section bound implies this absolute bound on max(|Z/target - 1|).
    assert worst == pytest.approx(max(q1_errors), abs=max(expected_z) / TARGET * z_rtol)
    band = path.band
    _check_band(band, FREQUENCIES, *lossless_sdd(FREQUENCIES, inputs, PORT_OHM))
    print(f"    {revision}: worst {100 * worst:.6f}% ({worst_id}), |SDD11|max {band.worst_sdd11_abs:.7f} "
          f"at {band.worst_sdd11_hz / 1e9:.3f} GHz (RL {band.min_return_loss_db:.7f} dB); "
          f"Q1 {100 * max(q1_errors):.6f}%, analytic |SDD11|max {q1_reflection:.7f}")
    return worst


@pytest.fixture(scope="module")
def real_search():
    setup = loads(Setup, (ROOT / "examples/contracts/setup.v1.json").read_bytes())
    setup = replace(setup, frequency=SWEEP, reference_ohm=PORT_OHM, source_ohm=PORT_OHM, load_ohm=PORT_OHM)
    section_cache = SectionCache()

    def run(label, revision, *, min_width=5, cap_nm=CAP_NM, min_return_loss_db=None):
        print(f"\n{label}: cap={cap_nm} nm; min width={min_width} mil; min RL={min_return_loss_db} dB")
        baseline_pair = DIMENSIONS[revision]
        snapshot = _synthetic_design(revision)
        settings = replace(setup, selection=replace(setup.selection, pair=snapshot.pair))
        band = (None if min_return_loss_db is None else
                BandLimit(SWEEP.start_hz, SWEEP.stop_hz, min_return_loss_db=min_return_loss_db))
        limits = Limits(
            segment_ids=("s2",), width_nm=tuple(w * MIL_NM for w in WIDTHS),
            gap_nm=tuple(g * MIL_NM for g in GAPS), min_width_nm=min_width * MIL_NM, max_width_nm=6 * MIL_NM,
            min_gap_nm=5 * MIL_NM, max_gap_nm=7 * MIL_NM, max_total_width_nm=cap_nm,
            target_ohm=TARGET, max_impedance_rel_error=MAX_ERROR, move_centerlines=False, max_candidates=9,
            band=band,
        )
        # Independently establish the entire candidate list, reasons and rank
        # before running O01/O02, including the one-piece modification cost.
        geom = _integer_mil_grid(min_width, cap_nm)
        electrical = {
            pair: _q1_failures(name, min_return_loss_db) for name, pair in DIMENSIONS.items() if not geom[pair]
        }
        all_failures = {pair: reasons or electrical[pair] for pair, reasons in geom.items()}
        reference_name = {pair: name for name, pair in DIMENSIONS.items()}
        baseline_reasons = {f"{reason}:s2" for reason in geom[baseline_pair]} | _q1_failures(
            revision, min_return_loss_db,
        )

        def rank(pair):
            _, _, errors, reflected = _q1_path(reference_name[pair])
            return (max(errors), reflected, *_cost(baseline_pair, pair), *pair)

        expected_order = sorted((pair for pair in all_failures if not all_failures[pair]), key=rank)
        screened = enumerate_candidates(snapshot, limits)
        assert [(item.width_nm, item.gap_nm) for item in screened] == [
            (w * MIL_NM, g * MIL_NM) for w, g in sorted(geom)
        ]
        for item, pair in zip(screened, sorted(geom), strict=True):
            expected = geom[pair]
            assert item.status == (CandidateStatus.REJECTED if expected else CandidateStatus.UNKNOWN)
            assert set(item.reasons) == (expected or {"PENDING_ELECTRICAL"})
            assert item.score is None

        result = search_with_evidence(snapshot, settings, limits, cache=section_cache)
        decision = result.decision
        assert result.selected_segment_ids == ("s2",)
        assert set(result.baseline.reasons) == baseline_reasons
        worst = _check_modeled_path(result.baseline, revision)
        if not baseline_reasons:
            assert decision.status == DecisionStatus.KEEP and not decision.complete
            assert not decision.candidates and decision.preferred_index is None
            return result, worst

        assert decision.complete and not decision.diagnostics.blocking
        assert decision.status == (DecisionStatus.CHANGE if expected_order else DecisionStatus.INFEASIBLE)
        assert decision.preferred_index == (0 if expected_order else None)
        actual_order = [(item.width_nm, item.gap_nm) for item in decision.candidates]
        rejected_order = sorted(pair for pair in all_failures if all_failures[pair])
        assert actual_order == [(w * MIL_NM, g * MIL_NM) for w, g in (*expected_order, *rejected_order)]
        for item, proof, pair in zip(decision.candidates, result.candidate_evidence,
                                     (*expected_order, *rejected_order), strict=True):
            failures = all_failures[pair]
            assert set(item.reasons) == failures
            assert item.status == (CandidateStatus.REJECTED if failures else CandidateStatus.FEASIBLE)
            assert (proof.changed_segments, proof.total_delta_nm) == _cost(baseline_pair, pair)
            if geom[pair]:
                assert proof.path is None
            else:
                path_error = _check_modeled_path(proof.path, reference_name[pair])
                if item.score:
                    assert item.score.worst_impedance_rel_error == path_error
                    assert item.score.worst_sdd11_abs == proof.path.band.worst_sdd11_abs
                    assert (item.score.changed_segments, item.score.total_delta_nm) == _cost(baseline_pair, pair)
            assert (item.score is None) == bool(failures)
            print(f"    {pair[0]}/{pair[1]} mil: {item.status}; {', '.join(sorted(failures)) or 'qualified'}")
        counts = Counter(code for failure in all_failures.values() for code in {r.split(":")[0] for r in failure})
        assert dict(result.rejection_counts) == counts
        return result, worst

    return run


def test_frozen_b_revisions_and_c_no_room(real_search):
    b0, start = real_search("B0 frozen", "B0")
    wrong, wrong_error = real_search("Bwrong frozen", "Bwrong")
    b1, repair_error = real_search("B1 frozen", "B1")
    no_room, _ = real_search("C-no-room frozen", "B0", cap_nm=NO_ROOM_NM)
    assert b0.decision.status == wrong.decision.status == DecisionStatus.CHANGE
    assert b1.decision.status == DecisionStatus.KEEP and no_room.decision.status == DecisionStatus.INFEASIBLE

    assert start > MAX_ERROR and b0.baseline.worst_segment.segment.id == "s2"
    picked = b0.decision.candidates[b0.decision.preferred_index]
    assert (picked.width_nm, picked.gap_nm) == (127_000, 127_000)
    assert (2 * picked.width_nm + picked.gap_nm) == CAP_NM  # exact legal equality
    assert 2 * 5 * MIL_NM + 5 * MIL_NM > NO_ROOM_NM  # a constraint conflict, not missing evidence
    wrong_neck = wrong.baseline.segments[1].segment
    assert (wrong_neck.width_m, wrong_neck.gap_m) != (picked.width_nm / 1e9, picked.gap_nm / 1e9)
    assert wrong.baseline.reasons == ("WIDTH_OUT_OF_RANGE:s2",)
    predicted = picked.score.worst_impedance_rel_error
    assert predicted == pytest.approx(repair_error, abs=1e-14)
    assert wrong_error == pytest.approx(repair_error, abs=1e-14)
    assert (start - predicted) / start >= MIN_IMPROVEMENT
    assert (start - repair_error) / start >= MIN_IMPROVEMENT
    print(f"    Relative improvement: prediction {(start - predicted) / start:.6%}; "
          f"nominal B1 {(start - repair_error) / start:.6%}; nominal Bwrong {(start - wrong_error) / start:.6%}")


def test_competing_geometries_use_band_rank_and_electrical_rejection(real_search):
    # Separate synthetic controls only: relaxing the floor to 4 mil does not
    # supersede the frozen B02 process. Now both alternative pitches qualify.
    competing, _ = real_search("Competition control", "B0", min_width=4)
    best, second = (item for item in competing.decision.candidates if item.score is not None)
    assert best.score.worst_impedance_rel_error == second.score.worst_impedance_rel_error
    assert best.score.worst_sdd11_abs < second.score.worst_sdd11_abs
    assert best.score.total_delta_nm > second.score.total_delta_nm  # return loss wins over cheaper change

    limited, _ = real_search("Electrical rejection control", "B0", min_width=4, min_return_loss_db=20)
    wrong = next(item for item in limited.decision.candidates if item.width_nm == 4 * MIL_NM
                 and item.gap_nm == 6 * MIL_NM)
    assert wrong.status == CandidateStatus.REJECTED and wrong.reasons == ("RETURN_LOSS_BELOW_MINIMUM",)


def test_wave_reference_on_quarter_wave_and_tied_extrema():
    # A 75-ohm quarter-wave in 100-ohm ports transforms Z_in to 56.25
    # ohms, hence S11=-0.28; S21=-0.96j by energy and one-way phase.
    # At 3x the frequency the magnitudes tie but the S21 phase flips.
    freq = np.array([0, 1e9, 2e9, 3e9])
    s11, s21 = lossless_sdd(freq, [(75, 250e-12)])
    np.testing.assert_allclose(s11, [0, -.28, 0, -.28], rtol=0, atol=MAG_ATOL)
    np.testing.assert_allclose(s21, [1, -.96j, -1, .96j], rtol=0, atol=MAG_ATOL)
    band = BandEvidence(0, 3e9, 4, .28, 3e9, -20 * log10(.28), .96, 1e9, -20 * log10(.96))
    _check_band(band, freq, s11, s21)


@pytest.mark.parametrize(("mutation", "caught_by"), [
    ("scaled-and-relabeled", "O02 SDD11 peak magnitude"),
    ("wrong-frequency", "O02 SDD11 peak frequency"),
    ("wrong-return-loss", "O02 return loss"),
])
def test_wave_oracle_rejects_corrupt_o02_band_evidence(real_search, monkeypatch, mutation, caught_by):
    product_search = import_module("jlceda_sipi.optimize.search")
    original = product_search._band_metrics

    def corrupt_band_test_double(*args):
        band = original(*args)
        if mutation == "wrong-return-loss":
            return replace(band, min_return_loss_db=band.min_return_loss_db + 1)
        if mutation == "wrong-frequency":
            return replace(band, worst_sdd11_hz=SWEEP.start_hz)
        inflated = band.worst_sdd11_abs * 1.30
        return replace(band, worst_sdd11_abs=inflated, worst_sdd11_hz=SWEEP.start_hz,
                       min_return_loss_db=-20 * log10(inflated))

    # The mutator only alters the product's reported band evidence. In the
    # scaled case the reported amplitude and dB agree, but both are false.
    monkeypatch.setattr(product_search, "_band_metrics", corrupt_band_test_double)
    with pytest.raises(AssertionError, match=caught_by):
        real_search(f"Corrupt evidence: {mutation}", "B0")
