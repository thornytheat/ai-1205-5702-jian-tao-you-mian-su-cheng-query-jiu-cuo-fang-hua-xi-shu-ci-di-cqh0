"""Command-line entrypoint for ceramic_tile_query."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from ceramic_tile_query.pipeline import CeramicQueryPipeline
from ceramic_tile_query.tile_lexicon_rollout import HotfixGateError


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with demo, degraded, query, rollout, audit-verify, and serve."""
    parser = argparse.ArgumentParser(
        prog="ceramic-tile-query",
        description="Ceramic glaze dialect normalization, slip calibration, wet-zone ban guard, and canary rollout CLI.",
    )
    parser.add_argument("--runtime-dir", default=None, help="Writable directory for SQLite WAL and JSON exports.")
    parser.add_argument("--config", default=None, help="Path to ceramic lexicon defaults JSON config.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run full sample_data foreman query batch and emit manifest.")
    sub.add_parser("degraded", help="Run adversarial/degraded TRAP benchmark suite.")

    q_cmd = sub.add_parser("query", help="Resolve a single foreman ceramic query.")
    q_cmd.add_argument("--text", required=True, help="Raw foreman query text.")
    q_cmd.add_argument("--query-id", default="Q-CLI-01", help="Query identifier.")
    q_cmd.add_argument("--foreman-id", default="FM-CLI-01", help="Foreman routing key.")
    q_cmd.add_argument("--zone", default=None, help="Optional installation zone hint.")
    q_cmd.add_argument("--date", default="2026-12-05", help="Evaluation date YYYY-MM-DD.")

    r_cmd = sub.add_parser("rollout", help="Inspect or update canary lexicon edition rollout.")
    r_cmd.add_argument("--edition-id", default="ed-2026-12-canary", help="Target edition ID.")
    r_cmd.add_argument("--canary-pct", type=int, default=None, help="New canary traffic percentage [0..100].")
    r_cmd.add_argument("--expected-version", type=int, default=None, help="Optimistic lock expected version.")
    r_cmd.add_argument("--rollback-to", default=None, help="Baseline edition ID to roll back to.")

    hf_cmd = sub.add_parser("hotfix", help="Stage, verify, or publish a rule hotfix, or gate a traffic adjustment.")
    hf_sub = hf_cmd.add_subparsers(dest="hotfix_command", required=True)

    hf_submit = hf_sub.add_parser("submit", help="Stage and verify a rule hotfix patch.")
    hf_submit.add_argument("--patch-id", required=True, help="Unique hotfix patch ID.")
    hf_submit.add_argument("--edition-id", default="ed-2026-12-canary", help="Target edition ID.")
    hf_submit.add_argument("--patch-file", required=True, help="JSON file with payload_patch rules.")
    hf_submit.add_argument("--no-verify", action="store_true", help="Stage as PENDING_VERIFICATION without verifying.")

    hf_verify = hf_sub.add_parser("verify", help="Re-run verification on a staged hotfix.")
    hf_verify.add_argument("--patch-id", required=True, help="Hotfix patch ID.")

    hf_publish = hf_sub.add_parser("publish", help="Publish a verified hotfix atomically.")
    hf_publish.add_argument("--patch-id", required=True, help="Verified hotfix patch ID.")
    hf_publish.add_argument("--canary-pct", type=int, default=None, help="Optional new canary traffic percentage.")
    hf_publish.add_argument("--status", default=None, help="Optional new edition status.")

    hf_list = hf_sub.add_parser("list", help="List hotfix patches for an edition.")
    hf_list.add_argument("--edition-id", default=None, help="Optional edition ID filter.")
    hf_list.add_argument("--state", default=None, help="Optional lifecycle state filter.")

    hf_gate = hf_sub.add_parser("adjust-traffic", help="Gate a scheduled traffic adjustment against unverified hotfixes.")
    hf_gate.add_argument("--edition-id", default="ed-2026-12-canary", help="Target edition ID.")
    hf_gate.add_argument("--canary-pct", type=int, required=True, help="Requested canary traffic percentage.")

    sub.add_parser("audit-verify", help="Verify hash-chain integrity and count conservation of audit vault.")

    s_cmd = sub.add_parser("serve", help="Start pure-stdlib ThreadingHTTPServer JSON API.")
    s_cmd.add_argument("--host", default="0.0.0.0", help="Bind host address.")
    s_cmd.add_argument("--port", type=int, default=8000, help="Listen port.")
    return parser


def _handle_hotfix(pipeline: CeramicQueryPipeline, args: argparse.Namespace) -> Any:
    """Dispatch hotfix subcommands and serialize their receipts/decisions."""
    rollout = pipeline.rollout_service
    sub = args.hotfix_command
    if sub == "submit":
        payload_patch = json.loads(Path(args.patch_file).read_text(encoding="utf-8-sig"))
        record = rollout.submit_hotfix(
            patch_id=args.patch_id,
            edition_id=args.edition_id,
            payload_patch=payload_patch,
            verify_now=not args.no_verify,
        )
        return record.to_dict()
    if sub == "verify":
        return rollout.verify_hotfix(patch_id=args.patch_id).to_dict()
    if sub == "publish":
        receipt = rollout.publish_hotfix(
            patch_id=args.patch_id,
            canary_pct=args.canary_pct,
            status=args.status,
        )
        return receipt.to_dict()
    if sub == "list":
        states = (args.state,) if args.state else None
        patches = rollout.list_hotfix_patches(edition_id=args.edition_id, states=states)
        return {"patches": [p.to_dict() for p in patches], "count": len(patches)}
    if sub == "adjust-traffic":
        decision = rollout.adjust_traffic_with_gate(
            edition_id=args.edition_id,
            requested_canary_pct=args.canary_pct,
        )
        return decision.to_dict()
    raise HotfixGateError("HOTFIX_UNKNOWN_SUBCOMMAND", sub)


def main(argv: Sequence[str] | None = None) -> int:
    """Execute CLI subcommand and emit structured JSON output."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        from ceramic_tile_query.server import run_server

        run_server(host=args.host, port=args.port, runtime_dir=args.runtime_dir, config_path=args.config)
        return 0

    pipeline = CeramicQueryPipeline(runtime_dir=args.runtime_dir, config_path=args.config)

    if args.command == "demo":
        output = pipeline.run_sample_batch()
    elif args.command == "degraded":
        output = pipeline.run_degraded_suite()
    elif args.command == "query":
        output = pipeline.resolve_query(
            raw_query=args.text,
            query_id=args.query_id,
            foreman_id=args.foreman_id,
            zone_hint=args.zone,
            eval_date=args.date,
        )
    elif args.command == "rollout":
        if args.rollback_to:
            receipt = pipeline.rollout_service.rollback(target_baseline_id=args.rollback_to)
            output = receipt.to_dict()
        elif args.canary_pct is not None and args.expected_version is not None:
            receipt = pipeline.rollout_service.adjust_canary_or_patch(
                edition_id=args.edition_id,
                expected_version=args.expected_version,
                canary_pct=args.canary_pct,
            )
            output = receipt.to_dict()
        else:
            output = pipeline.rollout_service.get_rollout_status()
    elif args.command == "hotfix":
        output = _handle_hotfix(pipeline, args)
    elif args.command == "audit-verify":
        output = pipeline.audit_service.verify_chain().to_dict()
    else:
        parser.error(f"Unsupported command: {args.command}")
        return 2

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
