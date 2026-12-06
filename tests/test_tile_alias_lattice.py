"""Standalone unit tests for tile_alias_lattice (M3, , )."""

from __future__ import annotations

import unittest

from ceramic_tile_query.tile_alias_lattice import (
    AliasCycleError,
    AliasRule,
    StaleLatticeCacheError,
    TileAliasLatticeService,
    is_valid_bio_sequence,
)


class TestTileAliasLattice(unittest.TestCase):
    """Tarjan SCC cycle detection, BIO transition mask, length-normalized beam, and cache tests."""

    def setUp(self) -> None:
        self.svc = TileAliasLatticeService(beam_width=4, length_alpha=0.65, max_ngram_repeat=1)
        self.clean_rules = [
            AliasRule("通体大理石", "FULL_BODY_MARBLE_GLAZE", 0.94, "FINISH"),
            AliasRule("全瓷", "PORCELAIN_BIa", 0.96, "BODY"),
            AliasRule("止滑", "SLIP_GUARD_MIN_R11", 0.90, "SLIP"),
            AliasRule("莱姆石", "LIMESTONE_MATTE_GRIP", 0.95, "FINISH"),
        ]

    def test_tarjan_scc_detects_multinode_cycle(self) -> None:
        # 3-node alias cycle must be detected without recursion overflow.
        cyclic = [
            AliasRule("全瓷砖", "玻化砖", 0.9, "BODY"),
            AliasRule("玻化砖", "抛光通体砖", 0.9, "BODY"),
            AliasRule("抛光通体砖", "全瓷砖", 0.9, "BODY"),
        ]
        report = self.svc.check_cycles(cyclic)
        self.assertTrue(report.has_cycle)
        self.assertGreaterEqual(len(report.cycles), 1)
        with self.assertRaises(AliasCycleError):
            self.svc.load_edition_lattice("ed-bad", "hash-bad", cyclic)

    def test_tarjan_scc_detects_self_loop(self) -> None:
        # direct self-loop A -> A must trigger AliasCycleError.
        self_loop = [AliasRule("柔光砖", "柔光砖", 0.85, "FINISH")]
        report = self.svc.check_cycles(self_loop)
        self.assertTrue(report.has_cycle)
        self.assertIn("柔光砖", report.self_loops)

    def test_length_normalized_beam_retains_multi_slot_constraints(self) -> None:
        # beam search must retain BODY, FINISH, ABSORPTION, SLIP, and ZONE rather than collapsing short.
        terms = [
            ("全瓷", "BODY", "PORCELAIN_BIa"),
            ("通体大理石", "FINISH", "FULL_BODY_MARBLE_GLAZE"),
            ("BIa", "ABSORPTION", "BIa(E<=0.5%)"),
            ("R11", "SLIP", "R11(BAREFOOT_B)"),
            ("SHOWER_FLOOR", "ZONE", "SHOWER_FLOOR"),
        ]
        res = self.svc.decode("ed-clean", "hash-1", terms, rules=self.clean_rules)
        best = res.best_hypothesis
        self.assertEqual(len(best.canonical_tokens), 5)
        self.assertTrue(best.valid_transitions)
        self.assertEqual(set(best.slot_assignments.keys()), {"BODY", "FINISH", "ABSORPTION", "SLIP", "ZONE"})

    def test_ngram_repeat_blocking_and_bio_transition_mask(self) -> None:
        # repeated canonical terms are blocked and illegal BIO transitions O -> I-BODY are rejected.
        self.assertFalse(is_valid_bio_sequence(["O", "I-BODY"]))
        self.assertFalse(is_valid_bio_sequence(["B-BODY", "I-FINISH"]))
        self.assertTrue(is_valid_bio_sequence(["B-BODY", "B-FINISH", "B-SLIP"]))
        terms = [
            ("全瓷", "BODY", "PORCELAIN_BIa"),
            ("全瓷", "BODY", "PORCELAIN_BIa"),
            ("莱姆石", "FINISH", "LIMESTONE_MATTE_GRIP"),
        ]
        res = self.svc.decode("ed-clean", "hash-1", terms, rules=self.clean_rules)
        tokens = res.best_hypothesis.canonical_tokens
        self.assertEqual(tokens.count("PORCELAIN_BIa"), 1)
        self.assertIn("LIMESTONE_MATTE_GRIP", tokens)

    def test_edition_cache_hit_and_stale_hash_rejection(self) -> None:
        self.svc.load_edition_lattice("ed-1", "h1", self.clean_rules)
        terms = [("全瓷", "BODY", "PORCELAIN_BIa")]
        res = self.svc.decode("ed-1", "h1", terms)
        self.assertTrue(res.cache_hit)
        with self.assertRaises(StaleLatticeCacheError):
            self.svc.decode("ed-1", "h1", terms, expected_active_hash="h2-newer")

    def test_invalidate_cache_evicts_old_hashes(self) -> None:
        self.svc.load_edition_lattice("ed-1", "h1", self.clean_rules)
        evicted = self.svc.invalidate_cache(edition_id="ed-1", config_hash="h2", reason="test_bump")
        self.assertEqual(evicted, 1)
        with self.assertRaises(StaleLatticeCacheError):
            self.svc.decode("ed-1", "h1", [("全瓷", "BODY", "PORCELAIN_BIa")])
