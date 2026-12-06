"""Half-open effective-window overlap validator and wet-zone low-slip ban evaluator."""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Any, Sequence

from ceramic_tile_query.wetzone_ban_guard.contracts import (
    PolicyWindowOverlapError,
    WetZoneBanOrder,
    WetZoneCandidateSpec,
    WetZonePolicy,
)

DIN_ORDER: dict[str, int] = {
    "UNRATED_SLIP": 0,
    "R9": 1,
    "R10": 2,
    "R11": 3,
    "R12": 4,
    "R13": 5,
}
BAREFOOT_ORDER: dict[str, int] = {"NONE": 0, "A": 1, "B": 2, "C": 3}
BAND_UPPER_PCT: dict[str, float] = {
    "BIa": 0.5,
    "BIb": 3.0,
    "BIIa": 6.0,
    "BIIb": 10.0,
    "BIII": 20.0,
}


def _parse_iso_date(raw: str) -> date:
    return date.fromisoformat(raw.strip())


def detect_policy_window_overlaps(policies: Sequence[WetZonePolicy]) -> list[dict[str, Any]]:
    """Detect overlapping half-open [effective_from, effective_to) policy intervals per zone.

    Adjacent windows where p1.effective_to == p2.effective_from are non-overlapping.
    """
    by_zone: dict[str, list[WetZonePolicy]] = {}
    for pol in policies:
        start_d = _parse_iso_date(pol.effective_from)
        end_d = _parse_iso_date(pol.effective_to)
        if end_d <= start_d:
            raise ValueError(f"Invalid half-open window [{pol.effective_from}, {pol.effective_to}) for {pol.policy_id}")
        by_zone.setdefault(pol.zone, []).append(pol)

    overlaps: list[dict[str, Any]] = []
    for zone, zone_policies in sorted(by_zone.items()):
        ordered = sorted(zone_policies, key=lambda p: (p.effective_from, p.effective_to, p.policy_id))
        for i in range(len(ordered)):
            p1 = ordered[i]
            s1, e1 = _parse_iso_date(p1.effective_from), _parse_iso_date(p1.effective_to)
            for j in range(i + 1, len(ordered)):
                p2 = ordered[j]
                s2, e2 = _parse_iso_date(p2.effective_from), _parse_iso_date(p2.effective_to)
                # Half-open intersection [max(s1, s2), min(e1, e2)) is non-empty iff max(s1, s2) < min(e1, e2)
                overlap_start = max(s1, s2)
                overlap_end = min(e1, e2)
                if overlap_start < overlap_end:
                    overlaps.append(
                        {
                            "zone": zone,
                            "policy_a": p1.policy_id,
                            "policy_b": p2.policy_id,
                            "overlap_window": [overlap_start.isoformat(), overlap_end.isoformat()],
                        }
                    )
    return overlaps


def compile_policy_index(
    policies: Sequence[WetZonePolicy],
    strict_windows: bool = True,
) -> tuple[dict[str, list[WetZonePolicy]], tuple[str, ...]]:
    """Compile zone policy table with optional strict half-open overlap rejection."""
    overlaps = detect_policy_window_overlaps(policies)
    if overlaps and strict_windows:
        raise PolicyWindowOverlapError(tuple(overlaps))
    warnings = tuple(
        f"RULE_WINDOW_OVERLAP:{ov['zone']}:{ov['policy_a']}<->{ov['policy_b']}@{ov['overlap_window'][0]}..{ov['overlap_window'][1]}"
        for ov in overlaps
    )
    index: dict[str, list[WetZonePolicy]] = {}
    for pol in policies:
        index.setdefault(pol.zone, []).append(pol)
    for zone in index:
        # Deterministic resolution regardless of insertion order
        index[zone].sort(key=lambda p: (-p.priority, p.effective_from, p.policy_id))
    return index, warnings


