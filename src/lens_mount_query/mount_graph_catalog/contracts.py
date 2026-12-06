"""Contracts for physical mount adapter graph and beam-search rewrite expressions."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class MountEdge:
    """Directed physical adapter edge from lens mount to camera body mount."""

    lens_mount: str
    body_mount: str
    min_thickness_mm: Decimal
    optical_relay: bool
    weight: float
    adapter_code: str

    def to_dict(self) -> dict[str, object]:
        return {
            "lens_mount": self.lens_mount,
            "body_mount": self.body_mount,
            "min_thickness_mm": str(self.min_thickness_mm),
            "optical_relay": self.optical_relay,
            "weight": round(self.weight, 4),
            "adapter_code": self.adapter_code,
        }


@dataclass(frozen=True)
class AdapterPath:
    """Candidate rewrite expression traversing one or more mount adapters."""

    source_mount: str
    target_mount: str
    hops: tuple[MountEdge, ...]
    total_thickness_mm: Decimal
    flange_clearance_mm: Decimal
    length_normalized_score: float
    canonical_expr: str

    def to_dict(self) -> dict[str, object]:
        return {
            "source_mount": self.source_mount,
            "target_mount": self.target_mount,
            "hops": [h.to_dict() for h in self.hops],
            "total_thickness_mm": str(self.total_thickness_mm),
            "flange_clearance_mm": str(self.flange_clearance_mm),
            "length_normalized_score": round(self.length_normalized_score, 4),
            "canonical_expr": self.canonical_expr,
        }


@dataclass(frozen=True)
class CatalogSyncState:
    """Synchronization status tying edge table and beam cache to WAL edition."""

    edition_id: str
    config_hash: str
    edge_count: int
    cache_invalidations: int
    cache_hits: int

    def to_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "edge_count": self.edge_count,
            "cache_invalidations": self.cache_invalidations,
            "cache_hits": self.cache_hits,
        }


@dataclass(frozen=True)
class RewriteBeamTree:
    """Beam-search output containing ranked mount adapter paths and pruning counters."""

    edition_id: str
    config_hash: str
    paths: tuple[AdapterPath, ...]
    pruned_repeats: int = 0
    pruned_beam_cap: int = 0
    pruned_clearance: int = 0
    cache_hit: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "paths": [p.to_dict() for p in self.paths],
            "pruned_repeats": self.pruned_repeats,
            "pruned_beam_cap": self.pruned_beam_cap,
            "pruned_clearance": self.pruned_clearance,
            "cache_hit": self.cache_hit,
            "warnings": list(self.warnings),
        }
