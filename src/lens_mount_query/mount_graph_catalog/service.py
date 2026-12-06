"""Public service facade syncing mount compatibility graph with WAL lexicon editions."""

from __future__ import annotations

from typing import Any, Optional

from ..flange_unit_norm.contracts import NormalizedOpticQuery
from ..mount_release_switch.contracts import LexiconEdition
from ..mount_release_switch.service import MountReleaseSwitchService
from .contracts import CatalogSyncState, RewriteBeamTree
from .graph_beam import MountAdapterGraph

NO_WINDOW_EDITION_ID = "NO_ACTIVE_WINDOW"


class MountGraphCatalogService:
    """Service maintaining edition-bound mount adapter graph and invalidated query cache."""

    def __init__(self, release_service: MountReleaseSwitchService) -> None:
        self._release_service = release_service
        self._active_key: tuple[str, str] = ("", "")
        self._graph: MountAdapterGraph | None = None
        self._beam_cache: dict[tuple[str, str, str, str, str], RewriteBeamTree] = {}
        self._invalidations = 0
        self._cache_hits = 0
        # Graphs for explicitly window-resolved editions (query-time recall),
        # kept separate from the head graph so historical/timed queries never
        # thrash or leak the current-head edge table.
        self._edition_graphs: dict[tuple[str, str], MountAdapterGraph] = {}

    def _sync_from_wal(self) -> tuple[str, str, MountAdapterGraph]:
        active = self._release_service.active_edition()
        if active is None:
            raise RuntimeError("No active lexicon edition available in WAL store")
        key = (active.edition_id, active.config_hash)
        if key != self._active_key or self._graph is None:
            if self._active_key != ("", ""):
                self._invalidations += 1
            self._beam_cache.clear()
            self._graph = MountAdapterGraph.from_lexicon_payload(active.payload)
            self._active_key = key
        return active.edition_id, active.config_hash, self._graph

    def _graph_for_edition(self, edition: LexiconEdition) -> tuple[str, str, MountAdapterGraph]:
        key = (edition.edition_id, edition.config_hash)
        graph = self._edition_graphs.get(key)
        if graph is None:
            graph = MountAdapterGraph.from_lexicon_payload(edition.payload)
            self._edition_graphs[key] = graph
        return edition.edition_id, edition.config_hash, graph

    def sync_state(self) -> CatalogSyncState:
        """Synchronize graph with WAL edition and return current cache/edge telemetry."""
        edition_id, config_hash, graph = self._sync_from_wal()
        return CatalogSyncState(
            edition_id=edition_id,
            config_hash=config_hash,
            edge_count=graph.edge_count(),
            cache_invalidations=self._invalidations,
            cache_hits=self._cache_hits,
        )

    def expand(
        self,
        query: NormalizedOpticQuery,
        *,
        query_time: Any = None,
        at: Any = None,
        edition: Optional[LexiconEdition] = None,
    ) -> RewriteBeamTree:
        """Expand mount adapter rewrite paths using edition-aware cache invalidation.

        When ``query_time``/``at`` is supplied (or an explicit ``edition`` is
        passed), candidate ranking is bound to the lexicon generation whose
        half-open effective window contains that instant; out-of-window edge
        tables can never participate in ranking.  With neither argument the WAL
        head edition is used (immediate takeover after publish).
        """
        time_point = query_time if query_time is not None else at
        if edition is None and time_point is not None:
            edition = self._release_service.resolve_edition_at(time_point)
            if edition is None:
                return RewriteBeamTree(
                    edition_id=NO_WINDOW_EDITION_ID,
                    config_hash="none",
                    paths=(),
                    warnings=("NO_LEXICON_WINDOW_AT_QUERY_TIME",),
                )

        if edition is not None:
            edition_id, config_hash, graph = self._graph_for_edition(edition)
        else:
            edition_id, config_hash, graph = self._sync_from_wal()

        cache_key = (
            edition_id,
            config_hash,
            query.source_mount.mount_code if query.source_mount else "NONE",
            query.target_mount.mount_code if query.target_mount else "ANY",
            f"{query.sensor_format.format_code}:{query.focal_mm}:{query.t_stop}",
        )
        cached = self._beam_cache.get(cache_key)
        if cached is not None:
            self._cache_hits += 1
            return RewriteBeamTree(
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                paths=cached.paths,
                pruned_repeats=cached.pruned_repeats,
                pruned_beam_cap=cached.pruned_beam_cap,
                pruned_clearance=cached.pruned_clearance,
                cache_hit=True,
                warnings=cached.warnings,
            )
        tree = graph.expand_beam(query, edition_id=edition_id, config_hash=config_hash)
        self._beam_cache[cache_key] = tree
        return tree
