"""Unit tests for M7 optic_trace_ledger persistence, atomic export, and replay parity."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lens_mount_query.cine_rewrite_scorer import CineRewriteScorerService
from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.flange_unit_norm import FlangeUnitNormService
from lens_mount_query.mount_graph_catalog import MountGraphCatalogService
from lens_mount_query.mount_release_switch import MountReleaseSwitchService, ReleasePublishRequest
from lens_mount_query.optic_token_scanner import OpticTokenScannerService
from lens_mount_query.optic_trace_ledger import OpticTraceLedgerService
from lens_mount_query.vignette_ban_fence import VignetteBanFenceService

ROOT = Path(__file__).resolve().parents[1]


class TestOpticTraceLedger(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
        self.seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
        self.wal = CatalogWalStore(Path(self._tmp.name) / "ledger.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)
        self.scanner = OpticTokenScannerService()
        self.norm = FlangeUnitNormService(self.seed["mounts"])
        self.catalog = MountGraphCatalogService(self.release)
        self.fence = VignetteBanFenceService(self.release)
        self.scorer = CineRewriteScorerService(self.release)
        self.ledger = OpticTraceLedgerService(self.wal)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_once(self, query_id: str, raw_query: str, target_sensor: str | None = None):
        scan = self.scanner.scan(raw_query)
        norm = self.norm.normalize(scan, target_sensor=target_sensor)
        beam = self.catalog.expand(norm)
        fence = self.fence.evaluate(norm, beam)
        verdict = self.scorer.score(norm, beam, fence)
        return verdict, fence

    def test_append_and_fetch_recent_traces(self) -> None:
        v, f = self._run_once("Q1", "PL头 35mm 转 E卡口")
        entry = self.ledger.record("Q1", "PL头 35mm 转 E卡口", v, f)
        self.assertEqual(entry.decision_status, "ALLOW")
        recent = self.ledger.recent_traces(limit=10)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].trace_id, entry.trace_id)

    def test_deterministic_replay_verification_matches(self) -> None:
        q = "EF口 50定 FF 转 RF口"
        v1, f1 = self._run_once("Q2", q)
        entry = self.ledger.record("Q2", q, v1, f1)
        v2, f2 = self._run_once("Q2", q)
        replay = self.ledger.verify_replay(entry.trace_id, q, v2, f2)
        self.assertTrue(replay.matched)
        self.assertEqual(replay.expected_hash, replay.recomputed_hash)

    def test_replay_detects_hash_drift_after_edition_change(self) -> None:
        q = "PL头 35mm 转 E卡口"
        v1, f1 = self._run_once("Q3", q)
        entry = self.ledger.record("Q3", q, v1, f1)
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-drift",
                effective_from="2027-01-01T00:00:00+00:00",
                effective_until="2027-02-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                policy_overrides={"temperature": 1.8},
                expected_edition=self.seed["edition_id"],
            )
        )
        v2, f2 = self._run_once("Q3", q)
        replay = self.ledger.verify_replay(entry.trace_id, q, v2, f2)
        self.assertFalse(replay.matched)

    def test_atomic_json_export_roundtrip(self) -> None:
        v, f = self._run_once("Q4", "LPL 75mm 转 E卡口")
        self.ledger.record("Q4", "LPL 75mm 转 E卡口", v, f)
        out_path = Path(self._tmp.name) / "exports" / "trace_snapshot.json"
        written = self.ledger.export_json(out_path)
        data = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual(data["summary"]["total_traces"], 1)
        self.assertEqual(len(data["entries"]), 1)

    def test_parity_summary_counts_allow_blocked_ood(self) -> None:
        for qid, text in [
            ("QA", "PL头 35mm 转 E卡口"),
            ("QB", "E卡口 24mm 转 PL口"),
            ("QC", "意式咖啡机 300W"),
        ]:
            v, f = self._run_once(qid, text)
            self.ledger.record(qid, text, v, f)
        summary = self.ledger.summary()
        self.assertEqual(summary.total_traces, 3)
        self.assertEqual(summary.allow_count, 1)
        self.assertEqual(summary.blocked_count, 1)
        self.assertEqual(summary.ood_count, 1)

    def test_unknown_trace_id_raises_key_error(self) -> None:
        v, f = self._run_once("Q6", "PL头 35mm")
        with self.assertRaises(KeyError):
            self.ledger.verify_replay("tr-missing", "PL头 35mm", v, f)


if __name__ == "__main__":
    unittest.main()
