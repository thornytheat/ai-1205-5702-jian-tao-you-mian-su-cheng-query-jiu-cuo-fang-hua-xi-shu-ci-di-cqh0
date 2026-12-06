"""Hash-chained SQLite WAL audit journal and atomic snapshot exporter."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ceramic_tile_query.ceramic_audit_vault.contracts import VaultAuditEntry, VaultVerificationReport
from ceramic_tile_query.core import CeramicWalStore, atomic_write_json

GENESIS_HASH = "0" * 64


def compute_entry_hash(
    entry_id: str,
    event_type: str,
    edition_id: str,
    config_hash: str,
    query_id: str,
    verdict: str,
    payload_json: str,
    prev_hash: str,
    created_at: str,
) -> str:
    """Compute deterministic SHA-256 chain digest linking previous record."""
    body = "|".join(
        (entry_id, event_type, edition_id, config_hash, query_id, verdict, payload_json, prev_hash, created_at)
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class CeramicVaultJournal:
    """Append-only tamper-evident audit ledger backed by CeramicWalStore."""

    def __init__(self, store: CeramicWalStore) -> None:
        self.store = store

    def append_record(
        self,
        event_type: str,
        edition_id: str,
        config_hash: str,
        query_id: str,
        verdict: str,
        payload: dict[str, Any],
    ) -> VaultAuditEntry:
        """Append a single hash-chained audit record inside an immediate WAL transaction."""
        now_iso = datetime.now(timezone.utc).isoformat()
        entry_id = f"AUD-{uuid.uuid4().hex[:12].upper()}"
        payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT entry_hash FROM vault_ledger ORDER BY seq_id DESC LIMIT 1;").fetchone()
            prev_hash = row["entry_hash"] if row is not None else GENESIS_HASH
            entry_hash = compute_entry_hash(
                entry_id=entry_id,
                event_type=event_type,
                edition_id=edition_id,
                config_hash=config_hash,
                query_id=query_id,
                verdict=verdict,
                payload_json=payload_json,
                prev_hash=prev_hash,
                created_at=now_iso,
            )
            cur = conn.execute(
                """
                INSERT INTO vault_ledger (
                    entry_id, event_type, edition_id, config_hash, query_id,
                    verdict, payload_json, prev_hash, entry_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    entry_id,
                    event_type,
                    edition_id,
                    config_hash,
                    query_id,
                    verdict,
                    payload_json,
                    prev_hash,
                    entry_hash,
                    now_iso,
                ),
            )
            seq_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

        return VaultAuditEntry(
            seq_id=seq_id,
            entry_id=entry_id,
            event_type=event_type,
            edition_id=edition_id,
            config_hash=config_hash,
            query_id=query_id,
            verdict=verdict,
            payload=payload,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_at=now_iso,
        )

    def list_records(self, limit: int = 200, event_type: str | None = None) -> list[VaultAuditEntry]:
        """Fetch ordered audit entries."""
        conn = self.store.connect()
        try:
            if event_type:
                rows = conn.execute(
                    "SELECT * FROM vault_ledger WHERE event_type = ? ORDER BY seq_id ASC LIMIT ?;",
                    (event_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM vault_ledger ORDER BY seq_id ASC LIMIT ?;",
                    (limit,),
                ).fetchall()
        finally:
            conn.close()

        entries: list[VaultAuditEntry] = []
        for row in rows:
            entries.append(
                VaultAuditEntry(
                    seq_id=int(row["seq_id"]),
                    entry_id=row["entry_id"],
                    event_type=row["event_type"],
                    edition_id=row["edition_id"],
                    config_hash=row["config_hash"],
                    query_id=row["query_id"],
                    verdict=row["verdict"],
                    payload=json.loads(row["payload_json"]),
                    prev_hash=row["prev_hash"],
                    entry_hash=row["entry_hash"],
                    created_at=row["created_at"],
                )
            )
        return entries

    def verify_integrity(self) -> VaultVerificationReport:
        """Verify SHA-256 linkage across every ledger row and check query verdict conservation."""
        conn = self.store.connect()
        try:
            rows = conn.execute("SELECT * FROM vault_ledger ORDER BY seq_id ASC;").fetchall()
        finally:
            conn.close()

        expected_prev = GENESIS_HASH
        broken: list[int] = []
        query_total = 0
        allowed = 0
        banned = 0
        abstained = 0
        rollouts = 0

        for row in rows:
            seq_id = int(row["seq_id"])
            if row["prev_hash"] != expected_prev:
                broken.append(seq_id)
            recomputed = compute_entry_hash(
                entry_id=row["entry_id"],
                event_type=row["event_type"],
                edition_id=row["edition_id"],
                config_hash=row["config_hash"],
                query_id=row["query_id"],
                verdict=row["verdict"],
                payload_json=row["payload_json"],
                prev_hash=row["prev_hash"],
                created_at=row["created_at"],
            )
            if recomputed != row["entry_hash"] and seq_id not in broken:
                broken.append(seq_id)
            expected_prev = row["entry_hash"]

            ev = row["event_type"]
            vd = row["verdict"]
            if ev == "QUERY_EVALUATED":
                query_total += 1
                if vd == "ALLOWED":
                    allowed += 1
                elif vd == "WETZONE_BANNED":
                    banned += 1
                elif vd == "OOD_ABSTAINED":
                    abstained += 1
            elif ev == "ROLLOUT_CHANGE":
                rollouts += 1

        conservation_ok = query_total == (allowed + banned + abstained)
        diagnostics: list[str] = []
        if broken:
            diagnostics.append(f"BROKEN_HASH_CHAIN_AT:{broken}")
        if not conservation_ok:
            diagnostics.append("QUERY_VERDICT_CONSERVATION_MISMATCH")

        return VaultVerificationReport(
            chain_valid=len(broken) == 0,
            total_entries=len(rows),
            broken_seq_ids=tuple(broken),
            query_events_total=query_total,
            allowed_count=allowed,
            banned_count=banned,
            abstained_count=abstained,
            rollout_events_count=rollouts,
            conservation_ok=conservation_ok,
            diagnostics=tuple(diagnostics),
        )

    def export_report_json(self, output_path: str | Path) -> Path:
        """Atomically export full audit ledger and verification summary to JSON."""
        verification = self.verify_integrity()
        entries = self.list_records(limit=1000)
        payload = {
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        return atomic_write_json(output_path, payload)
