"""Pure Python 3.11 stdlib ThreadingHTTPServer JSON API for ceramic_tile_query."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from ceramic_tile_query.pipeline import CeramicQueryPipeline
from ceramic_tile_query.porosity_fit_ranker import PorosityQueryTarget
from ceramic_tile_query.slip_rating_norm import SlipNormalizationInput
from ceramic_tile_query.tile_alias_lattice import AliasCycleError, StaleLatticeCacheError
from ceramic_tile_query.tile_lexicon_rollout import (
    HotfixGateError,
    HotfixValidationError,
    RuleVersionDriftError,
    StaleEditionError,
)
from ceramic_tile_query.wetzone_ban_guard import PolicyWindowOverlapError, WetZoneCandidateSpec

ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness and SQLite WAL readiness probe"},
    {"method": "GET", "path": "/routes", "summary": "Structured JSON route index"},
    {"method": "POST", "path": "/api/v1/ceramic/dialect/parse", "summary": "Parse foreman glaze dialect with raw offsets"},
    {"method": "POST", "path": "/api/v1/ceramic/slip/normalize", "summary": "Normalize DIN 51130 / PTV / ISO 10545-3 bands"},
    {"method": "POST", "path": "/api/v1/ceramic/lattice/rewrite", "summary": "Verify alias cycles and decode beam rewrite"},
    {"method": "POST", "path": "/api/v1/ceramic/wetzone/evaluate", "summary": "Evaluate wet-zone slip/porosity ban order"},
    {"method": "POST", "path": "/api/v1/ceramic/ranker/score", "summary": "Score SKUs with temperature softmax and OOD energy"},
    {"method": "GET", "path": "/api/v1/ceramic/rollout/status", "summary": "Inspect baseline and canary lexicon editions"},
    {"method": "POST", "path": "/api/v1/ceramic/rollout/transition", "summary": "Update canary pct or rollback with optimistic lock"},
    {"method": "POST", "path": "/api/v1/ceramic/rollout/hotfix/submit", "summary": "Stage and verify a rule hotfix without changing live rules"},
    {"method": "POST", "path": "/api/v1/ceramic/rollout/hotfix/verify", "summary": "Re-run alias-cycle and wet-zone window verification on a hotfix"},
    {"method": "POST", "path": "/api/v1/ceramic/rollout/hotfix/publish", "summary": "Atomically publish a verified hotfix with version + traffic receipt"},
    {"method": "GET", "path": "/api/v1/ceramic/rollout/hotfix/list", "summary": "List hotfix patches and their verification states"},
    {"method": "POST", "path": "/api/v1/ceramic/rollout/traffic/adjust", "summary": "Gate a scheduled traffic adjustment against unverified hotfixes"},
    {"method": "POST", "path": "/api/v1/ceramic/pipeline/resolve", "summary": "Run full 7-module foreman query resolution"},
    {"method": "GET", "path": "/api/v1/ceramic/audit/verify", "summary": "Verify SHA-256 audit ledger and count conservation"},
    {"method": "GET", "path": "/api/v1/ceramic/audit/entries", "summary": "List hash-chained audit ledger entries"},
]


class CeramicHttpHandler(BaseHTTPRequestHandler):
    """JSON-only HTTP handler dispatching modular ceramic_tile_query endpoints."""

    pipeline: CeramicQueryPipeline

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: HTTPStatus, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/healthz":
                ptr = self.pipeline.rollout_service.get_rollout_status()["pointer"]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "ceramic_tile_query",
                        "baseline_edition": ptr["baseline_edition"],
                        "canary_edition": ptr["canary_edition"],
                        "canary_pct": ptr["canary_pct"],
                    },
                )
            elif path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
            elif path == "/api/v1/ceramic/rollout/status":
                self._send_json(HTTPStatus.OK, self.pipeline.rollout_service.get_rollout_status())
            elif path == "/api/v1/ceramic/rollout/hotfix/list":
                edition_id = qs.get("edition_id", [None])[0]
                state = qs.get("state", [None])[0]
                states = (state,) if state else None
                patches = self.pipeline.rollout_service.list_hotfix_patches(
                    edition_id=edition_id, states=states
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"patches": [p.to_dict() for p in patches], "count": len(patches)},
                )
            elif path == "/api/v1/ceramic/audit/verify":
                self._send_json(HTTPStatus.OK, self.pipeline.audit_service.verify_chain().to_dict())
            elif path == "/api/v1/ceramic/audit/entries":
                limit = int(qs.get("limit", ["100"])[0])
                ev_type = qs.get("event_type", [None])[0]
                entries = [e.to_dict() for e in self.pipeline.audit_service.list_entries(limit=limit, event_type=ev_type)]
                self._send_json(HTTPStatus.OK, {"entries": entries, "count": len(entries)})
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "INTERNAL_ERROR", "detail": str(exc)})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "detail": str(exc)})
            return

        try:
            if path == "/api/v1/ceramic/dialect/parse":
                res = self.pipeline.parser_service.parse_query(
                    raw_query=str(body.get("raw_query", "")),
                    query_id=str(body.get("query_id", "Q-API")),
                    zone_hint=body.get("zone_hint"),
                )
                self._send_json(HTTPStatus.OK, res.to_dict())
            elif path == "/api/v1/ceramic/slip/normalize":
                res = self.pipeline.slip_service.normalize_from_dict(body)
                self._send_json(HTTPStatus.OK, res.to_dict())
            elif path == "/api/v1/ceramic/lattice/rewrite":
                edition_id = str(body.get("edition_id") or self.pipeline.rollout_service.get_rollout_status()["pointer"]["canary_edition"])
                ed = self.pipeline.rollout_service.get_edition(edition_id)
                raw_terms = body.get("query_terms", [])
                terms = [(str(t[0]), str(t[1]), str(t[2])) for t in raw_terms]
                rules = body.get("rules") if body.get("rules") is not None else ed.payload.get("alias_rules", [])
                res = self.pipeline.lattice_service.decode(
                    edition_id=ed.edition_id,
                    config_hash=str(body.get("config_hash") or ed.config_hash),
                    query_terms=terms,
                    rules=rules,
                    expected_active_hash=ed.config_hash if body.get("enforce_active_hash") else None,
                )
                self._send_json(HTTPStatus.OK, res.to_dict())
            elif path == "/api/v1/ceramic/wetzone/evaluate":
                edition_id = str(body.get("edition_id") or self.pipeline.rollout_service.get_rollout_status()["pointer"]["canary_edition"])
                ed = self.pipeline.rollout_service.get_edition(edition_id)
                spec = WetZoneCandidateSpec(
                    query_id=str(body.get("query_id", "Q-WZ")),
                    zone=str(body.get("zone", "UNKNOWN")),
                    din_grade=str(body.get("din_grade", "UNRATED_SLIP")),
                    barefoot_grade=str(body.get("barefoot_grade", "NONE")),
                    absorption_pct=float(body["absorption_pct"]) if body.get("absorption_pct") is not None else None,
                    iso_absorption_band=str(body.get("iso_absorption_band", "UNKNOWN")),
                    eval_date=str(body.get("eval_date", "2026-12-05")),
                )
                policies = body.get("policies") if body.get("policies") is not None else ed.payload.get("wetzone_policies", [])
                res = self.pipeline.wetzone_service.evaluate(
                    spec=spec,
                    edition_id=ed.edition_id,
                    config_hash=ed.config_hash,
                    policies=policies,
                    strict_windows=bool(body.get("strict_windows", True)),
                )
                self._send_json(HTTPStatus.OK, res.to_dict())
            elif path == "/api/v1/ceramic/ranker/score":
                edition_id = str(body.get("edition_id") or self.pipeline.rollout_service.get_rollout_status()["pointer"]["canary_edition"])
                ed = self.pipeline.rollout_service.get_edition(edition_id)
                target = PorosityQueryTarget(
                    query_id=str(body.get("query_id", "Q-RNK")),
                    zone=str(body.get("zone", "UNKNOWN")),
                    required_din_rank=int(body.get("required_din_rank", 0)),
                    required_barefoot_rank=int(body.get("required_barefoot_rank", 0)),
                    target_absorption_pct=float(body["target_absorption_pct"]) if body.get("target_absorption_pct") is not None else None,
                    canonical_tokens=tuple(body.get("canonical_tokens") or ()),
                    raw_terms=tuple(body.get("raw_terms") or ()),
                    has_ceramic_signal=bool(body.get("has_ceramic_signal", True)),
                )
                res = self.pipeline.ranker_service.rank(
                    target=target,
                    edition_id=ed.edition_id,
                    config_hash=ed.config_hash,
                    catalog=self.pipeline.catalog_data,
                    temperature=float(body.get("temperature", ed.payload.get("temperature", 1.48))),
                    ood_energy_threshold=float(body.get("ood_energy_threshold", ed.payload.get("ood_energy_threshold", -1.35))),
                    top_k=int(body.get("top_k", 5)),
                )
                self._send_json(HTTPStatus.OK, res.to_dict())
            elif path == "/api/v1/ceramic/rollout/transition":
                action = str(body.get("action", "update"))
                if action == "rollback":
                    receipt = self.pipeline.rollout_service.rollback(
                        target_baseline_id=str(body["target_baseline_id"]),
                        expected_pointer_version=body.get("expected_pointer_version"),
                        reason=str(body.get("reason", "api_rollback")),
                    )
                else:
                    receipt = self.pipeline.rollout_service.adjust_canary_or_patch(
                        edition_id=str(body["edition_id"]),
                        expected_version=int(body["expected_version"]),
                        canary_pct=int(body["canary_pct"]) if body.get("canary_pct") is not None else None,
                        status=body.get("status"),
                        payload_patch=body.get("payload_patch"),
                        reason=str(body.get("reason", "api_canary_update")),
                    )
                self._send_json(HTTPStatus.OK, receipt.to_dict())
            elif path == "/api/v1/ceramic/rollout/hotfix/submit":
                record = self.pipeline.rollout_service.submit_hotfix(
                    patch_id=str(body["patch_id"]),
                    edition_id=str(body["edition_id"]),
                    payload_patch=dict(body["payload_patch"]),
                    reason=str(body.get("reason", "api_hotfix_submit")),
                    verify_now=bool(body.get("verify_now", True)),
                )
                if record.state == "REJECTED":
                    reason_code = (
                        record.verification_errors[0]["reason_code"]
                        if record.verification_errors
                        else "HOTFIX_REJECTED"
                    )
                    self._send_json(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        {
                            "error": reason_code,
                            "detail": f"hotfix {record.patch_id} failed verification; live edition unchanged",
                            "conflicts": [dict(c) for c in record.verification_errors],
                            "patch": record.to_dict(),
                        },
                    )
                else:
                    self._send_json(HTTPStatus.OK, record.to_dict())
            elif path == "/api/v1/ceramic/rollout/hotfix/verify":
                record = self.pipeline.rollout_service.verify_hotfix(
                    patch_id=str(body["patch_id"]),
                    reason=str(body.get("reason", "api_hotfix_verify")),
                )
                if record.state == "REJECTED":
                    reason_code = (
                        record.verification_errors[0]["reason_code"]
                        if record.verification_errors
                        else "HOTFIX_REJECTED"
                    )
                    self._send_json(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        {
                            "error": reason_code,
                            "detail": f"hotfix {record.patch_id} failed verification",
                            "conflicts": [dict(c) for c in record.verification_errors],
                            "patch": record.to_dict(),
                        },
                    )
                else:
                    self._send_json(HTTPStatus.OK, record.to_dict())
            elif path == "/api/v1/ceramic/rollout/hotfix/publish":
                receipt = self.pipeline.rollout_service.publish_hotfix(
                    patch_id=str(body["patch_id"]),
                    canary_pct=int(body["canary_pct"]) if body.get("canary_pct") is not None else None,
                    status=body.get("status"),
                    reason=str(body.get("reason", "api_hotfix_publish")),
                )
                self._send_json(HTTPStatus.OK, receipt.to_dict())
            elif path == "/api/v1/ceramic/rollout/traffic/adjust":
                decision = self.pipeline.rollout_service.adjust_traffic_with_gate(
                    edition_id=str(body["edition_id"]),
                    requested_canary_pct=int(body["canary_pct"]),
                    reason=str(body.get("reason", "api_scheduled_traffic")),
                )
                # A blocked adjustment is an explicit, well-formed gate verdict — still 200 with effective=false.
                self._send_json(HTTPStatus.OK, decision.to_dict())
            elif path == "/api/v1/ceramic/pipeline/resolve":
                res = self.pipeline.resolve_query(
                    raw_query=str(body.get("raw_query", "")),
                    query_id=str(body.get("query_id", "Q-API")),
                    foreman_id=str(body.get("foreman_id", "FM-API")),
                    zone_hint=body.get("zone_hint"),
                    eval_date=str(body.get("eval_date", "2026-12-05")),
                    record_audit=bool(body.get("record_audit", True)),
                )
                self._send_json(HTTPStatus.OK, res)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})
        except (StaleEditionError, StaleLatticeCacheError, HotfixGateError, RuleVersionDriftError) as exc:
            code = getattr(exc, "reason_code", None) or "CONFLICT"
            self._send_json(HTTPStatus.CONFLICT, {"error": code, "detail": str(exc)})
        except (AliasCycleError, PolicyWindowOverlapError, HotfixValidationError, ValueError) as exc:
            code = getattr(exc, "reason_code", None) or "VALIDATION_ERROR"
            payload = {"error": code, "detail": str(exc)}
            conflicts = getattr(exc, "conflicts", None)
            if conflicts:
                payload["conflicts"] = [dict(c) for c in conflicts]
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, payload)
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "RESOURCE_NOT_FOUND", "detail": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "INTERNAL_ERROR", "detail": str(exc)})


def create_http_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    runtime_dir: str | None = None,
    config_path: str | None = None,
) -> ThreadingHTTPServer:
    """Instantiate a ThreadingHTTPServer bound to a CeramicQueryPipeline."""
    pipeline = CeramicQueryPipeline(runtime_dir=runtime_dir, config_path=config_path)

    class _BoundHandler(CeramicHttpHandler):
        pass

    _BoundHandler.pipeline = pipeline
    return ThreadingHTTPServer((host, port), _BoundHandler)


def run_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    runtime_dir: str | None = None,
    config_path: str | None = None,
) -> None:
    """Serve HTTP API until interrupted."""
    server = create_http_server(host=host, port=port, runtime_dir=runtime_dir, config_path=config_path)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    arg_parser = argparse.ArgumentParser(description="ceramic_tile_query HTTP API server")
    arg_parser.add_argument("--host", default="0.0.0.0")
    arg_parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    arg_parser.add_argument("--runtime-dir", default=None)
    arg_parser.add_argument("--config", default=None)
    ns = arg_parser.parse_args()
    run_server(host=ns.host, port=ns.port, runtime_dir=ns.runtime_dir, config_path=ns.config)
