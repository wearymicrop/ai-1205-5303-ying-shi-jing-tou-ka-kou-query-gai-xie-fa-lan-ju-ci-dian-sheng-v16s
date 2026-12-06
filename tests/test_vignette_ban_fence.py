"""Unit tests for M4 vignette_ban_fence covering , , and ."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.flange_unit_norm import FlangeUnitNormService
from lens_mount_query.mount_graph_catalog import MountGraphCatalogService
from lens_mount_query.mount_release_switch import MountReleaseSwitchService, ReleasePublishRequest
from lens_mount_query.optic_token_scanner import OpticTokenScannerService
from lens_mount_query.vignette_ban_fence import VignetteBanFenceService

ROOT = Path(__file__).resolve().parents[1]


class TestVignetteBanFence(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
        self.seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
        self.wal = CatalogWalStore(Path(self._tmp.name) / "fence.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)
        self.scanner = OpticTokenScannerService()
        self.norm = FlangeUnitNormService(self.seed["mounts"])
        self.catalog = MountGraphCatalogService(self.release)
        self.fence = VignetteBanFenceService(self.release)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rule_priority_order_invariant_to_input_shuffle(self) -> None:
        """Overlapping ban rules resolve identically regardless of rule array order."""
        rules_a = [
            {
                "rule_id": "R-LOW",
                "lens_mount": "ARRI_PL",
                "body_mount": "MFT",
                "sensor_format": "*",
                "severity": 75,
                "priority": 60,
                "reason_code": "ERR_LOW_RULE",
                "message": "Low priority warning",
                "max_rear_protrusion_mm": "15.00",
                "effective_from": "2026-12-01T00:00:00+00:00",
                "effective_until": "2027-06-01T00:00:00+00:00",
            },
            {
                "rule_id": "R-HIGH",
                "lens_mount": "ARRI_PL",
                "body_mount": "MFT",
                "sensor_format": "*",
                "severity": 98,
                "priority": 120,
                "reason_code": "ERR_HIGH_PRIORITY_COLLISION",
                "message": "High priority mechanical collision",
                "max_rear_protrusion_mm": "18.00",
                "effective_from": "2026-12-01T00:00:00+00:00",
                "effective_until": "2027-06-01T00:00:00+00:00",
            },
        ]
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-order-a",
                effective_from="2026-12-02T00:00:00+00:00",
                effective_until="2027-01-02T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=rules_a,
                expected_edition=self.seed["edition_id"],
            )
        )
        nq = self.norm.normalize(self.scanner.scan("PL口 50定 转 M43 深后组21mm"))
        beam = self.catalog.expand(nq)
        dec_a = self.fence.evaluate(nq, beam, eval_at=datetime(2026, 12, 10, tzinfo=timezone.utc))

        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-order-b",
                effective_from="2026-12-02T00:00:00+00:00",
                effective_until="2027-01-02T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=list(reversed(rules_a)),
                expected_edition="ed-order-a",
            )
        )
        dec_b = self.fence.evaluate(nq, self.catalog.expand(nq), eval_at=datetime(2026, 12, 10, tzinfo=timezone.utc))
        self.assertEqual(dec_a.blocked_tickets[0].rule_id, "R-HIGH")
        self.assertEqual(dec_a.blocked_tickets[0].rule_id, dec_b.blocked_tickets[0].rule_id)

    def test_half_open_rule_boundary_utc(self) -> None:
        """Rule applies on [effective_from, effective_until) and expires strictly at effective_until."""
        nq = self.norm.normalize(self.scanner.scan("PL口 50定 转 M43 深后组21mm"))
        beam = self.catalog.expand(nq)
        at_start = self.fence.evaluate(nq, beam, eval_at=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))
        at_end = self.fence.evaluate(nq, beam, eval_at=datetime(2027, 6, 1, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(at_start.allowed_paths, ())
        self.assertGreater(len(at_end.allowed_paths), 0)

    def test_fence_cache_flushed_on_rule_change(self) -> None:
        """Fence decision cache invalidates when WAL ban rules change."""
        nq = self.norm.normalize(self.scanner.scan("PL头 35mm 转 E卡口"))
        beam = self.catalog.expand(nq)
        d1 = self.fence.evaluate(nq, beam)
        d2 = self.fence.evaluate(nq, beam)
        self.assertFalse(d1.cache_hit)
        self.assertTrue(d2.cache_hit)

        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-fence-v2",
                effective_from="2026-12-04T00:00:00+00:00",
                effective_until="2027-01-04T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=[],
                expected_edition=self.seed["edition_id"],
            )
        )
        d3 = self.fence.evaluate(nq, self.catalog.expand(nq))
        self.assertFalse(d3.cache_hit)
        self.assertEqual(self.fence.invalidation_count, 1)

    def test_vignette_blocks_s35_on_vv_sensor(self) -> None:
        nq = self.norm.normalize(
            self.scanner.scan("PL头 18mm S35 转 E卡口"),
            target_sensor="VV",
            lens_image_circle_mm="28.20",
        )
        dec = self.fence.evaluate(nq, self.catalog.expand(nq))
        self.assertEqual(dec.allowed_paths, ())
        self.assertEqual(dec.blocked_tickets[0].reason_code, "ERR_VIGNETTE_CIRCLE_DEFICIT")

    def test_short_flange_on_deep_body_blocked(self) -> None:
        nq = self.norm.normalize(self.scanner.scan("E卡口 24mm 转 PL口"))
        dec = self.fence.evaluate(nq, self.catalog.expand(nq))
        self.assertEqual(dec.allowed_paths, ())
        self.assertEqual(dec.blocked_tickets[0].reason_code, "ERR_FLANGE_PHYSICAL_INCOMPATIBLE")
        self.assertEqual(dec.blocked_tickets[0].flange_delta_mm, Decimal("-34.00"))

    def test_compatible_ef_to_rf_full_frame_allowed(self) -> None:
        nq = self.norm.normalize(self.scanner.scan("EF口 50定 FF 转 RF口"))
        dec = self.fence.evaluate(nq, self.catalog.expand(nq))
        self.assertGreater(len(dec.allowed_paths), 0)
        self.assertEqual(dec.blocked_tickets, ())


if __name__ == "__main__":
    unittest.main()
