"""Numerically stable logsumexp, temperature scaling calibration, and Helmholtz free-energy OOD guard."""

from __future__ import annotations

import math
from typing import Sequence

from ceramic_tile_query.porosity_fit_ranker.contracts import (
    CeramicSkuProfile,
    PorosityQueryTarget,
    PorosityRankResult,
    RankedSkuCandidate,
)

DIN_RANK_TABLE: dict[str, int] = {
    "UNRATED_SLIP": 0,
    "R9": 1,
    "R10": 2,
    "R11": 3,
    "R12": 4,
    "R13": 5,
}
BAREFOOT_RANK_TABLE: dict[str, int] = {"NONE": 0, "A": 1, "B": 2, "C": 3}


def stable_logsumexp(values: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) with max-shift to prevent overflow/underflow."""
    if not values:
        return float("-inf")
    max_val = max(values)
    if math.isinf(max_val):
        return max_val
    acc = sum(math.exp(v - max_val) for v in values)
    return max_val + math.log(acc)


def temperature_scaled_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute shift-invariant temperature-scaled softmax probabilities."""
    if temperature <= 0.0:
        raise ValueError(f"Temperature must be strictly positive, got {temperature}")
    if not logits:
        return []
    scaled = [x / temperature for x in logits]
    max_s = max(scaled)
    exps = [math.exp(s - max_s) for s in scaled]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [val / denom for val in exps]


def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute E(x) = -T * logsumexp(logits / T) for OOD detection."""
    if not logits:
        return float("inf")
    if temperature <= 0.0:
        raise ValueError(f"Temperature must be strictly positive, got {temperature}")
    scaled = [x / temperature for x in logits]
    return -temperature * stable_logsumexp(scaled)


def expected_calibration_error(
    probs_matrix: Sequence[Sequence[float]],
    labels: Sequence[int],
    num_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error (ECE) over top-1 predicted probabilities."""
    if not probs_matrix or len(probs_matrix) != len(labels):
        return 0.0
    n = len(labels)
    bin_counts = [0] * num_bins
    bin_conf_sums = [0.0] * num_bins
    bin_acc_sums = [0.0] * num_bins
    for probs, label in zip(probs_matrix, labels):
        pred = max(range(len(probs)), key=lambda i: probs[i])
        conf = probs[pred]
        acc = 1.0 if pred == label else 0.0
        b = min(num_bins - 1, max(0, int(conf * num_bins)))
        bin_counts[b] += 1
        bin_conf_sums[b] += conf
        bin_acc_sums[b] += acc
    ece = 0.0
    for b in range(num_bins):
        if bin_counts[b] > 0:
            avg_conf = bin_conf_sums[b] / bin_counts[b]
            avg_acc = bin_acc_sums[b] / bin_counts[b]
            ece += (bin_counts[b] / n) * abs(avg_acc - avg_conf)
    return ece


def fit_temperature_nll(
    logits_matrix: Sequence[Sequence[float]],
    labels: Sequence[int],
    t_min: float = 0.5,
    t_max: float = 5.0,
    steps: int = 90,
) -> float:
    """Fit optimal scalar temperature T minimizing negative log-likelihood on validation logits."""
    if not logits_matrix or len(logits_matrix) != len(labels):
        return 1.0
    best_t = 1.0
    best_nll = float("inf")
    for idx in range(steps + 1):
        t = t_min + (t_max - t_min) * (idx / steps)
        nll = 0.0
        for logits, label in zip(logits_matrix, labels):
            probs = temperature_scaled_softmax(logits, temperature=t)
            nll -= math.log(max(1e-12, probs[label]))
        nll /= len(labels)
        if nll < best_nll:
            best_nll = nll
            best_t = t
    return best_t


