"""Complete differential channel response for the analysis pipeline."""

from collections.abc import Mapping

from ..contracts import Response, SectionResult, Setup, Snapshot


def evaluate(path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup) -> Response:
    """Evaluate SDD, loaded PRBS7 eye and matched-source TDR on their proper grids."""
    from .eye import evaluate_eye

    return evaluate_eye(path, sections, setup, include_tdr=True)


__all__ = ["evaluate"]
