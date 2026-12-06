"""Decimal-exact optical unit and mount alias normalization engine."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Mapping, Optional

from ..optic_token_scanner.contracts import TokenScanResult
from .contracts import FlangeSpec, NormalizedOpticQuery, SensorFormatSpec, UnitWarning

TWO_PLACES = Decimal("0.01")

DEFAULT_MOUNT_REGISTRY: dict[str, FlangeSpec] = {
    "ARRI_PL": FlangeSpec("ARRI_PL", Decimal("52.00"), Decimal("54.00"), Decimal("31.10")),
    "ARRI_LPL": FlangeSpec("ARRI_LPL", Decimal("44.00"), Decimal("62.00"), Decimal("46.31")),
    "CANON_EF": FlangeSpec("CANON_EF", Decimal("44.00"), Decimal("54.00"), Decimal("43.27")),
    "CANON_RF": FlangeSpec("CANON_RF", Decimal("20.00"), Decimal("54.00"), Decimal("43.27")),
    "SONY_E": FlangeSpec("SONY_E", Decimal("18.00"), Decimal("46.10"), Decimal("43.27")),
    "NIKON_Z": FlangeSpec("NIKON_Z", Decimal("16.00"), Decimal("55.00"), Decimal("43.27")),
    "LEICA_M": FlangeSpec("LEICA_M", Decimal("27.80"), Decimal("44.00"), Decimal("43.27")),
    "MFT": FlangeSpec("MFT", Decimal("19.25"), Decimal("38.00"), Decimal("21.63")),
    "PANAVISION_XPL": FlangeSpec("PANAVISION_XPL", Decimal("40.00"), Decimal("64.00"), Decimal("46.70")),
}

DEFAULT_ALIAS_MAP: dict[str, str] = {
    "PL": "ARRI_PL",
    "PL口": "ARRI_PL",
    "PL卡口": "ARRI_PL",
    "PL头": "ARRI_PL",
    "ARRI PL": "ARRI_PL",
    "ARRI_PL": "ARRI_PL",
    "LPL": "ARRI_LPL",
    "LPL口": "ARRI_LPL",
    "ARRI LPL": "ARRI_LPL",
    "ARRI_LPL": "ARRI_LPL",
    "EF": "CANON_EF",
    "EF口": "CANON_EF",
    "EF卡口": "CANON_EF",
    "佳能EF": "CANON_EF",
    "EOS EF": "CANON_EF",
    "CANON EF": "CANON_EF",
    "CANON_EF": "CANON_EF",
    "RF": "CANON_RF",
    "RF口": "CANON_RF",
    "RF卡口": "CANON_RF",
    "佳能RF": "CANON_RF",
    "CANON RF": "CANON_RF",
    "CANON_RF": "CANON_RF",
    "E": "SONY_E",
    "FE": "SONY_E",
    "E口": "SONY_E",
    "E卡口": "SONY_E",
    "SONY E": "SONY_E",
    "SONY_E": "SONY_E",
    "Z": "NIKON_Z",
    "Z口": "NIKON_Z",
    "Z卡口": "NIKON_Z",
    "尼康Z": "NIKON_Z",
    "NIKON Z": "NIKON_Z",
    "NIKON_Z": "NIKON_Z",
    "M口": "LEICA_M",
    "LEICA M": "LEICA_M",
    "LEICA_M": "LEICA_M",
    "徕卡M": "LEICA_M",
    "M43": "MFT",
    "MFT": "MFT",
    "微四三": "MFT",
    "XPL": "PANAVISION_XPL",
    "PANAVISION XPL": "PANAVISION_XPL",
    "PANAVISION_XPL": "PANAVISION_XPL",
}

SENSOR_FORMATS: dict[str, SensorFormatSpec] = {
    "MFT": SensorFormatSpec("MFT", Decimal("17.30"), Decimal("13.00"), Decimal("21.63")),
    "S35": SensorFormatSpec("S35", Decimal("24.89"), Decimal("18.66"), Decimal("31.11")),
    "FF": SensorFormatSpec("FF", Decimal("36.00"), Decimal("24.00"), Decimal("43.27")),
    "VV": SensorFormatSpec("VV", Decimal("40.96"), Decimal("21.60"), Decimal("46.31")),
    "LF": SensorFormatSpec("LF", Decimal("36.70"), Decimal("25.54"), Decimal("44.71")),
}

SENSOR_ALIASES: dict[str, str] = {
    "S35": "S35",
    "SUPER 35": "S35",
    "SUPER35": "S35",
    "APS-C": "S35",
    "FF": "FF",
    "FULL FRAME": "FF",
    "全画幅": "FF",
    "VV": "VV",
    "LF": "LF",
    "大画幅": "LF",
    "MFT": "MFT",
    "M43": "MFT",
}


def _to_decimal(val: str) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def resolve_mount_code(
    raw_name: str,
    alias_map: Mapping[str, str] | None = None,
    mount_registry: Mapping[str, FlangeSpec] | None = None,
) -> Optional[FlangeSpec]:
    """Resolve shorthand mount alias into canonical FlangeSpec.

    Explicit empty maps are honored (a window-scoped edition with no matching
    mount must not fall back to the built-in default dictionary).
    """
    aliases = DEFAULT_ALIAS_MAP if alias_map is None else alias_map
    registry = DEFAULT_MOUNT_REGISTRY if mount_registry is None else mount_registry
    cleaned = re.sub(r"\s+", " ", raw_name.strip()).upper()
    canonical = aliases.get(cleaned) or aliases.get(raw_name.strip())
    if canonical and canonical in registry:
        return registry[canonical]
    return registry.get(cleaned)


def parse_focal_mm(raw_token: str) -> Optional[Decimal]:
    """Convert focal expression (mm, cm, or CJK '定') to Decimal millimeters."""
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(cm|mm|定焦|定)\s*$", raw_token, re.IGNORECASE)
    if not match:
        return None
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None
    unit = match.group(2).lower()
    if unit == "cm":
        value = value * Decimal("10")
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def parse_tstop(raw_token: str) -> Optional[Decimal]:
    """Parse T-stop or F-stop token into Decimal."""
    match = re.match(r"^\s*[TF]\s*(\d+(?:\.\d+)?)\s*$", raw_token, re.IGNORECASE)
    if not match:
        return None
    try:
        return Decimal(match.group(1)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def parse_squeeze_factor(raw_token: str) -> Optional[Decimal]:
    """Parse anamorphic squeeze ratio token such as 2.0x or 变形宽银幕."""
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*[xX]", raw_token)
    if match:
        return Decimal(match.group(1)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if "变形" in raw_token or "ANAMORPHIC" in raw_token.upper():
        return Decimal("2.00")
    return None


def normalize_scanned_query(
    scan_result: TokenScanResult,
    target_body: Optional[str] = None,
    target_sensor: Optional[str] = None,
    lens_image_circle_mm: Optional[str] = None,
    rear_protrusion_mm: Optional[str] = None,
    alias_map: Mapping[str, str] | None = None,
    mount_registry: Mapping[str, FlangeSpec] | None = None,
) -> NormalizedOpticQuery:
    """Build a canonical Decimal-exact NormalizedOpticQuery from scanned tokens."""
    warnings: list[UnitWarning] = []
    mounts_found: list[FlangeSpec] = []
    focal_mm: Optional[Decimal] = None
    t_stop: Optional[Decimal] = None
    squeeze = Decimal("1.00")
    sensor_code = "S35"
    require_no_vignette = False
    rear_depth = _to_decimal(rear_protrusion_mm) if rear_protrusion_mm else Decimal("10.00")

    for tok in scan_result.tokens:
        if tok.kind == "MOUNT":
            spec = resolve_mount_code(tok.normalized_text, alias_map, mount_registry)
            if spec is not None:
                mounts_found.append(spec)
            else:
                warnings.append(UnitWarning("UNKNOWN_MOUNT", tok.normalized_text, "Mount alias missing from lexicon"))
        elif tok.kind == "FOCAL" and focal_mm is None:
            focal_mm = parse_focal_mm(tok.normalized_text)
        elif tok.kind == "TSTOP" and t_stop is None:
            t_stop = parse_tstop(tok.normalized_text)
        elif tok.kind == "ANAMORPHIC":
            parsed_sq = parse_squeeze_factor(tok.normalized_text)
            if parsed_sq is not None:
                squeeze = parsed_sq
        elif tok.kind == "FORMAT":
            norm_fmt = re.sub(r"\s+", " ", tok.normalized_text.upper())
            sensor_code = SENSOR_ALIASES.get(norm_fmt, SENSOR_ALIASES.get(tok.normalized_text, sensor_code))
        elif tok.kind == "REAR_DEPTH" and rear_protrusion_mm is None:
            m = re.search(r"(\d+(?:\.\d+)?)", tok.normalized_text)
            if m:
                rear_depth = _to_decimal(m.group(1))
        elif tok.kind == "MODIFIER" and "无暗角" in tok.normalized_text:
            require_no_vignette = True

    source_mount = mounts_found[0] if mounts_found else None
    inferred_target = mounts_found[1] if len(mounts_found) >= 2 else None
    if target_body:
        explicit_target = resolve_mount_code(target_body, alias_map, mount_registry)
        if explicit_target is not None:
            inferred_target = explicit_target
        else:
            warnings.append(UnitWarning("UNKNOWN_TARGET_BODY", target_body, "Explicit target body mount unrecognized"))

    if target_sensor:
        canon_sensor = SENSOR_ALIASES.get(target_sensor.strip().upper(), target_sensor.strip().upper())
        if canon_sensor in SENSOR_FORMATS:
            sensor_code = canon_sensor
        else:
            warnings.append(UnitWarning("UNKNOWN_SENSOR", target_sensor, "Fallback to default S35 sensor"))

    sensor_spec = SENSOR_FORMATS[sensor_code]
    if lens_image_circle_mm is not None:
        circle_mm = _to_decimal(lens_image_circle_mm)
    elif source_mount is not None:
        circle_mm = source_mount.default_circle_mm
    else:
        circle_mm = Decimal("0.00")

    return NormalizedOpticQuery(
        raw_query=scan_result.raw_query,
        source_mount=source_mount,
        target_mount=inferred_target,
        sensor_format=sensor_spec,
        focal_mm=focal_mm,
        t_stop=t_stop,
        squeeze_factor=squeeze,
        lens_image_circle_mm=circle_mm,
        rear_protrusion_mm=rear_depth,
        require_no_vignette=require_no_vignette,
        optic_token_coverage=scan_result.optic_token_coverage,
        warnings=tuple(warnings),
    )
