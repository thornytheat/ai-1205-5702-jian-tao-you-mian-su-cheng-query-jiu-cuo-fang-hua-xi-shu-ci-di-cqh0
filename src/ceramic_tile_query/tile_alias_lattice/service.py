"""Public service facade for alias cycle verification, edition-keyed lattice cache, and decoding."""

from __future__ import annotations

from typing import Any, Sequence

from ceramic_tile_query.tile_alias_lattice.contracts import (
    AliasCycleError,
    AliasRule,
    CycleReport,
    LatticeDecodeResult,
    RewriteHypothesis,
    StaleLatticeCacheError,
)
from ceramic_tile_query.tile_alias_lattice.rewrite_lattice import (
    compile_acyclic_lattice,
    decode_rewrite_beam,
    detect_alias_cycles,
    is_valid_bio_sequence,
)


class TileAliasLatticeService:
    """Manages compiled alias rewrite lattices with (edition_id, config_hash) cache invalidation."""

    def __init__(self, beam_width: int = 5, length_alpha: float = 0.65, max_ngram_repeat: int = 1) -> None:
        self.beam_width = beam_width
        self.length_alpha = length_alpha
        self.max_ngram_repeat = max_ngram_repeat
        self._compiled_cache: dict[tuple[str, str], dict[str, list[AliasRule]]] = {}
        self._active_key: tuple[str, str] | None = None
        self._invalidation_log: list[dict[str, str]] = []

    def check_cycles(self, rules: Sequence[AliasRule | dict[str, Any]]) -> CycleReport:
        """Inspect alias rules for cycles or self-loops without mutating cache."""
        parsed = [
            r if isinstance(r, AliasRule) else AliasRule(r["src"], r["dst"], float(r.get("weight", 0.9)), r.get("slot", "FINISH"))
            for r in rules
        ]
        return detect_alias_cycles(parsed)

    def load_edition_lattice(
        self,
        edition_id: str,
        config_hash: str,
        rules: Sequence[AliasRule | dict[str, Any]],
    ) -> bool:
        """Compile and cache an acyclic rewrite lattice keyed by (edition_id, config_hash)."""
        key = (edition_id, config_hash)
        if key in self._compiled_cache:
            self._active_key = key
            return True
        parsed = [
            r if isinstance(r, AliasRule) else AliasRule(r["src"], r["dst"], float(r.get("weight", 0.9)), r.get("slot", "FINISH"))
            for r in rules
        ]
        compiled = compile_acyclic_lattice(parsed)
        self._compiled_cache[key] = compiled
        self._active_key = key
        return False

    def invalidate_cache(self, edition_id: str | None = None, config_hash: str | None = None, reason: str = "rollout_update") -> int:
        """Evict cached lattices upon rollout/rollback/config change."""
        before = len(self._compiled_cache)
        if edition_id is None and config_hash is None:
            self._compiled_cache.clear()
            self._active_key = None
        else:
            to_drop = [
                k for k in self._compiled_cache
                if (edition_id is None or k[0] == edition_id) and (config_hash is None or k[1] != config_hash)
            ]
            for k in to_drop:
                del self._compiled_cache[k]
            if self._active_key and self._active_key not in self._compiled_cache:
                self._active_key = None
        evicted = before - len(self._compiled_cache)
        self._invalidation_log.append(
            {"edition_id": edition_id or "*", "config_hash": config_hash or "*", "reason": reason, "evicted": str(evicted)}
        )
        return evicted

    def decode(
        self,
        edition_id: str,
        config_hash: str,
        query_terms: Sequence[tuple[str, str, str]],
        rules: Sequence[AliasRule | dict[str, Any]] | None = None,
        expected_active_hash: str | None = None,
    ) -> LatticeDecodeResult:
        """Decode rewrite hypotheses; rejects stale config hashes if active key mismatches."""
        if expected_active_hash is not None and expected_active_hash != config_hash:
            raise StaleLatticeCacheError(
                f"STALE_CACHE_REJECTED: caller expected {expected_active_hash}, got {config_hash}"
            )
        key = (edition_id, config_hash)
        cache_hit = key in self._compiled_cache
        if not cache_hit:
            if rules is None:
                raise StaleLatticeCacheError(f"LATTICE_CACHE_MISS_NO_RULES: {edition_id}@{config_hash[:12]}")
            self.load_edition_lattice(edition_id, config_hash, rules)
        compiled = self._compiled_cache[key]
        hyps = decode_rewrite_beam(
            query_terms=query_terms,
            compiled_lattice=compiled,
            beam_width=self.beam_width,
            length_alpha=self.length_alpha,
            max_ngram_repeat=self.max_ngram_repeat,
        )
        diag = ("CACHE_HIT",) if cache_hit else ("CACHE_REBUILT",)
        return LatticeDecodeResult(
            edition_id=edition_id,
            config_hash=config_hash,
            best_hypothesis=hyps[0],
            beam_candidates=tuple(hyps),
            cache_hit=cache_hit,
            diagnostics=diag,
        )

    @property
    def invalidation_history(self) -> list[dict[str, str]]:
        return list(self._invalidation_log)


__all__ = [
    "AliasCycleError",
    "AliasRule",
    "CycleReport",
    "LatticeDecodeResult",
    "RewriteHypothesis",
    "StaleLatticeCacheError",
    "TileAliasLatticeService",
    "is_valid_bio_sequence",
]
