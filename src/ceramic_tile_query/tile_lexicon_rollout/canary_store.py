"""SQLite WAL canary edition store with optimistic locking and deterministic hash routing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from ceramic_tile_query.core import CeramicWalStore, compute_config_hash
from ceramic_tile_query.tile_lexicon_rollout.contracts import (
    HOTFIX_PENDING,
    HOTFIX_PUBLISHED,
    HOTFIX_SUPERSEDED,
    CanaryRouteDecision,
    HotfixPatchRecord,
    LexiconEditionRecord,
    StaleEditionError,
    VALID_HOTFIX_STATES,
)


def compute_routing_bucket(canary_edition_id: str, routing_key: str) -> int:
    """Map (canary_edition_id, routing_key) deterministically to [0, 99]."""
    digest = hashlib.sha256(f"{canary_edition_id}:{routing_key}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


class CanaryEditionStore:
    """Transactional SQLite WAL store for ceramic lexicon rollout editions and pointers."""

    def __init__(self, store: CeramicWalStore) -> None:
        self.store = store

    # ------------------------------------------------------------------ seeds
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

    # ---------------------------------------------------------------- editions
    def get_edition(self, edition_id: str) -> LexiconEditionRecord:
        """Load single lexicon edition by ID."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM lexicon_editions WHERE edition_id = ?;", (edition_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError(f"EDITION_NOT_FOUND: {edition_id}")
        return self._row_to_edition(row)

    @staticmethod
    def _row_to_edition(row: Any) -> LexiconEditionRecord:
        return LexiconEditionRecord(
            edition_id=row["edition_id"],
            version=int(row["version"]),
            status=row["status"],
            canary_pct=int(row["canary_pct"]),
            config_hash=row["config_hash"],
            payload=json.loads(row["payload_json"]),
            updated_at=row["updated_at"],
        )

    # ------------------------------------------------------------- traffic epoch
    def get_traffic_epoch(self) -> dict[str, int]:
        """Return the monotonic traffic generation and the generation of the last rollback."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM rollout_traffic_epochs WHERE epoch_id = 1;").fetchone()
        finally:
            conn.close()
        if row is None:  # defensive: schema always seeds the singleton row
            return {"traffic_generation": 0, "last_rollback_generation": 0}
        return {
            "traffic_generation": int(row["traffic_generation"]),
            "last_rollback_generation": int(row["last_rollback_generation"]),
        }

    def _bump_traffic_generation(self, conn: Any, now_iso: str, rollback: bool = False) -> dict[str, int]:
        row = conn.execute("SELECT * FROM rollout_traffic_epochs WHERE epoch_id = 1;").fetchone()
        next_gen = int(row["traffic_generation"]) + 1
        last_rb = next_gen if rollback else int(row["last_rollback_generation"])
        conn.execute(
            """
            UPDATE rollout_traffic_epochs
            SET traffic_generation = ?, last_rollback_generation = ?, updated_at = ?
            WHERE epoch_id = 1;
            """,
            (next_gen, last_rb, now_iso),
        )
        return {"traffic_generation": next_gen, "last_rollback_generation": last_rb}

    # ---------------------------------------------------------------- pointer
    def get_pointer(self) -> dict[str, Any]:
        """Return current baseline/canary rollout pointer and traffic generation."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM rollout_pointer WHERE slot_id = 'PRIMARY';").fetchone()
            epoch = conn.execute("SELECT * FROM rollout_traffic_epochs WHERE epoch_id = 1;").fetchone()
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
            "traffic_generation": int(epoch["traffic_generation"]) if epoch is not None else 0,
            "last_rollback_generation": int(epoch["last_rollback_generation"]) if epoch is not None else 0,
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
            traffic_generation=int(ptr["traffic_generation"]),
        )

    # ----------------------------------------------------------- hotfix staging
    def insert_hotfix_patch(
        self,
        patch_id: str,
        edition_id: str,
        payload_patch: dict[str, Any],
        base_version: int,
        base_config_hash: str,
        verification_errors: tuple[dict[str, Any], ...] = (),
        state: str = HOTFIX_PENDING,
    ) -> HotfixPatchRecord:
        """Persist a hotfix patch candidate; it never mutates the published edition."""
        if state not in VALID_HOTFIX_STATES:
            raise ValueError(f"INVALID_HOTFIX_STATE: {state}")
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                "SELECT patch_id FROM hotfix_patches WHERE patch_id = ?;", (patch_id,)
            ).fetchone()
            if existing is not None:
                raise ValueError(f"HOTFIX_PATCH_ID_CONFLICT: {patch_id}")
            conn.execute(
                """
                INSERT INTO hotfix_patches (
                    patch_id, edition_id, state, base_version, base_config_hash,
                    payload_patch_json, verification_errors_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    patch_id,
                    edition_id,
                    state,
                    base_version,
                    base_config_hash,
                    json.dumps(payload_patch, ensure_ascii=False),
                    json.dumps(list(verification_errors), ensure_ascii=False),
                    now_iso,
                    now_iso,
                ),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_hotfix_patch(patch_id)

    def get_hotfix_patch(self, patch_id: str) -> HotfixPatchRecord:
        """Load a single hotfix patch candidate."""
        conn = self.store.connect()
        try:
            row = conn.execute("SELECT * FROM hotfix_patches WHERE patch_id = ?;", (patch_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError(f"HOTFIX_PATCH_NOT_FOUND: {patch_id}")
        return self._row_to_patch(row)

    def list_hotfix_patches(
        self,
        edition_id: str | None = None,
        states: tuple[str, ...] | None = None,
    ) -> list[HotfixPatchRecord]:
        """List hotfix patches, optionally filtered by edition and lifecycle state."""
        conn = self.store.connect()
        try:
            sql = "SELECT * FROM hotfix_patches"
            clauses: list[str] = []
            params: list[Any] = []
            if edition_id is not None:
                clauses.append("edition_id = ?")
                params.append(edition_id)
            if states:
                clauses.append(f"state IN ({', '.join('?' for _ in states)})")
                params.extend(states)
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY rowid ASC;"
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [self._row_to_patch(row) for row in rows]

    @staticmethod
    def _row_to_patch(row: Any) -> HotfixPatchRecord:
        return HotfixPatchRecord(
            patch_id=row["patch_id"],
            edition_id=row["edition_id"],
            state=row["state"],
            payload_patch=json.loads(row["payload_patch_json"]),
            base_version=int(row["base_version"]),
            base_config_hash=row["base_config_hash"],
            verification_errors=tuple(json.loads(row["verification_errors_json"])),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def update_hotfix_patch(
        self,
        patch_id: str,
        state: str,
        verification_errors: tuple[dict[str, Any], ...] | None = None,
    ) -> HotfixPatchRecord:
        """Transition a hotfix patch lifecycle state and/or attach verification findings."""
        if state not in VALID_HOTFIX_STATES:
            raise ValueError(f"INVALID_HOTFIX_STATE: {state}")
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT * FROM hotfix_patches WHERE patch_id = ?;", (patch_id,)).fetchone()
            if row is None:
                raise KeyError(f"HOTFIX_PATCH_NOT_FOUND: {patch_id}")
            errors = (
                json.loads(row["verification_errors_json"])
                if verification_errors is None
                else list(verification_errors)
            )
            conn.execute(
                """
                UPDATE hotfix_patches
                SET state = ?, verification_errors_json = ?, updated_at = ?
                WHERE patch_id = ?;
                """,
                (state, json.dumps(errors, ensure_ascii=False), now_iso, patch_id),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_hotfix_patch(patch_id)

    def get_open_hotfix_patch(self, edition_id: str) -> HotfixPatchRecord | None:
        """Return the currently unverified hotfix (PENDING_VERIFICATION) for an edition, if any."""
        conn = self.store.connect()
        try:
            row = conn.execute(
                "SELECT * FROM hotfix_patches WHERE edition_id = ? AND state = ? ORDER BY rowid DESC LIMIT 1;",
                (edition_id, HOTFIX_PENDING),
            ).fetchone()
        finally:
            conn.close()
        return self._row_to_patch(row) if row is not None else None

    # ------------------------------------------------------------ atomic writes
    def update_edition_optimistic(
        self,
        edition_id: str,
        expected_version: int,
        new_canary_pct: int | None = None,
        new_status: str | None = None,
        payload_patch: dict[str, Any] | None = None,
        preserve_traffic: bool = False,
    ) -> LexiconEditionRecord:
        """Update edition with strict optimistic concurrency version check.

        ``preserve_traffic`` keeps the rollout pointer's canary_pct unchanged even when
        the edition row itself carries a new percentage — used for term-only hotfixes,
        which must never re-open traffic withdrawn by a rollback.
        """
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
                prev_pointer_pct = int(ptr["canary_pct"])
                if eff_status == "ACTIVE_BASELINE" and eff_pct == 100:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET baseline_edition = ?, canary_pct = 0, active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (edition_id, new_hash, ptr_ver, now_iso),
                    )
                    self._bump_traffic_generation(conn, now_iso)
                elif preserve_traffic:
                    # Term-only hotfix: refresh config hash/version but keep traffic ownership exactly as-is.
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (new_hash, ptr_ver, now_iso),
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
                    if eff_pct != prev_pointer_pct:
                        self._bump_traffic_generation(conn, now_iso)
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

    def publish_hotfix_atomic(
        self,
        patch_id: str,
        new_canary_pct: int | None,
        new_status: str | None,
    ) -> LexiconEditionRecord:
        """Publish a verified hotfix in one transaction: optimistic version gate + patch state flip.

        The published edition bumps its version and config hash; the hotfix patch is
        marked PUBLISHED and any sibling open patches become SUPERSEDED.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            patch_row = conn.execute(
                "SELECT * FROM hotfix_patches WHERE patch_id = ?;", (patch_id,)
            ).fetchone()
            if patch_row is None:
                raise KeyError(f"HOTFIX_PATCH_NOT_FOUND: {patch_id}")
            edition_id = patch_row["edition_id"]
            expected_version = int(patch_row["base_version"])
            payload_patch = json.loads(patch_row["payload_patch_json"])

            ed_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?;", (edition_id,)
            ).fetchone()
            if ed_row is None:
                raise KeyError(f"EDITION_NOT_FOUND: {edition_id}")
            actual_version = int(ed_row["version"])
            if actual_version != expected_version:
                raise StaleEditionError(edition_id, expected_version, actual_version)

            payload = json.loads(ed_row["payload_json"])
            for k, v in payload_patch.items():
                payload[k] = v
            eff_pct = int(ed_row["canary_pct"]) if new_canary_pct is None else int(new_canary_pct)
            eff_status = ed_row["status"] if new_status is None else new_status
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

            conn.execute(
                "UPDATE hotfix_patches SET state = ?, updated_at = ? WHERE patch_id = ?;",
                (HOTFIX_PUBLISHED, now_iso, patch_id),
            )
            conn.execute(
                """
                UPDATE hotfix_patches
                SET state = ?, updated_at = ?
                WHERE edition_id = ? AND patch_id != ? AND state NOT IN (?, ?);
                """,
                (HOTFIX_SUPERSEDED, now_iso, edition_id, patch_id, HOTFIX_PUBLISHED, HOTFIX_SUPERSEDED),
            )

            ptr = conn.execute("SELECT * FROM rollout_pointer WHERE slot_id = 'PRIMARY';").fetchone()
            if ptr is not None:
                ptr_ver = int(ptr["pointer_version"]) + 1
                prev_pointer_pct = int(ptr["canary_pct"])
                if eff_status == "ACTIVE_BASELINE" and eff_pct == 100:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET baseline_edition = ?, canary_pct = 0, active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (edition_id, new_hash, ptr_ver, now_iso),
                    )
                    self._bump_traffic_generation(conn, now_iso)
                elif edition_id == ptr["canary_edition"] and new_canary_pct is not None:
                    conn.execute(
                        """
                        UPDATE rollout_pointer
                        SET canary_pct = ?, active_config_hash = ?, pointer_version = ?, updated_at = ?
                        WHERE slot_id = 'PRIMARY';
                        """,
                        (eff_pct, new_hash, ptr_ver, now_iso),
                    )
                    if eff_pct != prev_pointer_pct:
                        self._bump_traffic_generation(conn, now_iso)
                else:
                    # Term-only hotfix publication: pointer traffic split is preserved exactly.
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
            # Withdrawn traffic can never be restored by term-only edits: close every open hotfix.
            conn.execute(
                """
                UPDATE hotfix_patches
                SET state = ?, updated_at = ?
                WHERE state NOT IN (?, ?);
                """,
                (HOTFIX_SUPERSEDED, now_iso, HOTFIX_PUBLISHED, HOTFIX_SUPERSEDED),
            )
            self._bump_traffic_generation(conn, now_iso, rollback=True)
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_edition(target_baseline_id)
