"""Acceptance tests for the 2026-12 window-governance increment of M6.

Covers the release-switch contract described in the task brief:

* overlapping windows still activate (and are recorded);
* same-source overlap is smoothly bridged (old window closed at new ``from``);
* different-source / unresolved conflicts are refused, never silently live;
* publish and rollback validate concurrent versions;
* retrying the same version is idempotent (takes effect once);
* online recall and candidate ranking verify the query-time effective window;
* out-of-window dictionaries do not respond.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.cli import EngineRuntime
from lens_mount_query.mount_release_switch import (
    DuplicateEditionError,
    MountReleaseSwitchService,
    ReleasePublishRequest,
    VersionConflictError,
    WindowConflictError,
    select_edition_at,
)
from lens_mount_query.server import create_server

ROOT = Path(__file__).resolve().parents[1]
T_2026_12_10 = datetime(2026, 12, 10, tzinfo=timezone.utc)
T_2027_01_15 = datetime(2027, 1, 15, tzinfo=timezone.utc)
T_2027_06_10 = datetime(2027, 6, 10, tzinfo=timezone.utc)
T_2027_07_01 = datetime(2027, 7, 1, 0, 0, tzinfo=timezone.utc)


def load_fixtures() -> tuple[dict, dict]:
    policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
    seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
    return policy, seed


class TestWindowAdjudicationAndIdempotency(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy, self.seed = load_fixtures()
        self.wal = CatalogWalStore(Path(self._tmp.name) / "release_window.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)
        self.seed_id = self.seed["edition_id"]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _publish(self, edition_id: str, **overrides) -> object:
        params = dict(
            edition_id=edition_id,
            effective_from="2026-12-15T00:00:00+00:00",
            effective_until="2027-02-01T00:00:00+00:00",
            mounts=self.seed["mounts"],
            adapter_edges=self.seed["adapter_edges"],
            ban_rules=self.seed["ban_rules"],
            expected_edition=self.seed_id,
        )
        params.update(overrides)
        return self.release.publish(ReleasePublishRequest(**params))

    def test_overlap_without_lineage_still_activates_and_flags(self) -> None:
        """时间窗重叠照样激活: unknown lineage keeps legacy activate+flag behaviour."""
        res = self._publish("ed-overlap-legacy")
        self.assertEqual(res.active_edition.edition_id, "ed-overlap-legacy")
        self.assertEqual(len(res.overlap_conflicts), 1)
        self.assertEqual(res.overlap_conflicts[0].existing_edition_id, self.seed_id)
        self.assertFalse(res.idempotent)
        self.assertEqual(self.release.active_edition().edition_id, "ed-overlap-legacy")

    def test_same_source_chain_bridges_old_window_without_gap(self) -> None:
        """同源重叠 -> 平滑收口旧窗: old until becomes new from, windows adjacent."""
        self._publish(
            "ed-source-a",
            effective_from="2026-12-15T00:00:00+00:00",
            effective_until="2027-02-01T00:00:00+00:00",
            source_id="cine-lexicon",
        )
        res_b = self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-source-b",
                effective_from="2026-12-20T00:00:00+00:00",
                effective_until="2027-03-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                expected_edition="ed-source-a",
                source_id="cine-lexicon",
            )
        )
        self.assertEqual(res_b.resolution, "BRIDGED")
        self.assertTrue(res_b.bridged)
        self.assertEqual(len(res_b.window_closures), 1)
        closure = res_b.window_closures[0]
        self.assertEqual(closure.existing_edition_id, "ed-source-a")
        self.assertEqual(closure.new_effective_until_utc, "2026-12-20T00:00:00+00:00")

        old = next(e for e in self.release.history() if e.edition_id == "ed-source-a")
        self.assertEqual(old.effective_until, "2026-12-20T00:00:00+00:00")
        # Half-open adjacency: at the bridge boundary the new window starts
        # (inclusive) and the old one has already ended (exclusive).
        at_before = datetime(2026, 12, 19, tzinfo=timezone.utc)
        at_boundary = datetime(2026, 12, 20, tzinfo=timezone.utc)
        self.assertEqual(select_edition_at([old, res_b.active_edition], at_before).edition_id, "ed-source-a")
        self.assertEqual(select_edition_at([old, res_b.active_edition], at_boundary).edition_id, "ed-source-b")

    def test_explicit_same_source_bridges_seed_window(self) -> None:
        """An explicit same_source verdict bridges even when the seed lacks a source marker."""
        res = self._publish("ed-bridge-flag", same_source=True)
        self.assertEqual(res.resolution, "BRIDGED")
        self.assertTrue(res.window_closures)
        seed_after = next(e for e in self.release.history() if e.edition_id == self.seed_id)
        self.assertEqual(seed_after.effective_until, "2026-12-15T00:00:00+00:00")

    def test_different_source_overlap_refused_and_head_untouched(self) -> None:
        """异源重叠 -> 拒发: WindowConflictError, no row, head stays, no silent go-live."""
        self._publish("ed-vendor-a", source_id="vendor-a")
        with self.assertRaises(WindowConflictError) as ctx:
            self.release.publish(
                ReleasePublishRequest(
                    edition_id="ed-vendor-b",
                    effective_from="2026-12-20T00:00:00+00:00",
                    effective_until="2027-03-01T00:00:00+00:00",
                    mounts=self.seed["mounts"],
                    adapter_edges=self.seed["adapter_edges"],
                    ban_rules=self.seed["ban_rules"],
                    expected_edition="ed-vendor-a",
                    source_id="vendor-b",
                )
            )
        self.assertTrue(ctx.exception.conflicts)
        self.assertEqual(self.release.active_edition().edition_id, "ed-vendor-a")
        ids = {e.edition_id for e in self.release.history()}
        self.assertNotIn("ed-vendor-b", ids)

    def test_explicit_different_source_refused_even_without_markers(self) -> None:
        with self.assertRaises(WindowConflictError):
            self._publish("ed-cross-flag", same_source=False)
        self.assertEqual(self.release.active_edition().edition_id, self.seed_id)

    def test_strict_policy_rejects_any_overlap(self) -> None:
        with self.assertRaises(WindowConflictError):
            self._publish("ed-strict", conflict_policy="reject")
        self.assertEqual(self.release.active_edition().edition_id, self.seed_id)

    def test_permissive_policy_flags_overlap_but_activates(self) -> None:
        res = self._publish("ed-allow", conflict_policy="allow")
        self.assertEqual(res.resolution, "OVERLAP_FLAGGED")
        self.assertEqual(res.active_edition.edition_id, "ed-allow")

    def test_retry_same_version_takes_effect_once(self) -> None:
        """Retrying the identical edition request is idempotent: one row, one head move."""
        req = ReleasePublishRequest(
            edition_id="ed-retry",
            effective_from="2027-01-01T00:00:00+00:00",
            effective_until="2027-02-01T00:00:00+00:00",
            mounts=self.seed["mounts"],
            adapter_edges=self.seed["adapter_edges"],
            ban_rules=self.seed["ban_rules"],
            expected_edition=self.seed_id,
        )
        first = self.release.publish(req)
        seq_after_first = first.active_edition.edition_seq
        history_len = len(self.release.history())

        # Retry re-sends the original expected_edition which is now stale;
        # idempotent replay must win over the CAS conflict.
        second = self.release.publish(req)
        self.assertTrue(second.idempotent)
        self.assertEqual(second.resolution, "IDEMPOTENT_REPLAY")
        self.assertEqual(second.active_edition.edition_id, "ed-retry")
        self.assertEqual(second.active_edition.edition_seq, seq_after_first)
        self.assertEqual(len(self.release.history()), history_len)
        self.assertEqual(self.release.active_edition().edition_id, "ed-retry")

    def test_same_edition_id_with_different_content_is_conflict(self) -> None:
        self._publish("ed-dup", effective_from="2027-01-01T00:00:00+00:00", effective_until="2027-02-01T00:00:00+00:00")
        changed = dict(self.seed)
        changed_mounts = list(self.seed["mounts"]) + [
            {"code": "NEW_MOUNT", "ffd_mm": "30.00", "throat_mm": "40.00", "default_circle_mm": "43.27", "aliases": ["NEW"]}
        ]
        with self.assertRaises(DuplicateEditionError):
            self.release.publish(
                ReleasePublishRequest(
                    edition_id="ed-dup",
                    effective_from="2027-01-01T00:00:00+00:00",
                    effective_until="2027-02-01T00:00:00+00:00",
                    mounts=changed_mounts,
                    adapter_edges=self.seed["adapter_edges"],
                    ban_rules=self.seed["ban_rules"],
                    expected_edition="ed-dup",
                )
            )
            self.assertTrue(issubclass(DuplicateEditionError, VersionConflictError))

    def test_rollback_validates_concurrent_version(self) -> None:
        self._publish("ed-rb-v2", effective_from="2027-01-01T00:00:00+00:00", effective_until="2027-02-01T00:00:00+00:00")
        with self.assertRaises(VersionConflictError) as ctx:
            self.release.rollback(self.seed_id, expected_edition="ed-stale-head")
        self.assertEqual(ctx.exception.actual_edition, "ed-rb-v2")
        self.assertEqual(self.release.active_edition().edition_id, "ed-rb-v2")

    def test_rollback_retry_is_idempotent(self) -> None:
        self._publish("ed-rb-once", effective_from="2027-01-01T00:00:00+00:00", effective_until="2027-02-01T00:00:00+00:00")
        first = self.release.rollback(self.seed_id, expected_edition="ed-rb-once")
        self.assertEqual(first.active_edition.edition_id, self.seed_id)
        history_len = len(self.release.history())
        second = self.release.rollback(self.seed_id, expected_edition="ed-rb-once")
        self.assertTrue(second.idempotent)
        self.assertEqual(second.resolution, "IDEMPOTENT_REPLAY")
        self.assertEqual(len(self.release.history()), history_len)
        self.assertEqual(self.release.active_edition().edition_id, self.seed_id)

    def test_query_time_resolution_half_open_and_rollback_excluded(self) -> None:
        future = self._publish(
            "ed-window-future",
            effective_from="2027-06-01T00:00:00+00:00",
            effective_until="2027-07-01T00:00:00+00:00",
            expected_edition=self.seed_id,
        )
        # Seed window [2026-12-01, 2027-01-01); future window is disjoint.
        self.assertEqual(self.release.resolve_edition_at(T_2026_12_10).edition_id, self.seed_id)
        self.assertEqual(self.release.resolve_edition_at("2027-06-01T00:00:00+00:00").edition_id, "ed-window-future")
        # At the exclusive end of the future window neither generation covers.
        self.assertIsNone(self.release.resolve_edition_at(T_2027_07_01))
        # Roll the future edition back; it must never serve even inside its window.
        self.release.rollback(self.seed_id, expected_edition="ed-window-future")
        self.assertIsNone(self.release.resolve_edition_at(T_2027_06_10))
        self.assertEqual(self.release.resolve_edition_at(T_2026_12_10).edition_id, self.seed_id)
        serving = self.release.resolve_serving_edition(T_2026_12_10)
        self.assertEqual(serving.edition_id, self.seed_id)
        self.assertEqual(serving.matching_edition_ids, (self.seed_id,))


class TestWindowedOnlineRecallAndRanking(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "window_runtime.db"
        self.policy_path = ROOT / "configs" / "mount_lexicon_policy.json"
        self.seed_path = ROOT / "sample_data" / "mount_lexicon_seed.json"
        self.runtime = EngineRuntime.bootstrap(self.db_path, self.policy_path, self.seed_path)
        self.policy, self.seed = load_fixtures()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _publish_restricted_edition(self) -> str:
        """A 2027-01 edition whose lexicon drops CANON_RF and all RF edges."""
        mounts = [m for m in self.seed["mounts"] if m["code"] != "CANON_RF"]
        edges = [e for e in self.seed["adapter_edges"] if e["body_mount"] != "CANON_RF" and e["lens_mount"] != "CANON_RF"]
        res = self.runtime.release_ctrl.publish(
            ReleasePublishRequest(
                edition_id="ed-restricted-rf",
                effective_from="2027-01-01T00:00:00+00:00",
                effective_until="2027-02-01T00:00:00+00:00",
                mounts=mounts,
                adapter_edges=edges,
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        return res.active_edition.edition_id

    def test_default_head_path_still_takes_future_edition_immediately(self) -> None:
        """未来生效版也立刻接管改写: no query_time -> WAL head serves even if its window is future."""
        self._publish_restricted_edition()
        out = self.runtime.run_rewrite_pipeline(
            query_id="Q-HEAD",
            raw_query="PL口 35mm 转 E卡口",
        )
        self.assertEqual(out["verdict"]["edition_id"], "ed-restricted-rf")
        self.assertEqual(out["verdict"]["decision_status"], "ALLOW")

    def test_recall_verifies_window_out_of_window_alias_does_not_respond(self) -> None:
        self._publish_restricted_edition()

        # Inside the seed window (2026-12): full seed dictionary -> RF recalled and rewritten.
        old = self.runtime.run_rewrite_pipeline(
            query_id="Q-OLD-TIME",
            raw_query="RF口 50定 转 E卡口",
            query_time=T_2026_12_10,
        )
        self.assertEqual(old["window"]["serving_edition_id"], self.seed["edition_id"])
        self.assertEqual(old["normalized"]["source_mount"]["mount_code"], "CANON_RF")
        self.assertEqual(old["verdict"]["edition_id"], self.seed["edition_id"])

        # Inside the restricted edition window (2027-01): the RF dictionary
        # entry is absent, so an RF-only query cannot recall any mount.
        new = self.runtime.run_rewrite_pipeline(
            query_id="Q-NEW-TIME",
            raw_query="RF口 50定",
            query_time="2027-01-15T00:00:00+00:00",
        )
        self.assertEqual(new["window"]["serving_edition_id"], "ed-restricted-rf")
        self.assertIsNone(new["normalized"]["source_mount"])
        self.assertTrue(any(w["code"] == "UNKNOWN_MOUNT" for w in new["normalized"]["warnings"]))
        self.assertEqual(new["verdict"]["decision_status"], "REJECT_OOD")
        self.assertEqual(new["verdict"]["edition_id"], "ed-restricted-rf")

        # Outside every window: no dictionary responds at all.
        gap = self.runtime.run_rewrite_pipeline(
            query_id="Q-GAP",
            raw_query="PL口 35mm 转 E卡口",
            query_time=T_2027_07_01,
        )
        self.assertTrue(gap["window"]["out_of_window"])
        self.assertIsNone(gap["normalized"]["source_mount"])
        self.assertEqual(gap["verdict"]["edition_id"], "NO_ACTIVE_WINDOW")

    def test_candidate_ranking_uses_window_valid_edge_table(self) -> None:
        """候选排序: an extra high-weight edge only ranks inside its edition window."""
        extra_edge = {
            "lens_mount": "ARRI_PL",
            "body_mount": "CANON_RF",
            "min_thickness_mm": "28.00",
            "optical_relay": False,
            "weight": 0.999,
            "adapter_code": "PL-RF-NEW-HIGH",
        }
        ranking_edition = "ed-ranking-window"
        self.runtime.release_ctrl.publish(
            ReleasePublishRequest(
                edition_id=ranking_edition,
                effective_from="2027-03-01T00:00:00+00:00",
                effective_until="2027-04-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=list(self.seed["adapter_edges"]) + [extra_edge],
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        scan = self.runtime.scanner.scan("PL口 35mm 转 RF口")
        nq_seed = self.runtime.normalizer.normalize(scan)

        # At 2026-12 the seed graph ranks only the original PL->RF adapter.
        seed_tree = self.runtime.graph_catalog.expand(nq_seed, query_time=T_2026_12_10)
        self.assertEqual(seed_tree.edition_id, self.seed["edition_id"])
        seed_chain_codes = {h.adapter_code for p in seed_tree.paths for h in p.hops}
        self.assertNotIn("PL-RF-NEW-HIGH", seed_chain_codes)
        pl_rf_paths_seed = [p for p in seed_tree.paths if p.target_mount == "CANON_RF"]
        self.assertTrue(pl_rf_paths_seed)

        # At 2027-03 the ranking edition serves and the new high-weight edge is top-ranked.
        nq_new = self.runtime.normalizer.normalize(scan)
        new_tree = self.runtime.graph_catalog.expand(nq_new, query_time="2027-03-10T00:00:00+00:00")
        self.assertEqual(new_tree.edition_id, ranking_edition)
        top = new_tree.paths[0]
        self.assertIn("PL-RF-NEW-HIGH", [h.adapter_code for h in top.hops])
        self.assertEqual(top.target_mount, "CANON_RF")

    def test_windowed_pipeline_ledger_stamps_serving_edition(self) -> None:
        self._publish_restricted_edition()
        out = self.runtime.run_rewrite_pipeline(
            query_id="Q-LEDGER-TIME",
            raw_query="PL口 35mm 转 E卡口",
            query_time=T_2026_12_10,
        )
        trace = out["trace"]
        self.assertEqual(trace["edition_id"], self.seed["edition_id"])
        recent = self.runtime.ledger.recent_traces(limit=5)
        self.assertTrue(any(t.edition_id == self.seed["edition_id"] for t in recent))

    def test_normalizer_direct_query_time_recall_is_window_scoped(self) -> None:
        """Recall at the normalizer layer also verifies the query-time window."""
        self._publish_restricted_edition()
        old_scan = self.runtime.scanner.scan("RF口 50定 转 E卡口")
        old_nq = self.runtime.normalizer.normalize(old_scan, query_time=T_2026_12_10)
        self.assertEqual(old_nq.source_mount.mount_code, "CANON_RF")

        new_scan = self.runtime.scanner.scan("RF口 50定")
        new_nq = self.runtime.normalizer.normalize(new_scan, at="2027-01-15T00:00:00+00:00")
        self.assertIsNone(new_nq.source_mount)
        self.assertTrue(any(w.code == "UNKNOWN_MOUNT" for w in new_nq.warnings))


class TestWindowGovernanceHttp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "window_http.db"
        self.server = create_server(
            "127.0.0.1", 0, self.db_path, ROOT / "configs" / "mount_lexicon_policy.json",
            ROOT / "sample_data" / "mount_lexicon_seed.json",
        )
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

    def test_resolve_endpoint_and_windowed_rewrite(self) -> None:
        code, state = self._request("GET", "/api/release/resolve?at=2026-12-10T00:00:00Z")
        self.assertEqual(code, 200)
        self.assertEqual(state["serving_edition_id"], "ed-2026.12.01")

        code, rw = self._request(
            "POST",
            "/api/rewrite",
            {"query_id": "H-WIN", "raw_query": "PL口 35mm 转 E卡口", "query_time": "2026-12-10T00:00:00+00:00"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(rw["window"]["serving_edition_id"], "ed-2026.12.01")
        self.assertEqual(rw["verdict"]["edition_id"], "ed-2026.12.01")
        self.assertEqual(rw["verdict"]["decision_status"], "ALLOW")

        code, rw2 = self._request(
            "POST",
            "/api/rewrite",
            {"query_id": "H-WIN2", "raw_query": "PL口 35mm 转 E卡口", "at": "2027-07-01T00:00:00+00:00"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(rw2["window"]["out_of_window"])

    def test_cross_source_publish_returns_409_and_retry_is_idempotent(self) -> None:
        body_a = {
            "edition_id": "ed-http-a",
            "effective_from": "2026-12-15T00:00:00+00:00",
            "effective_until": "2027-02-01T00:00:00+00:00",
            "expected_edition": "ed-2026.12.01",
            "source_id": "http-vendor-a",
        }
        code, pub_a = self._request("POST", "/api/release/publish", body_a)
        self.assertEqual(code, 200, pub_a)
        self.assertEqual(pub_a["release"]["resolution"], "OVERLAP_FLAGGED")  # seed lineage unknown

        body_b = dict(body_a, edition_id="ed-http-b", source_id="http-vendor-b",
                      effective_from="2026-12-20T00:00:00+00:00",
                      effective_until="2027-03-01T00:00:00+00:00",
                      expected_edition="ed-http-a")
        code, err = self._request("POST", "/api/release/publish", body_b)
        self.assertEqual(code, 409)
        self.assertEqual(err["code"], "WINDOW_CONFLICT_UNRESOLVED")

        # Identical retry of body_a (same edition id) replays idempotently.
        code, retry = self._request("POST", "/api/release/publish", body_a)
        self.assertEqual(code, 200, retry)
        self.assertTrue(retry["release"]["idempotent"])
        self.assertEqual(retry["release"]["active_edition"]["edition_id"], "ed-http-a")


if __name__ == "__main__":
    unittest.main()
