"""Caller-owned, in-memory reuse of qualified cross-section solves."""

from ..contracts import MeshPolicy, SectionResult, SectionStatus


class SectionCache:
    """Pass one cache to ``solve(..., refine=True, cache=cache)`` for a batch.

    No files or global state are used. A hit reuses the original solve evidence
    (including its elapsed times). The section digest covers geometry/materials
    only; the cache key also includes the complete policy and solver version.
    """

    def __init__(self) -> None:
        self._results: dict[tuple[str, str, MeshPolicy], SectionResult] = {}

    def __len__(self) -> int:
        return len(self._results)

    def clear(self) -> None:
        self._results.clear()

    def _get(self, section_key: str, mesh: MeshPolicy, solver_version: str) -> SectionResult | None:
        return self._results.get((section_key, solver_version, mesh))

    def _store(self, result: SectionResult) -> None:
        if result.status is SectionStatus.CONVERGED and result.values is not None and not result.diagnostics.blocking:
            self._results[result.section_key, result.solver_version, result.mesh] = result
