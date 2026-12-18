"""Closed-form V01 oracles. No product code, network, EDA or third-party imports."""

import cmath
import math
from fractions import Fraction


C_VACUUM_M_S = 299_792_458
EPSILON_0_F_M = 8.8541878188e-12  # CODATA 2022 central value, fixed for V01 v1

T1_DELAY_PS = 600
T1_ZDIFF_OHM = 100


def parallel_plates(width_m, layers_m_er):
    """Ideal parallel plates per metre of line; layers stack normal to the field."""
    layers = tuple(layers_m_er)
    if not math.isfinite(width_m) or width_m <= 0 or not layers:
        raise ValueError("positive finite width and at least one layer required")
    for thickness, er in layers:
        if not (math.isfinite(thickness) and thickness > 0 and math.isfinite(er) and er >= 1):
            raise ValueError("each layer needs finite thickness > 0 and relative permittivity >= 1")
    return EPSILON_0_F_M * width_m / math.fsum(thickness / er for thickness, er in layers)


def plates():
    width_m = 1e-3
    cases = []
    for case, layers in (
        ("PP1", ((100e-6, 4.0),)),
        ("PP2", ((40e-6, 2.0), (60e-6, 6.0))),
    ):
        cases.append({
            "id": case,
            "width_m": width_m,
            "layers_from_bottom": [
                {"thickness_m": thickness, "relative_permittivity": er} for thickness, er in layers
            ],
            "capacitance_f_per_m": parallel_plates(width_m, layers),
        })
    return {"model": "invariant transverse field; no fringing", "cases": cases}


def t1(curves=False):
    """A matched, lossless differential line is a pure delay."""
    first_hz, last_hz, step_hz = 100_000_000, 12_000_000_000, 10_000_000
    freq = range(first_hz, last_hz + 1, step_hz)
    transmission = tuple(
        cmath.exp(-1j * math.tau * f * T1_DELAY_PS * 1e-12) for f in freq
    )
    phase = [cmath.phase(transmission[0])]
    for prev, nxt in zip(transmission, transmission[1:]):
        phase.append(phase[-1] + cmath.phase(nxt * prev.conjugate()))
    mean_hz = (first_hz + last_hz) / 2
    mean_phase = math.fsum(phase) / len(phase)
    slope = math.fsum((f - mean_hz) * (p - mean_phase) for f, p in zip(freq, phase)) / math.fsum(
        (f - mean_hz) ** 2 for f in freq
    )
    result = {
        "setup": {
            "frequency_start_hz": first_hz, "frequency_stop_hz": last_hz,
            "frequency_step_hz": step_hz, "line_zdiff_ohm": T1_ZDIFF_OHM,
            "tx_rx_reference_zdiff_ohm": [T1_ZDIFF_OHM, T1_ZDIFF_OHM],
            "one_way_delay_ps": T1_DELAY_PS, "lossless": True,
            "phasor_time_sign": "+jωt",
        },
        "summary": {
            "frequency_points": len(freq),
            "max_abs_sdd21_db": max(abs(20 * math.log10(abs(v))) for v in transmission),
            "max_sdd11_linear_magnitude": 0.0,
            "fitted_delay_ps": -slope / math.tau * 1e12,
        },
    }
    if curves:
        result["curve"] = {
            "columns": ["frequency_hz", "sdd21_re", "sdd21_im", "sdd11_re", "sdd11_im"],
            "rows": [[f, v.real, v.imag, 0.0, 0.0] for f, v in zip(freq, transmission)],
        }
    return result


def _linear_edge(t_ps, center_ps, full_edge_ps):
    return min(1.0, max(0.0, 0.5 + (t_ps - center_ps) / full_edge_ps))


def _crossing(x0, y0, x1, y1, level):
    return x0 + (x1 - x0) * (level - y0) / (y1 - y0)


def t2(curves=False):
    """One interface and matched end conditions: one delayed reflection, no echoes."""
    z1_ohm, z2_ohm, first_segment_ps = 100, 120, 300
    rt_ps = 2 * first_segment_ps
    gamma = Fraction(z2_ohm - z1_ohm, z2_ohm + z1_ohm)
    rise_10_90_ps = 50
    full_edge_ps = rise_10_90_ps / 0.8
    platform_ps = (800, 1000)  # relative to the incident half-amplitude at t=0
    t = range(-100, 1101)
    incident = [_linear_edge(p, 0, full_edge_ps) for p in t]
    rho = [float(gamma) * _linear_edge(p, rt_ps, full_edge_ps) for p in t]
    apparent_z = [z1_ohm * (1 + r) / (1 - r) for r in rho]
    half = float(gamma) / 2
    arrival = next(
        _crossing(p, a, p + 1, b, half)
        for p, a, b in zip(t, rho, rho[1:])
        if a < half <= b
    )
    platform = [z for p, z in zip(t, apparent_z) if platform_ps[0] <= p <= platform_ps[1]]
    result = {
        "setup": {
            "first_segment_zdiff_ohm": z1_ohm, "second_segment_zdiff_ohm": z2_ohm,
            "source_zdiff_ohm": z1_ohm, "load_zdiff_ohm": z2_ohm,
            "first_segment_one_way_delay_ps": first_segment_ps, "lossless": True,
            "incident_edge_10_to_90_ps": rise_10_90_ps, "incident_linear_full_edge_ps": full_edge_ps,
            "incident_half_amplitude_ps": 0, "platform_window_ps": list(platform_ps),
        },
        "summary": {
            "reflection_coefficient": float(gamma),
            "reflection_coefficient_exact": {
                "numerator": gamma.numerator, "denominator": gamma.denominator,
            },
            "first_reflection_sign": "positive" if gamma > 0 else "negative",
            "first_reflection_half_amplitude_ps": arrival,
            "plateau_average_ohm": math.fsum(platform) / len(platform),
        },
    }
    if curves:
        result["curve"] = {
            "columns": ["time_from_incident_half_ps", "incident_normalized", "rho", "tdr_ohm"],
            "rows": [list(row) for row in zip(t, incident, rho, apparent_z)],
        }
    return result


