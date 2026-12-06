"""Unit tests for M6 mount_release_switch covering , , and ."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lens_mount_query.core.catalog_wal import CatalogWalStore
from lens_mount_query.mount_release_switch import (
    MountReleaseSwitchService,
    ReleasePublishRequest,
    VersionConflictError,
)
from lens_mount_query.mount_release_switch.release_ctrl import compute_lexicon_config_hash

ROOT = Path(__file__).resolve().parents[1]


class TestMountReleaseSwitch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.policy = json.loads((ROOT / "configs" / "mount_lexicon_policy.json").read_text(encoding="utf-8"))
        self.seed = json.loads((ROOT / "sample_data" / "mount_lexicon_seed.json").read_text(encoding="utf-8"))
        self.wal = CatalogWalStore(Path(self._tmp.name) / "release.db")
        self.release = MountReleaseSwitchService(self.wal, self.policy)
        self.release.ensure_seed_edition(self.seed)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_optimistic_lock_rejects_stale_expected_edition(self) -> None:
        """Stale expected_edition raises VersionConflictError without overwriting WAL head."""
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-2026.12.02",
                effective_from="2027-01-01T00:00:00+00:00",
                effective_until="2027-02-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        with self.assertRaises(VersionConflictError) as ctx:
            self.release.publish(
                ReleasePublishRequest(
                    edition_id="ed-2026.12.03-stale",
                    effective_from="2027-02-01T00:00:00+00:00",
                    effective_until="2027-03-01T00:00:00+00:00",
                    mounts=self.seed["mounts"],
                    adapter_edges=self.seed["adapter_edges"],
                    ban_rules=self.seed["ban_rules"],
                    expected_edition=self.seed["edition_id"],
                )
            )
        self.assertEqual(ctx.exception.actual_edition, "ed-2026.12.02")
        self.assertEqual(self.release.active_edition().edition_id, "ed-2026.12.02")  # type: ignore[union-attr]

    def test_adjacent_half_open_windows_do_not_overlap(self) -> None:
        """Adjacent [t0, t1) and [t1, t2) windows yield zero overlap conflicts."""
        res = self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-adjacent",
                effective_from="2027-01-01T00:00:00+00:00",
                effective_until="2027-02-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        self.assertEqual(res.overlap_conflicts, ())

    def test_overlapping_window_is_detected_and_flagged(self) -> None:
        """Overlapping effective window records explicit EditionOverlapConflict."""
        res = self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-overlap",
                effective_from="2026-12-15T00:00:00+00:00",
                effective_until="2027-01-15T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=self.seed["adapter_edges"],
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        self.assertEqual(len(res.overlap_conflicts), 1)
        self.assertEqual(res.overlap_conflicts[0].existing_edition_id, self.seed["edition_id"])

    def test_config_hash_deterministic_and_sensitive_to_edge_order_invariance(self) -> None:
        """config_hash is order-invariant for edge permutation yet sensitive to weight change."""
        h1 = compute_lexicon_config_hash(
            self.seed["mounts"],
            self.seed["adapter_edges"],
            self.seed["ban_rules"],
            self.policy,
        )
        h2 = compute_lexicon_config_hash(
            list(reversed(self.seed["mounts"])),
            list(reversed(self.seed["adapter_edges"])),
            list(reversed(self.seed["ban_rules"])),
            self.policy,
        )
        self.assertEqual(h1, h2)
        mod_policy = dict(self.policy)
        mod_policy["beam_width"] = 8
        h3 = compute_lexicon_config_hash(
            self.seed["mounts"],
            self.seed["adapter_edges"],
            self.seed["ban_rules"],
            mod_policy,
        )
        self.assertNotEqual(h1, h3)

    def test_rollback_restores_prior_edition_and_hash(self) -> None:
        seed_hash = self.release.active_edition().config_hash  # type: ignore[union-attr]
        self.release.publish(
            ReleasePublishRequest(
                edition_id="ed-bad",
                effective_from="2027-01-01T00:00:00+00:00",
                effective_until="2027-02-01T00:00:00+00:00",
                mounts=self.seed["mounts"],
                adapter_edges=[],
                ban_rules=self.seed["ban_rules"],
                expected_edition=self.seed["edition_id"],
            )
        )
        rb = self.release.rollback(self.seed["edition_id"], expected_edition="ed-bad")
        self.assertEqual(rb.active_edition.edition_id, self.seed["edition_id"])
        self.assertEqual(rb.active_edition.config_hash, seed_hash)

    def test_seed_idempotent_and_history_ordered(self) -> None:
        again = self.release.ensure_seed_edition(self.seed)
        self.assertEqual(again.edition_id, self.seed["edition_id"])
        self.assertEqual(len(self.release.history()), 1)


if __name__ == "__main__":
    unittest.main()
