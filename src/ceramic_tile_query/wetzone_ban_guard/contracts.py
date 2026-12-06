"""Data contracts for wet-zone slip/porosity compliance policies and ban orders."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class PolicyWindowOverlapError(ValueError):
    """Raised when wet-zone compliance policies have overlapping half-open effective windows."""

    def __init__(self, overlaps: tuple[dict[str, Any], ...]) -> None:
        self.overlaps = overlaps
        super().__init__(f"WETZONE_POLICY_WINDOW_OVERLAP: {len(overlaps)} conflict(s)")


@dataclass(frozen=True)
class WetZonePolicy:
    """Half-open effective-window compliance policy for a ceramic installation zone."""

    policy_id: str
    zone: str
    min_din_grade: str
    min_barefoot: str
    max_absorption_pct: float
    effective_from: str  # inclusive YYYY-MM-DD
    effective_to: str    # exclusive YYYY-MM-DD
    priority: int = 100

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "zone": self.zone,
            "min_din_grade": self.min_din_grade,
            "min_barefoot": self.min_barefoot,
            "max_absorption_pct": self.max_absorption_pct,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "priority": self.priority,
        }


@dataclass(frozen=True)
class WetZoneCandidateSpec:
    """Normalized physical spec of a requested tile or SKU for wet-zone compliance check."""

    query_id: str
    zone: str
    din_grade: str
    barefoot_grade: str
    absorption_pct: float | None
    iso_absorption_band: str
    eval_date: str = "2026-12-05"
    sku_id: str | None = None


@dataclass(frozen=True)
class WetZoneBanOrder:
    """Structured wet-zone low-slip / high-porosity substitution ban verdict (湿区低防滑禁代单)."""

    allowed: bool
    ban_order_id: str | None
    ban_title: str
    zone: str
    applied_policy_id: str | None
    violated_clauses: tuple[str, ...]
    required_min_din: str | None
    required_min_barefoot: str | None
    required_max_absorption_pct: float | None
    edition_id: str
    config_hash: str
    overlap_warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "ban_order_id": self.ban_order_id,
            "ban_title": self.ban_title,
            "zone": self.zone,
            "applied_policy_id": self.applied_policy_id,
            "violated_clauses": list(self.violated_clauses),
            "required_min_din": self.required_min_din,
            "required_min_barefoot": self.required_min_barefoot,
            "required_max_absorption_pct": self.required_max_absorption_pct,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "overlap_warnings": list(self.overlap_warnings),
        }