def score_sku_against_target(
    sku: CeramicSkuProfile,
    target: PorosityQueryTarget,
) -> tuple[float, bool, dict[str, float]]:
    """Compute multi-factor physical & dialect match logit for one SKU."""
    sku_din_rank = DIN_RANK_TABLE.get(sku.din_51130.upper(), 0)
    sku_bf_rank = BAREFOOT_RANK_TABLE.get(sku.barefoot_class.upper(), 0)

    # 1. Lexical & canonical overlap
    joined_canon = " ".join(target.canonical_tokens).upper()
    lexical_hits = 0.0
    for tag in sku.dialect_tags:
        if any(tag in term or term in tag for term in target.raw_terms):
            lexical_hits += 1.0
    if sku.body_type in joined_canon:
        lexical_hits += 1.2
    if sku.glaze_finish in joined_canon:
        lexical_hits += 1.5
    lexical_score = min(4.2, lexical_hits * 1.15) - (1.8 if not target.has_ceramic_signal else 0.0)

    # 2. Slip rating margin (reward meeting/exceeding required DIN & barefoot, penalize under-spec)
    if target.required_din_rank > 0:
        slip_diff = sku_din_rank - target.required_din_rank
        slip_score = 1.6 + 0.45 * min(slip_diff, 2) if slip_diff >= 0 else -3.5 * abs(slip_diff)
    else:
        slip_score = 0.4 if target.has_ceramic_signal else -1.2

    if target.required_barefoot_rank > 0:
        bf_diff = sku_bf_rank - target.required_barefoot_rank
        slip_score += 0.9 if bf_diff >= 0 else -2.5 * abs(bf_diff)

    # 3. Water absorption fit (ISO 10545-3 proximity & upper-bound safety)
    if target.target_absorption_pct is not None:
        if sku.water_absorption_pct <= target.target_absorption_pct + 0.05:
            porosity_score = 1.8 - 0.25 * abs(target.target_absorption_pct - sku.water_absorption_pct)
        else:
            excess = sku.water_absorption_pct - target.target_absorption_pct
            porosity_score = -2.2 * min(excess, 4.0)
    else:
        porosity_score = 0.5 if sku.water_absorption_pct <= 0.5 else -0.3

    # 4. Zone compatibility
    zone_compatible = target.zone == "UNKNOWN" or target.zone in sku.suitable_zones
    if target.zone == "UNKNOWN":
        zone_score = -0.8 if not target.has_ceramic_signal else 0.1
    elif zone_compatible:
        zone_score = 1.4
    else:
        zone_score = -3.8

    # 5. Breaking strength structural bonus
    strength_score = min(0.6, (sku.breaking_strength_n - 1000.0) / 4000.0)

    total_logit = lexical_score + slip_score + porosity_score + zone_score + strength_score
    breakdown = {
        "lexical": lexical_score,
        "slip": slip_score,
        "porosity": porosity_score,
        "zone": zone_score,
        "strength": strength_score,
    }
    return total_logit, zone_compatible, breakdown


def rank_porosity_candidates(
    target: PorosityQueryTarget,
    catalog: Sequence[CeramicSkuProfile],
    edition_id: str,
    config_hash: str,
    temperature: float = 1.48,
    ood_energy_threshold: float = -1.35,
    top_k: int = 5,
) -> PorosityRankResult:
    """Score catalog SKUs, apply temperature-scaled softmax, and gate OOD via free energy."""
    if not catalog:
        return PorosityRankResult(
            query_id=target.query_id,
            edition_id=edition_id,
            config_hash=config_hash,
            temperature=temperature,
            free_energy=float("inf"),
            ood_energy_threshold=ood_energy_threshold,
            ood_rejected=True,
            abstained=True,
            rejection_reason="EMPTY_CATALOG",
            top_confidence=0.0,
            candidates=(),
            diagnostics=("EMPTY_SKU_CATALOG",),
        )

    scored_rows = []
    for sku in catalog:
        logit, zone_ok, breakdown = score_sku_against_target(sku, target)
        scored_rows.append((sku, logit, zone_ok, breakdown))

    raw_logits = [row[1] for row in scored_rows]
    probs = temperature_scaled_softmax(raw_logits, temperature=temperature)
    energy = helmholtz_free_energy(raw_logits, temperature=temperature)

    ranked: list[RankedSkuCandidate] = []
    for (sku, logit, zone_ok, breakdown), prob in zip(scored_rows, probs):
        ranked.append(
            RankedSkuCandidate(
                sku_id=sku.sku_id,
                name=sku.name,
                raw_logit=logit,
                calibrated_prob=prob,
                din_51130=sku.din_51130,
                water_absorption_pct=sku.water_absorption_pct,
                ptv_wet=sku.ptv_wet,
                zone_compatible=zone_ok,
                feature_breakdown=breakdown,
            )
        )
    ranked.sort(key=lambda c: (-c.calibrated_prob, -c.raw_logit, c.sku_id))

    ood_rejected = False
    rejection_reason: str | None = None
    diagnostics: list[str] = []

    if not target.has_ceramic_signal:
        ood_rejected = True
        rejection_reason = "OOD_NO_CERAMIC_DOMAIN_SIGNAL"
        diagnostics.append("OOD_ZERO_CERAMIC_TOKENS")
    if energy > ood_energy_threshold:
        ood_rejected = True
        rejection_reason = rejection_reason or f"OOD_HIGH_FREE_ENERGY(E={energy:.3f}>{ood_energy_threshold:.3f})"
        diagnostics.append("OOD_ENERGY_EXCEEDED")

    top_conf = ranked[0].calibrated_prob if ranked else 0.0
    if ood_rejected:
        diagnostics.append("ABSTAINED_OOD_PROTECTION")

    return PorosityRankResult(
        query_id=target.query_id,
        edition_id=edition_id,
        config_hash=config_hash,
        temperature=temperature,
        free_energy=energy,
        ood_energy_threshold=ood_energy_threshold,
        ood_rejected=ood_rejected,
        abstained=ood_rejected,
        rejection_reason=rejection_reason,
        top_confidence=top_conf,
        candidates=tuple(ranked[:top_k]),
        diagnostics=tuple(diagnostics),
    )
