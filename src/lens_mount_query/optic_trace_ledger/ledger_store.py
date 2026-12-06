"""WAL persistence and atomic JSON export for optical rewrite traces."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Mapping

from ..cine_rewrite_scorer.contracts import RewriteScoreVerdict
from ..core.catalog_wal import CatalogWalStore, atomic_write_json, canonical_json_sha256, utc_now_iso
from ..vignette_ban_fence.contracts import FenceDecision
from .contracts import LedgerParityReport, ReplayVerification, TraceEntry


def compute_rewrite_trace_hash(
    raw_query: str,
    verdict: RewriteScoreVerdict,
    fence: FenceDecision,
) -> str:
    """Compute canonical SHA-256 digest over query, active edition, rewrite expression, and ban tickets."""
    digest_input = {
        "raw_query": raw_query,
        "edition_id": verdict.edition_id,
        "config_hash": verdict.config_hash,
        "decision_status": verdict.decision_status,
        "top_expression": verdict.top_expression(),
        "candidates": [
            {
                "expr": c.canonical_expr,
                "allowed": c.allowed,
                "prob": round(c.calibrated_prob, 6),
            }
            for c in verdict.candidates
        ],
        "blocked_tickets": [t.to_dict() for t in fence.blocked_tickets],
    }
    return canonical_json_sha256(digest_input)


class TraceLedgerStore:
    """SQLite WAL ledger storing rewrite hashes and exporting verifiable JSON dumps."""

    def __init__(self, wal_store: CatalogWalStore) -> None:
        self._wal = wal_store

    def append_trace(
        self,
        query_id: str,
        raw_query: str,
        verdict: RewriteScoreVerdict,
        fence: FenceDecision,
    ) -> TraceEntry:
        """Record a rewrite verdict and deterministic hash inside an atomic WAL transaction."""
        trace_id = f"tr-{uuid.uuid4().hex[:12]}"
        trace_hash = compute_rewrite_trace_hash(raw_query, verdict, fence)
        canonical_expr = verdict.top_expression()
        payload = {
            "verdict": verdict.to_dict(),
            "fence": fence.to_dict(),
        }
        now_iso = utc_now_iso()
        with self._wal.immediate_tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO rewrite_trace_ledger (
                    trace_id, query_id, raw_query, edition_id, config_hash,
                    decision_status, canonical_expr, trace_hash, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    query_id,
                    raw_query,
                    verdict.edition_id,
                    verdict.config_hash,
                    verdict.decision_status,
                    canonical_expr,
                    trace_hash,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    now_iso,
                ),
            )
            seq = int(cur.lastrowid)
        return TraceEntry(
            trace_seq=seq,
            trace_id=trace_id,
            query_id=query_id,
            raw_query=raw_query,
            edition_id=verdict.edition_id,
            config_hash=verdict.config_hash,
            decision_status=verdict.decision_status,
            canonical_expr=canonical_expr,
            trace_hash=trace_hash,
            payload=payload,
            created_at=now_iso,
        )

    def fetch_recent(self, limit: int = 50) -> list[TraceEntry]:
        """Fetch latest trace entries from SQLite WAL."""
        with self._wal.read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM rewrite_trace_ledger ORDER BY trace_seq DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def verify_replay(
        self,
        trace_id: str,
        raw_query: str,
        verdict: RewriteScoreVerdict,
        fence: FenceDecision,
    ) -> ReplayVerification:
        """Compare stored trace_hash against a freshly recomputed digest."""
        with self._wal.read_conn() as conn:
            row = conn.execute(
                "SELECT trace_hash FROM rewrite_trace_ledger WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Trace ID not found: {trace_id}")
        expected_hash = str(row["trace_hash"])
        recomputed = compute_rewrite_trace_hash(raw_query, verdict, fence)
        return ReplayVerification(
            trace_id=trace_id,
            expected_hash=expected_hash,
            recomputed_hash=recomputed,
            matched=(expected_hash == recomputed),
        )

    def parity_summary(self) -> LedgerParityReport:
        """Summarize status counts and editions present in the ledger."""
        with self._wal.read_conn() as conn:
            rows = conn.execute(
                "SELECT decision_status, edition_id FROM rewrite_trace_ledger"
            ).fetchall()
        allow_n = sum(1 for r in rows if r["decision_status"] == "ALLOW")
        blocked_n = sum(1 for r in rows if r["decision_status"] == "BLOCKED")
        ood_n = sum(1 for r in rows if r["decision_status"] == "REJECT_OOD")
        editions = tuple(sorted({str(r["edition_id"]) for r in rows}))
        return LedgerParityReport(
            total_traces=len(rows),
            allow_count=allow_n,
            blocked_count=blocked_n,
            ood_count=ood_n,
            editions_seen=editions,
        )

    def export_snapshot(self, output_path: str | Path) -> Path:
        """Atomically export full trace ledger and summary to JSON."""
        entries = self.fetch_recent(limit=500)
        summary = self.parity_summary()
        bundle: dict[str, Any] = {
            "summary": summary.to_dict(),
            "entries": [item.to_dict() for item in entries],
        }
        return atomic_write_json(output_path, bundle)

    @staticmethod
    def _row_to_entry(row: Any) -> TraceEntry:
        return TraceEntry(
            trace_seq=int(row["trace_seq"]),
            trace_id=str(row["trace_id"]),
            query_id=str(row["query_id"]),
            raw_query=str(row["raw_query"]),
            edition_id=str(row["edition_id"]),
            config_hash=str(row["config_hash"]),
            decision_status=str(row["decision_status"]),
            canonical_expr=str(row["canonical_expr"]),
            trace_hash=str(row["trace_hash"]),
            payload=json.loads(str(row["payload_json"])),
            created_at=str(row["created_at"]),
        )
