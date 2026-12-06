"""WAL-backed release controller with optimistic concurrency and window governance.

Governance semantics (see docs/SPEC.md and the release-switch contract):

* Overlapping half-open windows are never rejected *merely* for overlapping:
  the new generation is still persisted and takes the WAL head.
* Overlap / early scheduling is adjudicated by provenance (``source_id``):
  same-source generations are smoothly bridged by truncating the old window at
  the new ``effective_from`` (no coverage gap); determinably different-source
  conflicts are refused with :class:`WindowConflictError` so an unresolved
  conflict never goes live silently.
* Retrying the same ``edition_id`` with the same hash/window is idempotent and
  takes effect exactly once.
* Publish and rollback both validate the concurrent head via ``expected_edition``.
* :meth:`select_edition_at` resolves the dictionary generation that owns a
  given query instant for online recall / candidate ranking.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Optional

from ..core.catalog_wal import CatalogWalStore, canonical_json_sha256, utc_now_iso
from .contracts import (
    DuplicateEditionError,
    EditionOverlapConflict,
    LexiconEdition,
    ReleasePublishRequest,
    ReleaseSwitchResult,
    VersionConflictError,
    WindowConflictError,
)
from .windowing import (
    adjudicate_overlaps,
    normalize_source_id,
    parse_query_time,
    parse_utc_instant,
    select_edition_at,
)

__all__ = [
    "ReleaseController",
    "compute_lexicon_config_hash",
    "find_half_open_overlaps",
    "parse_utc_instant",
]


def compute_lexicon_config_hash(
    mounts: list[Mapping[str, Any]],
    adapter_edges: list[Mapping[str, Any]],
    ban_rules: list[Mapping[str, Any]],
    policy: Mapping[str, Any],
) -> str:
    """Compute canonical SHA-256 hash over normalized lexicon, rules, and policy parameters."""
    norm_mounts = sorted((dict(m) for m in mounts), key=lambda m: str(m.get("code", "")))
    norm_edges = sorted(
        (dict(e) for e in adapter_edges),
        key=lambda e: (str(e.get("lens_mount", "")), str(e.get("body_mount", "")), str(e.get("adapter_code", ""))),
    )
    norm_rules = sorted((dict(r) for r in ban_rules), key=lambda r: str(r.get("rule_id", "")))
    canonical_payload = {
        "mounts": norm_mounts,
        "adapter_edges": norm_edges,
        "ban_rules": norm_rules,
        "policy": dict(policy),
    }
    return canonical_json_sha256(canonical_payload)


def find_half_open_overlaps(
    new_edition_id: str,
    new_from: Any,
    new_until: Any,
    existing_rows: list[Mapping[str, Any]],
) -> list[EditionOverlapConflict]:
    """Detect half-open [from, until) overlaps against prior non-rolled-back editions."""
    if not hasattr(new_from, "tzinfo"):
        new_from = parse_utc_instant(str(new_from))
    if not hasattr(new_until, "tzinfo"):
        new_until = parse_utc_instant(str(new_until))
    conflicts: list[EditionOverlapConflict] = []
    if new_until <= new_from:
        raise ValueError(f"Invalid effective interval [{new_from.isoformat()}, {new_until.isoformat()})")
    for row in existing_rows:
        if row["edition_id"] == new_edition_id or row["status"] == "ROLLED_BACK":
            continue
        ex_from = parse_utc_instant(row["effective_from"])
        ex_until = parse_utc_instant(row["effective_until"])
        if new_from < ex_until and ex_from < new_until:
            ov_start = max(new_from, ex_from).isoformat()
            ov_end = min(new_until, ex_until).isoformat()
            conflicts.append(
                EditionOverlapConflict(
                    existing_edition_id=str(row["edition_id"]),
                    new_edition_id=new_edition_id,
                    overlap_start_utc=ov_start,
                    overlap_end_utc=ov_end,
                )
            )
    return conflicts


class ReleaseController:
    """SQLite WAL controller managing atomic edition publish and rollback."""

    def __init__(self, wal_store: CatalogWalStore, base_policy: Mapping[str, Any]) -> None:
        self._wal = wal_store
        self._base_policy = dict(base_policy)
        self._ensure_source_column()

    def _ensure_source_column(self) -> None:
        """Idempotently add the provenance column to older WAL schemas."""
        with self._wal.immediate_tx() as conn:
            columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(lexicon_editions)")}
            if "source_id" not in columns:
                conn.execute("ALTER TABLE lexicon_editions ADD COLUMN source_id TEXT")

    def get_active_edition(self) -> Optional[LexiconEdition]:
        """Return currently active lexicon edition from SQLite WAL head."""
        with self._wal.read_conn() as conn:
            head = conn.execute(
                "SELECT edition_id FROM active_lexicon_head WHERE singleton_id = 1"
            ).fetchone()
            if head is None:
                return None
            row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?",
                (head["edition_id"],),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_edition(row)

    def list_editions(self) -> list[LexiconEdition]:
        """List all persisted editions in descending sequence order."""
        with self._wal.read_conn() as conn:
            rows = conn.execute("SELECT * FROM lexicon_editions ORDER BY edition_seq DESC").fetchall()
            return [self._row_to_edition(r) for r in rows]

    def select_edition_at(self, query_time: Any = None) -> Optional[LexiconEdition]:
        """Resolve the dictionary generation valid at ``query_time`` (UTC half-open windows)."""
        at = parse_query_time(query_time)
        return select_edition_at(self.list_editions(), at)

    def publish_edition(self, req: ReleasePublishRequest) -> ReleaseSwitchResult:
        """Atomically publish a lexicon edition with CAS, idempotent retry, and window adjudication."""
        eff_from = parse_utc_instant(req.effective_from)
        eff_until = parse_utc_instant(req.effective_until)
        if eff_until <= eff_from:
            raise ValueError(f"Invalid effective interval [{eff_from.isoformat()}, {eff_until.isoformat()})")

        merged_policy = dict(self._base_policy)
        merged_policy.update(req.policy_overrides)
        config_hash = compute_lexicon_config_hash(req.mounts, req.adapter_edges, req.ban_rules, merged_policy)
        new_source = normalize_source_id(req.source_id)

        payload = {
            "mounts": [dict(m) for m in req.mounts],
            "adapter_edges": [dict(e) for e in req.adapter_edges],
            "ban_rules": [dict(r) for r in req.ban_rules],
            "policy": merged_policy,
        }
        now_iso = utc_now_iso()

        with self._wal.immediate_tx() as conn:
            head = conn.execute(
                "SELECT edition_id, edition_seq FROM active_lexicon_head WHERE singleton_id = 1"
            ).fetchone()
            current_id = str(head["edition_id"]) if head is not None else None

            existing_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?",
                (req.edition_id,),
            ).fetchone()
            if existing_row is not None:
                return self._replay_or_reject_duplicate(
                    conn=conn,
                    existing_row=existing_row,
                    req=req,
                    config_hash=config_hash,
                    eff_from=eff_from,
                    eff_until=eff_until,
                    current_id=current_id,
                )

            if req.expected_edition != current_id:
                raise VersionConflictError(req.expected_edition, current_id)

            existing = conn.execute(
                "SELECT edition_id, effective_from, effective_until, status, source_id "
                "FROM lexicon_editions"
            ).fetchall()
            existing_dicts = [dict(r) for r in existing]
            conflicts = find_half_open_overlaps(
                req.edition_id,
                eff_from,
                eff_until,
                existing_dicts,
            )
            outcome = adjudicate_overlaps(
                conflicts=conflicts,
                existing_rows=existing_dicts,
                new_from=eff_from,
                new_until=eff_until,
                new_source=new_source,
                explicit_same_source=req.same_source,
                policy=req.conflict_policy,
            )
            if outcome.decision == "REJECT":
                unresolved = tuple(
                    item for item in outcome.unresolved if isinstance(item, EditionOverlapConflict)
                ) or tuple(conflicts)
                raise WindowConflictError(
                    outcome.reason or "Unresolved effective-window conflict; publish refused",
                    conflicts=unresolved,
                    adjudication=outcome.to_dict(),
                )

            # Same-source smooth hand-off: close overlapping old windows at new_from.
            for closure in outcome.closures:
                conn.execute(
                    "UPDATE lexicon_editions SET effective_until = ? WHERE edition_id = ?",
                    (closure.new_effective_until_utc, closure.existing_edition_id),
                )

            if current_id is not None:
                conn.execute(
                    "UPDATE lexicon_editions SET status = 'SUPERSEDED' WHERE edition_id = ?",
                    (current_id,),
                )

            try:
                cur = conn.execute(
                    """
                    INSERT INTO lexicon_editions (
                        edition_id, config_hash, effective_from, effective_until,
                        status, payload_json, parent_edition_id, created_at, source_id
                    ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)
                    """,
                    (
                        req.edition_id,
                        config_hash,
                        eff_from.isoformat(),
                        eff_until.isoformat(),
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        current_id,
                        now_iso,
                        new_source,
                    ),
                )
            except sqlite3.IntegrityError as exc:  # pragma: no cover - race fallback
                raise DuplicateEditionError(req.edition_id, "<unknown>", config_hash) from exc
            new_seq = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO active_lexicon_head (singleton_id, edition_id, edition_seq, config_hash, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    edition_id = excluded.edition_id,
                    edition_seq = excluded.edition_seq,
                    config_hash = excluded.config_hash,
                    updated_at = excluded.updated_at
                """,
                (req.edition_id, new_seq, config_hash, now_iso),
            )
            row = conn.execute("SELECT * FROM lexicon_editions WHERE edition_id = ?", (req.edition_id,)).fetchone()
            active = self._row_to_edition(row)

        resolution = {
            "BRIDGE": "BRIDGED",
            "FLAG": "OVERLAP_FLAGGED",
            "ACTIVATE": "ACTIVATED",
        }.get(outcome.decision, "ACTIVATED")
        return ReleaseSwitchResult(
            action="PUBLISH",
            active_edition=active,
            previous_edition_id=current_id,
            overlap_conflicts=tuple(conflicts),
            resolution=resolution,
            idempotent=False,
            window_closures=outcome.closures,
            adjudication=outcome.to_dict(),
        )

    def _replay_or_reject_duplicate(
        self,
        *,
        conn: sqlite3.Connection,
        existing_row: sqlite3.Row,
        req: ReleasePublishRequest,
        config_hash: str,
        eff_from: Any,
        eff_until: Any,
        current_id: Optional[str],
    ) -> ReleaseSwitchResult:
        """Return the original edition for an identical retry; reject conflicting reuse."""
        existing_hash = str(existing_row["config_hash"])
        try:
            existing_from = parse_utc_instant(str(existing_row["effective_from"]))
            existing_until = parse_utc_instant(str(existing_row["effective_until"]))
        except ValueError:
            existing_from, existing_until = eff_from, eff_until
        same_fingerprint = (
            existing_hash == config_hash
            and existing_from == eff_from
            and existing_until == eff_until
        )
        if not same_fingerprint:
            raise DuplicateEditionError(req.edition_id, existing_hash, config_hash)

        # Identical retry: the version already took effect once.  No insert, no
        # head move, no status/window mutation.
        edition = self._row_to_edition(existing_row)
        return ReleaseSwitchResult(
            action="PUBLISH",
            active_edition=edition,
            previous_edition_id=current_id,
            overlap_conflicts=(),
            resolution="IDEMPOTENT_REPLAY",
            idempotent=True,
            window_closures=(),
            adjudication={"decision": "IDEMPOTENT_REPLAY", "edition_id": req.edition_id},
        )

    def rollback_edition(self, target_edition_id: str, expected_edition: Optional[str] = None) -> ReleaseSwitchResult:
        """Atomically revert active head to a previously persisted edition."""
        now_iso = utc_now_iso()
        with self._wal.immediate_tx() as conn:
            head = conn.execute(
                "SELECT edition_id FROM active_lexicon_head WHERE singleton_id = 1"
            ).fetchone()
            current_id = str(head["edition_id"]) if head is not None else None

            target_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?",
                (target_edition_id,),
            ).fetchone()
            if target_row is None:
                raise KeyError(f"Unknown target edition: {target_edition_id}")

            # Retrying a rollback that already landed on the target is a safe
            # idempotent no-op (the version switch takes effect exactly once).
            if current_id == target_edition_id:
                active = self._row_to_edition(target_row)
                return ReleaseSwitchResult(
                    action="ROLLBACK",
                    active_edition=active,
                    previous_edition_id=current_id,
                    overlap_conflicts=(),
                    resolution="IDEMPOTENT_REPLAY",
                    idempotent=True,
                )

            # Concurrent-version guard for a rollback that actually moves the head.
            if expected_edition is not None and expected_edition != current_id:
                raise VersionConflictError(expected_edition, current_id)

            if current_id and current_id != target_edition_id:
                conn.execute(
                    "UPDATE lexicon_editions SET status = 'ROLLED_BACK' WHERE edition_id = ?",
                    (current_id,),
                )
            conn.execute(
                "UPDATE lexicon_editions SET status = 'ACTIVE' WHERE edition_id = ?",
                (target_edition_id,),
            )
            conn.execute(
                """
                UPDATE active_lexicon_head
                SET edition_id = ?, edition_seq = ?, config_hash = ?, updated_at = ?
                WHERE singleton_id = 1
                """,
                (target_edition_id, int(target_row["edition_seq"]), str(target_row["config_hash"]), now_iso),
            )
            updated_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?",
                (target_edition_id,),
            ).fetchone()
            active = self._row_to_edition(updated_row)
        return ReleaseSwitchResult(
            action="ROLLBACK",
            active_edition=active,
            previous_edition_id=current_id,
            overlap_conflicts=(),
            resolution="ROLLED_BACK",
            idempotent=False,
        )

    @staticmethod
    def _row_to_edition(row: Any) -> LexiconEdition:
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        return LexiconEdition(
            edition_seq=int(row["edition_seq"]),
            edition_id=str(row["edition_id"]),
            config_hash=str(row["config_hash"]),
            effective_from=str(row["effective_from"]),
            effective_until=str(row["effective_until"]),
            status=str(row["status"]),
            parent_edition_id=row["parent_edition_id"],
            payload=json.loads(str(row["payload_json"])),
            created_at=str(row["created_at"]),
            source_id=str(row["source_id"]) if "source_id" in keys and row["source_id"] is not None else None,
        )
