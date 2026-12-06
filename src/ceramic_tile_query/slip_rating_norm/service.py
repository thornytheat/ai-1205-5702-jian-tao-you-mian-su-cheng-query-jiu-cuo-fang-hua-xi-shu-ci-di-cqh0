"""Public service facade for slip rating and water absorption normalization."""

from __future__ import annotations

from typing import Any

from ceramic_tile_query.slip_rating_norm.contracts import SlipAbsorptionProfile, SlipNormalizationInput
from ceramic_tile_query.slip_rating_norm.pendulum_mapper import (
    DIN_RANK_MAP,
    ISO_BAND_UPPER_PCT,
    classify_iso_10545_3_absorption,
    map_ptv_to_din,
    map_ramp_angle_to_din,
    normalize_slip_and_absorption,
)


class SlipRatingNormService:
    """Service wrapper for DIN 51130 / BS 7976 / ISO 10545-3 normalization."""

    def normalize(self, req: SlipNormalizationInput) -> SlipAbsorptionProfile:
        """Compute conservative normalized slip & absorption equivalence specification."""
        return normalize_slip_and_absorption(req)

    def normalize_from_dict(self, payload: dict[str, Any]) -> SlipAbsorptionProfile:
        """Normalize directly from JSON-like payload dictionary."""
        req = SlipNormalizationInput(
            din_grade=payload.get("din_grade"),
            barefoot_grade=payload.get("barefoot_grade"),
            ptv=float(payload["ptv"]) if payload.get("ptv") is not None else None,
            ramp_angle=float(payload["ramp_angle"]) if payload.get("ramp_angle") is not None else None,
            absorption_pct=float(payload["absorption_pct"]) if payload.get("absorption_pct") is not None else None,
            absorption_band=payload.get("absorption_band"),
            dialect_hints=tuple(payload.get("dialect_hints") or ()),
        )
        return self.normalize(req)

    def classify_absorption(self, absorption_pct: float) -> str:
        """Return ISO 10545-3 absorption band for numeric percentage."""
        return classify_iso_10545_3_absorption(absorption_pct)

    def compare_din_grades(self, candidate_grade: str, required_grade: str) -> bool:
        """Return True iff candidate DIN grade meets or exceeds required grade."""
        cand = DIN_RANK_MAP.get(candidate_grade.upper(), 0)
        req = DIN_RANK_MAP.get(required_grade.upper(), 0)
        return cand >= req

    def max_pct_for_band(self, band: str) -> float:
        """Return upper water-absorption percentage bound for an ISO 10545-3 band."""
        return ISO_BAND_UPPER_PCT.get(band, 100.0)


__all__ = [
    "SlipAbsorptionProfile",
    "SlipNormalizationInput",
    "SlipRatingNormService",
    "classify_iso_10545_3_absorption",
    "map_ptv_to_din",
    "map_ramp_angle_to_din",
]
