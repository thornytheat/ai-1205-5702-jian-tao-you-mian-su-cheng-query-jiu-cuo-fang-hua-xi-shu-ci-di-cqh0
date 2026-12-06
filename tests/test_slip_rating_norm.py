"""Standalone unit tests for slip_rating_norm (M2)."""

from __future__ import annotations

import unittest

from ceramic_tile_query.slip_rating_norm import (
    SlipNormalizationInput,
    SlipRatingNormService,
    classify_iso_10545_3_absorption,
    map_ptv_to_din,
    map_ramp_angle_to_din,
)


class TestSlipRatingNorm(unittest.TestCase):
    """DIN 51130, BS 7976 PTV, DIN 51097, and ISO 10545-3 exact boundary tests."""

    def setUp(self) -> None:
        self.svc = SlipRatingNormService()

    def test_iso_10545_3_exact_boundaries(self) -> None:
        self.assertEqual(classify_iso_10545_3_absorption(0.5), "BIa")
        self.assertEqual(classify_iso_10545_3_absorption(0.5001), "BIb")
        self.assertEqual(classify_iso_10545_3_absorption(3.0), "BIb")
        self.assertEqual(classify_iso_10545_3_absorption(3.01), "BIIa")
        self.assertEqual(classify_iso_10545_3_absorption(6.0), "BIIa")
        self.assertEqual(classify_iso_10545_3_absorption(10.0), "BIIb")
        self.assertEqual(classify_iso_10545_3_absorption(10.05), "BIII")

    def test_negative_absorption_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            classify_iso_10545_3_absorption(-0.1)

    def test_din_ramp_angle_half_open_intervals(self) -> None:
        self.assertEqual(map_ramp_angle_to_din(5.9), "UNRATED_SLIP")
        self.assertEqual(map_ramp_angle_to_din(6.0), "R9")
        self.assertEqual(map_ramp_angle_to_din(10.0), "R10")
        self.assertEqual(map_ramp_angle_to_din(18.99), "R10")
        self.assertEqual(map_ramp_angle_to_din(19.0), "R11")
        self.assertEqual(map_ramp_angle_to_din(27.0), "R12")
        self.assertEqual(map_ramp_angle_to_din(35.0), "R13")

    def test_ptv_mapping_thresholds(self) -> None:
        self.assertEqual(map_ptv_to_din(14.0), "UNRATED_SLIP")
        self.assertEqual(map_ptv_to_din(22.0), "R9")
        self.assertEqual(map_ptv_to_din(30.0), "R10")
        self.assertEqual(map_ptv_to_din(36.0), "R11")
        self.assertEqual(map_ptv_to_din(48.0), "R12")
        self.assertEqual(map_ptv_to_din(58.0), "R13")

    def test_conservative_conflict_arbitration_caps_inflated_claim(self) -> None:
        # Claimed R11 but measured PTV=22 (R9): conservative safety minimum must resolve to R9.
        profile = self.svc.normalize(
            SlipNormalizationInput(
                din_grade="R11",
                ptv=22.0,
                absorption_pct=0.45,
            )
        )
        self.assertEqual(profile.din_grade, "R9")
        self.assertEqual(profile.iso_absorption_band, "BIa")
        self.assertTrue(any("SLIP_SIGNAL_CONFLICT" in c for c in profile.conflicts))

    def test_dialect_fallback_and_equivalence_formula(self) -> None:
        profile = self.svc.normalize_from_dict(
            {
                "dialect_hints": ["PORCELAIN_BIa", "LIMESTONE_MATTE_GRIP"],
                "absorption_pct": 0.3,
            }
        )
        self.assertEqual(profile.din_grade, "R11")
        self.assertEqual(profile.barefoot_grade, "B")
        self.assertEqual(profile.iso_absorption_band, "BIa")
        self.assertIn("ISO_10545_3:BIa(E<=0.5%)", profile.equivalence_formula)
        self.assertIn("DIN_51130:R11", profile.equivalence_formula)

    def test_grade_comparison_helper(self) -> None:
        self.assertTrue(self.svc.compare_din_grades("R12", "R11"))
        self.assertTrue(self.svc.compare_din_grades("R11", "R11"))
        self.assertFalse(self.svc.compare_din_grades("R10", "R11"))
