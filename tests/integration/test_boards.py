"""Default V03 tests exercise the verifier, not an unmerged product CLI."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, Decision, DecisionStatus, Diagnostic, Diagnostics, Run, RunStatus, Stage,
)
from jlceda_sipi.storage import RunWriter, load_run


_path = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "boards" / "replay.py"
_spec = spec_from_file_location("v03_board_replay", _path)
replay = module_from_spec(_spec)
_spec.loader.exec_module(replay)


def test_preflight_never_reserves_existing_or_input_directories(tmp_path):
    inputs = tmp_path / "source"
    inputs.mkdir()
    existing = tmp_path / "previous"
    existing.mkdir()
    sentinel = existing / "report.html"
    sentinel.write_bytes(b"old")
    for target, error in (
        (existing, "new directory"),
        (inputs / "child", "outside all input directories"),
        (tmp_path / "missing-parent" / "child", "parent directory"),
    ):
        with pytest.raises(replay.ReplayError, match=error):
            replay.new_output(target, (inputs,))
    proposed = tmp_path / "new"
    assert replay.new_output(proposed, (inputs,)) == proposed
    assert not proposed.exists() and sentinel.read_bytes() == b"old"


def test_pin_verifies_input_bytes_without_normalizing_newlines(tmp_path):
    source = tmp_path / "sample.json"
    frozen = b'{"shape": "v03 preflight test double"}\n'
    pin = sha256(frozen).hexdigest()
    source.write_bytes(frozen)
    assert replay.pinned(source, pin, "sample") == frozen
    source.write_bytes(frozen.replace(b"\n", b"\r\n"))
    with pytest.raises(replay.ReplayError, match="sample: unexpected input SHA-256"):
        replay.pinned(source, pin, "sample")


def test_wrong_manifest_fails_before_creating_any_output(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "fixture-inputs.json").write_bytes(b"{}")
    target = tmp_path / "new"
    assert replay.main(["--fixtures", str(source), "--raw-a", str(source / "raw.json"), "--out", str(target)]) == 1
    assert "fixture-inputs.json: unexpected input SHA-256" in capsys.readouterr().err
    assert not target.exists()


def diagnostic_test_double(code, path, message, ids=()):
    return Diagnostic(Stage.NORMALIZE, code, path, message, primitive_ids=ids)


def test_a_requires_two_distinct_blocked_return_checks():
    ids = ("aaddcabf4ddb2e20", "b47df379c1f5d6b7", "8ae04fdd0c579834")
    line = diagnostic_test_double("UNKNOWN_PLANE", "/pours/0/fill_status", "s1: unknown", ids)
    band = replace(line, message="declared board return rectangle is unknown")
    capture_notice = replace(line, stage=Stage.CAPTURE, path="/pours", blocking=False)
    replay.check_diagnostics("A", (capture_notice, line, band))
    for items in ((line, line), (line, replace(band, blocking=False)), (line, replace(band, primitive_ids=ids[:2]))):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics("A", items)


@pytest.mark.parametrize("case, items", (
    ("C-missing-thickness", (diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "layer 'D1'"),)),
    ("C-t-branch", (diagnostic_test_double("BRANCH", "/lines/0", "branch", ("B-P-S1", "B-P-S2", "C-P-T1")),)),
    ("C-plane-slot", tuple(
        diagnostic_test_double("PLANE_GAP", "/pours/0/fills", message, ("B-P-S2", "B-N-S2", "B-SYNTHETIC-L2-FILL"))
        for message in ("s2: hole", "declared board return rectangle has a hole")
    )),
))
def test_c_requires_specific_field_or_primitive_diagnostics(case, items):
    replay.check_diagnostics(case, items)
    for fault in (replace(items[0], path="/wrong-field"), replace(items[0], code="UNKNOWN_PLANE")):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics(case, (fault, *items[1:]))


def decision_test_double(has_room):
    """Only the verifier is under test; not product scores or the choice algorithm."""
    rows = []
    for width in (3, 4, 5):
        for gap in (5, 6, 7):
            feasible = has_room and (width, gap) == (5, 5)
            reason = "WIDTH_OUT_OF_RANGE" if has_room or (width, gap) == (3, 5) else "TOTAL_WIDTH_EXCEEDED"
            rows.append(Candidate(width * 25400, gap * 25400,
                                  CandidateStatus.FEASIBLE if feasible else CandidateStatus.REJECTED,
                                  () if feasible else (reason,)))
    return Decision(DecisionStatus.CHANGE if has_room else DecisionStatus.INFEASIBLE,
                    tuple(rows), True, 6 if has_room else None)


def test_b0_accepts_only_frozen_preferred_size_and_unique_grid():
    decision = decision_test_double(has_room=True)
    replay.check_decision("B0", decision)
    with pytest.raises(replay.ReplayError, match="preferred dimensions"):
        replay.check_decision("B0", replace(decision, preferred_index=4))
    with pytest.raises(replay.ReplayError, match="incomplete candidate grid"):
        replay.check_decision("B0", replace(decision, candidates=(*decision.candidates, decision.candidates[0])))


def test_b1_keep_does_not_claim_candidate_enumeration():
    keep = Decision(DecisionStatus.KEEP, (), False)
    replay.check_decision("B1", keep)
    with pytest.raises(replay.ReplayError, match="should not enumerate changes"):
        replay.check_decision("B1", replace(keep, complete=True))


def test_infeasible_does_not_mask_uncomputed_candidate():
    decision = decision_test_double(has_room=False)
    replay.check_decision("C-no-room", decision)
    row = replace(decision.candidates[0], status=CandidateStatus.UNKNOWN)
    with pytest.raises(replay.ReplayError, match="unexpected feasibility"):
        replay.check_decision("C-no-room", replace(decision, candidates=(row, *decision.candidates[1:])))


def test_published_failure_cannot_pass_with_stale_success_artifact(tmp_path):
    raw = Run("diagnostic-test", RunStatus.PARTIAL, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics((diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "D1"),)))
    clean = tmp_path / "clean"
    RunWriter(clean).finish(raw)
    replay.check_blocked_run(load_run(clean, allow_incomplete=True))
    mixed = tmp_path / "mixed"
    writer = RunWriter(mixed)
    writer.write_bytes("sdd.csv", b"stale-success-test-double")
    writer.finish(raw)
    with pytest.raises(replay.ReplayError, match="success artifact"):
        replay.check_blocked_run(load_run(mixed, allow_incomplete=True))