def select_active_policy(
    policy_index: dict[str, list[WetZonePolicy]],
    zone: str,
    eval_date: str,
) -> WetZonePolicy | None:
    """Select active policy covering eval_date in half-open [effective_from, effective_to)."""
    target_d = _parse_iso_date(eval_date)
    candidates = [
        pol
        for pol in policy_index.get(zone, ())
        if _parse_iso_date(pol.effective_from) <= target_d < _parse_iso_date(pol.effective_to)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (-p.priority, p.effective_from, p.policy_id))
    return candidates[0]


def evaluate_wet_compliance(
    spec: WetZoneCandidateSpec,
    policy_index: dict[str, list[WetZonePolicy]],
    overlap_warnings: tuple[str, ...],
    edition_id: str,
    config_hash: str,
) -> WetZoneBanOrder:
    """Evaluate wet-zone slip and porosity compliance, issuing 湿区低防滑禁代单 on violation."""
    policy = select_active_policy(policy_index, spec.zone, spec.eval_date)
    if policy is None:
        return WetZoneBanOrder(
            allowed=True,
            ban_order_id=None,
            ban_title="干区/无湿区禁代限制放行",
            zone=spec.zone,
            applied_policy_id=None,
            violated_clauses=(),
            required_min_din=None,
            required_min_barefoot=None,
            required_max_absorption_pct=None,
            edition_id=edition_id,
            config_hash=config_hash,
            overlap_warnings=overlap_warnings,
        )

    violations: list[str] = []
    cand_din_rank = DIN_ORDER.get(spec.din_grade.upper(), 0)
    req_din_rank = DIN_ORDER.get(policy.min_din_grade.upper(), 0)
    if cand_din_rank < req_din_rank:
        violations.append(
            f"LOW_SLIP_RATING_BANNED(candidate={spec.din_grade},required>={policy.min_din_grade})"
        )

    cand_bf_rank = BAREFOOT_ORDER.get(spec.barefoot_grade.upper(), 0)
    req_bf_rank = BAREFOOT_ORDER.get(policy.min_barefoot.upper(), 0)
    if req_bf_rank > 0 and cand_bf_rank < req_bf_rank:
        violations.append(
            f"BAREFOOT_SLIP_BANNED(candidate={spec.barefoot_grade},required>={policy.min_barefoot})"
        )

    effective_pct = spec.absorption_pct
    if effective_pct is None and spec.iso_absorption_band in BAND_UPPER_PCT:
        effective_pct = BAND_UPPER_PCT[spec.iso_absorption_band]

    if effective_pct is not None:
        if Decimal(str(effective_pct)) > Decimal(str(policy.max_absorption_pct)):
            violations.append(
                f"HIGH_POROSITY_BANNED(candidate={effective_pct}%,max<={policy.max_absorption_pct}%)"
            )
    elif spec.iso_absorption_band == "UNKNOWN":
        violations.append("UNSPECIFIED_ABSORPTION_IN_WETZONE")

    if violations:
        digest = hashlib.sha256(
            f"{spec.query_id}:{spec.zone}:{policy.policy_id}:{edition_id}:{config_hash}".encode("utf-8")
        ).hexdigest()[:10].upper()
        return WetZoneBanOrder(
            allowed=False,
            ban_order_id=f"BAN-{digest}",
            ban_title="湿区低防滑禁代单",
            zone=spec.zone,
            applied_policy_id=policy.policy_id,
            violated_clauses=tuple(violations),
            required_min_din=policy.min_din_grade,
            required_min_barefoot=policy.min_barefoot,
            required_max_absorption_pct=policy.max_absorption_pct,
            edition_id=edition_id,
            config_hash=config_hash,
            overlap_warnings=overlap_warnings,
        )

    return WetZoneBanOrder(
        allowed=True,
        ban_order_id=None,
        ban_title="湿区防滑与吸水率合规通过",
        zone=spec.zone,
        applied_policy_id=policy.policy_id,
        violated_clauses=(),
        required_min_din=policy.min_din_grade,
        required_min_barefoot=policy.min_barefoot,
        required_max_absorption_pct=policy.max_absorption_pct,
        edition_id=edition_id,
        config_hash=config_hash,
        overlap_warnings=overlap_warnings,
    )
