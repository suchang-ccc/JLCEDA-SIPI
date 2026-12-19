"""PRBS7 and sampled linear-full-swing differential excitation."""

from math import ceil

import numpy as np
from numpy.typing import NDArray

from jlceda_sipi.channel.network import _fail

PRBS7_PERIOD = 127


def prbs7(seed: int) -> tuple[int, ...]:
    """Return one TX-order period: MSB first, b[k+7] = b[k+6] XOR b[k]."""
    if type(seed) is not int or not 1 <= seed <= 127:
        _fail("INVALID_PRBS7_SEED", "/stimulus/seed", "PRBS7 requires a seven-bit nonzero integer seed")
    state = seed
    bits = []
    for _ in range(PRBS7_PERIOD):
        bit = state >> 6
        bits.append(bit)
        state = ((state << 1) & 127) | (bit ^ (state & 1))
    return tuple(bits)


def _sample_open_train(
    period: tuple[int, ...], ui_count: int, samples_per_ui: int, edge_samples: float,
) -> tuple[NDArray[np.float64], int]:
    """Sample a finite train at unit open peak; return samples and launch index.

    Each full-swing transition is centered on its UI boundary. The train
    ramps from/to zero at its exterior boundaries, both outside the observed
    receive UIs. Integer sample indices keep long runs aligned to their UI.
    """
    levels = 2.0 * np.resize(period, ui_count) - 1.0
    pad = ceil(edge_samples / 2)
    index = np.arange(-pad, ui_count * samples_per_ui + pad + 1)
    ui, phase = np.divmod(index, samples_per_ui)

    # Also cover the partial UI just before launch and after shutdown, with
    # zero drive outside the train.
    levels = np.pad(levels, (2, 2))
    prev, center, following = (levels[ui + offset] for offset in (1, 2, 3))
    left_mix = np.clip(0.5 - phase / edge_samples, 0.0, 0.5)
    right_mix = np.clip(0.5 - (samples_per_ui - phase) / edge_samples, 0.0, 0.5)
    return center + (prev - center) * left_mix + (following - center) * right_mix, pad
