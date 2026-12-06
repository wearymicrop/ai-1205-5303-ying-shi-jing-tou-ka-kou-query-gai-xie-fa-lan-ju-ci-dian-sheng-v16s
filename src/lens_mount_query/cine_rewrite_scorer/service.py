"""Public service facade for temperature-calibrated rewrite scoring and cache invalidation."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..flange_unit_norm.contracts import NormalizedOpticQuery
from ..mount_graph_catalog.contracts import RewriteBeamTree
from ..mount_release_switch.contracts import LexiconEdition
from ..mount_release_switch.service import MountReleaseSwitchService
from ..vignette_ban_fence.contracts import FenceDecision
from .calibration import calibrate_temperature, score_rewrite_candidates, stable_softmax
from .contracts import CalibrationReport, RewriteScoreVerdict


class CineRewriteScorerService:
    """Service scoring rewrite trees with WAL-edition cache invalidation."""

    def __init__(self, release_service: MountReleaseSwitchService) -> None:
        self._release_service = release_service
        self._active_key: tuple[str, str] = ("", "")
        self._temperature: float = 1.15
        self._ood_energy_threshold: float = -1.25
        self._ood_min_raw_logit: float = 0.45
        self._ood_min_token_coverage: float = 0.34
        self._score_cache: dict[tuple[str, str, str, int, int], RewriteScoreVerdict] = {}
        self._invalidations = 0

    def _sync_policy(self) -> tuple[str, str]:
        active = self._release_service.active_edition()
        if active is None:
            raise RuntimeError("No active lexicon edition for scorer")
        key = (active.edition_id, active.config_hash)
        if key != self._active_key:
            if self._active_key != ("", ""):
                self._invalidations += 1
            self._score_cache.clear()
            self._apply_policy(active.payload.get("policy", {}))
            self._active_key = key
        return key

    def _apply_policy(self, policy: Mapping[str, Any]) -> None:
        self._temperature = float(policy.get("temperature", 1.15))
        self._ood_energy_threshold = float(policy.get("ood_energy_threshold", -1.25))
        self._ood_min_raw_logit = float(policy.get("ood_min_raw_logit", 0.45))
        self._ood_min_token_coverage = float(policy.get("ood_min_token_coverage", 0.34))

    @property
    def invalidation_count(self) -> int:
        return self._invalidations

    def score(
        self,
        query: NormalizedOpticQuery,
        beam_tree: RewriteBeamTree,
        fence: FenceDecision,
        *,
        edition: Optional[LexiconEdition] = None,
    ) -> RewriteScoreVerdict:
        """Score rewrite candidates with cache key bound to (edition_id, config_hash).

        Passing ``edition`` scores a query-time window-resolved generation with
        that edition's calibration/OOD policy and bypasses the shared head
        cache (the verdict itself is always stamped with the beam tree edition).
        """
        if edition is not None:
            policy = edition.payload.get("policy", {})
            return score_rewrite_candidates(
                query=query,
                beam_tree=beam_tree,
                fence=fence,
                temperature=float(policy.get("temperature", 1.15)),
                ood_energy_threshold=float(policy.get("ood_energy_threshold", -1.25)),
                ood_min_raw_logit=float(policy.get("ood_min_raw_logit", 0.45)),
                ood_min_token_coverage=float(policy.get("ood_min_token_coverage", 0.34)),
            )

        edition_id, config_hash = self._sync_policy()
        cache_key = (
            edition_id,
            config_hash,
            f"{query.raw_query}|{query.sensor_format.format_code}|{query.lens_image_circle_mm}",
            len(beam_tree.paths),
            len(fence.allowed_paths),
        )
        cached = self._score_cache.get(cache_key)
        if cached is not None:
            return RewriteScoreVerdict(
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                decision_status=cached.decision_status,
                temperature=cached.temperature,
                free_energy=cached.free_energy,
                max_raw_logit=cached.max_raw_logit,
                ood_reason=cached.ood_reason,
                candidates=cached.candidates,
                cache_hit=True,
            )
        verdict = score_rewrite_candidates(
            query=query,
            beam_tree=beam_tree,
            fence=fence,
            temperature=self._temperature,
            ood_energy_threshold=self._ood_energy_threshold,
            ood_min_raw_logit=self._ood_min_raw_logit,
            ood_min_token_coverage=self._ood_min_token_coverage,
        )
        self._score_cache[cache_key] = verdict
        return verdict

    def fit_temperature(
        self,
        validation_logits: Sequence[Sequence[float]],
        labels: Sequence[int],
    ) -> CalibrationReport:
        """Calibrate temperature parameter on validation logits."""
        return calibrate_temperature(validation_logits, labels)

    def probabilities(self, logits: Sequence[float], temperature: float | None = None) -> list[float]:
        """Compute numerically stable softmax probabilities."""
        self._sync_policy()
        return stable_softmax(logits, temperature=self._temperature if temperature is None else temperature)
