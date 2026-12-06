"""End-to-end hotfix integration tests through CeramicQueryPipeline and the CLI surface."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ceramic_tile_query.cli import main as cli_main
from ceramic_tile_query.pipeline import CeramicQueryPipeline
from ceramic_tile_query.tile_lexicon_rollout import HOTFIX_PUBLISHED, HOTFIX_REJECTED

CANARY_EDITION = "ed-2026-12-canary"
BASELINE_EDITION = "ed-2026-11-stable"


class TestHotfixPipelineIntegration(unittest.TestCase):
    """The full 7-module pipeline pins one rule version even while hotfixes are published."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime_dir = self.tmp.name
        self.pipeline = CeramicQueryPipeline(runtime_dir=self.runtime_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _resolve_canary_query(self) -> dict:
        # Find a foreman key routed to the canary edition so hotfix changes are observable.
        key = next(
            f"FM-E2E-{i}"
            for i in range(100)
            if self.pipeline.rollout_service.route_query(f"FM-E2E-{i}:Q1").selected_edition_id
            == CANARY_EDITION
        )
        foreman = key
        return self.pipeline.resolve_query(
            raw_query="亮面抛釉砖 吸水率0.3% R11 铺淋浴房地面",
            query_id="Q-E2E-1",
            foreman_id=foreman,
            zone_hint="SHOWER_FLOOR",
        )

    def test_pipeline_stages_share_one_version_before_and_after_hotfix(self) -> None:
        before = self._resolve_canary_query()
        routed_hash = before["routing"]["config_hash"]
        self.assertEqual(before["lattice_rewrite"]["config_hash"], routed_hash)
        self.assertEqual(before["wetzone_ban_order"]["config_hash"], routed_hash)
        self.assertEqual(before["porosity_ranking"]["config_hash"], routed_hash)

        ed = self.pipeline.rollout_service.get_edition(CANARY_EDITION)
        tuned = [dict(r, weight=min(0.99, float(r["weight"]) + 0.01)) for r in ed.payload["alias_rules"]]
        record = self.pipeline.rollout_service.submit_hotfix(
            "patch-e2e-term", CANARY_EDITION, {"alias_rules": tuned}
        )
        self.assertEqual(record.state, "VERIFIED")
        receipt = self.pipeline.rollout_service.publish_hotfix("patch-e2e-term")
        self.assertEqual(receipt.published_version, ed.version + 1)

        after = self._resolve_canary_query()
        new_hash = after["routing"]["config_hash"]
        self.assertNotEqual(new_hash, routed_hash)
        # Every stage of the post-publish query pins the new hash — no mixed versions.
        self.assertEqual(after["lattice_rewrite"]["config_hash"], new_hash)
        self.assertEqual(after["wetzone_ban_order"]["config_hash"], new_hash)
        self.assertEqual(after["porosity_ranking"]["config_hash"], new_hash)
        self.assertTrue(self.pipeline.audit_service.verify_chain().chain_valid)

    def test_rejected_cyclic_hotfix_leaves_query_results_unchanged(self) -> None:
        before = self._resolve_canary_query()
        cyclic_patch = {
            "alias_rules": [
                {"src": "全瓷", "dst": "玻化砖", "weight": 0.95, "slot": "BODY"},
                {"src": "玻化砖", "dst": "全瓷", "weight": 0.91, "slot": "BODY"},
            ]
        }
        record = self.pipeline.rollout_service.submit_hotfix(
            "patch-e2e-cycle", CANARY_EDITION, cyclic_patch
        )
        self.assertEqual(record.state, HOTFIX_REJECTED)
        after = self._resolve_canary_query()
        self.assertEqual(
            after["standard_equivalence_rewrite"], before["standard_equivalence_rewrite"]
        )
        self.assertEqual(after["routing"]["config_hash"], before["routing"]["config_hash"])

    def test_rollback_then_term_hotfix_keeps_zero_traffic_end_to_end(self) -> None:
        self.pipeline.rollout_service.rollback(BASELINE_EDITION, reason="e2e_incident")
        ed = self.pipeline.rollout_service.get_edition(CANARY_EDITION)
        record = self.pipeline.rollout_service.submit_hotfix(
            "patch-e2e-post-rb", CANARY_EDITION, {"temperature": 1.23}
        )
        self.assertEqual(record.state, "VERIFIED")
        receipt = self.pipeline.rollout_service.publish_hotfix("patch-e2e-post-rb")
        self.assertEqual(receipt.canary_pct, 0)
        # All traffic now resolves to the baseline edition regardless of routing key.
        for i in range(20):
            decision = self.pipeline.rollout_service.route_query(f"FM-RB-{i}")
            self.assertFalse(decision.is_canary)
            self.assertEqual(decision.selected_edition_id, BASELINE_EDITION)
        self.assertEqual(ed.version + 1, receipt.published_version)
        self.assertEqual(
            self.pipeline.rollout_service.get_hotfix_patch("patch-e2e-post-rb").state,
            HOTFIX_PUBLISHED,
        )


class TestHotfixCli(unittest.TestCase):
    """CLI hotfix subcommands emit structured receipts and gate decisions."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime_dir = self.tmp.name
        self.patch_file = Path(self.runtime_dir) / "patch.json"
        self.patch_file.write_text(
            json.dumps({"temperature": 1.27}, ensure_ascii=False), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cli_hotfix_submit_publish_and_gate_flow(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--runtime-dir", self.runtime_dir,
                    "hotfix", "submit",
                    "--patch-id", "patch-cli-1",
                    "--edition-id", CANARY_EDITION,
                    "--patch-file", str(self.patch_file),
                ]
            )
        self.assertEqual(rc, 0)
        submitted = json.loads(buf.getvalue())
        self.assertEqual(submitted["state"], "VERIFIED")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--runtime-dir", self.runtime_dir,
                    "hotfix", "publish",
                    "--patch-id", "patch-cli-1",
                ]
            )
        self.assertEqual(rc, 0)
        receipt = json.loads(buf.getvalue())
        self.assertEqual(receipt["action"], "HOTFIX_PUBLISH")
        self.assertIn("traffic_assignment", receipt)
        self.assertEqual(receipt["traffic_assignment"]["canary_pct"], 25)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--runtime-dir", self.runtime_dir,
                    "hotfix", "list",
                    "--edition-id", CANARY_EDITION,
                ]
            )
        self.assertEqual(rc, 0)
        listing = json.loads(buf.getvalue())
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["patches"][0]["state"], HOTFIX_PUBLISHED)

    def test_cli_pending_hotfix_blocks_traffic_adjustment(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli_main(
                [
                    "--runtime-dir", self.runtime_dir,
                    "hotfix", "submit",
                    "--patch-id", "patch-cli-pending",
                    "--edition-id", CANARY_EDITION,
                    "--patch-file", str(self.patch_file),
                    "--no-verify",
                ]
            )
        gate_buf = io.StringIO()
        with contextlib.redirect_stdout(gate_buf):
            rc = cli_main(
                [
                    "--runtime-dir", self.runtime_dir,
                    "hotfix", "adjust-traffic",
                    "--edition-id", CANARY_EDITION,
                    "--canary-pct", "75",
                ]
            )
        self.assertEqual(rc, 0)
        decision = json.loads(gate_buf.getvalue())
        self.assertFalse(decision["effective"])
        self.assertEqual(decision["reason_code"], "HOTFIX_PENDING_VERIFICATION")
        self.assertEqual(decision["applied_canary_pct"], 25)
        self.assertEqual(decision["effective_edition_id"], CANARY_EDITION)


if __name__ == "__main__":
    unittest.main()
