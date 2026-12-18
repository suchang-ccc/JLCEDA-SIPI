"""Lossless, piecewise-uniform differential two-port, with no mode conversion."""

from collections.abc import Mapping, Sequence
from math import dist, floor, isfinite, tau, ulp
from typing import NoReturn

import numpy as np
from numpy.typing import NDArray

from jlceda_sipi.contracts import (
    ChannelModel, ContractError, Diagnostic, Diagnostics, FrequencyResponse, FrequencySweep,
    Response, Section, SectionResult, SectionStatus, Segment, Setup, Snapshot, Stage,
    to_document, validate_business,
)

MODEL = ChannelModel(kind="lossless-mismatch", version="v1")
_MAX_FREQUENCIES = 1_000_001
_EPS = np.finfo(np.float64).eps
_FloatArray = NDArray[np.float64]


def _fail(code: str, path: str, message: str, *, segment: Segment | None = None) -> NoReturn:
    ids = segment.p.ids + segment.n.ids if segment is not None else ()
    raise ContractError(Diagnostics((Diagnostic(Stage.CHANNEL, code, path, message,
                                                primitive_ids=ids),)))


def _validate(record: Snapshot | SectionResult | Setup) -> None:
    to_document(record)
    diagnostics = validate_business(record)
    if diagnostics.blocking:
        raise ContractError(diagnostics)


def _validate_setup(setup: Setup) -> None:
    _validate(setup)
    if setup.model != MODEL:
        _fail("UNSUPPORTED_CHANNEL_MODEL", "/model", f"Implemented model is {MODEL.kind} {MODEL.version}")


def _compile_path(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup,
) -> tuple[tuple[float, float], ...]:
    """Return (impedance, delay) pairs in path order."""
    _validate(path)
    if path.pair != setup.selection.pair:
        _fail("CHANNEL_PORT_MISMATCH", "/selection/pair", "Use the same directed P/N ports as the snapshot")

    compiled = []
    # A lazy Mapping may return a fresh object on every lookup. Keep validated
    # instances alive so a later result cannot inherit a recycled object ID.
    checked_results: dict[int, SectionResult] = {}
    stack = path.stack
    for i, segment in enumerate(path.segments):
        at = f"/segments/{i}"
        result = sections.get(segment.id)
        if result is None:
            _fail("MISSING_CHANNEL_SECTION", at, f"No section result for {segment.id}", segment=segment)
        if result.status != SectionStatus.CONVERGED or result.values is None:
            _fail("CHANNEL_SECTION_NOT_CONVERGED", at, f"Section for {segment.id} has no converged values",
                  segment=segment)
        if checked_results.get(id(result)) is not result:
            try:
                _validate(result)
            except ContractError as exc:
                _fail("INVALID_CHANNEL_SECTION", at, f"Invalid section result for {segment.id}: {exc}",
                      segment=segment)
            checked_results[id(result)] = result

        expected = Section(kind=stack.kind, width_m=segment.width_m, gap_m=segment.gap_m,
                           trace_m=stack.trace_m, lower_m=stack.lower_m, er=stack.er,
                           upper_m=stack.upper_m, coat_m=stack.coat_m)
        if result.section != expected:
            _fail("CHANNEL_SECTION_MISMATCH", at, f"Section does not match the geometry and stack for {segment.id}",
                  segment=segment)

        # A normalized, aligned P/N pair has one propagation length. Use its
        # mean leg length to treat the two legs symmetrically under coordinate
        # quantization; this model does not represent leg skew.
        p_length = dist(segment.p.start_m, segment.p.end_m)
        n_length = dist(segment.n.start_m, segment.n.end_m)
        length = p_length + (n_length - p_length) / 2
        delay = result.values.delay_s_per_m * length
        if not isfinite(delay) or delay <= 0:
            _fail("UNREPRESENTABLE_CHANNEL_DELAY", at, f"Propagation delay for {segment.id} is outside float64 range",
                  segment=segment)
        compiled.append((float(result.values.zdiff_ohm), delay))
    return tuple(compiled)


def _sweep_axis(sweep: FrequencySweep) -> _FloatArray:
    start, stop, step = map(float, (sweep.start_hz, sweep.stop_hz, sweep.step_hz))
    intervals = (stop - start) / step
    if not isfinite(intervals) or intervals >= _MAX_FREQUENCIES:
        _fail("FREQUENCY_BUDGET", "/frequency", f"Limit the sweep to {_MAX_FREQUENCIES} frequency samples")
    nearest = round(intervals)
    # Preserve a grid-aligned endpoint despite tiny roundoff in the interval count.
    aligned = nearest > 0 and abs(intervals - nearest) <= 4 * ulp(intervals)
    count = 1 + (nearest if aligned else floor(intervals))
    if count > _MAX_FREQUENCIES:
        _fail("FREQUENCY_BUDGET", "/frequency", f"Limit the sweep to {_MAX_FREQUENCIES} frequency samples")
    with np.errstate(over="ignore"):
        axis = start + step * np.arange(count, dtype=np.float64)
    if aligned:
        axis[-1] = stop
    return _check_axis(axis)


