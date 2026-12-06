"""Data contracts for ceramic alias cycle detection and constrained beam rewrite lattice."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class AliasCycleError(ValueError):
    """Raised when circular alias dependencies or self-loops exist in rewrite rules."""

    def __init__(self, cycles: tuple[tuple[str, ...], ...]) -> None:
        self.cycles = cycles
        rendered = "; ".join(" -> ".join(c) for c in cycles[:3])
        super().__init__(f"ALIAS_CYCLE_DETECTED: {rendered}")


class StaleLatticeCacheError(RuntimeError):
    """Raised when caller references an outdated edition/config_hash lattice snapshot."""


@dataclass(frozen=True)
class AliasRule:
    """Directed rewrite edge from a dialect term to canonical ceramic attribute."""

    src: str
    dst: str
    weight: float
    slot: str  # BODY | FINISH | ABSORPTION | SLIP | ZONE

    def to_dict(self) -> dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "weight": self.weight, "slot": self.slot}


@dataclass(frozen=True)
class CycleReport:
    """Result of iterative Tarjan SCC dependency verification."""

    has_cycle: bool
    scc_count: int
    cycles: tuple[tuple[str, ...], ...]
    self_loops: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_cycle": self.has_cycle,
            "scc_count": self.scc_count,
            "cycles": [list(c) for c in self.cycles],
            "self_loops": list(self.self_loops),
        }


@dataclass(frozen=True)
class RewriteHypothesis:
    """Single decoded rewrite candidate from bounded lattice beam search."""

    canonical_tokens: tuple[str, ...]
    bio_tags: tuple[str, ...]
    slot_assignments: dict[str, str]
    raw_log_score: float
    length_normalized_score: float
    equivalence_expression: str
    valid_transitions: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_tokens": list(self.canonical_tokens),
            "bio_tags": list(self.bio_tags),
            "slot_assignments": dict(self.slot_assignments),
            "raw_log_score": round(self.raw_log_score, 6),
            "length_normalized_score": round(self.length_normalized_score, 6),
            "equivalence_expression": self.equivalence_expression,
            "valid_transitions": self.valid_transitions,
        }


@dataclass(frozen=True)
class LatticeDecodeResult:
    """Top-K constrained beam rewrite output for a foreman query."""

    edition_id: str
    config_hash: str
    best_hypothesis: RewriteHypothesis
    beam_candidates: tuple[RewriteHypothesis, ...]
    cache_hit: bool
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "best_hypothesis": self.best_hypothesis.to_dict(),
            "beam_candidates": [h.to_dict() for h in self.beam_candidates],
            "cache_hit": self.cache_hit,
            "diagnostics": list(self.diagnostics),
        }
