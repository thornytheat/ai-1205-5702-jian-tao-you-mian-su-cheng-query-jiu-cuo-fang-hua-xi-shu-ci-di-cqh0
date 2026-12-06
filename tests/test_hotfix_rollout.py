"""Unit tests for rule hotfix staging, verification gate, traffic ownership, and same-version snapshots."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from ceramic_tile_query.ceramic_audit_vault import CeramicAuditVaultService
from ceramic_tile_query.core import CeramicWalStore, read_json_file, resolve_project_root
from ceramic_tile_query.porosity_fit_ranker import PorosityFitRankerService
from ceramic_tile_query.tile_alias_lattice import TileAliasLatticeService
from ceramic_tile_query.tile_lexicon_rollout import (
    HOTFIX_PENDING,
    HOTFIX_PUBLISHED,
    HOTFIX_REJECTED,
    HOTFIX_SUPERSEDED,
    HOTFIX_VERIFIED,
    HotfixGateError,
    HotfixValidationError,
    RuleVersionDriftError,
    StaleEditionError,
    TileLexiconRolloutService,
)
from ceramic_tile_query.wetzone_ban_guard import WetZoneBanGuardService

CANARY_EDITION = "ed-2026-12-canary"
BASELINE_EDITION = "ed-2026-11-stable"


class HotfixRolloutTestBase(unittest.TestCase):
    """Shared in-memory-ish SQLite rollout wiring with all four sibling services."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CeramicWalStore(Path(self.tmp.name) / "hotfix_rollout.sqlite3")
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
        self.svc.seed_from_dict(self.seed)
        self.valid_rules = list(self.seed["editions"][-1]["alias_rules"])
        self.valid_policies = list(self.seed["editions"][-1]["wetzone_policies"])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def canary_edition(self):
        return self.svc.get_edition(CANARY_EDITION)


class TestHotfixVerificationFailure(HotfixRolloutTestBase):
    """Alias-cycle or wet-zone window overlap rejects the patch and preserves the original edition."""

    def test_alias_cycle_hotfix_is_rejected_and_live_edition_untouched(self) -> None:
        before = self.canary_edition()
        cyclic_patch = {
            "alias_rules": [
                {"src": "全瓷", "dst": "玻化砖", "weight": 0.95, "slot": "BODY"},
                {"src": "玻化砖", "dst": "全瓷", "weight": 0.91, "slot": "BODY"},
            ]
        }
        record = self.svc.submit_hotfix("patch-cycle-1", CANARY_EDITION, cyclic_patch)
        self.assertEqual(record.state, HOTFIX_REJECTED)
        self.assertEqual(record.base_version, before.version)
        self.assertTrue(any(c["reason_code"] == "ALIAS_CYCLE_DETECTED" for c in record.verification_errors))

        after = self.canary_edition()
        self.assertEqual(after.version, before.version)
        self.assertEqual(after.config_hash, before.config_hash)
        self.assertEqual(after.canary_pct, before.canary_pct)
        self.assertEqual(after.payload["alias_rules"], before.payload["alias_rules"])

        # Strict mode surfaces the same outcome as a 422-class validation error.
        with self.assertRaises(HotfixValidationError) as ctx:
            self.svc.submit_hotfix(
                "patch-cycle-2", CANARY_EDITION, cyclic_patch, raise_on_conflict=True
            )
        self.assertEqual(ctx.exception.reason_code, "ALIAS_CYCLE_DETECTED")
        # Even when raising, the rejected patch is persisted for the audit trail.
        self.assertEqual(self.svc.get_hotfix_patch("patch-cycle-2").state, HOTFIX_REJECTED)

    def test_self_loop_alias_hotfix_is_rejected(self) -> None:
        before = self.canary_edition()
        self_loop_patch = {
            "alias_rules": self.valid_rules
            + [{"src": "柔光砖", "dst": "柔光砖", "weight": 0.8, "slot": "FINISH"}]
        }
        record = self.svc.submit_hotfix("patch-self-loop", CANARY_EDITION, self_loop_patch)
        self.assertEqual(record.state, HOTFIX_REJECTED)
        self.assertTrue(
            any(c["reason_code"] == "ALIAS_CYCLE_DETECTED" for c in record.verification_errors)
        )
        self.assertEqual(self.canary_edition().config_hash, before.config_hash)

    def test_wetzone_window_overlap_hotfix_is_rejected_and_live_edition_untouched(self) -> None:
        before = self.canary_edition()
        overlapping = self.valid_policies + [
            {
                "policy_id": "WZ-SHOWER-HOTFIX-OVERLAP",
                "zone": "SHOWER_FLOOR",
                "min_din_grade": "R10",
                "min_barefoot": "A",
                "max_absorption_pct": 3.0,
                "effective_from": "2026-06-01",
                "effective_to": "2026-12-31",
                "priority": 50,
            }
        ]
        record = self.svc.submit_hotfix(
            "patch-window-overlap", CANARY_EDITION, {"wetzone_policies": overlapping}
        )
        self.assertEqual(record.state, HOTFIX_REJECTED)
        self.assertTrue(
            any(
                c["reason_code"] == "WETZONE_POLICY_WINDOW_OVERLAP"
                for c in record.verification_errors
            )
        )
        after = self.canary_edition()
        self.assertEqual(after.version, before.version)
        self.assertEqual(after.config_hash, before.config_hash)
        self.assertEqual(after.payload["wetzone_policies"], before.payload["wetzone_policies"])

    def test_adjacent_half_open_windows_do_not_fail_verification(self) -> None:
        adjacent = [
            {
                "policy_id": "WZ-A",
                "zone": "SHOWER_FLOOR",
                "min_din_grade": "R11",
                "min_barefoot": "B",
                "max_absorption_pct": 0.5,
                "effective_from": "2026-01-01",
                "effective_to": "2026-06-01",
                "priority": 100,
            },
            {
                "policy_id": "WZ-B",
                "zone": "SHOWER_FLOOR",
                "min_din_grade": "R11",
                "min_barefoot": "B",
                "max_absorption_pct": 0.5,
                "effective_from": "2026-06-01",
                "effective_to": "2027-01-01",
                "priority": 100,
            },
        ]
        record = self.svc.submit_hotfix("patch-adjacent", CANARY_EDITION, {"wetzone_policies": adjacent})
        self.assertEqual(record.state, HOTFIX_VERIFIED)
        self.assertEqual(record.verification_errors, ())


