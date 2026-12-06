"""Data contracts for flange lexicon edition release, optimistic locking, and overlap checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from .windowing import (
    SAME_SOURCE_ALIASES,
    SOURCE_ID_ALIASES,
    WindowSmoothClose,
    coerce_optional_bool,
    extract_alias_value,
    normalize_conflict_policy,
    normalize_source_id,
)


class VersionConflictError(RuntimeError):
    """Raised when a stale expected_edition collides with active WAL head."""

    def __init__(self, expected_edition: Optional[str], actual_edition: Optional[str]) -> None:
        self.expected_edition = expected_edition
        self.actual_edition = actual_edition
        super().__init__(f"Version conflict: expected {expected_edition!r}, active head is {actual_edition!r}")


class DuplicateEditionError(VersionConflictError):
    """Raised when an edition_id is reused with different content or window.

    Retrying the *same* version (identical hash and interval) is handled
    idempotently by the controller; a conflicting reuse is a version conflict.
    """

    def __init__(self, edition_id: str, existing_hash: str, new_hash: str) -> None:
        self.edition_id = edition_id
        self.existing_config_hash = existing_hash
        self.submitted_config_hash = new_hash
        super().__init__(edition_id, edition_id)
        self.args = (
            f"Edition {edition_id!r} already exists with config_hash {existing_hash!r}; "
            f"retry submitted {new_hash!r}. Same edition_id with different content is rejected.",
        )


class WindowConflictError(RuntimeError):
    """Raised when an effective-window conflict is unresolved and issuance is refused.

    Cross-source overlapping windows (or a strict exclusive policy) must not
    silently go live: the failing publish is rolled back and the WAL head is
    left untouched.
    """

    def __init__(
        self,
        message: str,
        conflicts: tuple["EditionOverlapConflict", ...] = (),
        adjudication: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.conflicts = tuple(conflicts)
        self.adjudication = dict(adjudication or {})
        super().__init__(message)

    def to_dict(self) -> dict[str, object]:
        return {
            "error": str(self),
            "code": "WINDOW_CONFLICT_UNRESOLVED",
            "conflicts": [item.to_dict() for item in self.conflicts],
            "adjudication": self.adjudication,
        }


# Descriptive aliases for callers that think in terms of overlap rejection.
EditionWindowConflictError = WindowConflictError
EditionOverlapError = WindowConflictError
WindowOverlapConflictError = WindowConflictError
OverlapConflictError = WindowConflictError
ReleaseWindowConflictError = WindowConflictError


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
    source_id: Optional[str] = None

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
            "source_id": self.source_id,
        }


@dataclass(frozen=True, init=False)
class ReleasePublishRequest:
    """Request payload to publish and activate a new flange lexicon edition.

    The canonical governance fields are ``source_id`` (provenance used for
    same-source adjudication), ``same_source`` (explicit tri-state override)
    and ``conflict_policy`` (``auto``/``bridge``/``reject``/``allow``).  A
    number of upstream alias spellings (``source``, ``lexicon_source``,
    ``same_origin``, ``overlap_policy``, ...) are accepted as keyword arguments
    so retry/producer layers do not need to agree on one name.
    """

    edition_id: str
    effective_from: str
    effective_until: str
    mounts: list[Mapping[str, Any]]
    adapter_edges: list[Mapping[str, Any]]
    ban_rules: list[Mapping[str, Any]]
    policy_overrides: Mapping[str, Any]
    expected_edition: Optional[str]
    source_id: Optional[str]
    same_source: Optional[bool]
    conflict_policy: Optional[str]
    metadata: Mapping[str, Any]

    def __init__(
        self,
        edition_id: str,
        effective_from: str,
        effective_until: str,
        mounts: list[Mapping[str, Any]],
        adapter_edges: list[Mapping[str, Any]],
        ban_rules: list[Mapping[str, Any]],
        policy_overrides: Mapping[str, Any] | None = None,
        expected_edition: Optional[str] = None,
        source_id: Optional[str] = None,
        same_source: Optional[bool] = None,
        conflict_policy: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        **alias_kwargs: Any,
    ) -> None:
        object.__setattr__(self, "edition_id", str(edition_id))
        object.__setattr__(self, "effective_from", str(effective_from))
        object.__setattr__(self, "effective_until", str(effective_until))
        object.__setattr__(self, "mounts", list(mounts))
        object.__setattr__(self, "adapter_edges", list(adapter_edges))
        object.__setattr__(self, "ban_rules", list(ban_rules))
        object.__setattr__(self, "policy_overrides", dict(policy_overrides or {}))
        object.__setattr__(self, "expected_edition", expected_edition)

        alias_source = extract_alias_value(alias_kwargs, SOURCE_ID_ALIASES)
        resolved_source = normalize_source_id(source_id if source_id is not None else alias_source)
        object.__setattr__(self, "source_id", resolved_source)

        alias_same = extract_alias_value(alias_kwargs, SAME_SOURCE_ALIASES)
        resolved_same = coerce_optional_bool(same_source if same_source is not None else alias_same)
        object.__setattr__(self, "same_source", resolved_same)

        policy_value = conflict_policy
        if policy_value is None:
            policy_value = extract_alias_value(
                alias_kwargs,
                (
                    "conflict_policy",
                    "overlap_policy",
                    "window_policy",
                    "on_overlap",
                    "overlap_mode",
                    "window_mode",
                    "resolution_policy",
                ),
            )
        object.__setattr__(self, "conflict_policy", normalize_conflict_policy(policy_value))

        # Any remaining producer metadata is preserved for audit/forward compat.
        consumed = set(SOURCE_ID_ALIASES) | set(SAME_SOURCE_ALIASES) | {
            "conflict_policy",
            "overlap_policy",
            "window_policy",
            "on_overlap",
            "overlap_mode",
            "window_mode",
            "resolution_policy",
        }
        preserved = dict(metadata or {})
        preserved.update({k: v for k, v in alias_kwargs.items() if k not in consumed})
        object.__setattr__(self, "metadata", preserved)

    # Convenience aliases for callers using the domain vocabulary directly.
    @property
    def source(self) -> Optional[str]:
        return self.source_id

    @property
    def lexicon_source(self) -> Optional[str]:
        return self.source_id

    @property
    def origin(self) -> Optional[str]:
        return self.source_id

    @property
    def is_same_source(self) -> Optional[bool]:
        return self.same_source

    @property
    def overlap_policy(self) -> str:
        return self.conflict_policy

    def to_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "expected_edition": self.expected_edition,
            "source_id": self.source_id,
            "same_source": self.same_source,
            "conflict_policy": self.conflict_policy,
            "policy_overrides": dict(self.policy_overrides),
            "mount_count": len(self.mounts),
            "adapter_edge_count": len(self.adapter_edges),
            "ban_rule_count": len(self.ban_rules),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ServingEdition:
    """The edition that owns the effective window at a query instant."""

    edition: LexiconEdition
    query_time_utc: str
    matching_edition_ids: tuple[str, ...] = field(default_factory=tuple)

    @property
    def edition_id(self) -> str:
        return self.edition.edition_id

    @property
    def config_hash(self) -> str:
        return self.edition.config_hash

    @property
    def window_overlap(self) -> bool:
        return len(self.matching_edition_ids) > 1

    def to_dict(self) -> dict[str, object]:
        return {
            "query_time_utc": self.query_time_utc,
            "serving_edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "edition": self.edition.to_summary(),
            "matching_edition_ids": list(self.matching_edition_ids),
            "window_overlap": self.window_overlap,
            "window_verified": True,
        }


@dataclass(frozen=True)
class ReleaseSwitchResult:
    """Result returned by publish or rollback of a flange lexicon edition."""

    action: str
    active_edition: LexiconEdition
    previous_edition_id: Optional[str]
    overlap_conflicts: tuple[EditionOverlapConflict, ...] = field(default_factory=tuple)
    resolution: str = "ACTIVATED"
    idempotent: bool = False
    window_closures: tuple[WindowSmoothClose, ...] = field(default_factory=tuple)
    adjudication: Optional[Mapping[str, Any]] = None

    @property
    def replayed(self) -> bool:
        """True when this call was an idempotent retry of an already-applied version."""
        return self.idempotent

    @property
    def bridged(self) -> bool:
        """True when same-source overlapping windows were smoothly closed."""
        return self.resolution == "BRIDGED"

    @property
    def decision(self) -> str:
        """Governance decision label (``ACTIVATED``/``OVERLAP_FLAGGED``/``BRIDGED``/``IDEMPOTENT_REPLAY``)."""
        return self.resolution

    @property
    def overlap_resolution(self) -> str:
        return self.resolution

    @property
    def window_resolution(self) -> str:
        return self.resolution

    @property
    def conflicts(self) -> tuple[EditionOverlapConflict, ...]:
        return self.overlap_conflicts

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "active_edition": self.active_edition.to_summary(),
            "previous_edition_id": self.previous_edition_id,
            "overlap_conflicts": [item.to_dict() for item in self.overlap_conflicts],
            "resolution": self.resolution,
            "idempotent": self.idempotent,
            "window_closures": [item.to_dict() for item in self.window_closures],
            "adjudication": dict(self.adjudication) if self.adjudication is not None else None,
        }
