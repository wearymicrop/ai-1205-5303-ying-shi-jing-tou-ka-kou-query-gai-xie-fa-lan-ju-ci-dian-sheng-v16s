"""Contracts for vignette optical coverage checks and mechanical flange ban tickets."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class BanRule:
    """Versioned mechanical or optical vignette ban rule with half-open UTC window."""

    rule_id: str
    lens_mount: str
    body_mount: str
    sensor_format: str
    severity: int
    priority: int
    reason_code: str
    message: str
    effective_from: str
    effective_until: str
    max_rear_protrusion_mm: Optional[Decimal] = None
    min_coverage_ratio: Optional[Decimal] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "lens_mount": self.lens_mount,
            "body_mount": self.body_mount,
            "sensor_format": self.sensor_format,
            "severity": self.severity,
            "priority": self.priority,
            "reason_code": self.reason_code,
            "message": self.message,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "max_rear_protrusion_mm": str(self.max_rear_protrusion_mm) if self.max_rear_protrusion_mm else None,
            "min_coverage_ratio": str(self.min_coverage_ratio) if self.min_coverage_ratio else None,
        }


@dataclass(frozen=True)
class VignetteBanTicket:
    """Issued block or warning ticket for an incompatible lens-to-body transition."""

    ticket_id: str
    rule_id: str
    reason_code: str
    severity: int
    priority: int
    source_mount: str
    target_mount: str
    sensor_format: str
    coverage_ratio: Decimal
    flange_delta_mm: Decimal
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "ticket_id": self.ticket_id,
            "rule_id": self.rule_id,
            "reason_code": self.reason_code,
            "severity": self.severity,
            "priority": self.priority,
            "source_mount": self.source_mount,
            "target_mount": self.target_mount,
            "sensor_format": self.sensor_format,
            "coverage_ratio": str(self.coverage_ratio),
            "flange_delta_mm": str(self.flange_delta_mm),
            "message": self.message,
        }


@dataclass(frozen=True)
class InterferenceVerdict:
    """Single candidate path evaluation verdict."""

    canonical_expr: str
    allowed: bool
    winning_ticket: Optional[VignetteBanTicket]
    all_matched_tickets: tuple[VignetteBanTicket, ...] = field(default_factory=tuple)
    rule_conflicts: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "canonical_expr": self.canonical_expr,
            "allowed": self.allowed,
            "winning_ticket": self.winning_ticket.to_dict() if self.winning_ticket else None,
            "all_matched_tickets": [t.to_dict() for t in self.all_matched_tickets],
            "rule_conflicts": list(self.rule_conflicts),
        }


@dataclass(frozen=True)
class FenceDecision:
    """Aggregated fence evaluation across all candidate adapter paths."""

    edition_id: str
    config_hash: str
    allowed_paths: tuple[str, ...]
    verdicts: tuple[InterferenceVerdict, ...]
    blocked_tickets: tuple[VignetteBanTicket, ...]
    cache_hit: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "allowed_paths": list(self.allowed_paths),
            "verdicts": [v.to_dict() for v in self.verdicts],
            "blocked_tickets": [t.to_dict() for t in self.blocked_tickets],
            "cache_hit": self.cache_hit,
        }
