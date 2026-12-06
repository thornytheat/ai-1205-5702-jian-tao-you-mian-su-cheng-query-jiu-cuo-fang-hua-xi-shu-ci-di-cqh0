"""SQLite WAL canary edition store with optimistic locking and deterministic hash routing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from ceramic_tile_query.core import CeramicWalStore, compute_config_hash
from ceramic_tile_query.tile_lexicon_rollout.contracts import (
    CanaryRouteDecision,
    LexiconEditionRecord,
    StaleEditionError,
)


def compute_routing_bucket(canary_edition_id: str, routing_key: str) -> int:
    """Map (canary_edition_id, routing_key) deterministically to [0, 99]."""
    digest = hashlib.sha256(f"{canary_edition_id}:{routing_key}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


class CanaryEditionStore:
    """Transactional SQLite WAL store for ceramic lexicon rollout editions and pointers."""

    def __init__(self, store: CeramicWalStore) -> None:
        self.store = store

    def seed_editions(self, seed_payload: dict[str, Any]) -> None:
        """Idempotently seed baseline and canary lexicon editions if absent."""
        editions = seed_payload.get("editions", [])
        if not editions:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            existing_count = conn.execute("SELECT COUNT(*) AS cnt FROM lexicon_editions;").fetchone()["cnt"]
            if existing_count == 0:
                baseline_id = editions[0]["edition_id"]
                canary_id = editions[-1]["edition_id"]
                canary_pct = int(editions[-1].get("canary_pct", 25))
                active_hash = ""
                for ed in editions:
                    ed_id = ed["edition_id"]
                    version = int(ed.get("version", 1))
                    status = ed.get("status", "CANARY")
                    pct = int(ed.get("canary_pct", 25))
                    cfg_hash = compute_config_hash(ed)
                    if ed_id == canary_id:
                        active_hash = cfg_hash
                    conn.execute(
                        """
                        INSERT INTO lexicon_editions (
                            edition_id, version, status, canary_pct, config_hash, payload_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?);
                        """,
                        (ed_id, version, status, pct, cfg_hash, json.dumps(ed, ensure_ascii=False), now_iso),
                    )
                    if status == "ACTIVE_BASELINE":
                        baseline_id = ed_id
                conn.execute(
                    """
                    INSERT OR REPLACE INTO rollout_pointer (
                        slot_id, baseline_edition, canary_edition, canary_pct,
                        active_config_hash, pointer_version, updated_at
                    ) VALUES ('PRIMARY', ?, ?, ?, ?, 1, ?);
                    """,
                    (baseline_id, canary_id, canary_pct, active_hash, now_iso),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_edition(self, edition_id: str) -> LexiconEditionRecord:
        """Load single lexicon edition by ID."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM lexicon_editions WHERE edition_id = ?;", (edition_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError(f"EDITION_NOT_FOUND: {edition_id}")
        return LexiconEditionRecord(
            edition_id=row["edition_id"],
            version=int(row["version"]),
            status=row["status"],
            canary_pct=int(row["canary_pct"]),
            config_hash=row["config_hash"],
            payload=json.loads(row["payload_json"]),
            updated_at=row["updated_at"],
        )

    def get_pointer(self) -> dict[str, Any]:
        """Return current baseline/canary rollout pointer."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM rollout_pointer WHERE slot_id = 'PRIMARY';").fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError("ROLLOUT_POINTER_UNINITIALIZED")
        return {
            "baseline_edition": row["baseline_edition"],
            "canary_edition": row["canary_edition"],
            "canary_pct": int(row["canary_pct"]),
            "active_config_hash": row["active_config_hash"],
            "pointer_version": int(row["pointer_version"]),
            "updated_at": row["updated_at"],
        }

    def route_for_key(self, routing_key: str) -> CanaryRouteDecision:
        """Route a foreman/query key deterministically between baseline and canary editions."""
        ptr = self.get_pointer()
        canary_id = ptr["canary_edition"]
        baseline_id = ptr["baseline_edition"]
        canary_pct = int(ptr["canary_pct"])
        bucket = compute_routing_bucket(canary_id, routing_key)
        use_canary = canary_pct > 0 and bucket < canary_pct and canary_id != baseline_id
        selected_id = canary_id if use_canary else baseline_id
        ed = self.get_edition(selected_id)
        return CanaryRouteDecision(
            routing_key=routing_key,
            bucket=bucket,
            canary_pct=canary_pct,
            selected_edition_id=ed.edition_id,
            selected_version=ed.version,
            config_hash=ed.config_hash,
            is_canary=use_canary,
        )

    def update_edition_optimistic(
        self,
        edition_id: str,
        expected_version: int,
        new_canary_pct: int | None = None,
        new_status: str | None = None,
        payload_patch: dict[str, Any] | None = None,
    ) -> LexiconEditionRecord:
        """Update edition with strict optimistic concurrency version check."""
        if new_canary_pct is not None and not (0 <= new_canary_pct <= 100):
            raise ValueError(f"canary_pct must be within [0, 100], got {new_canary_pct}")

        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT * FROM lexicon_editions WHERE edition_id = ?;", (edition_id,)).fetchone()
            if row is None:
                raise KeyError(f"EDITION_NOT_FOUND: {edition_id}")
            actual_version = int(row["version"])
            if actual_version != expected_version:
                raise StaleEditionError(edition_id, expected_version, actual_version)

            payload = json.loads(row["payload_json"])
            if payload_patch:
                for k, v in payload_patch.items():
                    payload[k] = v
            eff_pct = int(row["canary_pct"]) if new_canary_pct is None else int(new_canary_pct)
            eff_status = row["status"] if new_status is None else new_status
            next_version = actual_version + 1
            payload["version"] = next_version
            payload["canary_pct"] = eff_pct
            payload["status"] = eff_status
            new_hash = compute_config_hash(payload)

            cur = conn.execute(
                """
                UPDATE lexicon_editions
                SET version = ?, status = ?, canary_pct = ?, config_hash = ?, payload_json = ?, updated_at = ?
                WHERE edition_id = ? AND version = ?;
                """,
                (
                    next_version,
                    eff_status,
                    eff_pct,
                    new_hash,
                    json.dumps(payload, ensure_ascii=False),
                    now_iso,
                    edition_id,
                    expected_version,
                ),
            )
            if cur.rowcount != 1:
                raise StaleEditionError(edition_id, expected_version, actual_version)

            ptr = conn.execute("SELECT * FROM rollout_pointer WHERE slot_id = 'PRIMARY';").fetchone()
            if ptr is not None:
                ptr_ver = int(ptr["pointer_version"]) + 1
                if eff_status == "ACTIVE_BASELINE" and eff_pct == 100:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET baseline_edition = ?, canary_pct = 0, active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (edition_id, new_hash, ptr_ver, now_iso),
                    )
                elif edition_id == ptr["canary_edition"]:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET canary_pct = ?, active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (eff_pct, new_hash, ptr_ver, now_iso),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (new_hash, ptr_ver, now_iso),
                    )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

        return self.get_edition(edition_id)

    def rollback_to_baseline(self, target_baseline_id: str, expected_pointer_version: int | None = None) -> LexiconEditionRecord:
        """Set canary traffic to 0% and pin active baseline edition."""
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT * FROM lexicon_editions WHERE edition_id = ?;", (target_baseline_id,)).fetchone()
            if row is None:
                raise KeyError(f"EDITION_NOT_FOUND: {target_baseline_id}")
            ptr = conn.execute("SELECT * FROM rollout_pointer WHERE slot_id = 'PRIMARY';").fetchone()
            if ptr is not None and expected_pointer_version is not None:
                if int(ptr["pointer_version"]) != expected_pointer_version:
                    raise StaleEditionError("PRIMARY_POINTER", expected_pointer_version, int(ptr["pointer_version"]))
            ptr_ver = (int(ptr["pointer_version"]) + 1) if ptr is not None else 1
            conn.execute(
                """
                UPDATE rollout_pointer
                SET baseline_edition = ?, canary_pct = 0, active_config_hash = ?, pointer_version = ?, updated_at = ?
                WHERE slot_id = 'PRIMARY';
                """,
                (target_baseline_id, row["config_hash"], ptr_ver, now_iso),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_edition(target_baseline_id)
