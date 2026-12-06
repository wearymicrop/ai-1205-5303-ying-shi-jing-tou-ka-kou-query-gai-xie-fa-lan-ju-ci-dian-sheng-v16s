"""Standard-library ThreadingHTTPServer JSON API for cinema lens mount query rewriting."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .cli import EngineRuntime
from .mount_release_switch.contracts import ReleasePublishRequest, VersionConflictError, WindowConflictError
from .mount_release_switch.windowing import QUERY_TIME_ALIASES, parse_query_time

ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and active lexicon edition status"},
    {"method": "GET", "path": "/routes", "summary": "API route manifest"},
    {"method": "POST", "path": "/api/scan", "summary": "Scan raw query with Unicode/UTF-8 offsets"},
    {"method": "POST", "path": "/api/normalize", "summary": "Normalize mounts, focal, and Decimal flange depths"},
    {"method": "POST", "path": "/api/rewrite", "summary": "Execute full mount rewrite, ban fence, scorer, and ledger"},
    {"method": "POST", "path": "/api/release/publish", "summary": "Publish new lexicon edition with optimistic lock and window adjudication"},
    {"method": "POST", "path": "/api/release/rollback", "summary": "Roll back active lexicon edition"},
    {"method": "GET", "path": "/api/release/resolve", "summary": "Resolve the lexicon edition effective at ?at=<ISO-8601>"},
    {"method": "GET", "path": "/api/ledger/traces", "summary": "Fetch recent rewrite trace hashes and parity summary"},
)


def _first_body_value(body: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    for key in aliases:
        if key in body and body[key] is not None:
            return body[key]
    return None


class LensMountHttpHandler(BaseHTTPRequestHandler):
    """HTTP JSON request handler backed by shared EngineRuntime."""

    runtime: EngineRuntime
    server_version = "LensMountQuery/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            active = self.runtime.release_ctrl.active_edition()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "lens_mount_query",
                    "edition_id": active.edition_id if active else None,
                    "config_hash": active.config_hash if active else None,
                },
            )
            return
        if parsed.path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
            return
        if parsed.path == "/api/ledger/traces":
            qs = parse_qs(parsed.query)
            limit = int(qs.get("limit", ["25"])[0])
            traces = [t.to_dict() for t in self.runtime.ledger.recent_traces(limit=limit)]
            self._send_json(
                HTTPStatus.OK,
                {
                    "summary": self.runtime.ledger.summary().to_dict(),
                    "traces": traces,
                },
            )
            return
        if parsed.path == "/api/release/resolve":
            qs = parse_qs(parsed.query)
            at = qs.get("at", qs.get("query_time", [None]))[0]
            state = self.runtime.release_ctrl.window_state_at(at)
            self._send_json(HTTPStatus.OK, state)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON body: {exc}"})
            return

        try:
            if parsed.path == "/api/scan":
                raw_query = str(body.get("raw_query", ""))
                res = self.runtime.scanner.scan(raw_query)
                self._send_json(HTTPStatus.OK, res.to_dict())
                return
            if parsed.path == "/api/normalize":
                scan = self.runtime.scanner.scan(str(body.get("raw_query", "")))
                query_time = _first_body_value(body, QUERY_TIME_ALIASES)
                if query_time is not None:
                    serving = self.runtime.release_ctrl.resolve_serving_edition(query_time)
                    if serving is None:
                        norm = self.runtime.normalizer.normalize(
                            scan,
                            target_body=body.get("target_body"),
                            target_sensor=body.get("target_sensor"),
                            lens_image_circle_mm=body.get("lens_image_circle_mm"),
                            rear_protrusion_mm=body.get("rear_protrusion_mm"),
                            alias_map={},
                            mount_registry={},
                        )
                        payload = norm.to_dict()
                        payload["window"] = {
                            "query_time_utc": parse_query_time(query_time).isoformat(),
                            "serving_edition_id": None,
                            "out_of_window": True,
                        }
                        self._send_json(HTTPStatus.OK, payload)
                        return
                    registry, alias_map = self.runtime.normalizer.maps_for_payload(
                        serving.edition.payload.get("mounts", [])
                    )
                    norm = self.runtime.normalizer.normalize(
                        scan,
                        target_body=body.get("target_body"),
                        target_sensor=body.get("target_sensor"),
                        lens_image_circle_mm=body.get("lens_image_circle_mm"),
                        rear_protrusion_mm=body.get("rear_protrusion_mm"),
                        alias_map=alias_map,
                        mount_registry=registry,
                    )
                    payload = norm.to_dict()
                    payload["window"] = serving.to_dict()
                    self._send_json(HTTPStatus.OK, payload)
                    return
                norm = self.runtime.normalizer.normalize(
                    scan,
                    target_body=body.get("target_body"),
                    target_sensor=body.get("target_sensor"),
                    lens_image_circle_mm=body.get("lens_image_circle_mm"),
                    rear_protrusion_mm=body.get("rear_protrusion_mm"),
                )
                self._send_json(HTTPStatus.OK, norm.to_dict())
                return
            if parsed.path == "/api/rewrite":
                query_time = _first_body_value(body, QUERY_TIME_ALIASES)
                payload = self.runtime.run_rewrite_pipeline(
                    query_id=str(body.get("query_id", "HTTP-Q1")),
                    raw_query=str(body.get("raw_query", "")),
                    target_body=body.get("target_body"),
                    target_sensor=body.get("target_sensor"),
                    lens_image_circle_mm=body.get("lens_image_circle_mm"),
                    rear_protrusion_mm=body.get("rear_protrusion_mm"),
                    query_time=query_time,
                )
                self._send_json(HTTPStatus.OK, payload)
                return
            if parsed.path == "/api/release/publish":
                active = self.runtime.release_ctrl.active_edition()
                base_payload = active.payload if active else {}
                req = ReleasePublishRequest(
                    edition_id=str(body["edition_id"]),
                    effective_from=str(body["effective_from"]),
                    effective_until=str(body["effective_until"]),
                    mounts=list(body.get("mounts", base_payload.get("mounts", []))),
                    adapter_edges=list(body.get("adapter_edges", base_payload.get("adapter_edges", []))),
                    ban_rules=list(body.get("ban_rules", base_payload.get("ban_rules", []))),
                    policy_overrides=dict(body.get("policy_overrides", {})),
                    expected_edition=body.get("expected_edition"),
                    source_id=body.get("source_id") or body.get("source") or body.get("lexicon_source"),
                    same_source=body.get("same_source"),
                    conflict_policy=body.get("conflict_policy") or body.get("overlap_policy"),
                )
                result = self.runtime.release_ctrl.publish(req)
                sync = self.runtime.graph_catalog.sync_state()
                self._send_json(
                    HTTPStatus.OK,
                    {"release": result.to_dict(), "catalog_sync": sync.to_dict()},
                )
                return
            if parsed.path == "/api/release/rollback":
                target_id = str(body["target_edition_id"])
                result = self.runtime.release_ctrl.rollback(
                    target_edition_id=target_id,
                    expected_edition=body.get("expected_edition"),
                )
                sync = self.runtime.graph_catalog.sync_state()
                self._send_json(
                    HTTPStatus.OK,
                    {"release": result.to_dict(), "catalog_sync": sync.to_dict()},
                )
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})
        except VersionConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": str(exc),
                    "expected_edition": exc.expected_edition,
                    "actual_edition": exc.actual_edition,
                },
            )
        except WindowConflictError as exc:
            self._send_json(HTTPStatus.CONFLICT, exc.to_dict())
        except (KeyError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def create_server(
    host: str,
    port: int,
    db_path: str | Path,
    policy_path: str | Path,
    seed_path: str | Path,
) -> ThreadingHTTPServer:
    """Create configured ThreadingHTTPServer bound to (host, port)."""
    runtime = EngineRuntime.bootstrap(db_path, policy_path, seed_path)
    handler_cls = type(
        "BoundLensMountHandler",
        (LensMountHttpHandler,),
        {"runtime": runtime},
    )
    return ThreadingHTTPServer((host, port), handler_cls)


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Lens Mount Query HTTP server")
    parser.add_argument("--host", default=os.environ.get("LENS_MOUNT_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("LENS_MOUNT_PORT", "18403")))
    parser.add_argument("--db-path", default=os.environ.get("LENS_MOUNT_DB_PATH", ""))
    parser.add_argument(
        "--policy-path",
        default=os.environ.get("LENS_MOUNT_POLICY_PATH", str(root / "configs" / "mount_lexicon_policy.json")),
    )
    parser.add_argument(
        "--seed-path",
        default=os.environ.get("LENS_MOUNT_SEED_PATH", str(root / "sample_data" / "mount_lexicon_seed.json")),
    )
    args = parser.parse_args(argv)
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    db_path = args.db_path
    if not db_path:
        tmp_ctx = tempfile.TemporaryDirectory()
        db_path = str(Path(tmp_ctx.name) / "server_lens_mount.db")
    server = create_server(args.host, args.port, db_path, args.policy_path, args.seed_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
