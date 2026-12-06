"""Data contracts for flange lexicon edition release, optimistic locking, and overlap checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional


class VersionConflictError(RuntimeError):
    """Raised when a stale expected_edition collides with active WAL head."""

    def __init__(self, expected_edition: Optional[str], actual_edition: Optional[str]) -> None:
        self.expected_edition = expected_edition
        self.actual_edition = actual_edition
        super().__init__(f"Version conflict: expected {expected_edition!r}, active head is {actual_edition!r}")


@dataclass(frozen=True)
class EditionOverlapConflict:
    """Overlap record when two active/staged lexicon editions share a half-open UTC window."""

    existing_edition_id: str
    new_edition_id: str
    overlap_start_utc: str
    overlap_end_utc: str

    def to_dict(self) -> dict[str, object]:
        return {
            "existing_edition_id": self.existing_edition_id,
            "new_edition_id": self.new_edition_id,
            "overlap_start_utc": self.overlap_start_utc,
            "overlap_end_utc": self.overlap_end_utc,
        }


@dataclass(frozen=True)
class LexiconEdition:
    """Persisted mount lexicon generation metadata and payload."""

    edition_seq: int
    edition_id: str
    config_hash: str
    effective_from: str
    effective_until: str
    status: str
    parent_edition_id: Optional[str]
    payload: Mapping[str, Any]
    created_at: str

    def to_summary(self) -> dict[str, object]:
        return {
            "edition_seq": self.edition_seq,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "status": self.status,
            "parent_edition_id": self.parent_edition_id,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ReleasePublishRequest:
    """Request payload to publish and activate a new flange lexicon edition."""

    edition_id: str
    effective_from: str
    effective_until: str
    mounts: list[Mapping[str, Any]]
    adapter_edges: list[Mapping[str, Any]]
    ban_rules: list[Mapping[str, Any]]
    policy_overrides: Mapping[str, Any] = field(default_factory=dict)
    expected_edition: Optional[str] = None


@dataclass(frozen=True)
class ReleaseSwitchResult:
    """Result returned by publish or rollback of a flange lexicon edition."""

    action: str
    active_edition: LexiconEdition
    previous_edition_id: Optional[str]
    overlap_conflicts: tuple[EditionOverlapConflict, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "active_edition": self.active_edition.to_summary(),
            "previous_edition_id": self.previous_edition_id,
            "overlap_conflicts": [item.to_dict() for item in self.overlap_conflicts],
        }
