"""DIN 51130 / DIN 51097 / BS 7976 PTV and ISO 10545-3 exact boundary mapping."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from ceramic_tile_query.slip_rating_norm.contracts import SlipAbsorptionProfile, SlipNormalizationInput

DIN_RANK_MAP: dict[str, int] = {
    "UNRATED_SLIP": 0,
    "R9": 1,
    "R10": 2,
    "R11": 3,
    "R12": 4,
    "R13": 5,
}
RANK_TO_DIN: dict[int, str] = {v: k for k, v in DIN_RANK_MAP.items()}

DIN_PTV_FLOOR: dict[str, float] = {
    "UNRATED_SLIP": 12.0,
    "R9": 18.0,
    "R10": 25.0,
    "R11": 36.0,
    "R12": 45.0,
    "R13": 55.0,
}

BAREFOOT_RANK_MAP: dict[str, int] = {"NONE": 0, "A": 1, "B": 2, "C": 3}
RANK_TO_BAREFOOT: dict[int, str] = {v: k for k, v in BAREFOOT_RANK_MAP.items()}

ISO_BAND_LABELS: dict[str, str] = {
    "BIa": "E<=0.5%",
    "BIb": "0.5%<E<=3.0%",
    "BIIa": "3.0%<E<=6.0%",
    "BIIb": "6.0%<E<=10.0%",
    "BIII": "E>10.0%",
    "UNKNOWN": "E=UNSPECIFIED",
}

ISO_BAND_UPPER_PCT: dict[str, float] = {
    "BIa": 0.5,
    "BIb": 3.0,
    "BIIa": 6.0,
    "BIIb": 10.0,
    "BIII": 20.0,
}


def map_ramp_angle_to_din(angle_deg: float) -> str:
    """Map DIN 51130 oil-wet ramp angle [start, end) to R9..R13."""
    if angle_deg < 6.0:
        return "UNRATED_SLIP"
    if angle_deg < 10.0:
        return "R9"
    if angle_deg < 19.0:
        return "R10"
    if angle_deg < 27.0:
        return "R11"
    if angle_deg < 35.0:
        return "R12"
    return "R13"


def map_ptv_to_din(ptv: float) -> str:
    """Map BS 7976 wet Pendulum Test Value to conservative DIN 51130 equivalent."""
    if ptv < 15.0:
        return "UNRATED_SLIP"
    if ptv < 24.0:
        return "R9"
    if ptv < 36.0:
        return "R10"
    if ptv < 45.0:
        return "R11"
    if ptv < 55.0:
        return "R12"
    return "R13"


def map_barefoot_to_min_din(barefoot_grade: str) -> str:
    """Map DIN 51097 barefoot grade A/B/C to minimum DIN 51130 equivalent."""
    normalized = barefoot_grade.strip().upper()
    if normalized == "C":
        return "R12"
    if normalized == "B":
        return "R11"
    if normalized == "A":
        return "R10"
    return "UNRATED_SLIP"


def classify_iso_10545_3_absorption(absorption_pct: float) -> str:
    """Classify water absorption percentage E using exact Decimal boundaries.

    Boundaries:
      - BIa:  0.0 <= E <= 0.5
      - BIb:  0.5 <  E <= 3.0
      - BIIa: 3.0 <  E <= 6.0
      - BIIb: 6.0 <  E <= 10.0
      - BIII: E > 10.0
    """
    try:
        dec = Decimal(str(absorption_pct))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid water absorption percentage: {absorption_pct}") from exc
    if dec < Decimal("0"):
        raise ValueError(f"Negative water absorption percentage is invalid: {absorption_pct}")
    if dec <= Decimal("0.5"):
        return "BIa"
    if dec <= Decimal("3.0"):
        return "BIb"
    if dec <= Decimal("6.0"):
        return "BIIa"
    if dec <= Decimal("10.0"):
        return "BIIb"
    return "BIII"


def infer_band_from_dialects(dialect_hints: tuple[str, ...]) -> str | None:
    """Infer ISO 10545-3 band from ceramic body dialects when numeric % is omitted."""
    joined = " ".join(dialect_hints)
    if "EARTHENWARE_BIII" in joined:
        return "BIII"
    if "STONEWARE_BIb" in joined:
        return "BIb"
    if "PORCELAIN_BIa" in joined or "FROST_RESISTANT_BIa" in joined:
        return "BIa"
    if "POLISHED_GLAZE" in joined or "FULL_BODY_MARBLE_GLAZE" in joined:
        return "BIa"
    return None


def infer_slip_from_dialects(dialect_hints: tuple[str, ...]) -> tuple[str | None, str | None]:
    """Infer conservative DIN and barefoot ratings from glaze finish dialects."""
    joined = " ".join(dialect_hints)
    if "SLIP_GUARD_MIN_R13" in joined or "DEEP_PROFILE_GRIT" in joined:
        return "R13", "C"
    if "QUARRY_GRIT_TILE" in joined or "FLAMED_ANTIQUE_GRIP" in joined:
        return "R12", "B"
    if any(k in joined for k in ("LIMESTONE_MATTE_GRIP", "GROOVED_MARBLE_GRIP", "EMBOSSED_GRIP", "GROOVED_GRIP", "SLIP_GUARD_MIN_R11", "MICRO_DRY_GRANULE")):
        return "R11", "B"
    if any(k in joined for k in ("MATTE_GRIP", "MICRO_CEMENT_MATTE", "TERRAZZO_HONED", "SATIN_SOFT", "ANTIQUE_MATTE", "WOOD_EMBOSSED_GRIP")):
        return "R10", "A"
    if any(k in joined for k in ("HIGH_GLOSS_POLISHED", "POLISHED_GLAZE", "EARTHENWARE_BIII")):
        return "R9", "NONE"
    return None, None


def normalize_slip_and_absorption(inp: SlipNormalizationInput) -> SlipAbsorptionProfile:
    """Arbitrate slip and water-absorption metrics conservatively and emit equivalence formula."""
    conflicts: list[str] = []
    slip_candidates: list[tuple[str, str]] = []

    if inp.din_grade:
        g = inp.din_grade.strip().upper()
        if g in DIN_RANK_MAP:
            slip_candidates.append(("explicit_din", g))
        else:
            conflicts.append(f"UNKNOWN_DIN_GRADE:{inp.din_grade}")

    if inp.ptv is not None:
        slip_candidates.append(("ptv_mapped", map_ptv_to_din(inp.ptv)))

    if inp.ramp_angle is not None:
        slip_candidates.append(("ramp_angle_mapped", map_ramp_angle_to_din(inp.ramp_angle)))

    barefoot = inp.barefoot_grade.strip().upper() if inp.barefoot_grade else None
    if barefoot and barefoot in BAREFOOT_RANK_MAP and barefoot != "NONE":
        slip_candidates.append(("barefoot_mapped", map_barefoot_to_min_din(barefoot)))

    dialect_din, dialect_bf = infer_slip_from_dialects(inp.dialect_hints)
    if not slip_candidates and dialect_din:
        slip_candidates.append(("dialect_inferred", dialect_din))

    if slip_candidates:
        ranks = [DIN_RANK_MAP[g] for _, g in slip_candidates]
        min_rank = min(ranks)
        max_rank = max(ranks)
        if max_rank - min_rank >= 1 and len(slip_candidates) > 1:
            detail = ",".join(f"{src}={val}" for src, val in slip_candidates)
            conflicts.append(f"SLIP_SIGNAL_CONFLICT_CONSERVATIVE_MIN({detail})")
        # Conservative safety rule: measured physical PTV / ramp angle caps an inflated text claim
        resolved_din = RANK_TO_DIN[min_rank]
        resolved_rank = min_rank
    else:
        resolved_din = "UNRATED_SLIP"
        resolved_rank = 0

    if barefoot and barefoot in BAREFOOT_RANK_MAP:
        resolved_bf = barefoot
    elif dialect_bf:
        resolved_bf = dialect_bf
    elif resolved_rank >= 4:
        resolved_bf = "C" if resolved_rank >= 5 else "B"
    elif resolved_rank == 3:
        resolved_bf = "B"
    elif resolved_rank == 2:
        resolved_bf = "A"
    else:
        resolved_bf = "NONE"
    resolved_bf_rank = BAREFOOT_RANK_MAP[resolved_bf]

    est_ptv = float(inp.ptv) if inp.ptv is not None else DIN_PTV_FLOOR[resolved_din]

    resolved_band = "UNKNOWN"
    resolved_pct = inp.absorption_pct
    if resolved_pct is not None:
        pct_band = classify_iso_10545_3_absorption(resolved_pct)
        if inp.absorption_band and inp.absorption_band in ISO_BAND_LABELS and inp.absorption_band != pct_band:
            conflicts.append(f"ABSORPTION_BAND_MISMATCH(claimed={inp.absorption_band},measured={pct_band})")
        resolved_band = pct_band
    elif inp.absorption_band and inp.absorption_band in ISO_BAND_LABELS:
        resolved_band = inp.absorption_band
    else:
        inferred_band = infer_band_from_dialects(inp.dialect_hints)
        if inferred_band:
            resolved_band = inferred_band

    bound_expr = ISO_BAND_LABELS.get(resolved_band, "E=UNSPECIFIED")
    equiv_formula = (
        f"ISO_10545_3:{resolved_band}({bound_expr}) "
        f"&& DIN_51130:{resolved_din}(PTV>={int(round(DIN_PTV_FLOOR[resolved_din]))}) "
        f"&& DIN_51097:{resolved_bf}"
    )

    return SlipAbsorptionProfile(
        din_grade=resolved_din,
        din_rank=resolved_rank,
        barefoot_grade=resolved_bf,
        barefoot_rank=resolved_bf_rank,
        estimated_ptv=est_ptv,
        iso_absorption_band=resolved_band,
        absorption_pct=resolved_pct,
        absorption_bound_expr=bound_expr,
        equivalence_formula=equiv_formula,
        conflicts=tuple(conflicts),
    )
