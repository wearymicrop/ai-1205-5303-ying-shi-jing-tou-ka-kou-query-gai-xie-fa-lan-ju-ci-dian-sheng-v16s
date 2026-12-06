"""Public service facade for flange lexicon release switch and WAL state propagation."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..core.catalog_wal import CatalogWalStore
from .contracts import (
    LexiconEdition,
    ReleasePublishRequest,
    ReleaseSwitchResult,
    ServingEdition,
)
from .release_ctrl import ReleaseController
from .windowing import (
    matching_edition_ids_at,
    parse_query_time,
)


class MountReleaseSwitchService:
    """Service coordinating lexicon edition bootstrap, optimistic publish, rollback, and window resolution."""

    def __init__(self, wal_store: CatalogWalStore, base_policy: Mapping[str, Any]) -> None:
        self._controller = ReleaseController(wal_store, base_policy)

    def ensure_seed_edition(self, seed_payload: Mapping[str, Any]) -> LexiconEdition:
        """Seed initial edition if WAL head is empty; otherwise return current active edition."""
        active = self._controller.get_active_edition()
        if active is not None:
            return active
        source_id = seed_payload.get("source_id") or seed_payload.get("source") or seed_payload.get("lexicon_source")
        req = ReleasePublishRequest(
            edition_id=str(seed_payload["edition_id"]),
            effective_from=str(seed_payload["effective_from"]),
            effective_until=str(seed_payload["effective_until"]),
            mounts=list(seed_payload.get("mounts", [])),
            adapter_edges=list(seed_payload.get("adapter_edges", [])),
            ban_rules=list(seed_payload.get("ban_rules", [])),
            policy_overrides=dict(seed_payload.get("policy", {})),
            expected_edition=None,
            source_id=source_id,
        )
        return self._controller.publish_edition(req).active_edition

    def publish(self, request: ReleasePublishRequest) -> ReleaseSwitchResult:
        """Publish and atomically switch active flange lexicon edition."""
        return self._controller.publish_edition(request)

    def rollback(self, target_edition_id: str, expected_edition: Optional[str] = None) -> ReleaseSwitchResult:
        """Roll back active flange lexicon edition to a prior revision."""
        return self._controller.rollback_edition(target_edition_id, expected_edition=expected_edition)

    def active_edition(self) -> Optional[LexiconEdition]:
        """Get current active edition metadata and payload (WAL head, control-plane view)."""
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

    def resolve_edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        """Return the edition whose half-open UTC window contains ``query_time``.

        This is the online recall / ranking lookup: dictionaries whose window
        is outside the query instant (and rolled-back generations) never
        respond.  When several windows overlap at the instant, the newest
        published generation is selected deterministically.
        """
        return self._controller.select_edition_at(query_time)

    # Domain-vocabulary aliases for query-time serving lookup.
    def edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        return self.resolve_edition_at(query_time)

    def serving_edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        return self.resolve_edition_at(query_time)

    def active_edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        return self.resolve_edition_at(query_time)

    def get_edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        return self.resolve_edition_at(query_time)

    def resolve_serving_edition(self, query_time: Any = None) -> Optional[ServingEdition]:
        """Return a :class:`ServingEdition` bundle with all windows matching the query instant."""
        at = parse_query_time(query_time)
        editions = self._controller.list_editions()
        selected = None
        # Reuse the controller's deterministic selection via the public helper path.
        from .windowing import select_edition_at

        selected = select_edition_at(editions, at)
        if selected is None:
            return None
        return ServingEdition(
            edition=selected,
            query_time_utc=at.isoformat(),
            matching_edition_ids=matching_edition_ids_at(editions, at),
        )

    def window_state_at(self, query_time: Any = None) -> dict[str, Any]:
        """Serializable window resolution snapshot for HTTP/audit surfaces."""
        serving = self.resolve_serving_edition(query_time)
        if serving is None:
            return {
                "query_time_utc": parse_query_time(query_time).isoformat(),
                "serving_edition_id": None,
                "config_hash": None,
                "matching_edition_ids": [],
                "window_verified": False,
            }
        return {
            "query_time_utc": serving.query_time_utc,
            "serving_edition_id": serving.edition_id,
            "config_hash": serving.config_hash,
            "matching_edition_ids": list(serving.matching_edition_ids),
            "window_overlap": serving.window_overlap,
            "window_verified": True,
        }
