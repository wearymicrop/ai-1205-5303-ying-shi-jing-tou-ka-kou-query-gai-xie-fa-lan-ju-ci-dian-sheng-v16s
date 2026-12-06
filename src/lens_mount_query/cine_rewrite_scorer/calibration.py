"""Numerically stable logsumexp/softmax, NLL temperature calibration, and OOD energy gate."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Sequence

from ..flange_unit_norm.contracts import NormalizedOpticQuery
from ..mount_graph_catalog.contracts import AdapterPath, RewriteBeamTree
from ..vignette_ban_fence.contracts import FenceDecision
from .contracts import CalibrationReport, RewriteScoreVerdict, ScoredRewriteCandidate


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) with max-shift stability for extreme +/- logits."""
    if not logits:
        return float("-inf")
    m = max(logits)
    if math.isinf(m):
        return m
    total = sum(math.exp(x - m) for x in logits)
    return m + math.log(max(total, 1e-300))


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute overflow-free temperature-scaled softmax probabilities."""
    if not logits:
        return []
    temp = max(float(temperature), 1e-4)
    scaled = [float(x) / temp for x in logits]
    m = max(scaled)
    exps = [math.exp(val - m) for val in scaled]
    denom = sum(exps)
    if denom <= 0.0 or math.isnan(denom) or math.isinf(denom):
        return [1.0 / len(logits)] * len(logits)
    return [val / denom for val in exps]


def compute_nll_and_ece(
    validation_logits: Sequence[Sequence[float]],
    labels: Sequence[int],
    temperature: float,
    num_bins: int = 10,
) -> tuple[float, float]:
    """Evaluate negative log-likelihood and Expected Calibration Error on validation samples."""
    if not validation_logits or len(validation_logits) != len(labels):
        return 0.0, 0.0
    nll_total = 0.0
    bins: list[list[tuple[float, float]]] = [[] for _ in range(num_bins)]
    for row, target_idx in zip(validation_logits, labels):
        probs = stable_softmax(row, temperature=temperature)
        p_true = max(probs[target_idx], 1e-12)
        nll_total += -math.log(p_true)
        pred_idx = max(range(len(probs)), key=lambda i: probs[i])
        conf = probs[pred_idx]
        acc = 1.0 if pred_idx == target_idx else 0.0
        bucket = min(num_bins - 1, int(conf * num_bins))
        bins[bucket].append((conf, acc))

    n = len(labels)
    ece = 0.0
    for bucket in bins:
        if not bucket:
            continue
        avg_conf = sum(c for c, _ in bucket) / len(bucket)
        avg_acc = sum(a for _, a in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_acc - avg_conf)
    return nll_total / n, ece


def calibrate_temperature(
    validation_logits: Sequence[Sequence[float]],
    labels: Sequence[int],
) -> CalibrationReport:
    """Find NLL-minimizing temperature via coarse grid + golden-section search."""
    if not validation_logits:
        return CalibrationReport(1.0, 0.0, 0.0, 0.0, 0.0, 0)
    nll_before, ece_before = compute_nll_and_ece(validation_logits, labels, temperature=1.0)
    grid = [0.25 + 0.15 * i for i in range(30)]
    best_t = min(grid, key=lambda t: compute_nll_and_ece(validation_logits, labels, t)[0])

    low = max(0.05, best_t - 0.25)
    high = best_t + 0.25
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    c = high - phi * (high - low)
    d = low + phi * (high - low)
    fc = compute_nll_and_ece(validation_logits, labels, c)[0]
    fd = compute_nll_and_ece(validation_logits, labels, d)[0]
    for _ in range(20):
        if fc < fd:
            high = d
            d = c
            fd = fc
            c = high - phi * (high - low)
            fc = compute_nll_and_ece(validation_logits, labels, c)[0]
        else:
            low = c
            c = d
            fc = fd
            d = low + phi * (high - low)
            fd = compute_nll_and_ece(validation_logits, labels, d)[0]
    opt_t = (low + high) / 2.0
    nll_after, ece_after = compute_nll_and_ece(validation_logits, labels, temperature=opt_t)
    return CalibrationReport(
        optimal_temperature=opt_t,
        nll_before=nll_before,
        nll_after=nll_after,
        ece_before=ece_before,
        ece_after=ece_after,
        sample_count=len(labels),
    )


def compute_path_logit(query: NormalizedOpticQuery, path: AdapterPath, allowed: bool) -> float:
    """Compute uncalibrated physical + semantic match logit for a candidate adapter path."""
    base = math.log(max(path.length_normalized_score, 1e-4))
    coverage = float(query.coverage_ratio())
    coverage_bonus = min(coverage, 1.5) * 1.4
    clearance_val = float(path.flange_clearance_mm)
    clearance_bonus = 0.45 if clearance_val >= 0.0 else -2.5
    focal_bonus = 0.55 if query.focal_mm is not None else 0.0
    tstop_bonus = 0.35 if query.t_stop is not None else 0.0
    gate_penalty = 0.0 if allowed else -4.0
    token_scale = 0.8 + 0.6 * query.optic_token_coverage
    return (base + coverage_bonus + clearance_bonus + focal_bonus + tstop_bonus + gate_penalty) * token_scale


def score_rewrite_candidates(
    query: NormalizedOpticQuery,
    beam_tree: RewriteBeamTree,
    fence: FenceDecision,
    temperature: float,
    ood_energy_threshold: float,
    ood_min_raw_logit: float,
    ood_min_token_coverage: float,
) -> RewriteScoreVerdict:
    """Score allowed/blocked paths with calibrated softmax and decoupled OOD abstention."""
    verdict_by_expr = {v.canonical_expr: v.allowed for v in fence.verdicts}

    # Check OOD before accepting any candidate (even if only 1 candidate has softmax=1.0)
    if query.source_mount is None or query.optic_token_coverage < ood_min_token_coverage:
        reason = (
            "LOW_OPTIC_TOKEN_COVERAGE"
            if query.optic_token_coverage < ood_min_token_coverage
            else "NO_RECOGNIZED_OPTIC_MOUNT"
        )
        return RewriteScoreVerdict(
            edition_id=beam_tree.edition_id,
            config_hash=beam_tree.config_hash,
            decision_status="REJECT_OOD",
            temperature=temperature,
            free_energy=0.0,
            max_raw_logit=-10.0,
            ood_reason=reason,
            candidates=(),
        )

    if not beam_tree.paths:
        if fence.blocked_tickets:
            return RewriteScoreVerdict(
                edition_id=beam_tree.edition_id,
                config_hash=beam_tree.config_hash,
                decision_status="BLOCKED",
                temperature=temperature,
                free_energy=0.0,
                max_raw_logit=-4.0,
                ood_reason=None,
                candidates=(),
            )
        return RewriteScoreVerdict(
            edition_id=beam_tree.edition_id,
            config_hash=beam_tree.config_hash,
            decision_status="REJECT_OOD",
            temperature=temperature,
            free_energy=0.0,
            max_raw_logit=-10.0,
            ood_reason="NO_ADAPTER_PATHS",
            candidates=(),
        )

    raw_logits = [
        compute_path_logit(query, path, verdict_by_expr.get(path.canonical_expr, False))
        for path in beam_tree.paths
    ]
    probs = stable_softmax(raw_logits, temperature=temperature)
    free_energy = -temperature * stable_logsumexp([val / max(temperature, 1e-4) for val in raw_logits])
    max_logit = max(raw_logits)

    candidates = tuple(
        sorted(
            (
                ScoredRewriteCandidate(
                    canonical_expr=path.canonical_expr,
                    target_mount=path.target_mount,
                    raw_logit=logit,
                    calibrated_prob=prob,
                    clearance_mm=str(path.flange_clearance_mm),
                    hop_count=len(path.hops),
                    allowed=verdict_by_expr.get(path.canonical_expr, False),
                )
                for path, logit, prob in zip(beam_tree.paths, raw_logits, probs)
            ),
            key=lambda c: (-int(c.allowed), -c.calibrated_prob, c.hop_count, c.canonical_expr),
        )
    )

    any_allowed = any(c.allowed for c in candidates)
    if not any_allowed and fence.blocked_tickets:
        return RewriteScoreVerdict(
            edition_id=beam_tree.edition_id,
            config_hash=beam_tree.config_hash,
            decision_status="BLOCKED",
            temperature=temperature,
            free_energy=free_energy,
            max_raw_logit=max_logit,
            ood_reason=None,
            candidates=candidates,
        )

    if max_logit < ood_min_raw_logit or free_energy > -ood_energy_threshold:
        return RewriteScoreVerdict(
            edition_id=beam_tree.edition_id,
            config_hash=beam_tree.config_hash,
            decision_status="REJECT_OOD",
            temperature=temperature,
            free_energy=free_energy,
            max_raw_logit=max_logit,
            ood_reason="OOD_ENERGY_AND_LOGIT_ABSTENTION",
            candidates=candidates,
        )

    status = "ALLOW" if any_allowed else "BLOCKED"
    return RewriteScoreVerdict(
        edition_id=beam_tree.edition_id,
        config_hash=beam_tree.config_hash,
        decision_status=status,
        temperature=temperature,
        free_energy=free_energy,
        max_raw_logit=max_logit,
        ood_reason=None,
        candidates=candidates,
    )
