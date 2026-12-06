"""Offset-preserving NFKC scanner and ceramic glaze dialect extractor."""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

from ceramic_tile_query.glaze_dialect_parser.contracts import DialectToken, ParsedGlazeQuery

DIALECT_LEXICON: tuple[tuple[str, str, float], ...] = (
    ("通体大理石", "FULL_BODY_MARBLE_GLAZE", 0.96),
    ("金刚大理石", "GROOVED_MARBLE_GRIP", 0.96),
    ("玻化瓷质", "PORCELAIN_BIa", 0.96),
    ("通体瓷质", "PORCELAIN_BIa", 0.95),
    ("玻化砖", "PORCELAIN_BIa", 0.94),
    ("通体砖", "PORCELAIN_BIa", 0.92),
    ("全抛釉", "POLISHED_GLAZE", 0.95),
    ("抛釉砖", "POLISHED_GLAZE", 0.94),
    ("抛晶砖", "POLISHED_GLAZE", 0.92),
    ("微水泥", "MICRO_CEMENT_MATTE", 0.95),
    ("莱姆石", "LIMESTONE_MATTE_GRIP", 0.96),
    ("水磨石", "TERRAZZO_HONED", 0.94),
    ("麻面仿古", "FLAMED_ANTIQUE_GRIP", 0.95),
    ("仿古砖", "ANTIQUE_MATTE", 0.92),
    ("木纹瓷砖", "WOOD_EMBOSSED_GRIP", 0.94),
    ("木纹砖", "WOOD_EMBOSSED_GRIP", 0.93),
    ("红缸砖", "QUARRY_GRIT_TILE", 0.95),
    ("泡水砖", "EARTHENWARE_BIII", 0.97),
    ("内墙砖", "EARTHENWARE_BIII", 0.92),
    ("瓷片", "EARTHENWARE_BIII", 0.94),
    ("全瓷", "PORCELAIN_BIa", 0.95),
    ("半瓷", "STONEWARE_BIb", 0.92),
    ("凹凸止滑面", "EMBOSSED_GRIP", 0.94),
    ("拉槽防滑", "GROOVED_GRIP", 0.95),
    ("陡坡止滑", "DEEP_PROFILE_GRIT", 0.95),
    ("超强防滑", "SLIP_GUARD_MIN_R13", 0.93),
    ("细磨哑光", "HONED_MATTE", 0.91),
    ("干粒哑光", "MICRO_DRY_GRANULE", 0.93),
    ("哑光", "MATTE_GRIP", 0.89),
    ("柔光", "SATIN_SOFT", 0.88),
    ("镜面高光", "HIGH_GLOSS_POLISHED", 0.94),
    ("亮面", "HIGH_GLOSS_POLISHED", 0.91),
    ("素色砖", "PLAIN_MATTE_BODY", 0.86),
    ("抗冻", "FROST_RESISTANT_BIa", 0.89),
    ("抗油", "ANTI_GREASE_SURFACE", 0.89),
    ("止滑", "SLIP_GUARD_MIN_R11", 0.87),
    ("防滑", "SLIP_GUARD", 0.86),
)

ZONE_LEXICON: tuple[tuple[str, str, float], ...] = (
    ("淋浴房地面", "SHOWER_FLOOR", 0.98),
    ("卫生间淋浴区", "SHOWER_FLOOR", 0.98),
    ("卫生间湿区", "SHOWER_FLOOR", 0.96),
    ("浴室地", "SHOWER_FLOOR", 0.94),
    ("泳池溢水区", "POOL_DECK", 0.98),
    ("商厨湿区", "COMMERCIAL_KITCHEN", 0.97),
    ("工业后厨", "COMMERCIAL_KITCHEN", 0.95),
    ("厨房地面", "KITCHEN_WET", 0.94),
    ("楼梯踏步", "STAIR_TREAD", 0.95),
    ("干区地面", "BATHROOM_DRY", 0.93),
    ("客厅通铺", "DRY_LIVING", 0.95),
    ("客厅地砖", "DRY_LIVING", 0.95),
    ("餐厅", "DRY_LIVING", 0.88),
    ("露台", "BALCONY_OPEN", 0.92),
    ("阳台", "BALCONY_OPEN", 0.89),
)

