"""Constrained differential-channel optimization."""

from .search import (
    DEFAULT_MESH_POLICY, BandEvidence, CandidateEvidence, PathEvidence,
    SearchResult, SegmentEvidence, search, search_with_evidence,
)

__all__ = [
    "DEFAULT_MESH_POLICY", "BandEvidence", "CandidateEvidence", "PathEvidence",
    "SearchResult", "SegmentEvidence", "search", "search_with_evidence",
]
