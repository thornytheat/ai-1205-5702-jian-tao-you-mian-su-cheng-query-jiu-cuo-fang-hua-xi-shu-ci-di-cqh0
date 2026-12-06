"""Standalone unit tests for wetzone_ban_guard (M4, )."""

from __future__ import annotations

import unittest

from ceramic_tile_query.wetzone_ban_guard import (
    PolicyWindowOverlapError,
    WetZoneBanGuardService,
    WetZoneCandidateSpec,
    WetZonePolicy,
)


class TestWetZoneBanGuard(unittest.TestCase):
    """Half-open effective-window overlap checks, rule-order invariance, and wet-zone ban orders."""

    def setUp(self) -> None:
        self.svc = WetZoneBanGuardService()
        self.policies = [
            WetZonePolicy(
                policy_id="WZ-SHOWER-2026",
                zone="SHOWER_FLOOR",
                min_din_grade="R11",
                min_barefoot="B",
                max_absorption_pct=0.5,
                effective_from="2026-01-01",
                effective_to="2027-01-01",
                priority=100,
            ),
            WetZonePolicy(
                policy_id="WZ-POOL-2026",
                zone="POOL_DECK",
                min_din_grade="R12",
                min_barefoot="C",
                max_absorption_pct=0.5,
                effective_from="2026-01-01",
                effective_to="2027-01-01",
                priority=110,
            ),
        ]

    def test_overlapping_half_open_windows_detected(self) -> None:
        # overlapping [2026-01-01, 2026-09-01) and [2026-06-01, 2027-01-01) must fail strict load.
        overlapping = [
            WetZonePolicy("WZ-V1", "SHOWER_FLOOR", "R10", "A", 3.0, "2026-01-01", "2026-09-01", 80),
            WetZonePolicy("WZ-V2", "SHOWER_FLOOR", "R11", "B", 0.5, "2026-06-01", "2027-01-01", 100),
        ]
        conflicts = self.svc.check_window_overlaps(overlapping)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["overlap_window"], ["2026-06-01", "2026-09-01"])
        with self.assertRaises(PolicyWindowOverlapError):
            self.svc.load_policies("ed-ov", "h-ov", overlapping, strict_windows=True)

    def test_adjacent_half_open_windows_allowed(self) -> None:
        # [2026-01-01, 2026-06-01) and [2026-06-01, 2027-01-01) touch at boundary without overlap.
        adjacent = [
            WetZonePolicy("WZ-H1", "SHOWER_FLOOR", "R10", "A", 1.0, "2026-01-01", "2026-06-01", 80),
            WetZonePolicy("WZ-H2", "SHOWER_FLOOR", "R11", "B", 0.5, "2026-06-01", "2027-01-01", 100),
        ]
        self.assertEqual(self.svc.check_window_overlaps(adjacent), [])
        self.svc.load_policies("ed-adj", "h-adj", adjacent, strict_windows=True)
        spec = WetZoneCandidateSpec("Q1", "SHOWER_FLOOR", "R10", "A", 0.4, "BIa", eval_date="2026-06-01")
        verdict = self.svc.evaluate(spec, "ed-adj", "h-adj")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.applied_policy_id, "WZ-H2")

    def test_rule_order_invariance_under_priority_arbitration(self) -> None:
        # Reversing input policy order must yield identical verdict and applied policy.
        p_a = WetZonePolicy("WZ-LOW", "SHOWER_FLOOR", "R10", "A", 3.0, "2026-01-01", "2027-01-01", 50)
        p_b = WetZonePolicy("WZ-HIGH", "SHOWER_FLOOR", "R11", "B", 0.5, "2026-06-01", "2027-01-01", 120)
        spec = WetZoneCandidateSpec("Q-INV", "SHOWER_FLOOR", "R10", "A", 0.4, "BIa", eval_date="2026-12-05")
        v1 = self.svc.evaluate(spec, "ed-1", "h1", policies=[p_a, p_b], strict_windows=False)
        v2 = self.svc.evaluate(spec, "ed-2", "h2", policies=[p_b, p_a], strict_windows=False)
        self.assertEqual(v1.allowed, v2.allowed)
        self.assertEqual(v1.applied_policy_id, "WZ-HIGH")
        self.assertEqual(v2.applied_policy_id, "WZ-HIGH")

    def test_wetzone_ban_order_issued_for_low_slip_and_high_porosity(self) -> None:
        spec = WetZoneCandidateSpec("Q-BAN", "SHOWER_FLOOR", "R9", "NONE", 3.5, "BIIa", eval_date="2026-12-05")
        order = self.svc.evaluate(spec, "ed-std", "h-std", policies=self.policies)
        self.assertFalse(order.allowed)
        self.assertEqual(order.ban_title, "湿区低防滑禁代单")
        self.assertTrue(order.ban_order_id.startswith("BAN-"))
        self.assertEqual(len(order.violated_clauses), 3)

    def test_compliant_porcelain_r11_passes_shower_floor(self) -> None:
        spec = WetZoneCandidateSpec("Q-OK", "SHOWER_FLOOR", "R11", "B", 0.28, "BIa", eval_date="2026-12-05")
        order = self.svc.evaluate(spec, "ed-std", "h-std", policies=self.policies)
        self.assertTrue(order.allowed)
        self.assertIsNone(order.ban_order_id)
        self.assertEqual(order.violated_clauses, ())

    def test_dry_zone_without_policy_passes(self) -> None:
        spec = WetZoneCandidateSpec("Q-DRY", "DRY_LIVING", "R9", "NONE", 0.2, "BIa", eval_date="2026-12-05")
        order = self.svc.evaluate(spec, "ed-std", "h-std", policies=self.policies)
        self.assertTrue(order.allowed)
        self.assertIsNone(order.applied_policy_id)