class TestHotfixPublishReceipt(HotfixRolloutTestBase):
    """Successful publication bumps the version and the receipt names version + traffic ownership."""

    def test_valid_hotfix_publishes_new_version_with_traffic_receipt(self) -> None:
        before = self.canary_edition()
        tuned_rules = [dict(r, weight=min(0.99, float(r["weight"]) + 0.01)) for r in self.valid_rules]
        record = self.svc.submit_hotfix(
            "patch-tune-weights", CANARY_EDITION, {"alias_rules": tuned_rules}
        )
        self.assertEqual(record.state, HOTFIX_VERIFIED)

        receipt = self.svc.publish_hotfix("patch-tune-weights", reason="retune_alias_weights")
        after = self.canary_edition()

        self.assertEqual(receipt.action, "HOTFIX_PUBLISH")
        self.assertEqual(receipt.published_version, before.version + 1)
        self.assertEqual(after.version, before.version + 1)
        self.assertNotEqual(after.config_hash, before.config_hash)
        self.assertEqual(receipt.config_hash, after.config_hash)
        # Term-only hotfix preserves the existing 25% canary traffic split.
        self.assertEqual(receipt.canary_pct, before.canary_pct)
        assignment = receipt.traffic_assignment
        self.assertEqual(assignment["canary_edition_id"], CANARY_EDITION)
        self.assertEqual(assignment["baseline_edition_id"], BASELINE_EDITION)
        self.assertEqual(assignment["canary_pct"], 25)
        self.assertEqual(assignment["baseline_pct"], 75)
        self.assertEqual(assignment["effective_version"], after.version)
        self.assertEqual(self.svc.get_hotfix_patch("patch-tune-weights").state, HOTFIX_PUBLISHED)
        self.assertIn("TERM_ONLY_TRAFFIC_PRESERVED", receipt.diagnostics)
        self.assertIsNotNone(receipt.audit_entry_id)

    def test_unverified_hotfix_cannot_publish(self) -> None:
        record = self.svc.submit_hotfix(
            "patch-pending",
            CANARY_EDITION,
            {"temperature": 1.31},
            verify_now=False,
        )
        self.assertEqual(record.state, HOTFIX_PENDING)
        with self.assertRaises(HotfixGateError) as ctx:
            self.svc.publish_hotfix("patch-pending")
        self.assertEqual(ctx.exception.reason_code, "HOTFIX_NOT_VERIFIED")

        # Close the pending patch before staging another one on the same edition.
        self.svc.verify_hotfix("patch-pending")
        rejected = self.svc.submit_hotfix(
            "patch-bad",
            CANARY_EDITION,
            {"alias_rules": [
                {"src": "A", "dst": "B", "weight": 0.9, "slot": "BODY"},
                {"src": "B", "dst": "A", "weight": 0.9, "slot": "BODY"},
            ]},
        )
        self.assertEqual(rejected.state, HOTFIX_REJECTED)
        with self.assertRaises(HotfixGateError):
            self.svc.publish_hotfix("patch-bad")

    def test_publishing_supersedes_other_open_patches(self) -> None:
        self.svc.submit_hotfix("patch-a", CANARY_EDITION, {"temperature": 1.40}, verify_now=False)
        # Cannot open a second patch while one is pending; verify patch-a first.
        self.svc.verify_hotfix("patch-a")
        self.svc.submit_hotfix("patch-b", CANARY_EDITION, {"ood_energy_threshold": -1.4}, verify_now=False)
        self.svc.verify_hotfix("patch-b")
        self.svc.publish_hotfix("patch-a")
        self.assertEqual(self.svc.get_hotfix_patch("patch-a").state, HOTFIX_PUBLISHED)
        self.assertEqual(self.svc.get_hotfix_patch("patch-b").state, HOTFIX_SUPERSEDED)

    def test_concurrent_version_drift_blocks_publication_via_optimistic_lock(self) -> None:
        self.svc.submit_hotfix("patch-drift", CANARY_EDITION, {"temperature": 1.33})
        # Someone else advances the edition after the patch was staged on the old base version.
        self.svc.adjust_canary_or_patch(
            CANARY_EDITION, expected_version=self.canary_edition().version, canary_pct=30
        )
        with self.assertRaises(StaleEditionError):
            self.svc.publish_hotfix("patch-drift")
        self.assertNotEqual(self.svc.get_hotfix_patch("patch-drift").state, HOTFIX_PUBLISHED)


