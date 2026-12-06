"""Standalone unit tests for tile_lexicon_rollout (M6, , )."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ceramic_tile_query.ceramic_audit_vault import CeramicAuditVaultService
from ceramic_tile_query.core import CeramicWalStore, read_json_file, resolve_project_root
from ceramic_tile_query.porosity_fit_ranker import PorosityFitRankerService
from ceramic_tile_query.tile_alias_lattice import TileAliasLatticeService
from ceramic_tile_query.tile_lexicon_rollout import StaleEditionError, TileLexiconRolloutService
from ceramic_tile_query.wetzone_ban_guard import WetZoneBanGuardService


class TestTileLexiconRollout(unittest.TestCase):
    """Canary percentage routing, optimistic version locking, and cross-module cache invalidation tests."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CeramicWalStore(Path(self.tmp.name) / "rollout.sqlite3")
        self.lattice = TileAliasLatticeService()
        self.wetzone = WetZoneBanGuardService()
        self.ranker = PorosityFitRankerService()
        self.audit = CeramicAuditVaultService(self.store)
        self.svc = TileLexiconRolloutService(
            store=self.store,
            lattice_service=self.lattice,
            wetzone_service=self.wetzone,
            ranker_service=self.ranker,
            audit_service=self.audit,
        )
        seed_path = resolve_project_root() / "sample_data" / "lexicon_editions_seed.json"
        self.seed = read_json_file(seed_path)
        self.catalog = read_json_file(resolve_project_root() / "sample_data" / "ceramic_sku_catalog.json")
        self.svc.seed_from_dict(self.seed)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_optimistic_lock_rejects_stale_version(self) -> None:
        # stale expected_version must raise StaleEditionError without overwriting newer state.
        ed = self.svc.get_edition("ed-2026-12-canary")
        self.svc.adjust_canary_or_patch(
            edition_id=ed.edition_id,
            expected_version=ed.version,
            canary_pct=50,
            reason="bump_to_50",
        )
        with self.assertRaises(StaleEditionError):
            self.svc.adjust_canary_or_patch(
                edition_id=ed.edition_id,
                expected_version=ed.version,  # stale!
                canary_pct=10,
                reason="stale_overwrite_attempt",
            )
        refreshed = self.svc.get_edition(ed.edition_id)
        self.assertEqual(refreshed.canary_pct, 50)
        self.assertEqual(refreshed.version, ed.version + 1)

    def test_cross_module_cache_invalidation_on_canary_update(self) -> None:
        # updating edition config invalidates caches in lattice, wetzone, and ranker and logs to audit vault.
        ed = self.svc.get_edition("ed-2026-12-canary")
        self.lattice.load_edition_lattice(ed.edition_id, ed.config_hash, ed.payload["alias_rules"])
        self.wetzone.load_policies(ed.edition_id, ed.config_hash, ed.payload["wetzone_policies"])
        self.ranker.load_catalog(ed.edition_id, ed.config_hash, self.catalog)

        receipt = self.svc.adjust_canary_or_patch(
            edition_id=ed.edition_id,
            expected_version=ed.version,
            payload_patch={"temperature": 1.62},
            reason="tune_temperature",
        )
        self.assertEqual(receipt.evicted_caches["tile_alias_lattice"], 1)
        self.assertEqual(receipt.evicted_caches["wetzone_ban_guard"], 1)
        self.assertEqual(receipt.evicted_caches["porosity_fit_ranker"], 1)
        self.assertIsNotNone(receipt.audit_entry_id)
        entries = self.audit.list_entries(event_type="ROLLOUT_CHANGE")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].config_hash, receipt.config_hash)

    def test_deterministic_canary_percentage_routing(self) -> None:
        # Routing is deterministic for a fixed key and scales monotonically with canary_pct.
        d1 = self.svc.route_query("FM-100:Q1")
        d2 = self.svc.route_query("FM-100:Q1")
        self.assertEqual(d1.bucket, d2.bucket)
        self.assertEqual(d1.selected_edition_id, d2.selected_edition_id)

        canary_hits_25 = sum(1 for i in range(200) if self.svc.route_query(f"FM-{i}").is_canary)
        ed = self.svc.get_edition("ed-2026-12-canary")
        self.svc.adjust_canary_or_patch(ed.edition_id, expected_version=ed.version, canary_pct=75)
        canary_hits_75 = sum(1 for i in range(200) if self.svc.route_query(f"FM-{i}").is_canary)
        self.assertGreater(canary_hits_75, canary_hits_25)

    def test_full_promotion_pins_baseline_and_zeros_canary(self) -> None:
        ed = self.svc.get_edition("ed-2026-12-canary")
        receipt = self.svc.adjust_canary_or_patch(
            edition_id=ed.edition_id,
            expected_version=ed.version,
            canary_pct=100,
            status="ACTIVE_BASELINE",
            reason="promote_canary",
        )
        self.assertEqual(receipt.action, "FULL_PROMOTE")
        status = self.svc.get_rollout_status()
        self.assertEqual(status["pointer"]["baseline_edition"], "ed-2026-12-canary")
        self.assertEqual(status["pointer"]["canary_pct"], 0)

    def test_rollback_restores_stable_baseline_and_purges_caches(self) -> None:
        ed = self.svc.get_edition("ed-2026-12-canary")
        self.lattice.load_edition_lattice(ed.edition_id, ed.config_hash, ed.payload["alias_rules"])
        receipt = self.svc.rollback("ed-2026-11-stable", reason="incident_rollback")
        self.assertEqual(receipt.action, "ROLLBACK")
        self.assertEqual(receipt.evicted_caches["tile_alias_lattice"], 1)
        status = self.svc.get_rollout_status()
        self.assertEqual(status["pointer"]["baseline_edition"], "ed-2026-11-stable")
        self.assertEqual(status["pointer"]["canary_pct"], 0)

    def test_invalid_canary_pct_raises_value_error(self) -> None:
        ed = self.svc.get_edition("ed-2026-12-canary")
        with self.assertRaises(ValueError):
            self.svc.adjust_canary_or_patch(ed.edition_id, expected_version=ed.version, canary_pct=120)
