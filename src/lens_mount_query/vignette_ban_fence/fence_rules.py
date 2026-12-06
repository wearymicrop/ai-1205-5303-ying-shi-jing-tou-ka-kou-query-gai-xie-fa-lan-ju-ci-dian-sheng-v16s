"""Physical flange clearance, optical circle coverage, and priority-ordered ban rule engine."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional

from ..flange_unit_norm.contracts import FlangeSpec, NormalizedOpticQuery
from ..mount_graph_catalog.contracts import AdapterPath
from .contracts import BanRule, InterferenceVerdict, VignetteBanTicket


def parse_utc(iso_text: str) -> datetime:
    """Parse ISO-8601 timestamp into UTC aware datetime."""
    text = iso_text.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_active_half_open(eval_at: datetime, eff_from: str, eff_until: str) -> bool:
    """Check half-open [effective_from, effective_until) membership in UTC."""
    start = parse_utc(eff_from)
    end = parse_utc(eff_until)
    return start <= eval_at < end


def compile_ban_rules(payload: Mapping[str, Any]) -> list[BanRule]:
    """Build deterministic priority-sorted BanRule list from lexicon payload."""
    rules: list[BanRule] = []
    for raw in payload.get("ban_rules", []):
        rules.append(
            BanRule(
                rule_id=str(raw["rule_id"]),
                lens_mount=str(raw.get("lens_mount", "*")).upper(),
                body_mount=str(raw.get("body_mount", "*")).upper(),
                sensor_format=str(raw.get("sensor_format", "*")).upper(),
                severity=int(raw.get("severity", 50)),
                priority=int(raw.get("priority", 50)),
                reason_code=str(raw["reason_code"]),
                message=str(raw["message"]),
                effective_from=str(raw["effective_from"]),
                effective_until=str(raw["effective_until"]),
                max_rear_protrusion_mm=(
                    Decimal(str(raw["max_rear_protrusion_mm"]))
                    if raw.get("max_rear_protrusion_mm") is not None
                    else None
                ),
                min_coverage_ratio=(
                    Decimal(str(raw["min_coverage_ratio"]))
                    if raw.get("min_coverage_ratio") is not None
                    else None
                ),
            )
        )
    # Deterministic precedence independent of JSON input order
    rules.sort(key=lambda r: (-r.priority, -r.severity, r.rule_id))
    return rules


def _rule_matches_context(
    rule: BanRule,
    src_mount: str,
    dst_mount: str,
    sensor_code: str,
    eval_at: datetime,
) -> bool:
    if not is_active_half_open(eval_at, rule.effective_from, rule.effective_until):
        return False
    if rule.lens_mount != "*" and rule.lens_mount != src_mount:
        return False
    if rule.body_mount != "*" and rule.body_mount != dst_mount:
        return False
    if rule.sensor_format != "*" and rule.sensor_format != sensor_code:
        return False
    return True


def evaluate_path_interference(
    query: NormalizedOpticQuery,
    path: Optional[AdapterPath],
    rules: list[BanRule],
    mount_specs: Mapping[str, FlangeSpec],
    policy: Mapping[str, Any],
    eval_at: Optional[datetime] = None,
) -> InterferenceVerdict:
    """Evaluate physical flange clearance, optical circle coverage, and policy ban precedence."""
    now = eval_at or datetime.now(timezone.utc)
    if query.source_mount is None:
        return InterferenceVerdict(canonical_expr="NO_SOURCE_MOUNT", allowed=False, winning_ticket=None)

    src = query.source_mount.mount_code
    dst = path.target_mount if path is not None else (query.target_mount.mount_code if query.target_mount else src)
    expr = path.canonical_expr if path is not None else f"LENS_MOUNT={src} & TARGET={dst}"
    src_spec = mount_specs.get(src, query.source_mount)
    dst_spec = mount_specs.get(dst, query.target_mount or query.source_mount)

    min_adapter_mm = Decimal(str(policy.get("min_adapter_thickness_mm", "2.00")))
    flange_delta = (src_spec.ffd_mm - dst_spec.ffd_mm).quantize(Decimal("0.01"))
    cov_ratio = query.coverage_ratio()
    block_ratio = Decimal(str(policy.get("vignette_block_ratio", "0.88")))
    warn_ratio = Decimal(str(policy.get("vignette_warn_ratio", "0.95")))

    matched: list[VignetteBanTicket] = []
    ordered_rules = sorted(rules, key=lambda r: (-r.priority, -r.severity, r.rule_id))

    # 1. Built-in physical flange check when adapting across distinct mounts
    if src != dst and path is None and flange_delta < min_adapter_mm:
        matched.append(
            VignetteBanTicket(
                ticket_id=f"TKT-FLANGE-{src}-{dst}",
                rule_id="BUILTIN-FLANGE-DEPTH",
                reason_code="ERR_FLANGE_PHYSICAL_INCOMPATIBLE",
                severity=100,
                priority=120,
                source_mount=src,
                target_mount=dst,
                sensor_format=query.sensor_format.format_code,
                coverage_ratio=cov_ratio,
                flange_delta_mm=flange_delta,
                message=f"{src} ({src_spec.ffd_mm}mm) cannot adapt onto deeper {dst} ({dst_spec.ffd_mm}mm) body",
            )
        )

    # 2. Optical circle coverage check
    effective_thresh = Decimal("1.00") if query.require_no_vignette else block_ratio
    if cov_ratio < effective_thresh:
        sev = 90 if cov_ratio < block_ratio or query.require_no_vignette else 60
        matched.append(
            VignetteBanTicket(
                ticket_id=f"TKT-VIG-{src}-{query.sensor_format.format_code}",
                rule_id="BUILTIN-CIRCLE-COVERAGE",
                reason_code="ERR_VIGNETTE_CIRCLE_DEFICIT",
                severity=sev,
                priority=95,
                source_mount=src,
                target_mount=dst,
                sensor_format=query.sensor_format.format_code,
                coverage_ratio=cov_ratio,
                flange_delta_mm=flange_delta,
                message=(
                    f"Image circle {query.lens_image_circle_mm}mm covers only {cov_ratio} "
                    f"of {query.sensor_format.format_code} diagonal {query.sensor_format.diagonal_mm}mm"
                ),
            )
        )
    elif cov_ratio < warn_ratio:
        matched.append(
            VignetteBanTicket(
                ticket_id=f"TKT-SOFTVIG-{src}-{query.sensor_format.format_code}",
                rule_id="BUILTIN-CIRCLE-MARGINAL",
                reason_code="WARN_CORNER_SHADING",
                severity=40,
                priority=40,
                source_mount=src,
                target_mount=dst,
                sensor_format=query.sensor_format.format_code,
                coverage_ratio=cov_ratio,
                flange_delta_mm=flange_delta,
                message=f"Marginal corner illumination ratio {cov_ratio} below {warn_ratio}",
            )
        )

    # 3. Versioned lexicon ban rules
    for rule in ordered_rules:
        if not _rule_matches_context(rule, src, dst, query.sensor_format.format_code, now):
            continue
        triggered = False
        if rule.reason_code == "ERR_FLANGE_PHYSICAL_INCOMPATIBLE" and src != dst and flange_delta < min_adapter_mm:
            triggered = True
        elif rule.max_rear_protrusion_mm is not None and query.rear_protrusion_mm > rule.max_rear_protrusion_mm:
            triggered = True
        elif rule.min_coverage_ratio is not None and cov_ratio < rule.min_coverage_ratio:
            triggered = True
        if triggered:
            matched.append(
                VignetteBanTicket(
                    ticket_id=f"TKT-{rule.rule_id}-{src}-{dst}",
                    rule_id=rule.rule_id,
                    reason_code=rule.reason_code,
                    severity=rule.severity,
                    priority=rule.priority,
                    source_mount=src,
                    target_mount=dst,
                    sensor_format=query.sensor_format.format_code,
                    coverage_ratio=cov_ratio,
                    flange_delta_mm=flange_delta,
                    message=rule.message,
                )
            )

    matched.sort(key=lambda t: (-t.priority, -t.severity, t.rule_id))
    blocking = [t for t in matched if t.severity >= 70]
    conflicts = [f"{a.rule_id}<->{b.rule_id}" for a, b in zip(matched, matched[1:]) if a.priority == b.priority]
    winning = matched[0] if matched else None
    return InterferenceVerdict(
        canonical_expr=expr,
        allowed=not bool(blocking),
        winning_ticket=winning,
        all_matched_tickets=tuple(matched),
        rule_conflicts=tuple(conflicts),
    )