def _check_axis(axis: _FloatArray) -> _FloatArray:
    if axis.ndim != 1 or not axis.size:
        _fail("INVALID_FREQUENCY_AXIS", "/frequency/frequency_hz", "Use a nonempty, one-dimensional frequency axis")
    if axis.size > _MAX_FREQUENCIES:
        _fail("FREQUENCY_BUDGET", "/frequency/frequency_hz", f"Limit the axis to {_MAX_FREQUENCIES} samples")
    invalid = ~np.isfinite(axis) | (axis < 0)
    if invalid.any():
        _fail("INVALID_FREQUENCY_AXIS", f"/frequency/frequency_hz/{invalid.argmax()}",
              "Frequencies must be finite and nonnegative")
    unordered = axis[1:] <= axis[:-1]
    if unordered.any():
        _fail("UNORDERED_FREQUENCY_AXIS", f"/frequency/frequency_hz/{unordered.argmax() + 1}",
              "Frequencies must be strictly increasing in float64")
    return axis


def _explicit_axis(frequency_hz: Sequence[float] | NDArray) -> _FloatArray:
    try:
        axis = np.asarray(frequency_hz)
    except (ValueError, TypeError, OverflowError):
        _fail("INVALID_FREQUENCY_AXIS", "/frequency/frequency_hz", "Use a one-dimensional array of real frequencies")
    if axis.dtype.kind not in "fiu":
        _fail("INVALID_FREQUENCY_AXIS", "/frequency/frequency_hz", "Use real frequencies")
    with np.errstate(over="ignore"):
        return _check_axis(axis.astype(np.float64, copy=False))


def _cascade(
    path: Snapshot, compiled: tuple[tuple[float, float], ...], reference: float, frequency: _FloatArray,
) -> tuple[_FloatArray, _FloatArray, _FloatArray, _FloatArray]:
    # Work in (V, Zr*I) coordinates. For lossless lines, B and C are
    # pure imaginary; a,b,c,d store [[a, j*b], [j*c, d]].
    a = d = np.ones(frequency.size)
    b = c = np.zeros(frequency.size)
    if frequency[-1] == 0:
        return a, b, c, d
    for i, (zc, delay) in enumerate(compiled):
        ratio, inverse = zc / reference, reference / zc
        if not all(isfinite(v) and v > 0 for v in (ratio, inverse)):
            _fail("UNREPRESENTABLE_CHANNEL_IMPEDANCE", f"/segments/{i}",
                  "Section-to-reference impedance ratio is outside float64 range", segment=path.segments[i])
        phase = (frequency * delay) * tau
        finite_phase = np.isfinite(phase)
        if not finite_phase.all():
            _fail("UNREPRESENTABLE_CHANNEL_PHASE", f"/segments/{i}",
                  f"Propagation phase overflows at {frequency[(~finite_phase).argmax()]:g} Hz",
                  segment=path.segments[i])
        co, si = np.cos(phase), np.sin(phase)
        upper, lower = ratio * si, inverse * si
        # Append the next physical section on the right: M <- M @ Mi.
        a, b, c, d = (a * co - b * lower, a * upper + b * co,
                      c * co + d * lower, d * co - c * upper)
        finite = np.isfinite(a) & np.isfinite(b) & np.isfinite(c) & np.isfinite(d)
        if not finite.all():
            _fail("CHANNEL_CASCADE_OVERFLOW", f"/segments/{i}",
                  f"ABCD cascade overflows at {frequency[(~finite).argmax()]:g} Hz", segment=path.segments[i])
    return a, b, c, d


def _divide(
    nx: float | _FloatArray, ny: float | _FloatArray,
    x1: _FloatArray, x2: _FloatArray, y1: _FloatArray, y2: _FloatArray,
    frequency: _FloatArray, column: str,
) -> NDArray[np.complex128]:
    """Compute (nx+j*ny)/((x1+x2)+j*(y1+y2)) and reject unresolved cancellation."""
    real, imag = x1 + x2, y1 + y2
    scale = np.maximum(np.abs(real), np.abs(imag))
    term_scale = np.maximum.reduce((np.abs(x1), np.abs(x2), np.abs(y1), np.abs(y2)))
    bad = ~np.isfinite(scale) | (scale <= 16 * _EPS * term_scale)
    if bad.any():
        i = bad.argmax()
        _fail("UNUSABLE_CHANNEL_DENOMINATOR", f"/frequency/{column}/{i}",
              f"Denominator is zero, nonfinite or dominated by cancellation at {frequency[i]:g} Hz")
    # Scale before complex division to keep the denominator order-one even
    # when the input terms are large. Build the complex arrays without multiplying
    # a potentially nonfinite real array by the imaginary unit.
    num = np.empty(scale.shape, dtype=np.complex128)
    den = np.empty_like(num)
    num.real, num.imag = nx / scale, ny / scale
    den.real, den.imag = real / scale, imag / scale
    result = num / den
    bad = ~np.isfinite(result)
    if bad.any():
        i = bad.argmax()
        _fail("NONFINITE_CHANNEL_RESPONSE", f"/frequency/{column}/{i}",
              f"Response is outside float64 range at {frequency[i]:g} Hz")
    return result


