"""Independent differential two-port reference; no product code or ABCD cascade."""

from math import isfinite, sqrt

import numpy as np


def lossless_sdd(frequency_hz, sections, reference_ohm=100.0):
    """Return complex (SDD11, SDD21) on the supplied frequency axis.

    ``sections`` are (Zdiff in ohms, positive one-way delay in seconds)
    ordered TX→RX. Both power-wave port impedances equal ``reference_ohm``.
    Only reciprocal lossless sections with real positive impedances apply;
    this is not the loaded time-domain transfer for arbitrary terminations.
    """
    freq = np.asarray(frequency_hz, dtype=float)
    lines = tuple((float(z), float(delay)) for z, delay in sections)
    reference = float(reference_ohm)
    if (freq.ndim != 1 or not freq.size or not np.isfinite(freq).all()
            or freq[0] < 0 or np.any(np.diff(freq) <= 0)):
        raise ValueError("Expected a nonempty, increasing frequency axis in Hz")
    if (not isfinite(reference) or reference <= 0 or not lines
            or any(not (isfinite(z) and z > 0 and isfinite(delay) and delay > 0) for z, delay in lines)):
        raise ValueError("Expected positive finite port impedance, line impedances and one-way delays")

    # Start with the matched RX port. At each boundary r is the reflection
    # for incidence from the left (from the right it is -r). The downstream
    # reflection g gives feedback 1/(1+r*g); sqrt(1-r²) transmits power waves.
    downstream_z = reference
    reflected = np.zeros(freq.shape, dtype=complex)
    transmitted = np.ones(freq.shape, dtype=complex)
    for z, delay in reversed(((reference, 0.0), *lines)):
        r = (downstream_z - z) / (downstream_z + z)
        feedback = 1 + r * reflected
        flight = np.exp((-2j * np.pi * delay) * freq)
        reflected = flight**2 * (r + reflected) / feedback
        transmitted = flight * sqrt(1 - r*r) * transmitted / feedback
        downstream_z = z
    return reflected, transmitted