ABSORPTION_RE = re.compile(
    r"(?:吸水率|E)\s*(<=|>=|<|>|≤|≥|=)?\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
ISO_BAND_RE = re.compile(r"(?<![A-Za-z0-9])(BIa|BIb|BIIa|BIIb|BIII)(?![A-Za-z0-9])", re.IGNORECASE)
DIN_GRADE_RE = re.compile(r"(?<![A-Za-z0-9])(R(?:9|10|11|12|13))(?![A-Za-z0-9])", re.IGNORECASE)
BAREFOOT_RE = re.compile(r"(?:赤脚|光脚)\s*([ABC])\s*级?", re.IGNORECASE)
PTV_RE = re.compile(r"(?:摆锤\s*)?PTV\s*[:=]?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
ANGLE_RE = re.compile(r"(?:坡度角?|斜坡角?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*[°度]", re.IGNORECASE)


def build_nfkc_alignment(raw_text: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalize raw text via NFKC while tracking exact [raw_start, raw_end) span per normalized char.

    Combining marks attach to the previous base codepoint span when NFKC composes them,
    and multi-character compatibility expansions (e.g. full-width or ligatures) map back
    to the exact original source codepoint interval.
    """
    norm_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    idx = 0
    total_len = len(raw_text)
    while idx < total_len:
        ch = raw_text[idx]
        # Group base character with following Unicode combining marks so composed NFKC maps accurately
        end = idx + 1
        while end < total_len and unicodedata.combining(raw_text[end]) != 0:
            end += 1
        cluster = raw_text[idx:end]
        nfkc_piece = unicodedata.normalize("NFKC", cluster)
        if not nfkc_piece:
            idx = end
            continue
        for out_ch in nfkc_piece:
            # Replace full-width space / ideographic space / special separators with single ASCII space
            if out_ch in ("\u3000", "\xa0"):
                norm_chars.append(" ")
            else:
                norm_chars.append(out_ch)
            spans.append((idx, end))
        idx = end
    return "".join(norm_chars), spans


def _raw_span_for_norm_slice(spans: Sequence[tuple[int, int]], norm_start: int, norm_end: int) -> tuple[int, int]:
    """Recover tight [raw_start, raw_end) interval covering norm_text[norm_start:norm_end]."""
    if not spans or norm_start >= norm_end:
        return (0, 0)
    clamped_start = max(0, min(norm_start, len(spans) - 1))
    clamped_end = max(clamped_start + 1, min(norm_end, len(spans)))
    raw_start = min(spans[k][0] for k in range(clamped_start, clamped_end))
    raw_end = max(spans[k][1] for k in range(clamped_start, clamped_end))
    return raw_start, raw_end


def _normalize_comparator(symbol: str | None) -> str:
    if symbol in ("<=", "≤"):
        return "<="
    if symbol in (">=", "≥"):
        return ">="
    if symbol in ("<", ">"):
        return symbol
    return "="


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def scan_glaze_query(query_id: str, raw_query: str, zone_override: str | None = None) -> ParsedGlazeQuery:
    """Scan a foreman ceramic query into offset-verified tokens and physical constraints."""
    norm_text, spans = build_nfkc_alignment(raw_query)
    tokens: list[DialectToken] = []
    occupied_norm_ranges: list[tuple[int, int]] = []
    seq = 1

    def add_token(
        category: str,
        canonical_hint: str,
        n_start: int,
        n_end: int,
        confidence: float,
        numeric_value: float | None = None,
        comparator: str | None = None,
    ) -> None:
        nonlocal seq
        r_start, r_end = _raw_span_for_norm_slice(spans, n_start, n_end)
        tokens.append(
            DialectToken(
                token_id=f"{query_id}-T{seq:02d}",
                category=category,
                canonical_hint=canonical_hint,
                normalized_text=norm_text[n_start:n_end],
                raw_slice=raw_query[r_start:r_end],
                raw_start=r_start,
                raw_end=r_end,
                confidence=confidence,
                numeric_value=numeric_value,
                comparator=comparator,
            )
        )
        seq += 1

    extracted_abs_pct: float | None = None
    extracted_abs_cmp: str | None = None
    for match in ABSORPTION_RE.finditer(norm_text):
        cmp_sym = _normalize_comparator(match.group(1))
        val = float(match.group(2))
        if extracted_abs_pct is None:
            extracted_abs_pct = val
            extracted_abs_cmp = cmp_sym
        add_token("ABSORPTION_EXPR", f"E{cmp_sym}{val}%", match.start(), match.end(), 0.98, val, cmp_sym)
        occupied_norm_ranges.append((match.start(), match.end()))

    extracted_abs_band: str | None = None
    for match in ISO_BAND_RE.finditer(norm_text):
        band = match.group(1)
        if extracted_abs_band is None:
            extracted_abs_band = band
        add_token("ISO_BAND", band, match.start(), match.end(), 0.97)
        occupied_norm_ranges.append((match.start(), match.end()))

    extracted_din: str | None = None
    for match in DIN_GRADE_RE.finditer(norm_text):
        grade = match.group(1).upper()
        if extracted_din is None:
            extracted_din = grade
        add_token("SLIP_DIN", grade, match.start(), match.end(), 0.99, float(grade[1:]))
        occupied_norm_ranges.append((match.start(), match.end()))

    extracted_barefoot: str | None = None
    for match in BAREFOOT_RE.finditer(norm_text):
        bf = match.group(1).upper()
        if extracted_barefoot is None:
            extracted_barefoot = bf
        add_token("SLIP_BAREFOOT", f"BAREFOOT_{bf}", match.start(), match.end(), 0.96)
        occupied_norm_ranges.append((match.start(), match.end()))

    extracted_ptv: float | None = None
    for match in PTV_RE.finditer(norm_text):
        ptv_val = float(match.group(1))
        if extracted_ptv is None:
            extracted_ptv = ptv_val
        add_token("SLIP_PTV", f"PTV_{int(round(ptv_val))}", match.start(), match.end(), 0.97, ptv_val)
        occupied_norm_ranges.append((match.start(), match.end()))

    extracted_angle: float | None = None
    for match in ANGLE_RE.finditer(norm_text):
        ang_val = float(match.group(1))
        if extracted_angle is None:
            extracted_angle = ang_val
        add_token("SLIP_ANGLE", f"ANGLE_{ang_val:.1f}", match.start(), match.end(), 0.95, ang_val)
        occupied_norm_ranges.append((match.start(), match.end()))

    inferred_zone = zone_override or "UNKNOWN"
    for phrase, zone_code, conf in sorted(ZONE_LEXICON, key=lambda x: len(x[0]), reverse=True):
        start_pos = 0
        while True:
            pos = norm_text.find(phrase, start_pos)
            if pos < 0:
                break
            span_rng = (pos, pos + len(phrase))
            if not any(_overlaps(span_rng, occ) for occ in occupied_norm_ranges):
                add_token("ZONE_HINT", zone_code, span_rng[0], span_rng[1], conf)
                occupied_norm_ranges.append(span_rng)
                if inferred_zone == "UNKNOWN":
                    inferred_zone = zone_code
            start_pos = pos + len(phrase)

    for phrase, canonical, conf in sorted(DIALECT_LEXICON, key=lambda x: len(x[0]), reverse=True):
        start_pos = 0
        while True:
            pos = norm_text.find(phrase, start_pos)
            if pos < 0:
                break
            span_rng = (pos, pos + len(phrase))
            if not any(_overlaps(span_rng, occ) for occ in occupied_norm_ranges):
                add_token("DIALECT_TERM", canonical, span_rng[0], span_rng[1], conf)
                occupied_norm_ranges.append(span_rng)
            start_pos = pos + len(phrase)

    tokens.sort(key=lambda t: (t.raw_start, t.raw_end))
    offset_ok = all(raw_query[t.raw_start:t.raw_end] == t.raw_slice for t in tokens)
    diagnostics: list[str] = []
    if not tokens:
        diagnostics.append("NO_CERAMIC_TOKENS_DETECTED")
    if norm_text != raw_query:
        diagnostics.append("NFKC_NORMALIZED_WITH_RAW_OFFSETS")
    if not offset_ok:
        diagnostics.append("OFFSET_MISMATCH_DETECTED")

    return ParsedGlazeQuery(
        query_id=query_id,
        raw_query=raw_query,
        normalized_query=norm_text,
        tokens=tuple(tokens),
        extracted_absorption_pct=extracted_abs_pct,
        extracted_absorption_comparator=extracted_abs_cmp,
        extracted_absorption_band=extracted_abs_band,
        extracted_din_grade=extracted_din,
        extracted_barefoot_grade=extracted_barefoot,
        extracted_ptv=extracted_ptv,
        extracted_ramp_angle=extracted_angle,
        inferred_zone=inferred_zone,
        offset_verified=offset_ok,
        diagnostics=tuple(diagnostics),
    )
