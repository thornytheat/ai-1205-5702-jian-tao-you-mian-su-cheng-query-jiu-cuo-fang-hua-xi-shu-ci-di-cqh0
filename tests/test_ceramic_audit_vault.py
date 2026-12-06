"""Standalone unit tests for ceramic_audit_vault (M7)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ceramic_tile_query.ceramic_audit_vault import CeramicAuditVaultService
from ceramic_tile_query.core import CeramicWalStore, read_json_file


class TestCeramicAuditVault(unittest.TestCase):
    """Hash-chained ledger integrity, count conservation, tamper detection, and atomic export tests."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CeramicWalStore(Path(self.tmp.name) / "vault.sqlite3")
        self.svc = CeramicAuditVaultService(self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_empty_vault_verifies_cleanly(self) -> None:
        report = self.svc.verify_chain()
        self.assertTrue(report.chain_valid)
        self.assertTrue(report.conservation_ok)
        self.assertEqual(report.total_entries, 0)

    def test_append_and_verdict_conservation_invariance(self) -> None:
        self.svc.record_rollout_event("ed-1", "h1", "CANARY_UPDATE", {"canary_pct": 25})
        self.svc.record_query_evaluation("ed-1", "h1", "Q1", "ALLOWED", {"sku": "S1"})
        self.svc.record_query_evaluation("ed-1", "h1", "Q2", "WETZONE_BANNED", {"ban": "BAN-1"})
        self.svc.record_query_evaluation("ed-1", "h1", "Q3", "OOD_ABSTAINED", {"energy": 0.4})

        report = self.svc.verify_chain()
        self.assertTrue(report.chain_valid)
        self.assertTrue(report.conservation_ok)
        self.assertEqual(report.total_entries, 4)
        self.assertEqual(report.query_events_total, 3)
        self.assertEqual(report.allowed_count, 1)
        self.assertEqual(report.banned_count, 1)
        self.assertEqual(report.abstained_count, 1)
        self.assertEqual(report.rollout_events_count, 1)

    def test_tamper_detection_catches_modified_ledger_row(self) -> None:
        self.svc.record_query_evaluation("ed-1", "h1", "Q1", "ALLOWED", {"sku": "S1"})
        self.svc.record_query_evaluation("ed-1", "h1", "Q2", "WETZONE_BANNED", {"ban": "BAN-1"})

        conn = self.store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("UPDATE vault_ledger SET verdict = 'ALLOWED' WHERE query_id = 'Q2';")
            conn.execute("COMMIT;")
        finally:
            conn.close()

        report = self.svc.verify_chain()
        self.assertFalse(report.chain_valid)
        self.assertIn(2, report.broken_seq_ids)

    def test_list_entries_filters_by_event_type(self) -> None:
        self.svc.record_rollout_event("ed-1", "h1", "ROLLBACK", {"reason": "test"})
        self.svc.record_query_evaluation("ed-1", "h1", "Q1", "ALLOWED", {})
        rollouts = self.svc.list_entries(event_type="ROLLOUT_CHANGE")
        self.assertEqual(len(rollouts), 1)
        self.assertEqual(rollouts[0].verdict, "ROLLBACK")

    def test_atomic_snapshot_export_writes_valid_json(self) -> None:
        self.svc.record_query_evaluation("ed-1", "h1", "Q1", "ALLOWED", {"ok": True})
        out_path = Path(self.tmp.name) / "exports" / "vault_snapshot.json"
        written = self.svc.export_snapshot(out_path)
        self.assertTrue(written.is_file())
        data = read_json_file(written)
        self.assertTrue(data["verification"]["chain_valid"])
        self.assertEqual(len(data["entries"]), 1)

    def test_hash_chain_links_prev_to_next(self) -> None:
        e1 = self.svc.record_query_evaluation("ed-1", "h1", "Q1", "ALLOWED", {})
        e2 = self.svc.record_query_evaluation("ed-1", "h1", "Q2", "ALLOWED", {})
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        self.assertNotEqual(e1.entry_hash, e2.entry_hash)
