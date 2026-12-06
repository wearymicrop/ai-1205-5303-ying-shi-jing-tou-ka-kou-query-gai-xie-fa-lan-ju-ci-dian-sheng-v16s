"""Pure UTC half-open effective-window helpers for lexicon edition governance.

The release switch models every lexicon generation as a half-open UTC interval
``[effective_from, effective_until)``.  This module is intentionally free of
SQLite / service dependencies so the adjudication and query-time resolution
rules can be reused by the controller, the facade, and online recall/ranking.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence

# Policy vocabulary accepted by publish requests.  The canonical value is one
# of ``auto`` / ``bridge`` / ``reject`` / ``allow``; the aliases make the
# governance knobs tolerant of upstream naming.
POLICY_AUTO = "auto"
POLICY_BRIDGE = "bridge"
POLICY_REJECT = "reject"
POLICY_ALLOW = "allow"

_POLICY_ALIASES: dict[str, str] = {
    "auto": POLICY_AUTO,
    "adjudicate": POLICY_AUTO,
    "adjudication": POLICY_AUTO,
    "governed": POLICY_AUTO,
    "same_source": POLICY_AUTO,
    "default": POLICY_AUTO,
    "bridge": POLICY_BRIDGE,
    "smooth_close": POLICY_BRIDGE,
    "smooth": POLICY_BRIDGE,
    "coalesce": POLICY_BRIDGE,
    "merge": POLICY_BRIDGE,
    "handover": POLICY_BRIDGE,
    "handoff": POLICY_BRIDGE,
    "connect": POLICY_BRIDGE,
    "衔接": POLICY_BRIDGE,
    "reject": POLICY_REJECT,
    "strict": POLICY_REJECT,
    "strict_exclusive": POLICY_REJECT,
    "exclusive": POLICY_REJECT,
    "deny": POLICY_REJECT,
    "拒发": POLICY_REJECT,
    "allow": POLICY_ALLOW,
    "flag": POLICY_ALLOW,
    "detect": POLICY_ALLOW,
    "permissive": POLICY_ALLOW,
    "activate": POLICY_ALLOW,
    "overlap_activate": POLICY_ALLOW,
    "照样激活": POLICY_ALLOW,
}

SOURCE_ID_ALIASES: tuple[str, ...] = (
    "source_id",
    "source",
    "lexicon_source",
    "lexicon_source_id",
    "source_name",
    "source_origin",
    "origin",
    "origin_id",
    "origin_source",
    "provenance",
    "data_source",
    "vendor_source",
)

SAME_SOURCE_ALIASES: tuple[str, ...] = (
    "same_source",
    "same_origin",
    "same_provenance",
    "same_origin_source",
    "is_same_source",
    "from_same_source",
    "同源",
)

QUERY_TIME_ALIASES: tuple[str, ...] = (
    "query_time",
    "query_at",
    "effective_at",
    "as_of",
    "at",
    "eval_at",
    "now",
)


def parse_utc_instant(iso_text: str) -> datetime:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    cleaned = str(iso_text).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        # Query-string form decoding turns an unencoded ``+`` offset into a
        # space (e.g. ``2026-12-10T00:00:00 00:00``); restore the offset sign.
        if " " in cleaned and ("+" not in cleaned.rsplit(" ", 1)[-1]):
            head, _, tail = cleaned.rpartition(" ")
            if len(tail) in {5, 6} and tail[0].isdigit() and tail[2] == ":":
                dt = datetime.fromisoformat(f"{head}+{tail}")
            else:
                raise
        else:
            raise
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_query_time(value: Any) -> datetime:
    """Normalize a query-time argument (datetime / ISO string / ``None``) to UTC.

    ``None`` resolves to the current instant so callers can use the same entry
    point for live traffic and deterministic historical/replay queries.
    """
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.lower() in {"now", "current", "utcnow"}:
        return datetime.now(timezone.utc)
    return parse_utc_instant(text)


def window_contains(at: datetime, effective_from: str, effective_until: str) -> bool:
    """Half-open membership test ``[effective_from, effective_until)`` in UTC."""
    start = parse_utc_instant(effective_from)
    end = parse_utc_instant(effective_until)
    return start <= at < end


def normalize_source_id(value: Any) -> Optional[str]:
    """Normalize a provenance/source marker; blank values become ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def coerce_optional_bool(value: Any) -> Optional[bool]:
    """Coerce tri-state boolean inputs (JSON bool, CLI strings) to ``True/False/None``."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"", "none", "null", "auto", "unknown"}:
        return None
    if text in {"true", "t", "1", "yes", "y", "same", "同源", "是"}:
        return True
    if text in {"false", "f", "0", "no", "n", "different", "异源", "否"}:
        return False
    return None


def normalize_conflict_policy(value: Any) -> str:
    """Map any accepted overlap-policy spelling to a canonical policy."""
    if value is None:
        return POLICY_AUTO
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _POLICY_ALIASES.get(key, POLICY_AUTO)


def extract_alias_value(kwargs: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    """Return the first non-``None`` value found under any of ``aliases``."""
    for name in aliases:
        if name in kwargs and kwargs[name] is not None:
            return kwargs[name]
    return None


def source_relation(
    new_source: Optional[str],
    existing_source: Optional[str],
    explicit_same_source: Optional[bool] = None,
) -> str:
    """Classify the provenance relation of two editions.

    Returns one of ``"same"``, ``"different"``, or ``"unknown"`` (when the
    lineage cannot be determined, e.g. legacy seed editions without a source
    marker).
    """
    if explicit_same_source is True:
        return "same"
    if explicit_same_source is False:
        return "different"
    if new_source is None or existing_source is None:
        return "unknown"
    return "same" if new_source == existing_source else "different"


@dataclass(frozen=True)
class WindowSmoothClose:
    """Record of smoothly closing an old edition window at the new edition's start."""

    existing_edition_id: str
    closed_at_utc: str
    previous_effective_until_utc: str
    new_effective_until_utc: str
    source_id: Optional[str] = None
    reason: str = "SAME_SOURCE_SMOOTH_CLOSE"

    def to_dict(self) -> dict[str, object]:
        return {
            "existing_edition_id": self.existing_edition_id,
            "closed_at_utc": self.closed_at_utc,
            "previous_effective_until_utc": self.previous_effective_until_utc,
            "new_effective_until_utc": self.new_effective_until_utc,
            "source_id": self.source_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AdjudicationOutcome:
    """Result of adjudicating detected window overlaps at publish time."""

    decision: str  # ACTIVATE | FLAG | BRIDGE | REJECT
    policy: str
    relations: tuple[str, ...] = field(default_factory=tuple)
    closures: tuple[WindowSmoothClose, ...] = field(default_factory=tuple)
    unresolved: tuple[Any, ...] = field(default_factory=tuple)
    reason: str = ""

    @property
    def accepted(self) -> bool:
        return self.decision != "REJECT"

    def to_dict(self) -> dict[str, object]:
        return {
            "decision": self.decision,
            "policy": self.policy,
            "relations": list(self.relations),
            "reason": self.reason,
            "closures": [item.to_dict() for item in self.closures],
            "unresolved": [item.to_dict() if hasattr(item, "to_dict") else item for item in self.unresolved],
        }


def adjudicate_overlaps(
    *,
    conflicts: Sequence[Any],
    existing_rows: Sequence[Mapping[str, Any]],
    new_from: datetime,
    new_until: datetime,
    new_source: Optional[str],
    explicit_same_source: Optional[bool] = None,
    policy: Any = None,
) -> AdjudicationOutcome:
    """Decide whether overlapping windows are bridged, flagged, or rejected.

    Governance rule (from the release contract): strict exclusivity prevents
    cross-version mixing but leaves coverage gaps; when new and old editions
    are provably same-source the old window is smoothly closed at the new
    window's start (a hand-off with no gap).  Determinably different-source
    overlaps are rejected so an unresolved conflict never goes live silently.
    Overlaps whose lineage is unknown keep the legacy activate-and-flag
    behaviour.
    """
    canonical_policy = normalize_conflict_policy(policy)
    if not conflicts:
        return AdjudicationOutcome(
            decision="ACTIVATE",
            policy=canonical_policy,
            reason="NO_WINDOW_OVERLAP",
        )

    row_by_id = {str(row["edition_id"]): row for row in existing_rows}
    relations: list[str] = []
    closures: list[WindowSmoothClose] = []
    different_conflicts: list[Any] = []

    for conflict in conflicts:
        existing_id = str(conflict.existing_edition_id)
        row = row_by_id.get(existing_id, {})
        ex_from = parse_utc_instant(str(row.get("effective_from", conflict.overlap_start_utc)))
        ex_until = parse_utc_instant(str(row.get("effective_until", conflict.overlap_end_utc)))
        ex_source = normalize_source_id(row.get("source_id"))
        relation = source_relation(new_source, ex_source, explicit_same_source)
        relations.append(relation)

        if canonical_policy == POLICY_REJECT:
            different_conflicts.append(conflict)
            continue
        if canonical_policy == POLICY_ALLOW:
            continue
        if canonical_policy == POLICY_BRIDGE or relation == "same":
            # Smooth closure is only geometrically valid when the new window
            # starts strictly inside the old one: truncate the old half-open
            # interval at new_from so the two windows become adjacent.
            if ex_from < new_from < ex_until:
                old_until_iso = ex_until.isoformat()
                close_iso = new_from.isoformat()
                closures.append(
                    WindowSmoothClose(
                        existing_edition_id=existing_id,
                        closed_at_utc=close_iso,
                        previous_effective_until_utc=old_until_iso,
                        new_effective_until_utc=close_iso,
                        source_id=new_source,
                    )
                )
        if relation == "different" and canonical_policy == POLICY_AUTO:
            different_conflicts.append(conflict)

    if canonical_policy == POLICY_REJECT or different_conflicts:
        return AdjudicationOutcome(
            decision="REJECT",
            policy=canonical_policy,
            relations=tuple(relations),
            unresolved=tuple(different_conflicts or conflicts),
            reason=(
                "Effective-window conflict between different lexicon sources is unresolved; "
                "publish refused to avoid silent cross-version activation"
            ),
        )

    if canonical_policy == POLICY_ALLOW:
        return AdjudicationOutcome(
            decision="FLAG",
            policy=canonical_policy,
            relations=tuple(relations),
            unresolved=tuple(conflicts),
            reason="OVERLAP_FLAGGED_PERMISSIVE_POLICY",
        )

    if closures:
        return AdjudicationOutcome(
            decision="BRIDGE",
            policy=canonical_policy,
            relations=tuple(relations),
            closures=tuple(closures),
            reason="SAME_SOURCE_WINDOWS_SMOOTHLY_BRIDGED",
        )

    # Overlaps existed but no smooth closure was applicable (containment /
    # unknown lineage): keep them recorded and activate as before.
    return AdjudicationOutcome(
        decision="FLAG",
        policy=canonical_policy,
        relations=tuple(relations),
        unresolved=tuple(conflicts),
        reason="OVERLAP_DETECTED_AND_FLAGGED",
    )


def select_edition_at(editions: Sequence[Any], at: datetime) -> Optional[Any]:
    """Select the edition whose half-open window covers ``at``.

    ``ROLLED_BACK`` editions are withdrawn and never serve.  ``SUPERSEDED``
    editions remain eligible while their own window is active (they are the
    correct dictionary for query moments before a successor window starts).
    When several windows cover the instant (recorded overlap), the latest
    published generation (highest ``edition_seq``, then newest creation) wins
    deterministically.
    """
    matches = [
        edition
        for edition in editions
        if str(getattr(edition, "status", "")) != "ROLLED_BACK"
        and window_contains(
            at,
            str(getattr(edition, "effective_from")),
            str(getattr(edition, "effective_until")),
        )
    ]
    if not matches:
        return None
    return max(
        matches,
        key=lambda e: (
            int(getattr(e, "edition_seq", 0)),
            str(getattr(e, "created_at", "")),
            str(getattr(e, "edition_id", "")),
        ),
    )


def matching_edition_ids_at(editions: Sequence[Any], at: datetime) -> tuple[str, ...]:
    """Return all non-rolled-back edition ids whose window covers ``at``, newest first."""
    matches = [
        edition
        for edition in editions
        if str(getattr(edition, "status", "")) != "ROLLED_BACK"
        and window_contains(
            at,
            str(getattr(edition, "effective_from")),
            str(getattr(edition, "effective_until")),
        )
    ]
    matches.sort(
        key=lambda e: (
            int(getattr(e, "edition_seq", 0)),
            str(getattr(e, "created_at", "")),
            str(getattr(e, "edition_id", "")),
        ),
        reverse=True,
    )
    return tuple(str(getattr(e, "edition_id")) for e in matches)
