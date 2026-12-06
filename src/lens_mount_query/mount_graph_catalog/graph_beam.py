"""Mount adapter graph builder and length-normalized beam search rewriter."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Mapping, Optional

from ..flange_unit_norm.contracts import FlangeSpec, NormalizedOpticQuery
from .contracts import AdapterPath, MountEdge, RewriteBeamTree


class MountAdapterGraph:
    """Directed mount adapter graph enforcing flange clearance and beam constraints."""

    def __init__(
        self,
        mounts: Mapping[str, FlangeSpec],
        edges: list[MountEdge],
        beam_width: int = 4,
        max_hops: int = 3,
        max_expansions: int = 32,
        hop_decay: float = 0.86,
    ) -> None:
        self._mounts = dict(mounts)
        self._adj: dict[str, list[MountEdge]] = {}
        for edge in edges:
            self._adj.setdefault(edge.lens_mount, []).append(edge)
        for src in self._adj:
            self._adj[src].sort(key=lambda e: (-e.weight, e.body_mount, e.adapter_code))
        self.beam_width = max(1, beam_width)
        self.max_hops = max(1, max_hops)
        self.max_expansions = max(1, max_expansions)
        self.hop_decay = hop_decay

    @classmethod
    def from_lexicon_payload(cls, payload: Mapping[str, Any]) -> "MountAdapterGraph":
        mounts: dict[str, FlangeSpec] = {}
        for row in payload.get("mounts", []):
            code = str(row["code"]).upper()
            mounts[code] = FlangeSpec(
                mount_code=code,
                ffd_mm=Decimal(str(row["ffd_mm"])),
                throat_mm=Decimal(str(row["throat_mm"])),
                default_circle_mm=Decimal(str(row["default_circle_mm"])),
            )
        edges: list[MountEdge] = []
        for row in payload.get("adapter_edges", []):
            edges.append(
                MountEdge(
                    lens_mount=str(row["lens_mount"]).upper(),
                    body_mount=str(row["body_mount"]).upper(),
                    min_thickness_mm=Decimal(str(row["min_thickness_mm"])),
                    optical_relay=bool(row.get("optical_relay", False)),
                    weight=float(row.get("weight", 0.85)),
                    adapter_code=str(row.get("adapter_code", "GENERIC")),
                )
            )
        policy = payload.get("policy", {})
        return cls(
            mounts=mounts,
            edges=edges,
            beam_width=int(policy.get("beam_width", 4)),
            max_hops=int(policy.get("max_hops", 3)),
            max_expansions=int(policy.get("max_expansions", 32)),
            hop_decay=float(policy.get("hop_decay", 0.86)),
        )

    def edge_count(self) -> int:
        return sum(len(v) for v in self._adj.values())

    def expand_beam(
        self,
        query: NormalizedOpticQuery,
        edition_id: str,
        config_hash: str,
    ) -> RewriteBeamTree:
        """Run bounded beam search from source_mount toward target_mount (or all reachable bodies)."""
        if query.source_mount is None:
            return RewriteBeamTree(
                edition_id=edition_id,
                config_hash=config_hash,
                paths=(),
                warnings=("NO_SOURCE_MOUNT",),
            )

        src = query.source_mount.mount_code
        target_code: Optional[str] = query.target_mount.mount_code if query.target_mount else None

        # Native direct match (zero adapter hops)
        completed: list[AdapterPath] = []
        if target_code is None or target_code == src:
            completed.append(
                AdapterPath(
                    source_mount=src,
                    target_mount=src,
                    hops=(),
                    total_thickness_mm=Decimal("0.00"),
                    flange_clearance_mm=Decimal("0.00"),
                    length_normalized_score=1.0,
                    canonical_expr=self._format_expr(src, src, (), query),
                )
            )

        # Beam state: (cumulative_log_score, current_mount, hops_tuple, visited_mounts, thickness_sum)
        beam: list[tuple[float, str, tuple[MountEdge, ...], frozenset[str], Decimal]] = [
            (0.0, src, (), frozenset({src}), Decimal("0.00"))
        ]
        pruned_repeats = 0
        pruned_beam_cap = 0
        pruned_clearance = 0
        expansions = 0

        for depth in range(1, self.max_hops + 1):
            next_states: list[tuple[float, str, tuple[MountEdge, ...], frozenset[str], Decimal]] = []
            for log_score, cur_mount, hops, visited, thick_sum in beam:
                for edge in self._adj.get(cur_mount, ()):
                    expansions += 1
                    if expansions > self.max_expansions:
                        pruned_beam_cap += 1
                        break
                    if edge.body_mount in visited:
                        pruned_repeats += 1
                        continue
                    src_spec = self._mounts.get(src)
                    dst_spec = self._mounts.get(edge.body_mount)
                    if src_spec is None or dst_spec is None:
                        continue
                    new_thick = (thick_sum + edge.min_thickness_mm).quantize(Decimal("0.01"))
                    clearance = (src_spec.ffd_mm - dst_spec.ffd_mm - new_thick).quantize(Decimal("0.01"))
                    if not edge.optical_relay and clearance < Decimal("-0.05"):
                        pruned_clearance += 1
                        continue

                    step_log = math.log(max(edge.weight, 1e-6)) + math.log(max(self.hop_decay, 1e-6))
                    new_log = log_score + step_log
                    # Length normalization penalty avoids short empty collapse & deep drift
                    norm_score = math.exp(new_log / ((depth + 0.5) ** 0.7))
                    new_hops = hops + (edge,)
                    new_visited = visited | {edge.body_mount}

                    if target_code is None or edge.body_mount == target_code:
                        completed.append(
                            AdapterPath(
                                source_mount=src,
                                target_mount=edge.body_mount,
                                hops=new_hops,
                                total_thickness_mm=new_thick,
                                flange_clearance_mm=clearance,
                                length_normalized_score=norm_score,
                                canonical_expr=self._format_expr(src, edge.body_mount, new_hops, query),
                            )
                        )
                    next_states.append((new_log, edge.body_mount, new_hops, new_visited, new_thick))
                if expansions > self.max_expansions:
                    break

            next_states.sort(key=lambda item: (-item[0], item[1]))
            if len(next_states) > self.beam_width:
                pruned_beam_cap += len(next_states) - self.beam_width
                next_states = next_states[: self.beam_width]
            beam = next_states
            if not beam:
                break

        # Deduplicate by (target_mount, adapter chain) keeping highest normalized score
        best_by_key: dict[tuple[str, tuple[str, ...]], AdapterPath] = {}
        for path in completed:
            key = (path.target_mount, tuple(h.adapter_code for h in path.hops))
            prev = best_by_key.get(key)
            if prev is None or path.length_normalized_score > prev.length_normalized_score:
                best_by_key[key] = path

        ranked = sorted(
            best_by_key.values(),
            key=lambda p: (-p.length_normalized_score, len(p.hops), p.target_mount),
        )
        return RewriteBeamTree(
            edition_id=edition_id,
            config_hash=config_hash,
            paths=tuple(ranked[: self.beam_width * 2]),
            pruned_repeats=pruned_repeats,
            pruned_beam_cap=pruned_beam_cap,
            pruned_clearance=pruned_clearance,
            cache_hit=False,
        )

    @staticmethod
    def _format_expr(
        src: str,
        dst: str,
        hops: tuple[MountEdge, ...],
        query: NormalizedOpticQuery,
    ) -> str:
        parts = [f"LENS_MOUNT={src}"]
        if query.focal_mm is not None:
            parts.append(f"FOCAL={query.focal_mm}mm")
        if query.t_stop is not None:
            parts.append(f"T={query.t_stop}")
        parts.append(f"SENSOR={query.sensor_format.format_code}")
        if hops:
            chain = "->".join(h.adapter_code for h in hops)
            parts.append(f"ADAPT[{chain}]->{dst}")
        else:
            parts.append(f"NATIVE->{dst}")
        return " & ".join(parts)
