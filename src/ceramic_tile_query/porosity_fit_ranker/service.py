"""Public service facade for calibrated porosity/slip ranking and edition-keyed catalog caching."""

from __future__ import annotations

from typing import Any, Sequence

from ceramic_tile_query.porosity_fit_ranker.absorption_scorer import (
    expected_calibration_error,
    fit_temperature_nll,
    helmholtz_free_energy,
    rank_porosity_candidates,
    stable_logsumexp,
    temperature_scaled_softmax,
)
from ceramic_tile_query.porosity_fit_ranker.contracts import (
    CeramicSkuProfile,
    PorosityQueryTarget,
    PorosityRankResult,
    RankedSkuCandidate,
)


class PorosityFitRankerService:
    """Ranks tile SKUs with temperature-calibrated probabilities and OOD rejection."""

    def __init__(self, default_temperature: float = 1.48, ood_energy_threshold: float = -1.35) -> None:
        self.default_temperature = default_temperature
        self.ood_energy_threshold = ood_energy_threshold
        self._catalog_cache: dict[tuple[str, str], tuple[CeramicSkuProfile, ...]] = {}
        self._invalidation_log: list[dict[str, str]] = []

    def _to_profiles(self, raw_catalog: Sequence[CeramicSkuProfile | dict[str, Any]]) -> tuple[CeramicSkuProfile, ...]:
        items: list[CeramicSkuProfile] = []
        for entry in raw_catalog:
            if isinstance(entry, CeramicSkuProfile):
                items.append(entry)
            else:
                items.append(
                    CeramicSkuProfile(
                        sku_id=entry["sku_id"],
                        name=entry["name"],
                        body_type=entry["body_type"],
                        glaze_finish=entry["glaze_finish"],
                        water_absorption_pct=float(entry["water_absorption_pct"]),
                        din_51130=entry["din_51130"],
                        barefoot_class=entry.get("barefoot_class", "NONE"),
                        ptv_wet=float(entry.get("ptv_wet", 20.0)),
                        breaking_strength_n=float(entry.get("breaking_strength_n", 1800.0)),
                        suitable_zones=tuple(entry.get("suitable_zones") or ()),
                        dialect_tags=tuple(entry.get("dialect_tags") or ()),
                    )
                )
        return tuple(items)

    def load_catalog(
        self,
        edition_id: str,
        config_hash: str,
        catalog: Sequence[CeramicSkuProfile | dict[str, Any]],
    ) -> bool:
        """Cache SKU catalog under (edition_id, config_hash)."""
        key = (edition_id, config_hash)
        if key in self._catalog_cache:
            return True
        self._catalog_cache[key] = self._to_profiles(catalog)
        return False

    def invalidate_cache(self, edition_id: str | None = None, config_hash: str | None = None, reason: str = "rollout_update") -> int:
        """Evict cached SKU scoring tables on edition rollout/rollback."""
        before = len(self._catalog_cache)
        if edition_id is None and config_hash is None:
            self._catalog_cache.clear()
        else:
            drop_keys = [
                k for k in self._catalog_cache
                if (edition_id is None or k[0] == edition_id) and (config_hash is None or k[1] != config_hash)
            ]
            for k in drop_keys:
                del self._catalog_cache[k]
        evicted = before - len(self._catalog_cache)
        self._invalidation_log.append(
            {"edition_id": edition_id or "*", "config_hash": config_hash or "*", "reason": reason, "evicted": str(evicted)}
        )
        return evicted

    def rank(
        self,
        target: PorosityQueryTarget,
        edition_id: str,
        config_hash: str,
        catalog: Sequence[CeramicSkuProfile | dict[str, Any]] | None = None,
        temperature: float | None = None,
        ood_energy_threshold: float | None = None,
        top_k: int = 5,
    ) -> PorosityRankResult:
        """Rank SKU candidates for normalized target with calibrated probabilities and OOD gating."""
        key = (edition_id, config_hash)
        if key not in self._catalog_cache:
            if catalog is None:
                raise KeyError(f"RANKER_CATALOG_CACHE_MISS: {edition_id}@{config_hash[:12]}")
            self.load_catalog(edition_id, config_hash, catalog)
        profiles = self._catalog_cache[key]
        return rank_porosity_candidates(
            target=target,
            catalog=profiles,
            edition_id=edition_id,
            config_hash=config_hash,
            temperature=temperature if temperature is not None else self.default_temperature,
            ood_energy_threshold=ood_energy_threshold if ood_energy_threshold is not None else self.ood_energy_threshold,
            top_k=top_k,
        )

    @property
    def invalidation_history(self) -> list[dict[str, str]]:
        return list(self._invalidation_log)


__all__ = [
    "CeramicSkuProfile",
    "PorosityFitRankerService",
    "PorosityQueryTarget",
    "PorosityRankResult",
    "RankedSkuCandidate",
    "expected_calibration_error",
    "fit_temperature_nll",
    "helmholtz_free_energy",
    "stable_logsumexp",
    "temperature_scaled_softmax",
]