class TestTrafficAdjustmentGate(HotfixRolloutTestBase):
    """Scheduled traffic moves while a hotfix is unverified must not take effect."""

    def test_pending_hotfix_blocks_scheduled_traffic_adjustment(self) -> None:
        before = self.canary_edition()
        self.svc.submit_hotfix(
            "patch-pending-gate", CANARY_EDITION, {"temperature": 1.29}, verify_now=False
        )
        decision = self.svc.adjust_traffic_with_gate(CANARY_EDITION, requested_canary_pct=60)

        self.assertFalse(decision.effective)
        self.assertEqual(decision.reason_code, "HOTFIX_PENDING_VERIFICATION")
        self.assertEqual(decision.blocking_patch_id, "patch-pending-gate")
        self.assertEqual(decision.blocking_state, HOTFIX_PENDING)
        # Live traffic and version remain exactly as they were.
        self.assertEqual(decision.applied_canary_pct, before.canary_pct)
        self.assertEqual(decision.effective_version, before.version)
        self.assertEqual(decision.config_hash, before.config_hash)
        ptr = self.svc.get_rollout_status()["pointer"]
        self.assertEqual(ptr["canary_pct"], before.canary_pct)
        self.assertEqual(self.canary_edition().version, before.version)
        self.assertIsNone(decision.receipt)
        self.assertIsNotNone(decision.audit_entry_id)

    def test_gate_opens_once_hotfix_is_verified(self) -> None:
        before = self.canary_edition()
        self.svc.submit_hotfix(
            "patch-verified-gate", CANARY_EDITION, {"temperature": 1.29}, verify_now=True
        )
        decision = self.svc.adjust_traffic_with_gate(CANARY_EDITION, requested_canary_pct=60)
        self.assertTrue(decision.effective)
        self.assertEqual(decision.reason_code, "TRAFFIC_ADJUSTMENT_EFFECTIVE")
        self.assertEqual(decision.applied_canary_pct, 60)
        self.assertEqual(decision.effective_version, before.version + 1)
        self.assertIsNotNone(decision.receipt)
        self.assertEqual(self.svc.get_rollout_status()["pointer"]["canary_pct"], 60)

    def test_rejected_hotfix_does_not_block_traffic_but_is_surfaced(self) -> None:
        bad_patch = {
            "alias_rules": [
                {"src": "A", "dst": "B", "weight": 0.9, "slot": "BODY"},
                {"src": "B", "dst": "A", "weight": 0.9, "slot": "BODY"},
            ]
        }
        self.svc.submit_hotfix("patch-rejected-gate", CANARY_EDITION, bad_patch)
        decision = self.svc.adjust_traffic_with_gate(CANARY_EDITION, requested_canary_pct=45)
        self.assertTrue(decision.effective)
        self.assertEqual(decision.applied_canary_pct, 45)
        self.assertTrue(any("REJECTED_PATCH" in d for d in decision.diagnostics))

    def test_routing_uses_live_version_while_hotfix_pending(self) -> None:
        before = self.svc.route_query("FM-GATE:Q1")
        self.svc.submit_hotfix(
            "patch-pending-route", CANARY_EDITION, {"temperature": 1.27}, verify_now=False
        )
        after = self.svc.route_query("FM-GATE:Q1")
        self.assertEqual(after.selected_version, before.selected_version)
        self.assertEqual(after.config_hash, before.config_hash)


