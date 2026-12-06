"""Public service facade for canary lexicon rollout, rule hotfixes, and cross-module propagation."""

from __future__ import annotations

import threading
from typing import Any

from ceramic_tile_query.ceramic_audit_vault.service import CeramicAuditVaultService
from ceramic_tile_query.core import CeramicWalStore
from ceramic_tile_query.porosity_fit_ranker.service import PorosityFitRankerService
from ceramic_tile_query.tile_alias_lattice.service import TileAliasLatticeService
from ceramic_tile_query.tile_lexicon_rollout.canary_store import CanaryEditionStore
from ceramic_tile_query.tile_lexicon_rollout.contracts import (
    HOTFIX_PENDING,
    HOTFIX_PUBLISHED,
    HOTFIX_REJECTED,
    HOTFIX_SUPERSEDED,
    HOTFIX_VERIFIED,
    CanaryRouteDecision,
    HotfixPatchRecord,
    HotfixPublishReceipt,
    HotfixValidationError,
    HotfixGateError,
    LexiconEditionRecord,
    RolloutPropagationReceipt,
    RuleVersionDriftError,
    StaleEditionError,
    TrafficAdjustmentDecision,
)
from ceramic_tile_query.wetzone_ban_guard.service import WetZoneBanGuardService

# Payload keys that carry rule content (alias graph, wet-zone windows, calibration).
_TRAFFIC_KEYS = frozenset({"canary_pct", "status"})


