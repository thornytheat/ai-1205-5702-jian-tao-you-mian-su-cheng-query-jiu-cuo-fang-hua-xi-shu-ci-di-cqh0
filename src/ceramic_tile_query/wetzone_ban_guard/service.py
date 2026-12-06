"""Public service facade for wet-zone compliance evaluation and edition-keyed policy caching."""

from __future__ import annotations

from typing import Any, Sequence

from ceramic_tile_query.wetzone_ban_guard.contracts import (
    PolicyWindowOverlapError,
    WetZoneBanOrder,
    WetZoneCandidateSpec,
    WetZonePolicy,
)
from ceramic_tile_query.wetzone_ban_guard.wet_compliance import (
    compile_policy_index,
    detect_policy_window_overlaps,
    evaluate_wet_compliance,
)


class WetZoneBanGuardService:
    """Enforces wet-zone low-slip/high-porosity ban orders with cached policy indexes."""

    def __init__(self) -> None:
        self._policy_cache: dict[tuple[str, str], tuple[dict[str, list[WetZonePolicy]], tuple[str, ...]]] = {}
        self._invalidation_log: list[dict[str, str]] = []

    def _to_policies(self, raw_policies: Sequence[WetZonePolicy | dict[str, Any]]) -> list[WetZonePolicy]:
        result: list[WetZonePolicy] = []
        for item in raw_policies:
            if isinstance(item, WetZonePolicy):
                result.append(item)
            else:
                result.append(
                    WetZonePolicy(
                        policy_id=item["policy_id"],
                        zone=item["zone"],
                        min_din_grade=item["min_din_grade"],
                        min_barefoot=item.get("min_barefoot", "NONE"),
                        max_absorption_pct=float(item["max_absorption_pct"]),
                        effective_from=item["effective_from"],
                        effective_to=item["effective_to"],
                        priority=int(item.get("priority", 100)),
                    )
                )
        return result

    def check_window_overlaps(self, policies: Sequence[WetZonePolicy | dict[str, Any]]) -> list[dict[str, Any]]:
        """Return half-open effective-window overlap conflicts for inspection."""
        return detect_policy_window_overlaps(self._to_policies(policies))

    def load_policies(
        self,
        edition_id: str,
        config_hash: str,
        policies: Sequence[WetZonePolicy | dict[str, Any]],
        strict_windows: bool = True,
    ) -> bool:
        """Compile and cache zone policies under (edition_id, config_hash)."""
        key = (edition_id, config_hash)
        if key in self._policy_cache:
            return True
        parsed = self._to_policies(policies)
        self._policy_cache[key] = compile_policy_index(parsed, strict_windows=strict_windows)
        return False

    def invalidate_cache(self, edition_id: str | None = None, config_hash: str | None = None, reason: str = "rollout_update") -> int:
        """Evict cached wet-zone policy tables on edition rollout/rollback."""
        before = len(self._policy_cache)
        if edition_id is None and config_hash is None:
            self._policy_cache.clear()
        else:
            drop_keys = [
                k for k in self._policy_cache
                if (edition_id is None or k[0] == edition_id) and (config_hash is None or k[1] != config_hash)
            ]
            for k in drop_keys:
                del self._policy_cache[k]
        evicted = before - len(self._policy_cache)
        self._invalidation_log.append(
            {"edition_id": edition_id or "*", "config_hash": config_hash or "*", "reason": reason, "evicted": str(evicted)}
        )
        return evicted

    def evaluate(
        self,
        spec: WetZoneCandidateSpec,
        edition_id: str,
        config_hash: str,
        policies: Sequence[WetZonePolicy | dict[str, Any]] | None = None,
        strict_windows: bool = True,
    ) -> WetZoneBanOrder:
        """Evaluate candidate tile spec against zone ban policies."""
        key = (edition_id, config_hash)
        if key not in self._policy_cache:
            if policies is None:
                raise KeyError(f"WETZONE_POLICY_CACHE_MISS: {edition_id}@{config_hash[:12]}")
            self.load_policies(edition_id, config_hash, policies, strict_windows=strict_windows)
        index, warnings = self._policy_cache[key]
        return evaluate_wet_compliance(spec, index, warnings, edition_id, config_hash)

    @property
    def invalidation_history(self) -> list[dict[str, str]]:
        return list(self._invalidation_log)


__all__ = [
    "PolicyWindowOverlapError",
    "WetZoneBanGuardService",
    "WetZoneBanOrder",
    "WetZoneCandidateSpec",
    "WetZonePolicy",
]
