"""Public service facade for canary lexicon rollout and cross-module state propagation."""

from __future__ import annotations

from typing import Any

from ceramic_tile_query.ceramic_audit_vault.service import CeramicAuditVaultService
from ceramic_tile_query.core import CeramicWalStore
from ceramic_tile_query.porosity_fit_ranker.service import PorosityFitRankerService
from ceramic_tile_query.tile_alias_lattice.service import TileAliasLatticeService
from ceramic_tile_query.tile_lexicon_rollout.canary_store import CanaryEditionStore
from ceramic_tile_query.tile_lexicon_rollout.contracts import (
    CanaryRouteDecision,
    LexiconEditionRecord,
    RolloutPropagationReceipt,
    StaleEditionError,
)
from ceramic_tile_query.wetzone_ban_guard.service import WetZoneBanGuardService


class TileLexiconRolloutService:
    """Coordinates versioned canary rollout, optimistic locking, and cache invalidation."""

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
        return self._canary_store.route_for_key(routing_key)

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
        updated = self._canary_store.update_edition_optimistic(
            edition_id=edition_id,
            expected_version=expected_version,
            new_canary_pct=canary_pct,
            new_status=status,
            payload_patch=payload_patch,
        )
        action = "FULL_PROMOTE" if (updated.status == "ACTIVE_BASELINE" and updated.canary_pct == 100) else "CANARY_UPDATE"
        return self._propagate_state_change(action=action, edition=updated, reason=reason)

    def rollback(
        self,
        target_baseline_id: str,
        expected_pointer_version: int | None = None,
        reason: str = "manual_rollback",
    ) -> RolloutPropagationReceipt:
        """Roll back canary traffic to 0% on target baseline and invalidate downstream caches."""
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
                },
            )
            audit_id = entry.entry_id

        return RolloutPropagationReceipt(
            action="ROLLBACK",
            edition_id=baseline.edition_id,
            version=baseline.version,
            config_hash=baseline.config_hash,
            canary_pct=0,
            evicted_caches=evicted,
            audit_entry_id=audit_id,
            diagnostics=("ROLLBACK_DOWNSTREAM_CACHES_PURGED",),
        )


__all__ = [
    "CanaryRouteDecision",
    "LexiconEditionRecord",
    "RolloutPropagationReceipt",
    "StaleEditionError",
    "TileLexiconRolloutService",
]
