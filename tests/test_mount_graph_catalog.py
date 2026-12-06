"""Unit tests for M3 mount_graph_catalog covering  beam caps and  cache invalidation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.flange_unit_norm import FlangeUnitNormService
from lens_mount_query.mount_graph_catalog import MountGraphCatalogService
from lens_mount_query.mount_release_switch import MountReleaseSwitchService, ReleasePublishRequest
from lens_mount_query.optic_token_scanner import OpticTokenScannerService

ROOT = Path(__file__).resolve().parents[1]


class TestMountGraphCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
        self.seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
        self.wal = CatalogWalStore(Path(self._tmp.name) / "catalog.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)
        self.scanner = OpticTokenScannerService()
        self.norm = FlangeUnitNormService(self.seed["mounts"])
        self.catalog = MountGraphCatalogService(self.release)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_beam_width_and_max_expansions_cap_fanout(self) -> None:
        """Beam width and max_expansions prevent combinatorial multi-hop fanout."""
        edges = list(self.seed["adapter_edges"])
        # Add dense artificial multi-hop edges between deeper and shallower mounts
        edges.extend([
            {"lens_mount": "ARRI_LPL", "body_mount": "NIKON_Z", "min_thickness_mm": "28.00", "optical_relay": False, "weight": 0.91, "adapter_code": "LPL-Z-1"},
            {"lens_mount": "ARRI_LPL", "body_mount": "MFT", "min_thickness_mm": "24.75", "optical_relay": False, "weight": 0.84, "adapter_code": "LPL-M43-1"},
            {"lens_mount": "CANON_RF", "body_mount": "NIKON_Z", "min_thickness_mm": "4.00", "optical_relay": False, "weight": 0.78, "adapter_code": "RF-Z-1"},
            {"lens_mount": "CANON_RF", "body_mount": "SONY_E", "min_thickness_mm": "2.00", "optical_relay": False, "weight": 0.77, "adapter_code": "RF-E-1"},
        ])
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-dense",
                effective_from="2026-12-02T00:00:00+00:00",
                effective_until="2027-01-02T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=edges,
                ban_rules=self.seed["ban_rules"],
                policy_overrides={"beam_width": 2, "max_expansions": 6, "max_hops": 3},
                expected_edition=self.seed["edition_id"],
            )
        )
        nq = self.norm.normalize(self.scanner.scan("PL头 35mm"))
        tree = self.catalog.expand(nq)
        self.assertLessEqual(len(tree.paths), 4)
        self.assertGreater(tree.pruned_beam_cap, 0)

    def test_cycle_avoidance_blocks_repeat_mounts(self) -> None:
        """Cyclic optical relay edges must not loop back onto already visited mounts."""
        edges = list(self.seed["adapter_edges"]) + [
            {"lens_mount": "ARRI_LPL", "body_mount": "ARRI_PL", "min_thickness_mm": "1.00", "optical_relay": True, "weight": 0.50, "adapter_code": "RELAY-LPL-PL"}
        ]
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-cycle",
                effective_from="2026-12-03T00:00:00+00:00",
                effective_until="2027-01-03T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=edges,
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        nq = self.norm.normalize(self.scanner.scan("PL头 50mm"))
        tree = self.catalog.expand(nq)
        self.assertGreater(tree.pruned_repeats, 0)
        for path in tree.paths:
            visited = [path.source_mount] + [h.body_mount for h in path.hops]
            self.assertEqual(len(visited), len(set(visited)))

    def test_cache_invalidates_on_edition_advance(self) -> None:
        """Graph cache invalidates and refreshes when WAL edition/config_hash advances."""
        nq = self.norm.normalize(self.scanner.scan("EF口 50定 转 RF口"))
        first = self.catalog.expand(nq)
        second = self.catalog.expand(nq)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-v2",
                effective_from="2026-12-05T00:00:00+00:00",
                effective_until="2027-01-05T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                policy_overrides={"hop_decay": 0.90},
                expected_edition=self.seed["edition_id"],
            )
        )
        third = self.catalog.expand(nq)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.edition_id, "ed-v2")
        self.assertEqual(self.catalog.sync_state().cache_invalidations, 1)

    def test_negative_flange_clearance_edge_pruned(self) -> None:
        nq = self.norm.normalize(self.scanner.scan("E卡口 24mm 转 PL口"))
        tree = self.catalog.expand(nq)
        self.assertEqual(tree.paths, ())

    def test_multi_hop_pl_to_lpl_to_e_discovered(self) -> None:
        nq = self.norm.normalize(self.scanner.scan("PL头 35mm 转 E卡口"))
        tree = self.catalog.expand(nq)
        hop_counts = {len(p.hops) for p in tree.paths}
        self.assertIn(1, hop_counts)
        self.assertIn(2, hop_counts)

    def test_sync_state_reports_edge_count(self) -> None:
        state = self.catalog.sync_state()
        self.assertEqual(state.edge_count, len(self.seed["adapter_edges"]))
        self.assertEqual(state.edition_id, self.seed["edition_id"])


if __name__ == "__main__":
    unittest.main()
