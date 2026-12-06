"""Public service facade for glaze dialect parsing and offset verification."""

from __future__ import annotations

from typing import Any

from ceramic_tile_query.glaze_dialect_parser.contracts import DialectToken, ParsedGlazeQuery
from ceramic_tile_query.glaze_dialect_parser.dialect_scanner import build_nfkc_alignment, scan_glaze_query


class GlazeDialectParserService:
    """Service wrapper exposing offset-preserving ceramic query scanning."""

    def parse_query(
        self,
        raw_query: str,
        query_id: str = "Q-ADHOC",
        zone_hint: str | None = None,
    ) -> ParsedGlazeQuery:
        """Parse raw foreman query into offset-verified dialect and physical tokens."""
        if not isinstance(raw_query, str) or not raw_query.strip():
            return ParsedGlazeQuery(
                query_id=query_id,
                raw_query=raw_query or "",
                normalized_query="",
                tokens=(),
                extracted_absorption_pct=None,
                extracted_absorption_comparator=None,
                extracted_absorption_band=None,
                extracted_din_grade=None,
                extracted_barefoot_grade=None,
                extracted_ptv=None,
                extracted_ramp_angle=None,
                inferred_zone=zone_hint or "UNKNOWN",
                offset_verified=True,
                diagnostics=("EMPTY_QUERY",),
            )
        return scan_glaze_query(query_id=query_id, raw_query=raw_query, zone_override=zone_hint)

    def verify_raw_offsets(self, parsed: ParsedGlazeQuery) -> dict[str, Any]:
        """Verify every extracted token's slice matches raw_query[raw_start:raw_end]."""
        mismatches = [
            {
                "token_id": tok.token_id,
                "expected": tok.raw_slice,
                "actual": parsed.raw_query[tok.raw_start:tok.raw_end],
                "span": [tok.raw_start, tok.raw_end],
            }
            for tok in parsed.tokens
            if parsed.raw_query[tok.raw_start:tok.raw_end] != tok.raw_slice
        ]
        norm_text, spans = build_nfkc_alignment(parsed.raw_query)
        return {
            "query_id": parsed.query_id,
            "token_count": len(parsed.tokens),
            "normalized_length": len(norm_text),
            "alignment_span_count": len(spans),
            "verified": len(mismatches) == 0,
            "mismatches": mismatches,
        }


__all__ = ["DialectToken", "GlazeDialectParserService", "ParsedGlazeQuery"]
