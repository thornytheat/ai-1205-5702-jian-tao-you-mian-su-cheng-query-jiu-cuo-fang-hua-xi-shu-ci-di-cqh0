"""End-to-end orchestration pipeline wiring the seven ceramic_tile_query subpackages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ceramic_tile_query.ceramic_audit_vault import CeramicAuditVaultService
from ceramic_tile_query.core import (
    CeramicRuntimePaths,
    CeramicWalStore,
    atomic_write_json,
    build_runtime_paths,
    load_defaults_config,
    read_json_file,
)
from ceramic_tile_query.glaze_dialect_parser import GlazeDialectParserService
from ceramic_tile_query.porosity_fit_ranker import PorosityFitRankerService, PorosityQueryTarget
from ceramic_tile_query.slip_rating_norm import SlipNormalizationInput, SlipRatingNormService
from ceramic_tile_query.tile_alias_lattice import AliasRule, TileAliasLatticeService
from ceramic_tile_query.tile_lexicon_rollout import RuleVersionDriftError, TileLexiconRolloutService
from ceramic_tile_query.wetzone_ban_guard import WetZoneBanGuardService, WetZoneCandidateSpec, WetZonePolicy


class CeramicQueryPipeline:
    """Stateless-friendly orchestrator operating on read-only seeds and writable TMPDIR state."""

    def __init__(
        self,
        runtime_dir: str | Path | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self.paths: CeramicRuntimePaths = build_runtime_paths(runtime_dir)
        self.defaults: dict[str, Any] = load_defaults_config(config_path)
        self.store = CeramicWalStore(self.paths.db_path)

        beam_cfg = self.defaults.get("beam_search", {})
        cal_cfg = self.defaults.get("calibration", {})

        self.parser_service = GlazeDialectParserService()
        self.slip_service = SlipRatingNormService()
        self.lattice_service = TileAliasLatticeService(
            beam_width=int(beam_cfg.get("beam_width", 5)),
            length_alpha=float(beam_cfg.get("length_alpha", 0.65)),
            max_ngram_repeat=int(beam_cfg.get("max_ngram_repeat", 1)),
        )
        self.wetzone_service = WetZoneBanGuardService()
        self.ranker_service = PorosityFitRankerService(
            default_temperature=float(cal_cfg.get("temperature", 1.48)),
            ood_energy_threshold=float(cal_cfg.get("ood_energy_threshold", -1.35)),
        )
        self.audit_service = CeramicAuditVaultService(self.store)
        self.rollout_service = TileLexiconRolloutService(
            store=self.store,
            lattice_service=self.lattice_service,
            wetzone_service=self.wetzone_service,
            ranker_service=self.ranker_service,
            audit_service=self.audit_service,
        )

        self.seed_data = self._load_seed_json("lexicon_editions_seed.json")
        self.catalog_data: list[dict[str, Any]] = self._load_seed_json("ceramic_sku_catalog.json")
        self.rollout_service.seed_from_dict(self.seed_data)

    def _load_seed_json(self, filename: str) -> Any:
        path = self.paths.project_root / "sample_data" / filename
        if not path.is_file():
            raise FileNotFoundError(f"Missing sample_data seed file: {path}")
        return read_json_file(path)

    def _build_lattice_terms(self, parsed: Any, profile: Any) -> list[tuple[str, str, str]]:
        """Assemble lattice rewrite query terms from dialect, absorption, slip, and zone cues."""
        terms: list[tuple[str, str, str]] = []
        for tok in parsed.tokens:
            if tok.category == "DIALECT_TERM":
                slot = "BODY" if tok.canonical_hint.endswith(("BIa", "BIb", "BIII")) else "FINISH"
                if tok.canonical_hint.startswith("SLIP_GUARD"):
                    slot = "SLIP"
                terms.append((tok.normalized_text, slot, tok.canonical_hint))
        if profile.iso_absorption_band != "UNKNOWN":
            terms.append((profile.iso_absorption_band, "ABSORPTION", f"{profile.iso_absorption_band}({profile.absorption_bound_expr})"))
        if profile.din_grade != "UNRATED_SLIP":
            terms.append((profile.din_grade, "SLIP", f"{profile.din_grade}(BAREFOOT_{profile.barefoot_grade})"))
        if parsed.inferred_zone != "UNKNOWN":
            terms.append((parsed.inferred_zone, "ZONE", parsed.inferred_zone))
        return terms

    def resolve_query(
        self,
        raw_query: str,
        query_id: str = "Q-ADHOC",
        foreman_id: str = "FM-DEFAULT",
        zone_hint: str | None = None,
        eval_date: str = "2026-12-05",
        record_audit: bool = True,
        max_snapshot_retries: int = 3,
    ) -> dict[str, Any]:
        """Resolve a query against one immutable rule snapshot, retrying on concurrent hotfix drift.

        Every stage inside a single attempt — routing, alias rewrite, wet-zone decision,
        ranking, and ledger posting — pins the same (edition_id, config_hash). If a hotfix
        publication lands mid-flight, the snapshot guard raises RuleVersionDriftError and the
        whole query re-routes onto the new version instead of mixing rules across stages.
        """
        last_drift: RuleVersionDriftError | None = None
        for attempt in range(max(1, max_snapshot_retries)):
            try:
                return self._resolve_query_once(
                    raw_query=raw_query,
                    query_id=query_id,
                    foreman_id=foreman_id,
                    zone_hint=zone_hint,
                    eval_date=eval_date,
                    record_audit=record_audit,
                )
            except RuleVersionDriftError as exc:
                last_drift = exc
                continue
        raise last_drift  # pragma: no cover - loop always returns or raises

    def _resolve_query_once(
        self,
        raw_query: str,
        query_id: str = "Q-ADHOC",
        foreman_id: str = "FM-DEFAULT",
        zone_hint: str | None = None,
        eval_date: str = "2026-12-05",
        record_audit: bool = True,
    ) -> dict[str, Any]:
        """One end-to-end attempt pinned to a single routed rule version snapshot."""
        # Routing + edition snapshot resolve under one rollout lock so every downstream stage
        # (alias rewrite, wet-zone decision, ranking, audit posting) shares the same rule version.
        route, edition = self.rollout_service.route_and_snapshot(
            routing_key=f"{foreman_id}:{query_id}"
        )
        snapshot_edition_id = edition.edition_id
        snapshot_config_hash = edition.config_hash

        parsed = self.parser_service.parse_query(raw_query=raw_query, query_id=query_id, zone_hint=zone_hint)
        dialect_hints = tuple(tok.canonical_hint for tok in parsed.tokens if tok.category == "DIALECT_TERM")
        profile = self.slip_service.normalize(
            SlipNormalizationInput(
                din_grade=parsed.extracted_din_grade,
                barefoot_grade=parsed.extracted_barefoot_grade,
                ptv=parsed.extracted_ptv,
                ramp_angle=parsed.extracted_ramp_angle,
                absorption_pct=parsed.extracted_absorption_pct,
                absorption_band=parsed.extracted_absorption_band,
                dialect_hints=dialect_hints,
            )
        )

        lattice_terms = self._build_lattice_terms(parsed, profile)
        lattice_res = self.lattice_service.decode(
            edition_id=edition.edition_id,
            config_hash=edition.config_hash,
            query_terms=lattice_terms,
            rules=edition.payload.get("alias_rules", []),
        )
        # Concurrent hotfix guard: alias rewrite must stay on the routed rule version.
        self.rollout_service.assert_snapshot_consistency(
            snapshot_edition_id,
            snapshot_config_hash,
            stage_observations={"alias_rewrite": lattice_res.config_hash},
        )

        wet_spec = WetZoneCandidateSpec(
            query_id=query_id,
            zone=parsed.inferred_zone,
            din_grade=profile.din_grade,
            barefoot_grade=profile.barefoot_grade,
            absorption_pct=profile.absorption_pct,
            iso_absorption_band=profile.iso_absorption_band,
            eval_date=eval_date,
        )
        ban_order = self.wetzone_service.evaluate(
            spec=wet_spec,
            edition_id=edition.edition_id,
            config_hash=edition.config_hash,
            policies=edition.payload.get("wetzone_policies", []),
        )
        # Wet-zone judgment must use the same rule version as routing and alias rewrite.
        self.rollout_service.assert_snapshot_consistency(
            snapshot_edition_id,
            snapshot_config_hash,
            stage_observations={"wetzone_guard": ban_order.config_hash},
        )

        has_ceramic_signal = any(
            tok.category in {"DIALECT_TERM", "SLIP_DIN", "SLIP_BAREFOOT", "SLIP_PTV", "SLIP_ANGLE", "ABSORPTION_EXPR", "ISO_BAND"}
            for tok in parsed.tokens
        )
        rank_target = PorosityQueryTarget(
            query_id=query_id,
            zone=parsed.inferred_zone,
            required_din_rank=profile.din_rank,
            required_barefoot_rank=profile.barefoot_rank,
            target_absorption_pct=profile.absorption_pct,
            canonical_tokens=lattice_res.best_hypothesis.canonical_tokens,
            raw_terms=tuple(tok.normalized_text for tok in parsed.tokens),
            has_ceramic_signal=has_ceramic_signal,
        )
        rank_res = self.ranker_service.rank(
            target=rank_target,
            edition_id=edition.edition_id,
            config_hash=edition.config_hash,
            catalog=self.catalog_data,
            temperature=float(edition.payload.get("temperature", 1.48)),
            ood_energy_threshold=float(edition.payload.get("ood_energy_threshold", -1.35)),
            top_k=5,
        )

        if rank_res.abstained:
            verdict = "OOD_ABSTAINED"
        elif not ban_order.allowed:
            verdict = "WETZONE_BANNED"
        else:
            verdict = "ALLOWED"

        standard_rewrite_formula = (
            f"{lattice_res.best_hypothesis.equivalence_expression} || {profile.equivalence_formula}"
        )

        audit_id: str | None = None
        if record_audit:
            # Final pre-ledger guard: routing, rewrite, wet-zone, ranking, and ledger all pin one version.
            self.rollout_service.assert_snapshot_consistency(
                snapshot_edition_id,
                snapshot_config_hash,
                stage_observations={
                    "alias_rewrite": lattice_res.config_hash,
                    "wetzone_guard": ban_order.config_hash,
                    "ranker": rank_res.config_hash,
                },
            )
            entry = self.audit_service.record_query_evaluation(
                edition_id=edition.edition_id,
                config_hash=edition.config_hash,
                query_id=query_id,
                verdict=verdict,
                payload={
                    "zone": parsed.inferred_zone,
                    "standard_equivalence_rewrite": standard_rewrite_formula,
                    "ban_order_id": ban_order.ban_order_id,
                    "free_energy": round(rank_res.free_energy, 6),
                    "top_sku": rank_res.candidates[0].sku_id if (rank_res.candidates and not rank_res.abstained) else None,
                    "traffic_generation": route.traffic_generation,
                },
            )
            audit_id = entry.entry_id

        return {
            "query_id": query_id,
            "verdict": verdict,
            "routing": route.to_dict(),
            "parsed_query": parsed.to_dict(),
            "slip_absorption_profile": profile.to_dict(),
            "lattice_rewrite": lattice_res.to_dict(),
            "standard_equivalence_rewrite": standard_rewrite_formula,
            "wetzone_ban_order": ban_order.to_dict(),
            "porosity_ranking": rank_res.to_dict(),
            "audit_entry_id": audit_id,
        }

    def run_sample_batch(self) -> dict[str, Any]:
        """Run all sample foreman queries end-to-end and export atomic runtime report."""
        queries = self._load_seed_json("foreman_queries_dirty.json")
        results = [
            self.resolve_query(
                raw_query=q["raw_query"],
                query_id=q["query_id"],
                foreman_id=q["foreman_id"],
                zone_hint=q.get("zone_hint"),
                eval_date=q.get("eval_date", "2026-12-05"),
                record_audit=True,
            )
            for q in queries
        ]
        verification = self.audit_service.verify_chain()
        report = {
            "mode": "demo",
            "total_queries": len(results),
            "verdict_summary": {
                "ALLOWED": sum(1 for r in results if r["verdict"] == "ALLOWED"),
                "WETZONE_BANNED": sum(1 for r in results if r["verdict"] == "WETZONE_BANNED"),
                "OOD_ABSTAINED": sum(1 for r in results if r["verdict"] == "OOD_ABSTAINED"),
            },
            "rollout_status": self.rollout_service.get_rollout_status(),
            "audit_verification": verification.to_dict(),
            "results": results,
        }
        export_path = self.paths.exports_dir / "demo_run_manifest.json"
        atomic_write_json(export_path, report)
        report["exported_manifest_path"] = str(export_path)
        return report

    def run_degraded_suite(self) -> dict[str, Any]:
        """Exercise adversarial/degraded cases across all modules and export verification report."""
        checks: dict[str, Any] = {}

        # 1. NFKC + emoji + full-width span alignment
        dirty_q = "Ｒ１１防滑🔥通体大理石｜吸水率≤０．５％　卫生间湿区"
        parsed = self.parser_service.parse_query(dirty_q, query_id="DEG-NFKC")
        checks["guard_45_nfkc_offsets"] = {
            "offset_verified": parsed.offset_verified,
            "token_count": len(parsed.tokens),
            "sample_slices": [
                {"raw": t.raw_slice, "norm": t.normalized_text, "span": [t.raw_start, t.raw_end]}
                for t in parsed.tokens[:4]
            ],
        }

        # 2. Circular alias rules detection
        cyclic_rules = [
            AliasRule(r["src"], r["dst"], float(r["weight"]), r["slot"])
            for r in self.seed_data.get("cyclic_alias_adversarial", [])
        ]
        cycle_report = self.lattice_service.check_cycles(cyclic_rules)
        checks["guard_20_alias_cycles"] = cycle_report.to_dict()

        # 3. Overlapping half-open policy windows detection
        overlap_policies = [
            WetZonePolicy(**p) for p in self.seed_data.get("overlapping_policy_adversarial", [])
        ]
        overlaps = self.wetzone_service.check_window_overlaps(overlap_policies)
        checks["guard_25_policy_overlaps"] = {"overlap_count": len(overlaps), "overlaps": overlaps}

        # 4.  & Extreme logits +/-500 softmax stability + OOD energy rejection
        from ceramic_tile_query.porosity_fit_ranker import (
            helmholtz_free_energy,
            temperature_scaled_softmax,
        )

        extreme_probs = temperature_scaled_softmax([500.0, 498.5, -500.0], temperature=1.48)
        ood_res = self.resolve_query(
            raw_query="外星纳米自修复液体地板 零摩擦太空胶膜 99999Hz",
            query_id="DEG-OOD",
            foreman_id="FM-DEG-01",
            zone_hint="UNKNOWN",
            record_audit=True,
        )
        checks["guard_31_extreme_softmax"] = {
            "probs": [round(p, 8) for p in extreme_probs],
            "sum_is_one": abs(sum(extreme_probs) - 1.0) < 1e-9,
        }
        checks["guard_44_ood_rejection"] = {
            "verdict": ood_res["verdict"],
            "ood_rejected": ood_res["porosity_ranking"]["ood_rejected"],
            "free_energy": ood_res["porosity_ranking"]["free_energy"],
            "sample_energy_finite": abs(helmholtz_free_energy([-2.0, -3.0], 1.5)) < 1e6,
        }

        # 5.  & Optimistic concurrency conflict + cache invalidation propagation
        canary_ed = self.rollout_service.get_edition("ed-2026-12-canary")
        self.lattice_service.load_edition_lattice(
            canary_ed.edition_id, canary_ed.config_hash, canary_ed.payload.get("alias_rules", [])
        )
        self.wetzone_service.load_policies(
            canary_ed.edition_id, canary_ed.config_hash, canary_ed.payload.get("wetzone_policies", [])
        )
        self.ranker_service.load_catalog(canary_ed.edition_id, canary_ed.config_hash, self.catalog_data)
        receipt = self.rollout_service.adjust_canary_or_patch(
            edition_id=canary_ed.edition_id,
            expected_version=canary_ed.version,
            canary_pct=40,
            reason="degraded_suite_canary_bump",
        )
        stale_rejected = False
        try:
            self.rollout_service.adjust_canary_or_patch(
                edition_id=canary_ed.edition_id,
                expected_version=canary_ed.version,  # now stale!
                canary_pct=60,
            )
        except Exception:
            stale_rejected = True
        checks["guard_26_54_rollout_propagation"] = {
            "receipt": receipt.to_dict(),
            "stale_version_rejected": stale_rejected,
        }

        # 6. Wet-zone low-slip ban order verification
        ban_res = self.resolve_query(
            raw_query="亮面抛釉砖 吸水率3.5% R9 铺淋浴房地面防滑代用",
            query_id="DEG-BAN",
            foreman_id="FM-DEG-02",
            zone_hint="SHOWER_FLOOR",
            record_audit=True,
        )
        checks["wetzone_ban_order"] = ban_res["wetzone_ban_order"]
        checks["audit_verification"] = self.audit_service.verify_chain().to_dict()

        export_path = self.paths.exports_dir / "degraded_run_manifest.json"
        atomic_write_json(export_path, checks)
        checks["exported_manifest_path"] = str(export_path)
        return checks
