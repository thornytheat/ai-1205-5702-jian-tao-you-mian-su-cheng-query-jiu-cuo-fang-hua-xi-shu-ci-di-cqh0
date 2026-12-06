"""Data contracts for hash-chained ceramic lexicon and wet-zone ban audit ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class VaultAuditEntry:
    """Immutable hash-chained audit record stored in SQLite WAL."""

    seq_id: int
    entry_id: str
    event_type: str
    edition_id: str
    config_hash: str
    query_id: str
    verdict: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq_id": self.seq_id,
            "entry_id": self.entry_id,
            "event_type": self.event_type,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "query_id": self.query_id,
            "verdict": self.verdict,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class VaultVerificationReport:
    """Integrity and count-conservation check result across the audit vault."""

    chain_valid: bool
    total_entries: int
    broken_seq_ids: tuple[int, ...]
    query_events_total: int
    allowed_count: int
    banned_count: int
    abstained_count: int
    rollout_events_count: int
    conservation_ok: bool
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain_valid": self.chain_valid,
            "total_entries": self.total_entries,
            "broken_seq_ids": list(self.broken_seq_ids),
            "query_events_total": self.query_events_total,
            "allowed_count": self.allowed_count,
            "banned_count": self.banned_count,
            "abstained_count": self.abstained_count,
            "rollout_events_count": self.rollout_events_count,
            "conservation_ok": self.conservation_ok,
            "diagnostics": list(self.diagnostics),
        }
