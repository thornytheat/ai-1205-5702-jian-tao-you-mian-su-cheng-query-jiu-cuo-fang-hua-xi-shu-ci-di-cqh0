"""Standalone unit tests for porosity_fit_ranker (M5, , )."""

from __future__ import annotations

import math
import unittest
from decimal import Decimal, getcontext

from ceramic_tile_query.porosity_fit_ranker import (
    CeramicSkuProfile,
    PorosityFitRankerService,
    PorosityQueryTarget,
    expected_calibration_error,
    fit_temperature_nll,
    helmholtz_free_energy,
    stable_logsumexp,
    temperature_scaled_softmax,
)


class TestPorosityFitRanker(unittest.TestCase):
    """Numerical stability (Decimal oracle), temperature ECE calibration, and OOD energy tests."""

    def setUp(self) -> None:
        self.svc = PorosityFitRankerService(default_temperature=1.48, ood_energy_threshold=-1.35)
        self.catalog = [
            CeramicSkuProfile(
                "TILE-LM-R11-01",
                "高止滑莱姆石通体瓷质砖",
                "PORCELAIN",
                "LIMESTONE_MATTE_GRIP",
                0.28,
                "R11",
                "B",
                40.0,
                2450.0,
                ("SHOWER_FLOOR", "KITCHEN_WET"),
                ("莱姆石", "通体大理石", "全瓷", "防滑"),
            ),
            CeramicSkuProfile(
                "TILE-GL-R09-05",
                "全抛釉镜面金丝玉瓷质砖",
                "PORCELAIN",
                "POLISHED_GLAZE",
                0.18,
                "R9",
                "NONE",
                19.0,
                2300.0,
                ("DRY_LIVING",),
                ("全抛釉", "抛釉砖", "亮面"),
            ),
        ]

    def test_extreme_logits_vs_decimal_oracle(self) -> None:
        # naive math.exp(800.0) overflows float64; shift-invariant softmax matches Decimal oracle <1e-6.
        logits = [800.0, 798.5, -800.0]
        with self.assertRaises(OverflowError):
            _ = [math.exp(x) for x in logits]

        probs = temperature_scaled_softmax(logits, temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

        getcontext().prec = 80
        m = Decimal(max(logits))
        d_exps = [(Decimal(str(x)) - m).exp() for x in logits]
        d_sum = sum(d_exps)
        d_probs = [float(val / d_sum) for val in d_exps]
        for p, ref in zip(probs, d_probs):
            self.assertLess(abs(p - ref), 1e-6)

        lse = stable_logsumexp(logits)
        self.assertTrue(math.isfinite(lse))
        self.assertLess(abs(lse - (800.0 + float(d_sum.ln()))), 1e-6)

    def test_shift_invariance_softmax_property(self) -> None:
        # shifting all logits by a large constant +450 leaves probabilities invariant.
        base = [2.4, 0.8, -1.5]
        shifted = [x + 450.0 for x in base]
        p_base = temperature_scaled_softmax(base, temperature=1.5)
        p_shift = temperature_scaled_softmax(shifted, temperature=1.5)
        for a, b in zip(p_base, p_shift):
            self.assertLess(abs(a - b), 1e-12)

    def test_temperature_scaling_reduces_ece(self) -> None:
        # overconfident uncalibrated logits have higher ECE than fitted temperature-scaled logits.
        logits_val = [
            [5.5, 0.2, 0.0],
            [5.2, 0.3, 0.1],
            [0.1, 5.4, 0.2],
            [0.2, 0.1, 5.3],
            [5.0, 0.4, 0.1],
            [0.2, 5.1, 0.3],
            [0.1, 0.2, 4.9],
            [4.8, 0.5, 0.2],
            [5.0, 0.4, 0.1],  # overconfident wrong prediction (conf ~0.98)
            [0.3, 5.1, 0.1],  # overconfident wrong prediction (conf ~0.98)
            [0.2, 4.8, 0.5],  # overconfident wrong prediction (conf ~0.97)
            [5.1, 0.2, 0.2],
        ]
        labels = [0, 0, 1, 2, 0, 1, 2, 0, 1, 0, 2, 0]
        uncal_probs = [temperature_scaled_softmax(row, temperature=1.0) for row in logits_val]
        ece_before = expected_calibration_error(uncal_probs, labels, num_bins=5)
        best_t = fit_temperature_nll(logits_val, labels, t_min=0.8, t_max=5.0, steps=100)
        cal_probs = [temperature_scaled_softmax(row, temperature=best_t) for row in logits_val]
        ece_after = expected_calibration_error(cal_probs, labels, num_bins=5)
        self.assertGreater(best_t, 1.5)
        self.assertLess(ece_after, ece_before)

    def test_ood_free_energy_rejects_out_of_distribution_query(self) -> None:
        # synthetic non-ceramic OOD input must trigger ood_rejected=True and abstain rather than confident guess.
        ood_target = PorosityQueryTarget(
            query_id="Q-OOD",
            zone="UNKNOWN",
            required_din_rank=0,
            required_barefoot_rank=0,
            target_absorption_pct=None,
            canonical_tokens=(),
            raw_terms=("外星纳米", "太空胶膜"),
            has_ceramic_signal=False,
        )
        res = self.svc.rank(ood_target, "ed-1", "h1", catalog=self.catalog)
        self.assertTrue(res.ood_rejected)
        self.assertTrue(res.abstained)
        self.assertGreater(res.free_energy, res.ood_energy_threshold)

    def test_in_distribution_ceramic_query_ranks_matching_sku_first(self) -> None:
        id_target = PorosityQueryTarget(
            query_id="Q-IN",
            zone="SHOWER_FLOOR",
            required_din_rank=3,
            required_barefoot_rank=2,
            target_absorption_pct=0.3,
            canonical_tokens=("PORCELAIN", "LIMESTONE_MATTE_GRIP"),
            raw_terms=("莱姆石", "全瓷", "防滑"),
            has_ceramic_signal=True,
        )
        res = self.svc.rank(id_target, "ed-1", "h1", catalog=self.catalog)
        self.assertFalse(res.ood_rejected)
        self.assertFalse(res.abstained)
        self.assertEqual(res.candidates[0].sku_id, "TILE-LM-R11-01")
        self.assertLess(res.free_energy, res.ood_energy_threshold)

    def test_invalid_temperature_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            temperature_scaled_softmax([1.0, 2.0], temperature=0.0)
        with self.assertRaises(ValueError):
            helmholtz_free_energy([1.0, 2.0], temperature=-1.0)
