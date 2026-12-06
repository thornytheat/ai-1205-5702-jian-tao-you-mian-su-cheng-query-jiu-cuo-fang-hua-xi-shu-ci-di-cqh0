"""End-to-end integration tests for CeramicQueryPipeline, CLI, and ThreadingHTTPServer API."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ceramic_tile_query.cli import main as cli_main
from ceramic_tile_query.pipeline import CeramicQueryPipeline
from ceramic_tile_query.server import create_http_server


class TestPipelineAndApi(unittest.TestCase):
    """End-to-end sample batch, CLI demo/degraded, and live stdlib HTTP API tests."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime_dir = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_end_to_end_sample_batch_produces_conservation_and_bans(self) -> None:
        pipeline = CeramicQueryPipeline(runtime_dir=self.runtime_dir)
        report = pipeline.run_sample_batch()
        self.assertEqual(report["total_queries"], 14)
        summary = report["verdict_summary"]
        self.assertEqual(summary["ALLOWED"] + summary["WETZONE_BANNED"] + summary["OOD_ABSTAINED"], 14)
        self.assertGreaterEqual(summary["WETZONE_BANNED"], 3)
        self.assertGreaterEqual(summary["OOD_ABSTAINED"], 1)
        self.assertTrue(report["audit_verification"]["chain_valid"])
        self.assertTrue(report["audit_verification"]["conservation_ok"])
        self.assertTrue(Path(report["exported_manifest_path"]).is_file())

    def test_pipeline_idempotent_rerun_does_not_duplicate_seeds(self) -> None:
        p1 = CeramicQueryPipeline(runtime_dir=self.runtime_dir)
        r1 = p1.resolve_query("Ｒ１１防滑通体大理石 吸水率0.3% 卫生间湿区", query_id="Q-IDEM-1")
        p2 = CeramicQueryPipeline(runtime_dir=self.runtime_dir)
        r2 = p2.resolve_query("Ｒ１１防滑通体大理石 吸水率0.3% 卫生间湿区", query_id="Q-IDEM-1")
        self.assertEqual(r1["standard_equivalence_rewrite"], r2["standard_equivalence_rewrite"])
        self.assertEqual(r1["verdict"], r2["verdict"])

    def test_cli_demo_and_degraded_commands_exit_zero(self) -> None:
        buf_demo = io.StringIO()
        buf_deg = io.StringIO()
        with contextlib.redirect_stdout(buf_demo):
            rc_demo = cli_main(["--runtime-dir", self.runtime_dir, "demo"])
        with contextlib.redirect_stdout(buf_deg):
            rc_deg = cli_main(["--runtime-dir", self.runtime_dir, "degraded"])
        self.assertEqual(rc_demo, 0)
        self.assertEqual(rc_deg, 0)
        demo_out = json.loads(buf_demo.getvalue())
        deg_out = json.loads(buf_deg.getvalue())
        self.assertEqual(demo_out["mode"], "demo")
        self.assertTrue(deg_out["guard_45_nfkc_offsets"]["offset_verified"])
        self.assertTrue((Path(self.runtime_dir) / "exports" / "demo_run_manifest.json").is_file())
        self.assertTrue((Path(self.runtime_dir) / "exports" / "degraded_run_manifest.json").is_file())

    def test_http_server_routes_resolve_and_conflict_status(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, runtime_dir=self.runtime_dir)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz") as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes") as resp:
                self.assertEqual(resp.status, 200)
                routes_data = json.loads(resp.read().decode("utf-8"))
                paths = {r["path"] for r in routes_data["routes"]}
                self.assertIn("/api/v1/ceramic/pipeline/resolve", paths)

            req_payload = json.dumps(
                {
                    "query_id": "Q-HTTP-BAN",
                    "foreman_id": "FM-HTTP-1",
                    "raw_query": "亮面抛釉砖 吸水率3.5% R9 铺淋浴房地面",
                    "zone_hint": "SHOWER_FLOOR",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/ceramic/pipeline/resolve",
                data=req_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["verdict"], "WETZONE_BANNED")
                self.assertEqual(body["wetzone_ban_order"]["ban_title"], "湿区低防滑禁代单")

            # Test HTTP 409 Conflict on stale optimistic lock version
            stale_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/ceramic/rollout/transition",
                data=json.dumps(
                    {
                        "edition_id": "ed-2026-12-canary",
                        "expected_version": 999,
                        "canary_pct": 55,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(stale_req)
            self.assertEqual(ctx.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_http_server_lattice_cycle_returns_422(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, runtime_dir=self.runtime_dir)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/ceramic/lattice/rewrite",
                data=json.dumps(
                    {
                        "query_terms": [["全瓷", "BODY", "PORCELAIN"]],
                        "rules": [
                            {"src": "A", "dst": "B", "weight": 0.9, "slot": "BODY"},
                            {"src": "B", "dst": "A", "weight": 0.9, "slot": "BODY"},
                        ],
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 422)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_degraded_suite_reports_all_traps_verified(self) -> None:
        pipeline = CeramicQueryPipeline(runtime_dir=self.runtime_dir)
        res = pipeline.run_degraded_suite()
        self.assertTrue(res["guard_45_nfkc_offsets"]["offset_verified"])
        self.assertTrue(res["guard_20_alias_cycles"]["has_cycle"])
        self.assertEqual(res["guard_25_policy_overlaps"]["overlap_count"], 1)
        self.assertTrue(res["guard_31_extreme_softmax"]["sum_is_one"])
        self.assertTrue(res["guard_44_ood_rejection"]["ood_rejected"])
        self.assertTrue(res["guard_26_54_rollout_propagation"]["stale_version_rejected"])
        self.assertFalse(res["wetzone_ban_order"]["allowed"])
        self.assertTrue(res["audit_verification"]["chain_valid"])
