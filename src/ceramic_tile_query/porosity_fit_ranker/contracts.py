"""Data contracts for temperature-calibrated tile porosity/slip ranking and OOD energy rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CeramicSkuProfile:
    """Catalog SKU physical and dialect attributes used for porosity-fit scoring."""

    sku_id: str
    name: str
    body_type: str
    glaze_finish: str
    water_absorption_pct: float
    din_51130: str
    barefoot_class: str
    ptv_wet: float
    breaking_strength_n: float
    suitable_zones: tuple[str, ...]
    dialect_tags: tuple[str, ...]


@dataclass(frozen=True)
class PorosityQueryTarget:
    """Target physical and lexical profile extracted from normalized foreman query."""

    query_id: str
    zone: str
    required_din_rank: int
    required_barefoot_rank: int
    target_absorption_pct: float | None
    canonical_tokens: tuple[str, ...]
    raw_terms: tuple[str, ...]
    has_ceramic_signal: bool


@dataclass(frozen=True)
class RankedSkuCandidate:
    """Single scored tile SKU with calibrated probability and safety margin breakdown."""

    sku_id: str
    name: str
    raw_logit: float
    calibrated_prob: float
    din_51130: str
    water_absorption_pct: float
    ptv_wet: float
    zone_compatible: bool
    feature_breakdown: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "din_51130": self.din_51130,
            "water_absorption_pct": self.water_absorption_pct,
            "ptv_wet": self.ptv_wet,
            "zone_compatible": self.zone_compatible,
            "feature_breakdown": {k: round(v, 4) for k, v in self.feature_breakdown.items()},
        }


@dataclass(frozen=True)
class PorosityRankResult:
    """Calibrated ranking result with free-energy OOD rejection decision."""

    query_id: str
    edition_id: str
    config_hash: str
    temperature: float
    free_energy: float
    ood_energy_threshold: float
    ood_rejected: bool
    abstained: bool
    rejection_reason: str | None
    top_confidence: float
    candidates: tuple[RankedSkuCandidate, ...]
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "temperature": round(self.temperature, 4),
            "free_energy": round(self.free_energy, 6),
            "ood_energy_threshold": round(self.ood_energy_threshold, 4),
            "ood_rejected": self.ood_rejected,
            "abstained": self.abstained,
            "rejection_reason": self.rejection_reason,
            "top_confidence": round(self.top_confidence, 6),
            "candidates": [c.to_dict() for c in self.candidates],
            "diagnostics": list(self.diagnostics),
        }
