"""Data contracts for canary lexicon editions, optimistic locking, and cross-module propagation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class StaleEditionError(RuntimeError):
    """Raised when an optimistic-locked rollout update supplies a stale version."""

    def __init__(self, edition_id: str, expected_version: int, actual_version: int | None) -> None:
        self.edition_id = edition_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"STALE_VERSION_CONFLICT: edition={edition_id} expected_v={expected_version} actual_v={actual_version}"
        )


@dataclass(frozen=True)
class LexiconEditionRecord:
    """Versioned lexicon edition containing alias rules, wet-zone policies, and calibration params."""

    edition_id: str
    version: int
    status: str
    canary_pct: int
    config_hash: str
    payload: dict[str, Any]
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "version": self.version,
            "status": self.status,
            "canary_pct": self.canary_pct,
            "config_hash": self.config_hash,
            "updated_at": self.updated_at,
            "alias_rule_count": len(self.payload.get("alias_rules", [])),
            "wetzone_policy_count": len(self.payload.get("wetzone_policies", [])),
        }


@dataclass(frozen=True)
class CanaryRouteDecision:
    """Deterministic traffic split outcome selecting baseline vs canary lexicon edition."""

    routing_key: str
    bucket: int
    canary_pct: int
    selected_edition_id: str
    selected_version: int
    config_hash: str
    is_canary: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "routing_key": self.routing_key,
            "bucket": self.bucket,
            "canary_pct": self.canary_pct,
            "selected_edition_id": self.selected_edition_id,
            "selected_version": self.selected_version,
            "config_hash": self.config_hash,
            "is_canary": self.is_canary,
        }


@dataclass(frozen=True)
class RolloutPropagationReceipt:
    """Summary of state change, invalidated downstream caches, and vault audit entry."""

    action: str
    edition_id: str
    version: int
    config_hash: str
    canary_pct: int
    evicted_caches: dict[str, int]
    audit_entry_id: str | None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "edition_id": self.edition_id,
            "version": self.version,
            "config_hash": self.config_hash,
            "canary_pct": self.canary_pct,
            "evicted_caches": dict(self.evicted_caches),
            "audit_entry_id": self.audit_entry_id,
            "diagnostics": list(self.diagnostics),
        }