class TileLexiconRolloutService:
    """Coordinates versioned canary rollout, rule hotfixes, optimistic locking, and cache invalidation."""

    def __init__(
        self,
        store: CeramicWalStore,
        lattice_service: TileAliasLatticeService | None = None,
        wetzone_service: WetZoneBanGuardService | None = None,
        ranker_service: PorosityFitRankerService | None = None,
        audit_service: CeramicAuditVaultService | None = None,
    ) -> None:
        self._canary_store = CanaryEditionStore(store)
        self._lattice_service = lattice_service
        self._wetzone_service = wetzone_service
        self._ranker_service = ranker_service
        self._audit_service = audit_service
        # Serializes concurrent hotfix publish / traffic adjustment so all stages observe one rule version.
        self._rollout_lock = threading.RLock()

    # ------------------------------------------------------------- seeding / reads
    def seed_from_dict(self, seed_payload: dict[str, Any]) -> None:
        """Seed baseline and canary editions idempotently."""
        self._canary_store.seed_editions(seed_payload)

    def get_edition(self, edition_id: str) -> LexiconEditionRecord:
        return self._canary_store.get_edition(edition_id)

    def get_rollout_status(self) -> dict[str, Any]:
        """Return rollout pointer plus baseline and canary edition summaries."""
        ptr = self._canary_store.get_pointer()
        baseline = self._canary_store.get_edition(ptr["baseline_edition"]).to_dict()
        canary = self._canary_store.get_edition(ptr["canary_edition"]).to_dict()
        return {"pointer": ptr, "baseline": baseline, "canary": canary}

    def route_query(self, routing_key: str) -> CanaryRouteDecision:
        """Select baseline or canary lexicon edition for a routing key."""
        with self._rollout_lock:
            return self._canary_store.route_for_key(routing_key)

    def route_and_snapshot(self, routing_key: str) -> tuple[CanaryRouteDecision, LexiconEditionRecord]:
        """Atomically resolve routing and the exact edition snapshot every pipeline stage must share.

        A concurrent hotfix publication between routing and edition load would otherwise let
        alias rewrite, wet-zone evaluation, and ledger posting observe different rule versions.
        The lock plus the active-hash cross-check make that drift fail loudly instead.
        """
        with self._rollout_lock:
            route = self._canary_store.route_for_key(routing_key)
            edition = self._canary_store.get_edition(route.selected_edition_id)
            if edition.config_hash != route.config_hash or edition.version != route.selected_version:
                raise RuleVersionDriftError(
                    route.config_hash,
                    {"edition": edition.config_hash},
                )
            return route, edition

    def assert_snapshot_consistency(
        self,
        edition_id: str,
        config_hash: str,
        stage_observations: dict[str, str] | None = None,
    ) -> None:
        """Guard used by pipeline stages to prove routing, rewrite, wet-zone, and ledger share one version."""
        with self._rollout_lock:
            edition = self._canary_store.get_edition(edition_id)
            if edition.config_hash != config_hash:
                raise RuleVersionDriftError(
                    config_hash,
                    {"live_edition": edition.config_hash, **(stage_observations or {})},
                )

    # ------------------------------------------------------------- traffic view
    def _traffic_assignment(self, edition: LexiconEditionRecord | None = None) -> dict[str, Any]:
        ptr = self._canary_store.get_pointer()
        canary_pct = int(ptr["canary_pct"])
        baseline_pct = 100 - canary_pct if ptr["baseline_edition"] != ptr["canary_edition"] else 100
        assignment: dict[str, Any] = {
            "baseline_edition_id": ptr["baseline_edition"],
            "canary_edition_id": ptr["canary_edition"],
            "canary_pct": canary_pct,
            "baseline_pct": baseline_pct,
            "traffic_generation": int(ptr["traffic_generation"]),
            "last_rollback_generation": int(ptr["last_rollback_generation"]),
        }
        if edition is not None:
            assignment["effective_edition_id"] = edition.edition_id
            assignment["effective_version"] = edition.version
            assignment["config_hash"] = edition.config_hash
        return assignment

    def _withdraw_state(self) -> dict[str, Any]:
        """Report whether the current traffic generation is the zero-traffic rollback generation."""
        ptr = self._canary_store.get_pointer()
        gen = int(ptr["traffic_generation"])
        last_rb = int(ptr["last_rollback_generation"])
        return {
            "withdrawn_by_rollback": gen > 0 and gen == last_rb and int(ptr["canary_pct"]) == 0,
            "canary_pct": int(ptr["canary_pct"]),
            "traffic_generation": gen,
            "last_rollback_generation": last_rb,
        }

    # ------------------------------------------------------------- propagation
    def _propagate_state_change(
        self,
        action: str,
        edition: LexiconEditionRecord,
        reason: str,
    ) -> RolloutPropagationReceipt:
        """Invalidate caches in sibling services and record immutable vault entry."""
        evicted: dict[str, int] = {}
        if self._lattice_service is not None:
            evicted["tile_alias_lattice"] = self._lattice_service.invalidate_cache(
                edition_id=edition.edition_id,
                config_hash=edition.config_hash,
                reason=reason,
            )
        if self._wetzone_service is not None:
            evicted["wetzone_ban_guard"] = self._wetzone_service.invalidate_cache(
                edition_id=edition.edition_id,
                config_hash=edition.config_hash,
                reason=reason,
            )
        if self._ranker_service is not None:
            evicted["porosity_fit_ranker"] = self._ranker_service.invalidate_cache(
                edition_id=edition.edition_id,
                config_hash=edition.config_hash,
                reason=reason,
            )

        audit_id: str | None = None
        if self._audit_service is not None:
            entry = self._audit_service.record_rollout_event(
                edition_id=edition.edition_id,
                config_hash=edition.config_hash,
                action=action,
                payload={
                    "version": edition.version,
                    "canary_pct": edition.canary_pct,
                    "status": edition.status,
                    "evicted_caches": evicted,
                    "reason": reason,
                    "traffic_assignment": self._traffic_assignment(edition),
                },
            )
            audit_id = entry.entry_id

        return RolloutPropagationReceipt(
            action=action,
            edition_id=edition.edition_id,
            version=edition.version,
            config_hash=edition.config_hash,
            canary_pct=edition.canary_pct,
            evicted_caches=evicted,
            audit_entry_id=audit_id,
            diagnostics=("CROSS_MODULE_CACHE_INVALIDATED",),
        )

    # ------------------------------------------------------------- standard updates
    def adjust_canary_or_patch(
        self,
        edition_id: str,
        expected_version: int,
        canary_pct: int | None = None,
        status: str | None = None,
        payload_patch: dict[str, Any] | None = None,
        reason: str = "canary_rollout_update",
    ) -> RolloutPropagationReceipt:
        """Apply optimistic-locked update and propagate (edition_id, config_hash) to sibling caches."""
        with self._rollout_lock:
            # A term-only patch (no traffic keys) must never move the pointer traffic split.
            preserve_traffic = bool(payload_patch) and not any(k in _TRAFFIC_KEYS for k in payload_patch)
            updated = self._canary_store.update_edition_optimistic(
                edition_id=edition_id,
                expected_version=expected_version,
                new_canary_pct=canary_pct,
                new_status=status,
                payload_patch=payload_patch,
                preserve_traffic=preserve_traffic,
            )
            action = (
                "FULL_PROMOTE"
                if (updated.status == "ACTIVE_BASELINE" and updated.canary_pct == 100)
                else "CANARY_UPDATE"
            )
            receipt = self._propagate_state_change(action=action, edition=updated, reason=reason)
            return RolloutPropagationReceipt(
                action=receipt.action,
                edition_id=receipt.edition_id,
                version=receipt.version,
                config_hash=receipt.config_hash,
                canary_pct=self._canary_store.get_pointer()["canary_pct"] if preserve_traffic else receipt.canary_pct,
                evicted_caches=receipt.evicted_caches,
                audit_entry_id=receipt.audit_entry_id,
                diagnostics=receipt.diagnostics
                + (f"TRAFFIC_GENERATION={self._canary_store.get_pointer()['traffic_generation']}",),
            )

    # ------------------------------------------------------------- hotfix verification
    def _build_merged_payload(self, edition: LexiconEditionRecord, payload_patch: dict[str, Any]) -> dict[str, Any]:
        merged = dict(edition.payload)
        for key, value in payload_patch.items():
            merged[key] = value
        return merged

    def verify_hotfix_payload(
        self,
        edition_id: str,
        payload_patch: dict[str, Any],
    ) -> dict[str, Any]:
        """Run alias-cycle and wet-zone window verification against the merged candidate payload.

        Pure read-only check: the published edition is never touched. Returns the structured
        conflict report so callers can persist it on a rejected patch.
        """
        edition = self._canary_store.get_edition(edition_id)
        merged = self._build_merged_payload(edition, payload_patch)
        conflicts: list[dict[str, Any]] = []

        if "alias_rules" in payload_patch:
            if self._lattice_service is None:
                raise HotfixGateError("HOTFIX_VERIFIER_UNAVAILABLE", "tile_alias_lattice service not wired")
            cycle_report = self._lattice_service.check_cycles(merged.get("alias_rules", []))
            if cycle_report.has_cycle:
                conflicts.append(
                    {
                        "check": "alias_cycle",
                        "reason_code": "ALIAS_CYCLE_DETECTED",
                        "detail": cycle_report.to_dict(),
                    }
                )

        if "wetzone_policies" in payload_patch:
            if self._wetzone_service is None:
                raise HotfixGateError("HOTFIX_VERIFIER_UNAVAILABLE", "wetzone_ban_guard service not wired")
            overlaps = self._wetzone_service.check_window_overlaps(merged.get("wetzone_policies", []))
            if overlaps:
                conflicts.append(
                    {
                        "check": "wetzone_window_overlap",
                        "reason_code": "WETZONE_POLICY_WINDOW_OVERLAP",
                        "detail": {"overlap_count": len(overlaps), "overlaps": overlaps},
                    }
                )

        return {
            "edition_id": edition_id,
            "base_version": edition.version,
            "base_config_hash": edition.config_hash,
            "valid": not conflicts,
            "conflicts": tuple(conflicts),
        }

    def submit_hotfix(
        self,
        patch_id: str,
        edition_id: str,
        payload_patch: dict[str, Any],
        reason: str = "hotfix_submit",
        verify_now: bool = True,
        raise_on_conflict: bool = False,
    ) -> HotfixPatchRecord:
        """Stage a rule hotfix without touching the live edition; verify immediately by default.

        On alias-cycle / wet-zone window conflicts the patch is persisted as REJECTED and the
        published edition stays on its original version and traffic split. With
        ``raise_on_conflict=True`` a HotfixValidationError is raised instead (the rejected
        patch is still recorded first so the audit trail is preserved).
        """
        if not payload_patch:
            raise ValueError("HOTFIX_EMPTY_PATCH: payload_patch must contain at least one rule key")
        with self._rollout_lock:
            edition = self._canary_store.get_edition(edition_id)
            open_patch = self._canary_store.get_open_hotfix_patch(edition_id)
            if open_patch is not None:
                raise HotfixGateError(
                    "HOTFIX_ALREADY_PENDING",
                    f"patch {open_patch.patch_id} is still {open_patch.state}; verify or reject it first",
                )

            if verify_now:
                report = self.verify_hotfix_payload(edition_id, payload_patch)
                if report["conflicts"]:
                    record = self._canary_store.insert_hotfix_patch(
                        patch_id=patch_id,
                        edition_id=edition_id,
                        payload_patch=payload_patch,
                        base_version=edition.version,
                        base_config_hash=edition.config_hash,
                        verification_errors=report["conflicts"],
                        state=HOTFIX_REJECTED,
                    )
                    self._record_hotfix_audit("HOTFIX_REJECTED", record, reason, report["conflicts"])
                    if raise_on_conflict:
                        raise HotfixValidationError(
                            report["conflicts"][0]["reason_code"],
                            f"hotfix {patch_id} failed verification and was not published",
                            conflicts=report["conflicts"],
                        )
                    return record
                state = HOTFIX_VERIFIED
                errors: tuple[dict[str, Any], ...] = ()
            else:
                state = HOTFIX_PENDING
                errors = ()

            record = self._canary_store.insert_hotfix_patch(
                patch_id=patch_id,
                edition_id=edition_id,
                payload_patch=payload_patch,
                base_version=edition.version,
                base_config_hash=edition.config_hash,
                verification_errors=errors,
                state=state,
            )
            self._record_hotfix_audit("HOTFIX_SUBMITTED", record, reason, errors)
            return record

    def verify_hotfix(
        self,
        patch_id: str,
        reason: str = "hotfix_verify",
        raise_on_conflict: bool = False,
    ) -> HotfixPatchRecord:
        """(Re-)run verification for a staged patch and move it to VERIFIED or REJECTED."""
        with self._rollout_lock:
            patch = self._canary_store.get_hotfix_patch(patch_id)
            if patch.state == HOTFIX_PUBLISHED:
                raise HotfixGateError("HOTFIX_ALREADY_PUBLISHED", f"patch {patch_id} is already published")
            report = self.verify_hotfix_payload(patch.edition_id, patch.payload_patch)
            if report["conflicts"]:
                updated = self._canary_store.update_hotfix_patch(
                    patch_id, HOTFIX_REJECTED, verification_errors=report["conflicts"]
                )
                self._record_hotfix_audit("HOTFIX_REJECTED", updated, reason, report["conflicts"])
                if raise_on_conflict:
                    raise HotfixValidationError(
                        report["conflicts"][0]["reason_code"],
                        f"hotfix {patch_id} failed verification",
                        conflicts=report["conflicts"],
                    )
                return updated
            updated = self._canary_store.update_hotfix_patch(patch_id, HOTFIX_VERIFIED, verification_errors=())
            self._record_hotfix_audit("HOTFIX_VERIFIED", updated, reason, ())
            return updated

    def get_hotfix_patch(self, patch_id: str) -> HotfixPatchRecord:
        return self._canary_store.get_hotfix_patch(patch_id)

    def list_hotfix_patches(
        self,
        edition_id: str | None = None,
        states: tuple[str, ...] | None = None,
    ) -> list[HotfixPatchRecord]:
        return self._canary_store.list_hotfix_patches(edition_id=edition_id, states=states)

    # ------------------------------------------------------------- hotfix publish
    def publish_hotfix(
        self,
        patch_id: str,
        canary_pct: int | None = None,
        status: str | None = None,
        reason: str = "hotfix_publish",
    ) -> HotfixPublishReceipt:
        """Publish a verified hotfix atomically and return a receipt naming version + traffic ownership.

        Term-only hotfixes (no explicit traffic change) preserve the pointer traffic split, so
        traffic withdrawn by a rollback-to-zero stays at zero. Asking a hotfix to re-open
        withdrawn canary traffic is rejected outright.
        """
        with self._rollout_lock:
            patch = self._canary_store.get_hotfix_patch(patch_id)
            if patch.state != HOTFIX_VERIFIED:
                raise HotfixGateError(
                    "HOTFIX_NOT_VERIFIED",
                    f"patch {patch_id} is {patch.state}; only {HOTFIX_VERIFIED} patches can publish",
                )
            withdraw = self._withdraw_state()
            if withdraw["withdrawn_by_rollback"] and canary_pct is not None and canary_pct > 0:
                raise HotfixGateError(
                    "TRAFFIC_WITHDRAWN_BY_ROLLBACK",
                    "rollback zeroed canary traffic; term-only fixes cannot restore withdrawn traffic",
                )

            term_only = canary_pct is None and status is None
            updated = self._canary_store.publish_hotfix_atomic(
                patch_id=patch_id,
                new_canary_pct=canary_pct,
                new_status=status,
            )
            # Term-only publication keeps the pointer canary_pct exactly where it was.
            effective_pct = self._canary_store.get_pointer()["canary_pct"] if term_only else updated.canary_pct
            receipt = self._propagate_state_change(
                action="HOTFIX_PUBLISH",
                edition=updated,
                reason=reason,
            )
            assignment = self._traffic_assignment(updated)
            diagnostics = list(receipt.diagnostics) + [
                f"HOTFIX_PATCH={patch_id}",
                f"TRAFFIC_GENERATION={assignment['traffic_generation']}",
            ]
            if term_only:
                diagnostics.append("TERM_ONLY_TRAFFIC_PRESERVED")
            return HotfixPublishReceipt(
                action="HOTFIX_PUBLISH",
                patch_id=patch_id,
                edition_id=updated.edition_id,
                published_version=updated.version,
                config_hash=updated.config_hash,
                canary_pct=effective_pct,
                traffic_assignment=assignment,
                evicted_caches=receipt.evicted_caches,
                audit_entry_id=receipt.audit_entry_id,
                diagnostics=tuple(diagnostics),
            )

    # ------------------------------------------------------------- traffic gate
    def adjust_traffic_with_gate(
        self,
        edition_id: str,
        requested_canary_pct: int,
        reason: str = "scheduled_traffic_adjustment",
    ) -> TrafficAdjustmentDecision:
        """Decide whether a scheduled traffic adjustment can take effect while a hotfix is unverified.

        A PENDING_VERIFICATION hotfix blocks the adjustment: the live version and traffic split
        remain untouched and the decision reports which version keeps serving. A REJECTED patch
        does not block live traffic moves (its rules were never published) but is surfaced.
        """
        if not (0 <= requested_canary_pct <= 100):
            raise ValueError(f"canary_pct must be within [0, 100], got {requested_canary_pct}")
        with self._rollout_lock:
            edition = self._canary_store.get_edition(edition_id)
            ptr = self._canary_store.get_pointer()
            current_pct = int(ptr["canary_pct"])
            pending = self._canary_store.get_open_hotfix_patch(edition_id)
            rejected = self._canary_store.list_hotfix_patches(
                edition_id=edition_id, states=(HOTFIX_REJECTED,)
            )

            if pending is not None:
                live_edition = self._canary_store.get_edition(ptr["canary_edition"])
                assignment = self._traffic_assignment(live_edition)
                audit_id = self._record_gate_audit(
                    "HOTFIX_TRAFFIC_BLOCKED",
                    edition,
                    reason,
                    requested_canary_pct,
                    current_pct,
                    pending.patch_id,
                )
                return TrafficAdjustmentDecision(
                    requested_canary_pct=requested_canary_pct,
                    effective=False,
                    reason_code="HOTFIX_PENDING_VERIFICATION",
                    reason=(
                        f"hotfix {pending.patch_id} is still {pending.state}; traffic adjustment is held, "
                        f"live rules keep serving version {live_edition.version}"
                    ),
                    blocking_patch_id=pending.patch_id,
                    blocking_state=pending.state,
                    applied_canary_pct=current_pct,
                    effective_edition_id=live_edition.edition_id,
                    effective_version=live_edition.version,
                    config_hash=live_edition.config_hash,
                    traffic_assignment=assignment,
                    receipt=None,
                    audit_entry_id=audit_id,
                    diagnostics=tuple(
                        [f"REJECTED_PATCHES={len(rejected)}"] if rejected else ["NO_REJECTED_PATCHES"]
                    ),
                )

            diagnostics = ["GATE_OPEN"]
            if rejected:
                diagnostics.append(f"REJECTED_PATCH_NOT_LIVE={rejected[-1].patch_id}")
            receipt = self.adjust_canary_or_patch(
                edition_id=edition_id,
                expected_version=edition.version,
                canary_pct=requested_canary_pct,
                reason=reason,
            )
            refreshed = self._canary_store.get_edition(edition_id)
            ptr_after = self._canary_store.get_pointer()
            applied_pct = int(ptr_after["canary_pct"])
            assignment = self._traffic_assignment(refreshed)
            audit_id = self._record_gate_audit(
                "HOTFIX_TRAFFIC_APPLIED",
                refreshed,
                reason,
                requested_canary_pct,
                applied_pct,
                None,
            )
            if applied_pct == current_pct:
                diagnostics.append("REQUEST_MATCHED_CURRENT_PCT")
            return TrafficAdjustmentDecision(
                requested_canary_pct=requested_canary_pct,
                effective=True,
                reason_code="TRAFFIC_ADJUSTMENT_EFFECTIVE",
                reason=f"canary traffic moved {current_pct}% -> {applied_pct}% on version {refreshed.version}",
                blocking_patch_id=None,
                blocking_state=None,
                applied_canary_pct=applied_pct,
                effective_edition_id=refreshed.edition_id,
                effective_version=refreshed.version,
                config_hash=refreshed.config_hash,
                traffic_assignment=assignment,
                receipt=receipt,
                audit_entry_id=audit_id,
                diagnostics=tuple(diagnostics),
            )

    # ------------------------------------------------------------- rollback
    def rollback(
        self,
        target_baseline_id: str,
        expected_pointer_version: int | None = None,
        reason: str = "manual_rollback",
    ) -> RolloutPropagationReceipt:
        """Roll back canary traffic to 0% on target baseline and invalidate downstream caches."""
        with self._rollout_lock:
            baseline = self._canary_store.rollback_to_baseline(
                target_baseline_id=target_baseline_id,
                expected_pointer_version=expected_pointer_version,
            )
            # Evict all non-baseline cached editions across downstream modules
            evicted: dict[str, int] = {}
            if self._lattice_service is not None:
                evicted["tile_alias_lattice"] = self._lattice_service.invalidate_cache(reason=reason)
            if self._wetzone_service is not None:
                evicted["wetzone_ban_guard"] = self._wetzone_service.invalidate_cache(reason=reason)
            if self._ranker_service is not None:
                evicted["porosity_fit_ranker"] = self._ranker_service.invalidate_cache(reason=reason)

            audit_id: str | None = None
            if self._audit_service is not None:
                entry = self._audit_service.record_rollout_event(
                    edition_id=baseline.edition_id,
                    config_hash=baseline.config_hash,
                    action="ROLLBACK",
                    payload={
                        "baseline_edition": baseline.edition_id,
                        "canary_pct": 0,
                        "evicted_caches": evicted,
                        "reason": reason,
                        "traffic_assignment": self._traffic_assignment(baseline),
                    },
                )
                audit_id = entry.entry_id

            ptr = self._canary_store.get_pointer()
            return RolloutPropagationReceipt(
                action="ROLLBACK",
                edition_id=baseline.edition_id,
                version=baseline.version,
                config_hash=baseline.config_hash,
                canary_pct=0,
                evicted_caches=evicted,
                audit_entry_id=audit_id,
                diagnostics=(
                    "ROLLBACK_DOWNSTREAM_CACHES_PURGED",
                    f"TRAFFIC_GENERATION={ptr['traffic_generation']}",
                    "WITHDRAWN_TRAFFIC_LOCKED_AGAINST_TERM_FIXES",
                ),
            )

    # ------------------------------------------------------------- audit helpers
    def _record_hotfix_audit(
        self,
        action: str,
        patch: HotfixPatchRecord,
        reason: str,
        conflicts: tuple[dict[str, Any], ...],
    ) -> str | None:
        if self._audit_service is None:
            return None
        entry = self._audit_service.record_rollout_event(
            edition_id=patch.edition_id,
            config_hash=patch.base_config_hash,
            action=action,
            payload={
                "patch_id": patch.patch_id,
                "state": patch.state,
                "base_version": patch.base_version,
                "reason": reason,
                "verification_errors": [dict(c) for c in conflicts],
                "traffic_assignment": self._traffic_assignment(),
            },
        )
        return entry.entry_id

    def _record_gate_audit(
        self,
        action: str,
        edition: LexiconEditionRecord,
        reason: str,
        requested_pct: int,
        applied_pct: int,
        blocking_patch_id: str | None,
    ) -> str | None:
        if self._audit_service is None:
            return None
        entry = self._audit_service.record_rollout_event(
            edition_id=edition.edition_id,
            config_hash=edition.config_hash,
            action=action,
            payload={
                "reason": reason,
                "requested_canary_pct": requested_pct,
                "applied_canary_pct": applied_pct,
                "blocking_patch_id": blocking_patch_id,
                "traffic_assignment": self._traffic_assignment(edition),
            },
        )
        return entry.entry_id


__all__ = [
    "CanaryRouteDecision",
    "HotfixPatchRecord",
    "HotfixPublishReceipt",
    "HotfixValidationError",
    "HotfixGateError",
    "LexiconEditionRecord",
    "RolloutPropagationReceipt",
    "RuleVersionDriftError",
    "StaleEditionError",
    "TileLexiconRolloutService",
    "TrafficAdjustmentDecision",
]
