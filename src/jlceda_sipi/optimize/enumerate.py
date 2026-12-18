"""Complete, deterministic geometry screening; no field or channel evaluation."""

from itertools import product

from jlceda_sipi.contracts import Candidate, Limits, Snapshot

from .constraints import _interval, _screen, normalize_limits


def enumerate_candidates(snapshot: Snapshot, limits: Limits) -> tuple[Candidate, ...]:
    """Return every distinct (width, gap) in ascending nm order, rejections included.

    One pair applies to the entire selected interval. UNKNOWN with PENDING_ELECTRICAL
    is ready for O02, not a feasible recommendation. Keep any MANUAL_REVIEW reasons
    when scoring. Invalid inputs and over-budget grids raise ContractError before
    enumeration; these failures cannot prove infeasibility.
    """
    limits = normalize_limits(limits)
    interval = _interval(snapshot, limits)
    return tuple(
        _screen(interval, limits, width, gap)
        for width, gap in product(limits.width_nm, limits.gap_nm)
    )