def _evaluate(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup, axis: _FloatArray,
) -> Response:
    compiled = _compile_path(path, sections, setup)
    reference, source, load = map(float, (setup.reference_ohm, setup.source_ohm, setup.load_ohm))
    load_ref, ref_load, source_ref, source_load = load / reference, reference / load, source / reference, source / load
    if not all(isfinite(v) and v > 0 for v in (load_ref, ref_load, source_ref, source_load)):
        _fail("UNREPRESENTABLE_CHANNEL_TERMINATION", "/load_ohm",
              "Source, load or reference impedance ratio is outside float64 range")

    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        a, b, c, d = _cascade(path, compiled, reference, axis)
        s11 = _divide(a - d, b - c, a, d, b, c, axis, "sdd11")
        s21 = _divide(2.0, 0.0, a, d, b, c, axis, "sdd21")
        voltage = _divide(1.0, 0.0, a, source_load * d, ref_load * b, source_ref * c, axis, "load_over_open")

        # Clear the input impedance fraction before computing its reflection:
        # this avoids a spurious pole at C*ZL + D when the input looks open.
        az, cz = a * load_ref, c * load_ref
        gamma = _divide(az - d, b - cz, az, d, b, cz, axis, "gamma_in")

        for column, value in (("sdd21", s21), ("load_over_open", voltage)):
            zero = value == 0
            if zero.any():
                i = zero.argmax()
                _fail("CHANNEL_TRANSMISSION_UNDERFLOW", f"/frequency/{column}/{i}",
                      f"Nonzero transmission rounds to zero at {axis[i]:g} Hz")

        mag11, mag21 = np.abs(s11), np.abs(s21)
        # The identity is exact in this lossless model. Reject a cascade that
        # loses power conservation numerically rather than publishing its curves.
        roundoff = (128 * _EPS) * len(path.segments)
        inconsistent = ((np.abs(mag11 * mag11 + mag21 * mag21 - 1) > roundoff)
                        | (np.abs(gamma) > 1 + roundoff))
        if inconsistent.any():
            i = inconsistent.argmax()
            _fail("CHANNEL_POWER_IMBALANCE", f"/frequency/frequency_hz/{i}",
                  f"Lossless power balance lost to numerical error at {axis[i]:g} Hz")

        exact_zero = s11 == 0
        # Clip only negative dB roundoff, not the raw complex samples or small reflections.
        insertion = np.maximum(0, -20 * np.log10(mag21))
        returns = np.zeros_like(insertion)
        returns[~exact_zero] = np.maximum(0, -20 * np.log10(mag11[~exact_zero]))
    return Response(model=MODEL, frequency=FrequencyResponse(
        frequency_hz=tuple(axis.tolist()), sdd11=tuple(s11.tolist()), sdd21=tuple(s21.tolist()),
        load_over_open=tuple(voltage.tolist()), gamma_in=tuple(gamma.tolist()),
        insertion_loss_db=tuple(insertion.tolist()),
        return_loss_db=tuple(None if zero else db for zero, db in zip(exact_zero, returns.tolist(), strict=True)),
        infinite_return_loss=tuple(exact_zero.tolist()),
    ))


def evaluate(path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup) -> Response:
    """Evaluate the display sweep on a directed snapshot with a converged result per segment ID.

    The sweep includes the requested stop only if it is grid-aligned (within
    floating-point roundoff). Failures raise ``ContractError`` with blocking
    diagnostics; no partial response is returned.
    """
    _validate_setup(setup)
    return _evaluate(path, sections, setup, _sweep_axis(setup.frequency))


def evaluate_frequency(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup,
    frequency_hz: Sequence[float] | NDArray,
) -> Response:
    """Re-evaluate the same network on an explicit ascending grid, e.g. for an FFT.

    Do not interpolate the display sweep. Frequencies are finite, nonnegative
    float64 values in Hz; DC, when requested, uses the identity ABCD matrix.
    """
    _validate_setup(setup)
    return _evaluate(path, sections, setup, _explicit_axis(frequency_hz))
