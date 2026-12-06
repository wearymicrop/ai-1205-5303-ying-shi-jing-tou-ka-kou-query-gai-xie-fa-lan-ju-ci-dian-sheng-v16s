"""Contracts for calibrated cinema rewrite ranking and OOD abstention."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

VerdictStatus = Literal["ALLOW", "BLOCKED", "REJECT_OOD"]


@dataclass(frozen=True)
class ScoredRewriteCandidate:
    """Single scored rewrite path with raw logit and calibrated probability."""

    canonical_expr: str
    target_mount: str
    raw_logit: float
    calibrated_prob: float
    clearance_mm: str
    hop_count: int
    allowed: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "canonical_expr": self.canonical_expr,
            "target_mount": self.target_mount,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "clearance_mm": self.clearance_mm,
            "hop_count": self.hop_count,
            "allowed": self.allowed,
        }


@dataclass(frozen=True)
class CalibrationReport:
    """Validation NLL and ECE metrics before and after temperature scaling."""

    optimal_temperature: float
    nll_before: float
    nll_after: float
    ece_before: float
    ece_after: float
    sample_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "optimal_temperature": round(self.optimal_temperature, 4),
            "nll_before": round(self.nll_before, 6),
            "nll_after": round(self.nll_after, 6),
            "ece_before": round(self.ece_before, 6),
            "ece_after": round(self.ece_after, 6),
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class RewriteScoreVerdict:
    """Final rewrite scoring verdict including OOD energy and cache metadata."""

    edition_id: str
    config_hash: str
    decision_status: VerdictStatus
    temperature: float
    free_energy: float
    max_raw_logit: float
    ood_reason: Optional[str]
    candidates: tuple[ScoredRewriteCandidate, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def top_expression(self) -> str:
        if self.candidates:
            return self.candidates[0].canonical_expr
        return self.decision_status

    def to_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "decision_status": self.decision_status,
            "temperature": round(self.temperature, 4),
            "free_energy": round(self.free_energy, 6),
            "max_raw_logit": round(self.max_raw_logit, 6),
            "ood_reason": self.ood_reason,
            "candidates": [c.to_dict() for c in self.candidates],
            "cache_hit": self.cache_hit,
        }
