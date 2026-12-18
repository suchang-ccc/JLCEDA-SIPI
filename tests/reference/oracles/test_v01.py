"""V01 protocol regressions; these check reference generation, not the product."""

import ast
import csv
import hashlib
import json
import math
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
PROTOCOL = ROOT / "benchmarks" / "protocol"
CLI = PROTOCOL / "run_v01.py"
MATRIX = PROTOCOL.parent / "sections-v1.csv"
LIMITS = json.loads((PROTOCOL / "tolerances-v1.json").read_text(encoding="utf-8"))
DEV = ("M01", "M02", "M03", "M04", "S01", "S02", "S03", "S04")
HOLDOUT = ("M05", "M06", "S05", "S06")


def invoke(*args, stdlib=False):
    options = ("-E", "-S") if stdlib else ("-E",)
    return subprocess.run(
        [sys.executable, "-B", *options, str(CLI), *map(str, args)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )


def json_output(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout, parse_constant=lambda token: pytest.fail(f"nonfinite {token}"))


@pytest.fixture(scope="module")
def curves():
    return json_output(invoke("analytic", "--curves", stdlib=True))["cases"]


def test_frozen_matrix_has_twelve_inputs_and_exact_8_4_partition():
    frozen = json_output(invoke("verify", stdlib=True))
    assert frozen["sha256"] == hashlib.sha256(MATRIX.read_bytes()).hexdigest()
    assert list(frozen["groups"]) == ["microstrip", "stripline"]
    assert tuple(i for group in frozen["groups"].values() for i in group["dev"]) == DEV
    assert tuple(i for group in frozen["groups"].values() for i in group["holdout"]) == HOLDOUT
    assert not (set(DEV) & set(HOLDOUT))


@pytest.mark.parametrize("mutation", ["geometry", "split", "crlf"])
def test_drift_in_matrix_bytes_is_rejected(tmp_path, mutation):
    raw = MATRIX.read_bytes()
    changes = {
        "geometry": (b"0.1016", b"0.1017"),
        "split": (b"M05,holdout", b"M05,dev"),
        "crlf": (b"\n", b"\r\n"),
    }
    original, replacement = changes[mutation]
    changed = tmp_path / "matrix.csv"
    changed.write_bytes(raw.replace(original, replacement))
    result = invoke("verify", "--matrix", changed, stdlib=True)
    assert result.returncode == 2
    assert not result.stdout
    assert "SHA-256 mismatch" in result.stderr


@pytest.mark.parametrize("case", HOLDOUT)
def test_public_cli_refuses_every_holdout_before_loading_solver(case):
    result = invoke("sections", "--case", case, stdlib=True)
    assert result.returncode == 2
    assert not result.stdout
    assert "only frozen dev IDs" in result.stderr


def test_oracles_do_not_import_the_product():
    for path in PROTOCOL.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=path.name)):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("jlceda_sipi"), path.name
            if isinstance(node, ast.Import):
                assert not any(name.name.startswith("jlceda_sipi") for name in node.names), path.name


def test_parallel_plate_analytic_references(curves):
    pp1, pp2 = curves["plates"]["cases"]
    # Independent scale check: 40 ε0 and (100/3) ε0 in F/m.
    assert pp1["capacitance_f_per_m"] == pytest.approx(3.54167512752e-10, rel=1e-12, abs=0)
    assert pp2["capacitance_f_per_m"] / pp1["capacitance_f_per_m"] == pytest.approx(5 / 6)


def test_invalid_plate_gap_and_zero_prbs_seed():
    analytic = runpy.run_path(str(PROTOCOL / "analytic.py"))
    with pytest.raises(ValueError, match="thickness"):
        analytic["parallel_plates"](1e-3, [(0.0, 4.0)])
    with pytest.raises(ValueError, match="nonzero seed"):
        analytic["prbs7"]((0,) * 7)


def test_t1_integer_frequency_grid_and_complex_delay(curves):
    t1 = curves["T1"]
    rows = t1["curve"]["rows"]
    setup, summary, limit = t1["setup"], t1["summary"], LIMITS["T1"]
    assert setup["tx_rx_reference_zdiff_ohm"] == [100, 100]
    assert [row[0] for row in rows] == list(range(100_000_000, 12_000_000_001, 10_000_000))
    assert len(rows) == summary["frequency_points"] == limit["frequency_points"] == 1191
    assert max(abs(math.hypot(*row[1:3]) - 1) for row in rows) < 1e-14
    assert all(row[3:] == [0, 0] for row in rows)
    # 1.25 GHz × 600 ps = 3/4 cycle; an exp(+jωt) phasor is +j after this delay.
    assert rows[115][1:3] == pytest.approx([0, 1], abs=1e-13)
    assert summary["max_abs_sdd21_db"] <= limit["sdd21_abs_deviation_from_zero_db_max"]
    assert summary["max_sdd11_linear_magnitude"] <= limit["sdd11_linear_magnitude_max"]
    assert summary["fitted_delay_ps"] == pytest.approx(600, rel=0, abs=1e-9)


