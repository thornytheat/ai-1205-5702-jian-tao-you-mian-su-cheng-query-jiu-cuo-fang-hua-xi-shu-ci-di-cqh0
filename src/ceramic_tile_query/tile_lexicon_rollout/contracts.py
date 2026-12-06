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


class HotfixValidationError(ValueError):
    """Raised when a hotfix patch fails alias-cycle or wet-zone window verification.

    Verification failures never mutate the published edition: the original version
    and its traffic allocation remain in force.
    """

    def __init__(self, reason_code: str, detail: str, conflicts: tuple[dict[str, Any], ...] = ()) -> None:
        self.reason_code = reason_code
        self.conflicts = conflicts
        super().__init__(f"{reason_code}: {detail}")


class HotfixGateError(RuntimeError):
    """Raised when a traffic adjustment cannot take effect because of hotfix gating state."""

    def __init__(self, reason_code: str, detail: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {detail}")


class RuleVersionDriftError(RuntimeError):
    """Raised when concurrent hotfix activity makes pipeline stages observe different rule versions."""

    def __init__(self, expected_hash: str, observed: dict[str, str]) -> None:
        self.expected_hash = expected_hash
        self.observed = dict(observed)
        super().__init__(
            f"RULE_VERSION_DRIFT: expected {expected_hash[:12]}, observed "
            + ", ".join(f"{stage}={h[:12]}" for stage, h in observed.items())
        )


# Hotfix patch lifecycle states.
HOTFIX_PENDING = "PENDING_VERIFICATION"
HOTFIX_VERIFIED = "VERIFIED"
HOTFIX_REJECTED = "REJECTED"
HOTFIX_PUBLISHED = "PUBLISHED"
HOTFIX_SUPERSEDED = "SUPERSEDED"
VALID_HOTFIX_STATES = frozenset(
    {HOTFIX_PENDING, HOTFIX_VERIFIED, HOTFIX_REJECTED, HOTFIX_PUBLISHED, HOTFIX_SUPERSEDED}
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
    traffic_generation: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "routing_key": self.routing_key,
            "bucket": self.bucket,
            "canary_pct": self.canary_pct,
            "selected_edition_id": self.selected_edition_id,
            "selected_version": self.selected_version,
            "config_hash": self.config_hash,
            "is_canary": self.is_canary,
            "traffic_generation": self.traffic_generation,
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


@dataclass(frozen=True)
class HotfixPatchRecord:
    """A rule hotfix candidate held separately from the published edition until verified and published."""

    patch_id: str
    edition_id: str
    state: str
    payload_patch: dict[str, Any]
    base_version: int
    base_config_hash: str
    verification_errors: tuple[dict[str, Any], ...]
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "patch_id": self.patch_id,
            "edition_id": self.edition_id,
            "state": self.state,
            "payload_patch": dict(self.payload_patch),
            "base_version": self.base_version,
            "base_config_hash": self.base_config_hash,
            "verification_errors": [dict(item) for item in self.verification_errors],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class HotfixPublishReceipt:
    """Receipt for a hotfix publication, stating the effective version and exact traffic ownership."""

    action: str
    patch_id: str
    edition_id: str
    published_version: int
    config_hash: str
    canary_pct: int
    traffic_assignment: dict[str, Any]
    evicted_caches: dict[str, int]
    audit_entry_id: str | None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "patch_id": self.patch_id,
            "edition_id": self.edition_id,
            "published_version": self.published_version,
            "version": self.published_version,
            "config_hash": self.config_hash,
            "canary_pct": self.canary_pct,
            "traffic_assignment": dict(self.traffic_assignment),
            "evicted_caches": dict(self.evicted_caches),
            "audit_entry_id": self.audit_entry_id,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class TrafficAdjustmentDecision:
    """Gate decision for a scheduled traffic adjustment while a hotfix is still being verified.

    ``effective`` is False when an unverified (pending/rejected) hotfix blocks the
    adjustment; the live edition, version, and traffic split then stay untouched.
    """

    requested_canary_pct: int
    effective: bool
    reason_code: str
    reason: str
    blocking_patch_id: str | None
    blocking_state: str | None
    applied_canary_pct: int
    effective_edition_id: str
    effective_version: int
    config_hash: str
    traffic_assignment: dict[str, Any]
    receipt: RolloutPropagationReceipt | None
    audit_entry_id: str | None = None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_canary_pct": self.requested_canary_pct,
            "effective": self.effective,
            "reason_code": reason_code_for(self),
            "reason": self.reason,
            "blocking_patch_id": self.blocking_patch_id,
            "blocking_state": self.blocking_state,
            "applied_canary_pct": self.applied_canary_pct,
            "effective_edition_id": self.effective_edition_id,
            "effective_version": self.effective_version,
            "config_hash": self.config_hash,
            "traffic_assignment": dict(self.traffic_assignment),
            "receipt": self.receipt.to_dict() if self.receipt is not None else None,
            "audit_entry_id": self.audit_entry_id,
            "diagnostics": list(self.diagnostics),
        }


def reason_code_for(decision: "TrafficAdjustmentDecision") -> str:
    """Expose the machine-readable gate reason code on serializable decisions."""
    return decision.reason_code