class TestRollbackWithdrawsTraffic(HotfixRolloutTestBase):
    """After rollback-to-zero, term-only fixes must never restore withdrawn canary traffic."""

    def test_rollback_zeros_traffic_and_closes_open_hotfixes(self) -> None:
        self.svc.submit_hotfix(
            "patch-open-at-rollback", CANARY_EDITION, {"temperature": 1.27}, verify_now=False
        )
        receipt = self.svc.rollback(BASELINE_EDITION, reason="incident_zero")
        self.assertEqual(receipt.canary_pct, 0)
        ptr = self.svc.get_rollout_status()["pointer"]
        self.assertEqual(ptr["canary_pct"], 0)
        self.assertEqual(ptr["baseline_edition"], BASELINE_EDITION)
        self.assertEqual(
            self.svc.get_hotfix_patch("patch-open-at-rollback").state, HOTFIX_SUPERSEDED
        )
        self.assertIn("WITHDRAWN_TRAFFIC_LOCKED_AGAINST_TERM_FIXES", receipt.diagnostics)

    def test_term_only_hotfix_after_rollback_keeps_zero_traffic(self) -> None:
        self.svc.rollback(BASELINE_EDITION, reason="incident_zero")
        record = self.svc.submit_hotfix(
            "patch-after-rollback", CANARY_EDITION, {"temperature": 1.25}
        )
        self.assertEqual(record.state, HOTFIX_VERIFIED)
        receipt = self.svc.publish_hotfix("patch-after-rollback")
        self.assertEqual(receipt.canary_pct, 0)
        self.assertEqual(receipt.traffic_assignment["canary_pct"], 0)
        self.assertEqual(receipt.traffic_assignment["baseline_pct"], 100)
        self.assertEqual(self.svc.get_rollout_status()["pointer"]["canary_pct"], 0)

    def test_hotfix_cannot_reopen_traffic_after_rollback(self) -> None:
        self.svc.rollback(BASELINE_EDITION, reason="incident_zero")
        self.svc.submit_hotfix("patch-reopen", CANARY_EDITION, {"temperature": 1.25})
        with self.assertRaises(HotfixGateError) as ctx:
            self.svc.publish_hotfix("patch-reopen", canary_pct=25)
        self.assertEqual(ctx.exception.reason_code, "TRAFFIC_WITHDRAWN_BY_ROLLBACK")
        self.assertEqual(self.svc.get_rollout_status()["pointer"]["canary_pct"], 0)
        self.assertNotEqual(self.svc.get_hotfix_patch("patch-reopen").state, HOTFIX_PUBLISHED)

    def test_rollback_then_explicit_new_rollout_can_send_traffic_again(self) -> None:
        self.svc.rollback(BASELINE_EDITION, reason="incident_zero")
        self.svc.submit_hotfix("patch-relaunch", CANARY_EDITION, {"temperature": 1.25})
        self.svc.publish_hotfix("patch-relaunch")  # term-only: stays at 0
        # A deliberate, separately authorized rollout action may re-open traffic.
        decision = self.svc.adjust_traffic_with_gate(CANARY_EDITION, requested_canary_pct=10)
        self.assertTrue(decision.effective)
        self.assertEqual(decision.applied_canary_pct, 10)
        self.assertEqual(self.svc.get_rollout_status()["pointer"]["canary_pct"], 10)


