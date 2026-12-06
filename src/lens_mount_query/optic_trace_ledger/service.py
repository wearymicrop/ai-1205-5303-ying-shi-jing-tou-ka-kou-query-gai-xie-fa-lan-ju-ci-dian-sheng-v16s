"""Public service facade for optical rewrite trace persistence and replay checks."""

from __future__ import annotations

from pathlib import Path

from ..cine_rewrite_scorer.contracts import RewriteScoreVerdict
from ..core.catalog_wal import CatalogWalStore
from ..vignette_ban_fence.contracts import FenceDecision
from .contracts import LedgerParityReport, ReplayVerification, TraceEntry
from .ledger_store import TraceLedgerStore


class OpticTraceLedgerService:
    """Service recording rewrite trace hashes, exporting snapshots, and checking replay parity."""

    def __init__(self, wal_store: CatalogWalStore) -> None:
        self._store = TraceLedgerStore(wal_store)

    def record(
        self,
        query_id: str,
        raw_query: str,
        verdict: RewriteScoreVerdict,
        fence: FenceDecision,
    ) -> TraceEntry:
        """Persist a rewrite trace entry and return its TraceEntry."""
        return self._store.append_trace(query_id=query_id, raw_query=raw_query, verdict=verdict, fence=fence)

    def recent_traces(self, limit: int = 50) -> list[TraceEntry]:
        """List recent traces in reverse chronological order."""
        return self._store.fetch_recent(limit=limit)

    def verify_replay(
        self,
        trace_id: str,
        raw_query: str,
        verdict: RewriteScoreVerdict,
        fence: FenceDecision,
    ) -> ReplayVerification:
        """Verify deterministic hash equivalence across replay."""
        return self._store.verify_replay(trace_id=trace_id, raw_query=raw_query, verdict=verdict, fence=fence)

    def summary(self) -> LedgerParityReport:
        """Return aggregate ledger statistics."""
        return self._store.parity_summary()

    def export_json(self, output_path: str | Path) -> Path:
        """Atomically export ledger snapshot to disk."""
        return self._store.export_snapshot(output_path)
