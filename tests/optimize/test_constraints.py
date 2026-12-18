"""O01 geometry-only checks against the public neck snapshot and K02 grid."""

from dataclasses import replace
from pathlib import Path

import pytest

from jlceda_sipi.contracts import (
    CandidateStatus, ContractError, Limits, Snapshot, dumps, loads,
)
from jlceda_sipi.optimize.enumerate import enumerate_candidates


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture
def snapshot():
    return loads(Snapshot, (EXAMPLES / "design/neck.snapshot.json").read_bytes())


@pytest.fixture
def limits():
    return loads(Limits, (EXAMPLES / "contracts/limits.v1.json").read_bytes())


@pytest.mark.parametrize(("total_nm", "expected"), [
    (381_000, [(85_000, 169_000), (100_000, 154_000), (127_000, 127_000)]),
    (290_000, []),
])
def test_tdd_grid(snapshot, limits, total_nm, expected):
    limits = replace(limits, max_total_width_nm=total_nm)
    before = dumps(snapshot), dumps(limits)
    candidates = enumerate_candidates(snapshot, limits)
    assert len(candidates) == 9
    assert [(c.width_nm, c.gap_nm) for c in candidates if c.status == CandidateStatus.UNKNOWN] == expected
    for c in candidates:
        assert c.score is None
        if (c.width_nm, c.gap_nm) in expected:
            assert c.reasons == ("PENDING_ELECTRICAL",)
        else:
            assert c.status == CandidateStatus.REJECTED
            assert c.reasons
            if total_nm == 290_000:
                assert "TOTAL_WIDTH_EXCEEDED" in c.reasons
    assert before == (dumps(snapshot), dumps(limits))


def test_sorted_unique_grid_before_budget(snapshot, limits):
    repeated = replace(
        limits, width_nm=(127_000, 85_000, 85_000, 100_000),
        gap_nm=(154_000, 169_000, 127_000, 154_000),
    )
    assert enumerate_candidates(snapshot, repeated) == enumerate_candidates(snapshot, limits)
    with pytest.raises(ContractError, match="CANDIDATE_BUDGET_EXCEEDED") as exc:
        enumerate_candidates(snapshot, replace(repeated, max_candidates=8))
    assert exc.value.diagnostics.items[0].path == "/max_candidates"


def test_locked_segment_permits_only_original_geometry(snapshot, limits):
    # An unordered selection is evaluated in path order, with one shared pair.
    candidates = enumerate_candidates(snapshot, replace(limits, segment_ids=("neck", "in")))
    assert [(c.width_nm, c.gap_nm) for c in candidates if c.status == CandidateStatus.UNKNOWN] == [
        (127_000, 127_000)
    ]
    assert candidates[0].reasons == ("LOCKED:in", "FIXED_CENTERLINES:in", "FIXED_CENTERLINES:neck")


@pytest.mark.parametrize(("ids", "error"), [
    ((), "EMPTY"),
    (("neck", "neck"), "DUPLICATE_ID"),
    (("other",), "UNKNOWN_SEGMENT"),
    (("in", "out"), "NONCONTIGUOUS_INTERVAL"),
])
def test_invalid_interval(snapshot, limits, ids, error):
    with pytest.raises(ContractError, match=error):
        enumerate_candidates(snapshot, replace(limits, segment_ids=ids))


def test_manual_review_keeps_exact_signed_half_nm(snapshot, limits):
    limits = replace(
        limits, width_nm=(100_000,), gap_nm=(153_999, 154_000, 154_001), move_centerlines=True,
    )
    narrower, same, wider = enumerate_candidates(snapshot, limits)
    assert narrower.reasons == ("PENDING_ELECTRICAL", "MANUAL_REVIEW:P_nm=-1/2,N_nm=1/2:neck")
    assert same.reasons == ("PENDING_ELECTRICAL",)
    assert wider.reasons == ("PENDING_ELECTRICAL", "MANUAL_REVIEW:P_nm=1/2,N_nm=-1/2:neck")
    fixed = enumerate_candidates(snapshot, replace(limits, move_centerlines=False))
    assert fixed[0].reasons == fixed[2].reasons == ("FIXED_CENTERLINES:neck",)


def test_all_process_conflicts_and_one_nm_overflow(snapshot, limits):
    limits = replace(limits, min_width_nm=85_001, max_gap_nm=168_999, max_total_width_nm=380_999)
    candidates = enumerate_candidates(snapshot, limits)
    assert candidates[2].reasons == ("WIDTH_OUT_OF_RANGE", "GAP_OUT_OF_RANGE")
    assert candidates[6].reasons == ("TOTAL_WIDTH_EXCEEDED",)


def test_off_grid_input_fails_instead_of_moving_pitch(snapshot, limits):
    start, neck, end = snapshot.segments
    snapshot = replace(snapshot, segments=(start, replace(neck, gap_m=0.0001690005), end))
    with pytest.raises(ContractError, match="OFF_NM_GRID") as exc:
        enumerate_candidates(snapshot, limits)
    assert exc.value.diagnostics.items[0].path == "/segments/1/gap_mm"