class TestSameVersionSnapshotAndConcurrency(HotfixRolloutTestBase):
    """Routing, alias rewrite, wet-zone decision, and ledger must observe one rule version."""

    def test_route_and_snapshot_returns_consistent_version(self) -> None:
        route, edition = self.svc.route_and_snapshot("FM-SNAP:Q1")
        self.assertEqual(edition.edition_id, route.selected_edition_id)
        self.assertEqual(edition.version, route.selected_version)
        self.assertEqual(edition.config_hash, route.config_hash)

    def test_assert_snapshot_consistency_detects_drift(self) -> None:
        # Pick a routing key that lands on the canary edition, since the hotfix changes that one.
        canary_key = next(
            f"FM-DRIFT:{i}"
            for i in range(100)
            if self.svc.route_query(f"FM-DRIFT:{i}").selected_edition_id == CANARY_EDITION
        )
        route, edition = self.svc.route_and_snapshot(canary_key)
        self.assertEqual(edition.edition_id, CANARY_EDITION)
        stale_hash = route.config_hash
        # A hotfix publication changes the live hash behind the in-flight snapshot.
        self.svc.submit_hotfix("patch-drift-guard", CANARY_EDITION, {"temperature": 1.19})
        self.svc.publish_hotfix("patch-drift-guard")
        # The live edition moved on; a stage still holding the routed snapshot must fail loudly.
        with self.assertRaises(RuleVersionDriftError):
            self.svc.assert_snapshot_consistency(
                edition.edition_id,
                stale_hash,
                stage_observations={"alias_rewrite": stale_hash},
            )
        # Re-routing after publication observes the new, internally consistent version.
        new_route, new_edition = self.svc.route_and_snapshot(canary_key)
        self.assertEqual(new_route.config_hash, new_edition.config_hash)
        self.assertNotEqual(new_route.config_hash, stale_hash)

    def test_concurrent_hotfix_and_traffic_calls_never_mix_versions(self) -> None:
        errors: list[Exception] = []
        barrier = threading.Barrier(4)

        def publish_hotfixes() -> None:
            try:
                barrier.wait()
                for i in range(5):
                    patch_id = f"patch-concurrent-{i}"
                    try:
                        rec = self.svc.submit_hotfix(
                            patch_id, CANARY_EDITION, {"temperature": 1.20 + i * 0.01}
                        )
                        if rec.state == HOTFIX_VERIFIED:
                            self.svc.publish_hotfix(patch_id)
                    except (HotfixGateError, StaleEditionError):
                        continue
            except Exception as exc:  # pragma: no cover - surfaced as test failure
                errors.append(exc)

        def move_traffic() -> None:
            try:
                barrier.wait()
                for i in range(5):
                    try:
                        self.svc.adjust_traffic_with_gate(
                            CANARY_EDITION, requested_canary_pct=(20 + 5 * i)
                        )
                    except HotfixGateError:
                        continue
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        def route_queries() -> None:
            try:
                barrier.wait()
                for i in range(50):
                    # Production semantics: a whole query pins one version; on concurrent
                    # publication drift the request re-routes instead of mixing rule versions.
                    for _attempt in range(5):
                        try:
                            route, edition = self.svc.route_and_snapshot(f"FM-CONC:{i}")
                            self.assertEqual(route.config_hash, edition.config_hash)
                            self.assertEqual(route.selected_version, edition.version)
                            self.svc.assert_snapshot_consistency(
                                edition.edition_id, edition.config_hash
                            )
                            break
                        except RuleVersionDriftError:
                            continue
                    else:  # pragma: no cover - retries always converge under the lock
                        raise AssertionError("snapshot retries exhausted")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [
            threading.Thread(target=publish_hotfixes),
            threading.Thread(target=move_traffic),
            threading.Thread(target=route_queries),
            threading.Thread(target=route_queries),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        self.assertEqual(errors, [])

    def test_traffic_generation_monotonic_and_rollback_marked(self) -> None:
        g0 = self.svc.get_rollout_status()["pointer"]["traffic_generation"]
        ed = self.canary_edition()
        self.svc.adjust_canary_or_patch(
            CANARY_EDITION, expected_version=ed.version, canary_pct=50
        )
        g1 = self.svc.get_rollout_status()["pointer"]["traffic_generation"]
        self.assertEqual(g1, g0 + 1)
        self.svc.rollback(BASELINE_EDITION)
        ptr = self.svc.get_rollout_status()["pointer"]
        self.assertEqual(ptr["traffic_generation"], g1 + 1)
        self.assertEqual(ptr["last_rollback_generation"], ptr["traffic_generation"])
        # A term-only update after rollback must not bump the traffic generation.
        ed2 = self.canary_edition()
        before_gen = ptr["traffic_generation"]
        self.svc.adjust_canary_or_patch(
            CANARY_EDITION, expected_version=ed2.version, payload_patch={"temperature": 1.18}
        )
        self.assertEqual(
            self.svc.get_rollout_status()["pointer"]["traffic_generation"], before_gen
        )


class TestHotfixAuditTrail(HotfixRolloutTestBase):
    """Every hotfix and gate outcome lands in the hash-chained vault."""

    def test_hotfix_lifecycle_events_are_audited(self) -> None:
        self.svc.submit_hotfix("patch-audit-ok", CANARY_EDITION, {"temperature": 1.22})
        self.svc.publish_hotfix("patch-audit-ok")
        self.svc.submit_hotfix(
            "patch-audit-bad",
            CANARY_EDITION,
            {"alias_rules": [
                {"src": "A", "dst": "B", "weight": 0.9, "slot": "BODY"},
                {"src": "B", "dst": "A", "weight": 0.9, "slot": "BODY"},
            ]},
        )
        self.svc.adjust_traffic_with_gate(CANARY_EDITION, requested_canary_pct=70)
        actions = {e.verdict for e in self.audit.list_entries(event_type="ROLLOUT_CHANGE")}
        self.assertIn("HOTFIX_SUBMITTED", actions)
        self.assertIn("HOTFIX_PUBLISH", actions)
        self.assertIn("HOTFIX_REJECTED", actions)
        self.assertIn("HOTFIX_TRAFFIC_APPLIED", actions)
        report = self.audit.verify_chain()
        self.assertTrue(report.chain_valid)


class TestHotfixHttpApi(HotfixRolloutTestBase):
    """HTTP surface for hotfix submission, gate decisions, and receipts."""

    def _start_server(self):
        from ceramic_tile_query.pipeline import CeramicQueryPipeline
        from ceramic_tile_query.server import create_http_server

        pipeline = CeramicQueryPipeline(runtime_dir=self.tmp.name)
        server = create_http_server(host="127.0.0.1", port=0, runtime_dir=self.tmp.name)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread, port

    def test_hotfix_submit_cycle_returns_422_and_gate_blocks_traffic(self) -> None:
        import json as _json

        server, thread, port = self._start_server()
        try:
            bad_body = _json.dumps(
                {
                    "patch_id": "http-patch-cycle",
                    "edition_id": CANARY_EDITION,
                    "payload_patch": {
                        "alias_rules": [
                            {"src": "A", "dst": "B", "weight": 0.9, "slot": "BODY"},
                            {"src": "B", "dst": "A", "weight": 0.9, "slot": "BODY"},
                        ]
                    },
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/ceramic/rollout/hotfix/submit",
                data=bad_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req)
                self.fail("expected HTTP 422")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 422)
                payload = json.loads(exc.read().decode("utf-8"))
                self.assertEqual(payload["error"], "ALIAS_CYCLE_DETECTED")
                self.assertTrue(payload["conflicts"])

            # Stage a pending patch, then confirm the traffic gate reports effective=false.
            pending_body = _json.dumps(
                {
                    "patch_id": "http-patch-pending",
                    "edition_id": CANARY_EDITION,
                    "payload_patch": {"temperature": 1.21},
                    "verify_now": False,
                }
            ).encode("utf-8")
            urllib.request.urlopen(
                urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/v1/ceramic/rollout/hotfix/submit",
                    data=pending_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
            )
            gate_body = _json.dumps(
                {"edition_id": CANARY_EDITION, "canary_pct": 80}
            ).encode("utf-8")
            with urllib.request.urlopen(
                urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/v1/ceramic/rollout/traffic/adjust",
                    data=gate_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
            ) as resp:
                self.assertEqual(resp.status, 200)
                decision = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(decision["effective"])
            self.assertEqual(decision["reason_code"], "HOTFIX_PENDING_VERIFICATION")
            self.assertEqual(decision["effective_edition_id"], CANARY_EDITION)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