def prbs7(seed=(1,) * 7):
    """Return one period in TX order; b[k+7] = b[k+6] XOR b[k]."""
    if len(seed) != 7 or any(type(b) is not int or b not in (0, 1) for b in seed) or not any(seed):
        raise ValueError("PRBS7 needs seven binary integers and a nonzero seed")
    initial = state = tuple(seed)
    bits = []
    while True:
        bits.append(state[0])
        state = (*state[1:], state[-1] ^ state[0])
        if state == initial:
            return tuple(bits)


def _nrz_voltage(previous, bit, following, phase_ps, ui_ps, edge_ps, level_v):
    left, center, right = (level_v if b else -level_v for b in (previous, bit, following))
    if phase_ps < edge_ps / 2:
        mix = 0.5 + phase_ps / edge_ps
        return left + (center - left) * mix
    if phase_ps > ui_ps - edge_ps / 2:
        mix = 0.5 - (ui_ps - phase_ps) / edge_ps
        return center + (right - center) * mix
    return center


def _open_interval(phases, high, low, center, threshold):
    """Bounds of the opening containing the center; interpolate the two rails separately."""
    opened = [h > threshold and l < -threshold for h, l in zip(high, low)]
    if not opened[center]:
        raise ValueError("reference eye is closed at the center")
    left = right = center
    while left > 0 and opened[left - 1]:
        left -= 1
    while right + 1 < len(opened) and opened[right + 1]:
        right += 1
    if left == 0 or right + 1 == len(opened):
        raise ValueError("reference eye crossings are not bracketed")

    def crossing_times(outside, inside):
        return [
            _crossing(phases[outside], rail[outside], phases[inside], rail[inside], v)
            for rail, v, sign in ((high, threshold, 1), (low, -threshold, -1))
            if sign * (rail[outside] - v) <= 0
        ]

    return max(crossing_times(left - 1, left)), min(crossing_times(right + 1, right))


def t3(curves=False):
    """Direct retimed NRZ waveform and sampled eye; no FFT or network cascade."""
    bit_rate_bps, edge_ps, level_v = 8_000_000_000, 20, 0.5
    samples_per_ui, discarded_periods, kept_periods = 128, 1, 2
    ui_ps = 1e12 / bit_rate_bps
    phases = [k * ui_ps / samples_per_ui for k in range(samples_per_ui)]
    bits = prbs7()
    high, low = [math.inf] * samples_per_ui, [-math.inf] * samples_per_ui
    waveform = []
    sampled_uis = (discarded_periods + kept_periods) * len(bits)
    first_kept_ui = discarded_periods * len(bits)
    for i in range(sampled_uis):
        prev, bit, nxt = (bits[k % len(bits)] for k in (i - 1, i, i + 1))
        for j, p in enumerate(phases):
            voltage = _nrz_voltage(prev, bit, nxt, p, ui_ps, edge_ps, level_v)
            retained = i >= first_kept_ui
            if retained and bit == 1:
                high[j] = min(high[j], voltage)
            elif retained:
                low[j] = max(low[j], voltage)
            if curves:
                waveform.append([T1_DELAY_PS + i * ui_ps + p, i, p, voltage, bit, retained])

    center = samples_per_ui // 2
    threshold_v = 0.25
    left, right = _open_interval(phases, high, low, center, threshold_v)
    result = {
        "setup": {
            "bit_rate_bps": bit_rate_bps, "pattern": "PRBS7", "seed_in_tx_order": [1] * 7,
            "ui_ps": ui_ps, "edge_full_ps": edge_ps, "level_at_matched_rx_v": [-level_v, level_v],
            "rail_thresholds_v": [-threshold_v, threshold_v],
            "source_zdiff_ohm": T1_ZDIFF_OHM, "load_zdiff_ohm": T1_ZDIFF_OHM,
            "rx_phase_origin_ps": T1_DELAY_PS, "jitter_ps": 0, "noise_v": 0,
            "samples_per_ui": samples_per_ui, "discarded_complete_periods": discarded_periods,
        },
        "summary": {
            "prbs_period_ui": len(bits), "retained_complete_periods": kept_periods,
            "retained_ui": sampled_uis - first_kept_ui,
            "eye_height_v": high[center] - low[center], "eye_width_ps": right - left,
            "opening_bounds_phase_ps": [left, right],
        },
    }
    if curves:
        result["tx_period_bits"] = bits
        result["rx_waveform"] = {
            "columns": ["rx_time_ps", "ui_index", "rx_phase_ps", "diff_voltage_v", "bit", "retained"],
            "rows": waveform,
        }
        result["eye_envelope"] = {
            "columns": ["rx_phase_ps", "min_high_v", "max_low_v"],
            "rows": [list(row) for row in zip(phases, high, low)],
        }
    return result
