"""Independent, DC-inclusive FFT grids for channel time-domain calculations."""

from math import ceil, isfinite
from numbers import Real

import numpy as np
from numpy.typing import NDArray

from jlceda_sipi.channel.network import _fail, _validate_setup
from jlceda_sipi.contracts import Setup, Timebase

# The corresponding one-sided grid fits within C01's explicit frequency budget.
MAX_FFT_SIZE = 1 << 20


def _positive(value: float, path: str) -> float:
    try:
        if not isinstance(value, bool) and isinstance(value, Real):
            number = float(value)
            if isfinite(number) and number > 0:
                return number
    except OverflowError:
        pass
    _fail("INVALID_TIMEBASE_INPUT", path, "Expected a positive finite real number")


def build_timebase(
    setup: Setup, *, window_s: float, model_max_hz: float | None = None,
    max_fft_size: int = MAX_FFT_SIZE,
) -> Timebase:
    """Plan a power-of-two FFT covering at least ``window_s`` seconds.

    Samples per UI are integral and at least the requested count, 128, and
    enough for 20 intervals across the full-swing linear edge. Callers choose
    a window including their observation, propagation and tail protection.
    ``model_max_hz`` is the model's independently established upper validity
    limit, not the display sweep stop. None uses the ideal model as declared
    in Setup, with no additional bandwidth cap.
    """
    _validate_setup(setup)
    window = _positive(window_s, "/timebase/window_s")
    if type(max_fft_size) is not int or not 4 <= max_fft_size <= MAX_FFT_SIZE:
        _fail("INVALID_TIMEBASE_INPUT", "/timebase/max_fft_size",
              f"FFT budget must be an integer from 4 to {MAX_FFT_SIZE}")
    rate = _positive(setup.stimulus.bit_rate_bps, "/stimulus/bit_rate_bps")
    edge = _positive(setup.stimulus.edge_s, "/stimulus/edge_s")
    ui_s = 1 / rate
    required = (ui_s / edge) * 20
    if not isfinite(required) or required >= 1 << 53:
        _fail("UNREPRESENTABLE_TIMEBASE", "/stimulus/edge_s", "Cannot represent integer samples per UI in float64")
    per_ui = max(128, setup.sampling.samples_per_ui, ceil(required))
    if per_ui >= 1 << 53:
        _fail("UNREPRESENTABLE_TIMEBASE", "/sampling/samples_per_ui", "Sample count is outside exact float64 range")
    step_s = ui_s / per_ui
    # Keep the edge bound even if the ratio rounded down at an integer.
    if step_s > edge / 20:
        step_s = ui_s / (per_ui + 1)
    nyquist_hz = 0.5 / step_s if step_s > 0 else float("inf")
    if not isfinite(nyquist_hz) or nyquist_hz <= 0:
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase/step_s", "Nyquist frequency is outside float64 range")
    if model_max_hz is not None:
        cap = _positive(model_max_hz, "/timebase/model_max_hz")
        if nyquist_hz > cap:
            _fail("INSUFFICIENT_MODEL_BANDWIDTH", "/timebase/model_max_hz",
                  f"Required FFT Nyquist is {nyquist_hz:g} Hz; the model is valid only to {cap:g} Hz")

    count = window / step_s
    if not isfinite(count) or count > max_fft_size:
        _fail("TIMEBASE_FFT_BUDGET", "/timebase/fft_size",
              f"Requested time window exceeds the {max_fft_size}-point FFT budget")
    fft_size = 1 << (max(4, ceil(count)) - 1).bit_length()
    if fft_size * step_s < window:
        fft_size *= 2  # cover the request even if count rounded down at a power of two
    if fft_size > max_fft_size:
        _fail("TIMEBASE_FFT_BUDGET", "/timebase/fft_size",
              f"Power-of-two FFT ({fft_size} points) exceeds the {max_fft_size}-point budget")
    result = Timebase(step_s=step_s, fft_size=fft_size)
    _duration(result)
    return result


def _duration(timebase: Timebase) -> float:
    size = timebase.fft_size
    if type(size) is not int or not 4 <= size <= MAX_FFT_SIZE or size % 2:
        _fail("INVALID_TIMEBASE_INPUT", "/timebase/fft_size",
              f"Expected an even FFT size from 4 to {MAX_FFT_SIZE}")
    step = _positive(timebase.step_s, "/timebase/step_s")
    duration = step * size
    if not isfinite(duration) or not isfinite(0.5 / step) or 0.5 / step <= 0:
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase", "FFT duration or Nyquist is outside float64 range")
    return duration


def rfft_frequency_hz(timebase: Timebase) -> NDArray[np.float64]:
    """Uniform one-sided FFT bins, including exact DC and the Nyquist bin."""
    duration_s = _duration(timebase)
    return np.arange(timebase.fft_size // 2 + 1, dtype=np.float64) / duration_s
