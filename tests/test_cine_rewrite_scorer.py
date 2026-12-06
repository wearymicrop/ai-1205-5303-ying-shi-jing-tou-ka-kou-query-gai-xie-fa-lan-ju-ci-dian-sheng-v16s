"""Unit tests for M5 cine_rewrite_scorer covering , , and ."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from lens_mount_query.cine_rewrite_scorer import CineRewriteScorerService
from lens_mount_query.cine_rewrite_scorer.calibration import stable_logsumexp
from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.flange_unit_norm import FlangeUnitNormService
from lens_mount_query.mount_graph_catalog import MountGraphCatalogService
from lens_mount_query.mount_release_switch import MountReleaseSwitchService, ReleasePublishRequest
from lens_mount_query.optic_token_scanner import OpticTokenScannerService
from lens_mount_query.vignette_ban_fence import VignetteBanFenceService

ROOT = Path(__file__).resolve().parents[1]


class TestCineRewriteScorer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
        self.seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
        self.wal = CatalogWalStore(Path(self._tmp.name) / "scorer.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)
        self.scanner = OpticTokenScannerService()
        self.norm = FlangeUnitNormService(self.seed["mounts"])
        self.catalog = MountGraphCatalogService(self.release)
        self.fence = VignetteBanFenceService(self.release)
        self.scorer = CineRewriteScorerService(self.release)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extreme_logits_softmax_and_logsumexp_stability(self) -> None:
        """Logits of +/-500 produce finite normalized probabilities without overflow or NaN."""
        probs_hi = self.scorer.probabilities([500.0, 498.0, -500.0], temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs_hi))
        self.assertAlmostEqual(sum(probs_hi), 1.0, places=6)
        self.assertGreater(probs_hi[0], probs_hi[1])

        probs_lo = self.scorer.probabilities([-500.0, -501.0, -505.0], temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs_lo))
        self.assertAlmostEqual(sum(probs_lo), 1.0, places=6)

        lse = stable_logsumexp([500.0, 500.0])
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(lse, 500.0 + math.log(2.0), places=6)

    def test_temperature_calibration_reduces_nll_and_ece(self) -> None:
        """Temperature calibration lowers validation NLL and ECE on overconfident logits."""
        val_logits = [
            [8.0, 1.0, 0.5],
            [6.5, 2.0, 1.0],
            [5.0, 4.0, 0.2],
            [7.0, 2.5, 1.0],
            [4.5, 3.0, 0.1],
            [5.5, 3.5, 0.2],
        ]
        labels = [0, 1, 1, 0, 1, 0]
        report = self.scorer.fit_temperature(val_logits, labels)
        self.assertGreater(report.optimal_temperature, 1.0)
        self.assertLess(report.nll_after, report.nll_before)
        self.assertLessEqual(report.ece_after, report.ece_before)

    def test_non_optic_ood_query_rejected_despite_single_path(self) -> None:
        """Non-lens OOD query triggers REJECT_OOD rather than accepting softmax=1.0."""
        nq = self.norm.normalize(self.scanner.scan("意式咖啡机 磨豆机 300W 不锈钢"), target_body="SONY_E")
        beam = self.catalog.expand(nq)
        fence = self.fence.evaluate(nq, beam)
        verdict = self.scorer.score(nq, beam, fence)
        self.assertEqual(verdict.decision_status, "REJECT_OOD")
        self.assertIsNotNone(verdict.ood_reason)

    def test_weak_single_candidate_with_noise_rejected_as_ood(self) -> None:
        """Weak mount token buried in unrelated noise fails coverage/energy OOD gate."""
        nq = self.norm.normalize(self.scanner.scan("厨房 搅拌机 塑料杯 电机 PL口 说明书 维修"))
        beam = self.catalog.expand(nq)
        fence = self.fence.evaluate(nq, beam)
        verdict = self.scorer.score(nq, beam, fence)
        self.assertEqual(verdict.decision_status, "REJECT_OOD")

    def test_scorer_cache_invalidates_on_temperature_policy_update(self) -> None:
        """Changing temperature in WAL policy invalidates scorer cache and updates probabilities."""
        nq = self.norm.normalize(self.scanner.scan("PL头 35mm 转 E卡口"))
        beam = self.catalog.expand(nq)
        fence = self.fence.evaluate(nq, beam)
        v1 = self.scorer.score(nq, beam, fence)
        v2 = self.scorer.score(nq, beam, fence)
        self.assertFalse(v1.cache_hit)
        self.assertTrue(v2.cache_hit)

        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-temp-shift",
                effective_from="2026-12-06T00:00:00+00:00",
                effective_until="2027-01-06T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                policy_overrides={"temperature": 2.4},
                expected_edition=self.seed["edition_id"],
            )
        )
        beam2 = self.catalog.expand(nq)
        fence2 = self.fence.evaluate(nq, beam2)
        v3 = self.scorer.score(nq, beam2, fence2)
        self.assertFalse(v3.cache_hit)
        self.assertAlmostEqual(v3.temperature, 2.4, places=4)
        self.assertEqual(self.scorer.invalidation_count, 1)

    def test_allowed_paths_ranked_ahead_of_blocked_paths(self) -> None:
        nq = self.norm.normalize(self.scanner.scan("EF口 50定 FF 转 RF口"))
        beam = self.catalog.expand(nq)
        fence = self.fence.evaluate(nq, beam)
        verdict = self.scorer.score(nq, beam, fence)
        self.assertEqual(verdict.decision_status, "ALLOW")
        self.assertTrue(verdict.candidates[0].allowed)


if __name__ == "__main__":
    unittest.main()
