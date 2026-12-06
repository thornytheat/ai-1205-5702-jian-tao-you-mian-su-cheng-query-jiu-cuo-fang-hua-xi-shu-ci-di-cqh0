"""Public service facade for ceramic audit vault recording, verification, and atomic JSON export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ceramic_tile_query.ceramic_audit_vault.contracts import VaultAuditEntry, VaultVerificationReport
from ceramic_tile_query.ceramic_audit_vault.vault_journal import CeramicVaultJournal
from ceramic_tile_query.core import CeramicWalStore


class CeramicAuditVaultService:
    """Public service for tamper-evident ceramic query, ban-order, and rollout auditing."""

    def __init__(self, store: CeramicWalStore) -> None:
        self._journal = CeramicVaultJournal(store)

    def record_rollout_event(
        self,
        edition_id: str,
        config_hash: str,
        action: str,
        payload: dict[str, Any],
    ) -> VaultAuditEntry:
        """Record a rollout promotion, canary percentage change, or rollback event."""
        return self._journal.append_record(
            event_type="ROLLOUT_CHANGE",
            edition_id=edition_id,
            config_hash=config_hash,
            query_id="ROLLOUT",
            verdict=action,
            payload=payload,
        )

    def record_query_evaluation(
        self,
        edition_id: str,
        config_hash: str,
        query_id: str,
        verdict: str,
        payload: dict[str, Any],
    ) -> VaultAuditEntry:
        """Record an evaluated foreman query, equivalence expression, and ban verdict."""
        return self._journal.append_record(
            event_type="QUERY_EVALUATED",
            edition_id=edition_id,
            config_hash=config_hash,
            query_id=query_id,
            verdict=verdict,
            payload=payload,
        )

    def list_entries(self, limit: int = 200, event_type: str | None = None) -> list[VaultAuditEntry]:
        """List recorded audit entries in sequence order."""
        return self._journal.list_records(limit=limit, event_type=event_type)

    def verify_chain(self) -> VaultVerificationReport:
        """Verify SHA-256 hash chain and query verdict conservation."""
        return self._journal.verify_integrity()

    def export_snapshot(self, output_path: str | Path) -> Path:
        """Atomically export verification summary and ledger entries to JSON."""
        return self._journal.export_report_json(output_path)


__all__ = ["CeramicAuditVaultService", "VaultAuditEntry", "VaultVerificationReport"]
