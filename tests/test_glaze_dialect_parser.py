"""Standalone unit tests for glaze_dialect_parser (M1, )."""

from __future__ import annotations

import unittest

from ceramic_tile_query.glaze_dialect_parser import GlazeDialectParserService


class TestGlazeDialectParser(unittest.TestCase):
    """Contract, NFKC offset alignment, and boundary tests for glaze dialect scanning."""

    def setUp(self) -> None:
        self.svc = GlazeDialectParserService()

    def test_nfkc_fullwidth_emoji_raw_offsets(self) -> None:
        # full-width R11, emoji 🔥, full-width 0.5%, and ideographic space must not shift raw offsets.
        raw = "Ｒ１１防滑🔥通体大理石｜吸水率≤０．５％　卫生间湿区"
        parsed = self.svc.parse_query(raw, query_id="Q-T45")
        self.assertTrue(parsed.offset_verified)
        self.assertEqual(parsed.extracted_din_grade, "R11")
        self.assertEqual(parsed.extracted_absorption_pct, 0.5)
        self.assertEqual(parsed.extracted_absorption_comparator, "<=")
        self.assertEqual(parsed.inferred_zone, "SHOWER_FLOOR")
        check = self.svc.verify_raw_offsets(parsed)
        self.assertTrue(check["verified"])
        for tok in parsed.tokens:
            self.assertEqual(raw[tok.raw_start:tok.raw_end], tok.raw_slice)

    def test_combining_marks_and_compatibility_ligatures(self) -> None:
        # Unicode combining accent and compatibility ligatures preserve exact slice boundaries.
        raw = "e\u0301全抛釉\u3000PTV３８\u3000吸水率0.28%"
        parsed = self.svc.parse_query(raw, query_id="Q-COMB")
        self.assertTrue(parsed.offset_verified)
        self.assertEqual(parsed.extracted_ptv, 38.0)
        self.assertEqual(parsed.extracted_absorption_pct, 0.28)
        for tok in parsed.tokens:
            self.assertEqual(raw[tok.raw_start:tok.raw_end], tok.raw_slice)

    def test_barefoot_and_ramp_angle_extraction(self) -> None:
        raw = "赤脚C级 麻面仿古 坡度角28.5° 泳池溢水区"
        parsed = self.svc.parse_query(raw, query_id="Q-ANGLE")
        self.assertEqual(parsed.extracted_barefoot_grade, "C")
        self.assertEqual(parsed.extracted_ramp_angle, 28.5)
        self.assertEqual(parsed.inferred_zone, "POOL_DECK")
        hints = {t.canonical_hint for t in parsed.tokens}
        self.assertIn("FLAMED_ANTIQUE_GRIP", hints)

    def test_iso_band_and_comparator_variants(self) -> None:
        raw = "瓷片泡水砖 BIII 吸水率>10.0% 浴室地"
        parsed = self.svc.parse_query(raw, query_id="Q-BIII")
        self.assertEqual(parsed.extracted_absorption_band, "BIII")
        self.assertEqual(parsed.extracted_absorption_comparator, ">")
        self.assertEqual(parsed.extracted_absorption_pct, 10.0)
        self.assertEqual(parsed.inferred_zone, "SHOWER_FLOOR")

    def test_empty_and_whitespace_query_graceful(self) -> None:
        parsed = self.svc.parse_query("   \u3000  ", query_id="Q-EMPTY")
        self.assertEqual(parsed.tokens, ())
        self.assertIn("EMPTY_QUERY", parsed.diagnostics)
        self.assertTrue(parsed.offset_verified)

    def test_non_ceramic_ood_text_produces_zero_tokens(self) -> None:
        raw = "外星纳米自修复液体地板 零摩擦太空胶膜 99999Hz"
        parsed = self.svc.parse_query(raw, query_id="Q-OOD")
        self.assertEqual(parsed.tokens, ())
        self.assertIn("NO_CERAMIC_TOKENS_DETECTED", parsed.diagnostics)

    def test_zone_override_takes_precedence_when_explicit(self) -> None:
        raw = "微水泥 柔光 吸水率0.3%"
        parsed = self.svc.parse_query(raw, query_id="Q-ZONE", zone_hint="DRY_LIVING")
        self.assertEqual(parsed.inferred_zone, "DRY_LIVING")