def test_t2_reflection_is_delayed_normalized_and_matched(curves):
    t2 = curves["T2"]
    setup, summary, limit = t2["setup"], t2["summary"], LIMITS["T2"]
    assert setup["source_zdiff_ohm"] == 100 and setup["load_zdiff_ohm"] == 120
    assert setup["platform_window_ps"] == limit["plateau_window_ps"]
    assert summary["reflection_coefficient_exact"] == limit["ideal_reflection_coefficient"]
    assert summary["reflection_coefficient"] == pytest.approx(1 / 11)
    assert summary["first_reflection_sign"] == limit["first_reflection_sign"] == "positive"
    assert summary["first_reflection_half_amplitude_ps"] == pytest.approx(600)
    assert summary["plateau_average_ohm"] == pytest.approx(120)
    rows = {time: (incident, rho, z) for time, incident, rho, z in t2["curve"]["rows"]}
    assert [rows[p][0] for p in (-25, 0, 25)] == pytest.approx([0.1, 0.5, 0.9])
    assert rows[550][1:] == (0, 100)
    assert rows[600][1] == pytest.approx(1 / 22)
    assert [rows[p][1] for p in (575, 625, 900, 1100)] == pytest.approx([0.1/11, 0.9/11, 1/11, 1/11])
    assert all(rows[p][2] == pytest.approx(120) for p in range(800, 1001))


def test_t3_prbs7_cyclic_windows_and_receive_eye(curves):
    t3 = curves["T3"]
    setup, summary, limit = t3["setup"], t3["summary"], LIMITS["T3"]
    bits = t3["tx_period_bits"]
    assert bits[:7] == setup["seed_in_tx_order"] == [1] * 7
    assert len(bits) == summary["prbs_period_ui"] == limit["prbs_period_ui"] == 127
    repeated = bits * 2
    assert {tuple(repeated[k:k+7]) for k in range(127)} == {
        tuple((value >> j) & 1 for j in range(7)) for value in range(1, 128)
    }
    assert all(repeated[k+7] == repeated[k+6] ^ repeated[k] for k in range(127))
    assert setup["ui_ps"] == limit["ui_ps"] == 125
    assert setup["rail_thresholds_v"] == limit["rail_thresholds_v"]
    samples_per_ui = setup["samples_per_ui"]
    assert samples_per_ui >= limit["samples_per_ui_min"]
    assert setup["discarded_complete_periods"] == limit["discard_complete_periods"] == 1
    assert summary["retained_complete_periods"] == limit["retained_complete_periods_min"] == 2
    waveform = t3["rx_waveform"]["rows"]
    assert len(waveform) == 381 * samples_per_ui
    assert sum(row[-1] for row in waveform) == 254 * samples_per_ui
    for i, (time, ui, phase, _, bit, retained) in enumerate(waveform):
        assert ui == i // samples_per_ui
        assert retained == (ui >= 127)
        assert time == pytest.approx(600 + ui * 125 + phase)
        assert phase == (i % samples_per_ui) * 125 / samples_per_ui
        assert bit == bits[ui % len(bits)]
    assert t3["eye_envelope"]["rows"][samples_per_ui // 2] == [62.5, 0.5, -0.5]
    assert summary["opening_bounds_phase_ps"] == pytest.approx([5, 120])
    assert summary["eye_height_v"] == pytest.approx(1)
    assert summary["eye_width_ps"] == pytest.approx(115, abs=1e-10)


def test_fem_kernel_recovers_two_dielectrics_in_series(monkeypatch):
    # Side boundaries natural; the bottom and top planes are the only fixed nodes.
    import numpy as np

    monkeypatch.syspath_prepend(str(PROTOCOL))
    fem = runpy.run_path(str(PROTOCOL / "section_fem.py"))
    x = np.linspace(0, 1e-3, 5)
    y = np.array([0, 15e-6, 40e-6, 60e-6, 100e-6])
    fixed = np.zeros((len(y), len(x)), dtype=bool)
    fixed[[0, -1]] = True
    v = np.zeros(fixed.shape)
    v[-1] = 1
    materials = np.outer([2, 2, 6, 6], np.ones(len(x) - 1))
    field = np.ones(materials.shape, dtype=bool)
    energy, residual, _ = fem["solve_energy"](x, y, materials, field, fixed, v)
    assert energy == pytest.approx(100 / 3, rel=1e-12)
    assert residual < LIMITS["N02"]["residual_l2_relative_max"]
    with pytest.raises(ValueError, match="excitation"):
        fem["solve_energy"](x, y, materials, field, fixed, np.zeros(v.shape))


def test_all_dev_section_references_reproduce_public_snapshot():
    result = json_output(invoke("sections"))
    with (PROTOCOL / "sections-v1.dev-reference.csv").open(encoding="utf-8", newline="") as fd:
        snapshot = {row.pop("id"): row for row in csv.DictReader(fd)}
    assert result["split"] == "dev"
    assert tuple(snapshot) == tuple(case["id"] for case in result["results"]) == DEV
    quality = result["reference_quality_limits"]
    assert quality["fine_grid_relative_change_max"] < LIMITS["G02"]["last_two_grids_relative_change_max"]
    assert quality["far_boundary_relative_change_max"] < LIMITS["N04"]["open_boundary_doubling_relative_change_max"]
    for case in result["results"]:
        # Small replay tolerance for SciPy/platform variation, not product acceptance.
        assert case["reference"] == pytest.approx(
            {key: float(value) for key, value in snapshot[case["id"]].items()}, rel=1e-9, abs=0
        )
        assert max(case["fine_grid_relative_change"].values()) <= quality["fine_grid_relative_change_max"]
        assert max(case["far_boundary_relative_change"].values()) <= quality["far_boundary_relative_change_max"]
        assert all(level["relative_residual_max"] <= quality["relative_residual_max"] for level in case["levels"])
        if case["id"].startswith("S"):
            assert case["reference"]["odd_delay_ps_mm"] == pytest.approx(
                math.sqrt(3.4) * 1e9 / 299_792_458, rel=1e-12
            )
