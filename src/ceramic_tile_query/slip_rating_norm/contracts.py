"""Data contracts for DIN 51130 slip ratings, BS 7976 PTV, and ISO 10545-3 absorption classes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SlipAbsorptionProfile:
    """Normalized physical slip and water-absorption specification."""

    din_grade: str
    din_rank: int
    barefoot_grade: str
    barefoot_rank: int
    estimated_ptv: float
    iso_absorption_band: str
    absorption_pct: float | None
    absorption_bound_expr: str
    equivalence_formula: str
    conflicts: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "din_grade": self.din_grade,
            "din_rank": self.din_rank,
            "barefoot_grade": self.barefoot_grade,
            "barefoot_rank": self.barefoot_rank,
            "estimated_ptv": round(self.estimated_ptv, 2),
            "iso_absorption_band": self.iso_absorption_band,
            "absorption_pct": self.absorption_pct,
            "absorption_bound_expr": self.absorption_bound_expr,
            "equivalence_formula": self.equivalence_formula,
            "conflicts": list(self.conflicts),
        }


@dataclass(frozen=True)
class SlipNormalizationInput:
    """Input physical hints extracted from a foreman query or SKU spec."""

    din_grade: str | None = None
    barefoot_grade: str | None = None
    ptv: float | None = None
    ramp_angle: float | None = None
    absorption_pct: float | None = None
    absorption_band: str | None = None
    dialect_hints: tuple[str, ...] = ()
