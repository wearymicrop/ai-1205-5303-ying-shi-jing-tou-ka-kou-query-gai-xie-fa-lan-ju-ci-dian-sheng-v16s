"""End-to-end integration tests for CLI, HTTP server, WAL propagation, and sample batches."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lens_mount_query.server import create_server

ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndLensMountQuery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "e2e_lens.db"
        self.policy_path = ROOT / "configs" / "mount_lexicon_policy.json"
        self.seed_path = ROOT / "sample_data" / "mount_lexicon_seed.json"
        self.server = create_server("127.0.0.1", 0, self.db_path, self.policy_path, self.seed_path)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_http_healthz_and_routes_manifest(self) -> None:
        code, health = self._request("GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["edition_id"], "ed-2026.12.01")

        rc, routes = self._request("GET", "/routes")
        self.assertEqual(rc, 200)
        paths = {r["path"] for r in routes["routes"]}
        self.assertIn("/api/rewrite", paths)
        self.assertIn("/api/release/publish", paths)

    def test_http_rewrite_allow_block_and_ledger_persistence(self) -> None:
        c1, r1 = self._request(
            "POST",
            "/api/rewrite",
            {"query_id": "HTTP-1", "raw_query": "PL头 35mm T1.4 S35 转 E卡口"},
        )
        self.assertEqual(c1, 200)
        self.assertEqual(r1["verdict"]["decision_status"], "ALLOW")

        c2, r2 = self._request(
            "POST",
            "/api/rewrite",
            {
                "query_id": "HTTP-2",
                "raw_query": "PL头 18mm S35 转 E卡口",
                "target_sensor": "VV",
                "lens_image_circle_mm": "28.20",
            },
        )
        self.assertEqual(c2, 200)
        self.assertEqual(r2["verdict"]["decision_status"], "BLOCKED")

        c3, traces = self._request("GET", "/api/ledger/traces?limit=10")
        self.assertEqual(c3, 200)
        self.assertEqual(traces["summary"]["total_traces"], 2)

    def test_http_wal_release_propagation_and_conflict_409(self) -> None:
        c1, pub = self._request(
            "POST",
            "/api/release/publish",
            {
                "edition_id": "ed-2026.12.02",
                "effective_from": "2027-01-01T00:00:00+00:00",
                "effective_until": "2027-02-01T00:00:00+00:00",
                "policy_overrides": {"temperature": 1.75},
                "expected_edition": "ed-2026.12.01",
            },
        )
        self.assertEqual(c1, 200)
        self.assertEqual(pub["release"]["active_edition"]["edition_id"], "ed-2026.12.02")

        # Stale expected_edition returns HTTP 409
        c2, err = self._request(
            "POST",
            "/api/release/publish",
            {
                "edition_id": "ed-stale",
                "effective_from": "2027-02-01T00:00:00+00:00",
                "effective_until": "2027-03-01T00:00:00+00:00",
                "expected_edition": "ed-2026.12.01",
            },
        )
        self.assertEqual(c2, 409)
        self.assertEqual(err["actual_edition"], "ed-2026.12.02")

    def test_http_scan_and_normalize_endpoints(self) -> None:
        c1, scan = self._request("POST", "/api/scan", {"raw_query": "ＥＦ口 50定 转 ＲＦ口"})
        self.assertEqual(c1, 200)
        self.assertTrue(scan["alignment_verified"])
        c2, norm = self._request("POST", "/api/normalize", {"raw_query": "ＥＦ口 50定 FF 转 ＲＦ口"})
        self.assertEqual(c2, 200)
        self.assertEqual(norm["flange_delta_mm"], "24.00")

    def test_cli_demo_and_degraded_subcommands(self) -> None:
        env = {"PYTHONPATH": str(ROOT / "src")}
        res_demo = subprocess.run(
            [sys.executable, "-m", "lens_mount_query.cli", "--db-path", str(Path(self._tmp.name) / "cli1.db"), "demo"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        demo_json = json.loads(res_demo.stdout)
        self.assertEqual(demo_json["mode"], "demo")
        self.assertEqual(demo_json["processed"], 4)
        self.assertEqual(demo_json["ledger_summary"]["allow_count"], 4)

        res_deg = subprocess.run(
            [sys.executable, "-m", "lens_mount_query.cli", "--db-path", str(Path(self._tmp.name) / "cli2.db"), "degraded"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        deg_json = json.loads(res_deg.stdout)
        self.assertEqual(deg_json["mode"], "degraded")
        self.assertEqual(deg_json["processed"], 4)
        self.assertEqual(deg_json["ledger_summary"]["blocked_count"], 3)
        self.assertEqual(deg_json["ledger_summary"]["ood_count"], 1)

    def test_cli_rewrite_and_release_subcommands(self) -> None:
        cli_db = Path(self._tmp.name) / "cli3.db"
        env = {"PYTHONPATH": str(ROOT / "src")}
        r1 = subprocess.run(
            [
                sys.executable,
                "-m",
                "lens_mount_query.cli",
                "--db-path",
                str(cli_db),
                "release",
                "--edition-id",
                "ed-cli-v2",
                "--temperature",
                "1.5",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        rel_json = json.loads(r1.stdout)
        self.assertEqual(rel_json["release"]["active_edition"]["edition_id"], "ed-cli-v2")

        r2 = subprocess.run(
            [
                sys.executable,
                "-m",
                "lens_mount_query.cli",
                "--db-path",
                str(cli_db),
                "rewrite",
                "--query",
                "PL头 35mm 转 LPL",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        rw_json = json.loads(r2.stdout)
        self.assertEqual(rw_json["verdict"]["edition_id"], "ed-cli-v2")
        self.assertEqual(rw_json["verdict"]["decision_status"], "ALLOW")


if __name__ == "__main__":
    unittest.main()
