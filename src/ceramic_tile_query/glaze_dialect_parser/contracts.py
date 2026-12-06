"""Data contracts for ceramic glaze dialect scanning and offset-preserving tokenization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DialectToken:
    """Single extracted ceramic query token anchored to exact raw string offsets."""

    token_id: str
    category: str
    canonical_hint: str
    normalized_text: str
    raw_slice: str
    raw_start: int
    raw_end: int
    confidence: float
    numeric_value: float | None = None
    comparator: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "token_id": self.token_id,
            "category": self.category,
            "canonical_hint": self.canonical_hint,
            "normalized_text": self.normalized_text,
            "raw_slice": self.raw_slice,
            "raw_start": self.raw_start,
            "raw_end": self.raw_end,
            "confidence": round(self.confidence, 4),
            "numeric_value": self.numeric_value,
            "comparator": self.comparator,
        }


@dataclass(frozen=True)
class ParsedGlazeQuery:
    """Structured parse output with raw-to-NFKC alignment verification."""

    query_id: str
    raw_query: str
    normalized_query: str
    tokens: tuple[DialectToken, ...]
    extracted_absorption_pct: float | None
    extracted_absorption_comparator: str | None
    extracted_absorption_band: str | None
    extracted_din_grade: str | None
    extracted_barefoot_grade: str | None
    extracted_ptv: float | None
    extracted_ramp_angle: float | None
    inferred_zone: str
    offset_verified: bool
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "extracted_absorption_pct": self.extracted_absorption_pct,
            "extracted_absorption_comparator": self.extracted_absorption_comparator,
            "extracted_absorption_band": self.extracted_absorption_band,
            "extracted_din_grade": self.extracted_din_grade,
            "extracted_barefoot_grade": self.extracted_barefoot_grade,
            "extracted_ptv": self.extracted_ptv,
            "extracted_ramp_angle": self.extracted_ramp_angle,
            "inferred_zone": self.inferred_zone,
            "offset_verified": self.offset_verified,
            "diagnostics": list(self.diagnostics),
        }
