"""Public service facade for vignette coverage checks and physical ban ticket issuance."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping, Optional

from ..flange_unit_norm.contracts import FlangeSpec, NormalizedOpticQuery
from ..mount_graph_catalog.contracts import RewriteBeamTree
from ..mount_release_switch.contracts import LexiconEdition
from ..mount_release_switch.service import MountReleaseSwitchService
from .contracts import BanRule, FenceDecision, InterferenceVerdict, VignetteBanTicket
from .fence_rules import compile_ban_rules, evaluate_path_interference


class VignetteBanFenceService:
    """Service enforcing optical circle and flange interference bans synchronized with WAL."""

    def __init__(self, release_service: MountReleaseSwitchService) -> None:
        self._release_service = release_service
        self._active_key: tuple[str, str] = ("", "")
        self._rules: list[BanRule] = []
        self._mounts: dict[str, FlangeSpec] = {}
        self._policy: Mapping[str, Any] = {}
        self._decision_cache: dict[tuple[str, str, str, str, str, str], FenceDecision] = {}
        self._cache_invalidations = 0
        # Compiled rule/mount/policy bundles for query-time window-resolved editions.
        self._edition_bundles: dict[
            tuple[str, str],
            tuple[list[BanRule], dict[str, FlangeSpec], Mapping[str, Any]],
        ] = {}

    def _sync_rules(self) -> tuple[str, str]:
        active = self._release_service.active_edition()
        if active is None:
            raise RuntimeError("No active lexicon edition available")
        key = (active.edition_id, active.config_hash)
        if key != self._active_key:
            if self._active_key != ("", ""):
                self._cache_invalidations += 1
            self._decision_cache.clear()
            self._rules = compile_ban_rules(active.payload)
            self._mounts = {
                str(m["code"]).upper(): FlangeSpec(
                    mount_code=str(m["code"]).upper(),
                    ffd_mm=Decimal(str(m["ffd_mm"])),
                    throat_mm=Decimal(str(m["throat_mm"])),
                    default_circle_mm=Decimal(str(m["default_circle_mm"])),
                )
                for m in active.payload.get("mounts", [])
            }
            self._policy = dict(active.payload.get("policy", {}))
            self._active_key = key
        return key

    def _bundle_for_edition(
        self, edition: LexiconEdition
    ) -> tuple[str, str, list[BanRule], dict[str, FlangeSpec], Mapping[str, Any]]:
        key = (edition.edition_id, edition.config_hash)
        bundle = self._edition_bundles.get(key)
        if bundle is None:
            rules = compile_ban_rules(edition.payload)
            mounts = {
                str(m["code"]).upper(): FlangeSpec(
                    mount_code=str(m["code"]).upper(),
                    ffd_mm=Decimal(str(m["ffd_mm"])),
                    throat_mm=Decimal(str(m["throat_mm"])),
                    default_circle_mm=Decimal(str(m["default_circle_mm"])),
                )
                for m in edition.payload.get("mounts", [])
            }
            policy = dict(edition.payload.get("policy", {}))
            bundle = (rules, mounts, policy)
            self._edition_bundles[key] = bundle
        rules, mounts, policy = bundle
        return edition.edition_id, edition.config_hash, rules, mounts, policy

    @property
    def invalidation_count(self) -> int:
        return self._cache_invalidations

    def evaluate(
        self,
        query: NormalizedOpticQuery,
        beam_tree: RewriteBeamTree,
        eval_at: Optional[datetime] = None,
        edition: Optional[LexiconEdition] = None,
    ) -> FenceDecision:
        """Evaluate all beam paths (or direct target) and return FenceDecision.

        With ``edition`` supplied (query-time window resolution), rules, mount
        specs and policy are compiled from that exact generation and rule
        windows are tested at ``eval_at``.  Without it the WAL head bundle is
        used with the existing decision cache.
        """
        if edition is not None:
            edition_id, config_hash, rules, mount_specs, policy = self._bundle_for_edition(edition)
            return self._evaluate_bundle(
                query=query,
                beam_tree=beam_tree,
                eval_at=eval_at,
                edition_id=edition_id,
                config_hash=config_hash,
                rules=rules,
                mount_specs=mount_specs,
                policy=policy,
                use_cache=False,
            )

        edition_id, config_hash = self._sync_rules()
        cache_key = (
            edition_id,
            config_hash,
            query.source_mount.mount_code if query.source_mount else "NONE",
            query.target_mount.mount_code if query.target_mount else "ANY",
            f"{query.sensor_format.format_code}:{query.lens_image_circle_mm}:{query.rear_protrusion_mm}",
            str(len(beam_tree.paths)),
        )
        if eval_at is None and cache_key in self._decision_cache:
            cached = self._decision_cache[cache_key]
            return FenceDecision(
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                allowed_paths=cached.allowed_paths,
                verdicts=cached.verdicts,
                blocked_tickets=cached.blocked_tickets,
                cache_hit=True,
            )

        decision = self._evaluate_bundle(
            query=query,
            beam_tree=beam_tree,
            eval_at=eval_at,
            edition_id=edition_id,
            config_hash=config_hash,
            rules=self._rules,
            mount_specs=self._mounts,
            policy=self._policy,
            use_cache=True,
        )
        if eval_at is None:
            self._decision_cache[cache_key] = decision
        return decision

    def _evaluate_bundle(
        self,
        *,
        query: NormalizedOpticQuery,
        beam_tree: RewriteBeamTree,
        eval_at: Optional[datetime],
        edition_id: str,
        config_hash: str,
        rules: list[BanRule],
        mount_specs: Mapping[str, FlangeSpec],
        policy: Mapping[str, Any],
        use_cache: bool,
    ) -> FenceDecision:
        verdicts: list[InterferenceVerdict] = []
        if beam_tree.paths:
            for path in beam_tree.paths:
                verdicts.append(
                    evaluate_path_interference(
                        query=query,
                        path=path,
                        rules=rules,
                        mount_specs=mount_specs,
                        policy=policy,
                        eval_at=eval_at,
                    )
                )
        else:
            verdicts.append(
                evaluate_path_interference(
                    query=query,
                    path=None,
                    rules=rules,
                    mount_specs=mount_specs,
                    policy=policy,
                    eval_at=eval_at,
                )
            )

        allowed_paths = tuple(v.canonical_expr for v in verdicts if v.allowed)
        tickets: list[VignetteBanTicket] = []
        seen_ids: set[str] = set()
        for v in verdicts:
            if not v.allowed and v.winning_ticket is not None and v.winning_ticket.ticket_id not in seen_ids:
                seen_ids.add(v.winning_ticket.ticket_id)
                tickets.append(v.winning_ticket)

        return FenceDecision(
            edition_id=edition_id,
            config_hash=config_hash,
            allowed_paths=allowed_paths,
            verdicts=tuple(verdicts),
            blocked_tickets=tuple(tickets),
            cache_hit=False,
        )
