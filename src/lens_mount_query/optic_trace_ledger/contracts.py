"""Contracts for rewrite audit trace hashes and cross-edition replay parity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class TraceEntry:
    """Single persisted rewrite decision trace anchored by deterministic trace_hash."""

    trace_seq: int
    trace_id: str
    query_id: str
    raw_query: str
    edition_id: str
    config_hash: str
    decision_status: str
    canonical_expr: str
    trace_hash: str
    payload: Mapping[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "trace_seq": self.trace_seq,
            "trace_id": self.trace_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "decision_status": self.decision_status,
            "canonical_expr": self.canonical_expr,
            "trace_hash": self.trace_hash,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ReplayVerification:
    """Verification result comparing a fresh rewrite digest against stored trace_hash."""

    trace_id: str
    expected_hash: str
    recomputed_hash: str
    matched: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "trace_id": self.trace_id,
            "expected_hash": self.expected_hash,
            "recomputed_hash": self.recomputed_hash,
            "matched": self.matched,
        }


@dataclass(frozen=True)
class LedgerParityReport:
    """Aggregate trace ledger counts by status and edition."""

    total_traces: int
    allow_count: int
    blocked_count: int
    ood_count: int
    editions_seen: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "total_traces": self.total_traces,
            "allow_count": self.allow_count,
            "blocked_count": self.blocked_count,
            "ood_count": self.ood_count,
            "editions_seen": list(self.editions_seen),
        }
