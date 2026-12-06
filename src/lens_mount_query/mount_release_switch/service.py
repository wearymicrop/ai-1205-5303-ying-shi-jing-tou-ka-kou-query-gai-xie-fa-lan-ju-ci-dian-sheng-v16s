"""Public service facade for flange lexicon release switch and WAL state propagation."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..core.catalog_wal import CatalogWalStore
from .contracts import LexiconEdition, ReleasePublishRequest, ReleaseSwitchResult
from .release_ctrl import ReleaseController


class MountReleaseSwitchService:
    """Service coordinating lexicon edition bootstrap, optimistic publish, and rollback."""

    def __init__(self, wal_store: CatalogWalStore, base_policy: Mapping[str, Any]) -> None:
        self._controller = ReleaseController(wal_store, base_policy)

    def ensure_seed_edition(self, seed_payload: Mapping[str, Any]) -> LexiconEdition:
        """Seed initial edition if WAL head is empty; otherwise return current active edition."""
        active = self._controller.get_active_edition()
        if active is not None:
            return active
        req = ReleasePublishRequest(
            edition_id=str(seed_payload["edition_id"]),
            effective_from=str(seed_payload["effective_from"]),
            effective_until=str(seed_payload["effective_until"]),
            mounts=list(seed_payload.get("mounts", [])),
            adapter_edges=list(seed_payload.get("adapter_edges", [])),
            ban_rules=list(seed_payload.get("ban_rules", [])),
            policy_overrides=dict(seed_payload.get("policy", {})),
            expected_edition=None,
        )
        return self._controller.publish_edition(req).active_edition

    def publish(self, request: ReleasePublishRequest) -> ReleaseSwitchResult:
        """Publish and atomically switch active flange lexicon edition."""
        return self._controller.publish_edition(request)

    def rollback(self, target_edition_id: str, expected_edition: Optional[str] = None) -> ReleaseSwitchResult:
        """Roll back active flange lexicon edition to a prior revision."""
        return self._controller.rollback_edition(target_edition_id, expected_edition=expected_edition)

    def active_edition(self) -> Optional[LexiconEdition]:
        """Get current active edition metadata and payload."""
        return self._controller.get_active_edition()

    def active_cache_key(self) -> tuple[str, str]:
        """Return (edition_id, config_hash) key used by downstream services for invalidation."""
        active = self._controller.get_active_edition()
        if active is None:
            return ("uninitialized", "none")
        return (active.edition_id, active.config_hash)

    def history(self) -> list[LexiconEdition]:
        """Return persisted lexicon editions in reverse sequence order."""
        return self._controller.list_editions()
