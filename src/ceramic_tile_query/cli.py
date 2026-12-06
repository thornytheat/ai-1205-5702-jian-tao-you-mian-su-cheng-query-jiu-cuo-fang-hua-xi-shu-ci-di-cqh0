"""Command-line entrypoint for ceramic_tile_query."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from ceramic_tile_query.pipeline import CeramicQueryPipeline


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

    sub.add_parser("audit-verify", help="Verify hash-chain integrity and count conservation of audit vault.")

    s_cmd = sub.add_parser("serve", help="Start pure-stdlib ThreadingHTTPServer JSON API.")
    s_cmd.add_argument("--host", default="0.0.0.0", help="Bind host address.")
    s_cmd.add_argument("--port", type=int, default=8000, help="Listen port.")
    return parser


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
    elif args.command == "audit-verify":
        output = pipeline.audit_service.verify_chain().to_dict()
    else:
        parser.error(f"Unsupported command: {args.command}")
        return 2

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
