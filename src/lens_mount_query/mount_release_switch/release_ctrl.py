"""WAL-backed release controller with optimistic concurrency and half-open window validation."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from ..core.catalog_wal import CatalogWalStore, canonical_json_sha256, utc_now_iso
from .contracts import (
    EditionOverlapConflict,
    LexiconEdition,
    ReleasePublishRequest,
    ReleaseSwitchResult,
    VersionConflictError,
)


def parse_utc_instant(iso_text: str) -> datetime:
    """Parse ISO-8601 string into timezone-aware UTC datetime."""
    cleaned = iso_text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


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
    new_from: datetime,
    new_until: datetime,
    existing_rows: list[Mapping[str, Any]],
) -> list[EditionOverlapConflict]:
    """Detect half-open [from, until) window overlaps against prior non-rolled-back editions."""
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

    def publish_edition(self, req: ReleasePublishRequest) -> ReleaseSwitchResult:
        """Atomically publish a lexicon edition guarded by optimistic expected_edition CAS."""
        eff_from = parse_utc_instant(req.effective_from)
        eff_until = parse_utc_instant(req.effective_until)
        merged_policy = dict(self._base_policy)
        merged_policy.update(req.policy_overrides)
        config_hash = compute_lexicon_config_hash(req.mounts, req.adapter_edges, req.ban_rules, merged_policy)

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
            if req.expected_edition != current_id:
                raise VersionConflictError(req.expected_edition, current_id)

            existing = conn.execute(
                "SELECT edition_id, effective_from, effective_until, status FROM lexicon_editions"
            ).fetchall()
            conflicts = find_half_open_overlaps(
                req.edition_id,
                eff_from,
                eff_until,
                [dict(r) for r in existing],
            )
            if current_id is not None:
                conn.execute(
                    "UPDATE lexicon_editions SET status = 'SUPERSEDED' WHERE edition_id = ?",
                    (current_id,),
                )

            cur = conn.execute(
                """
                INSERT INTO lexicon_editions (
                    edition_id, config_hash, effective_from, effective_until,
                    status, payload_json, parent_edition_id, created_at
                ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                """,
                (
                    req.edition_id,
                    config_hash,
                    eff_from.isoformat(),
                    eff_until.isoformat(),
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    current_id,
                    now_iso,
                ),
            )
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
        return ReleaseSwitchResult(
            action="PUBLISH",
            active_edition=active,
            previous_edition_id=current_id,
            overlap_conflicts=tuple(conflicts),
        )

    def rollback_edition(self, target_edition_id: str, expected_edition: Optional[str] = None) -> ReleaseSwitchResult:
        """Atomically revert active head to a previously persisted edition."""
        now_iso = utc_now_iso()
        with self._wal.immediate_tx() as conn:
            head = conn.execute(
                "SELECT edition_id FROM active_lexicon_head WHERE singleton_id = 1"
            ).fetchone()
            current_id = str(head["edition_id"]) if head is not None else None
            if expected_edition is not None and expected_edition != current_id:
                raise VersionConflictError(expected_edition, current_id)

            target_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_id = ?",
                (target_edition_id,),
            ).fetchone()
            if target_row is None:
                raise KeyError(f"Unknown target edition: {target_edition_id}")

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
        )

    @staticmethod
    def _row_to_edition(row: Any) -> LexiconEdition:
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
        )
