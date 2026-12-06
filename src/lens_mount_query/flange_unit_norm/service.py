"""Public service facade for flange focal distance and optical unit normalization."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, Optional

from ..optic_token_scanner.contracts import TokenScanResult
from .contracts import FlangeSpec, NormalizedOpticQuery, SensorFormatSpec
from .normalizer import (
    DEFAULT_ALIAS_MAP,
    DEFAULT_MOUNT_REGISTRY,
    SENSOR_FORMATS,
    normalize_scanned_query,
    resolve_mount_code,
)


class FlangeUnitNormService:
    """Service maintaining mount flange specs and normalizing scanned queries."""

    def __init__(self, mounts_payload: list[Mapping[str, Any]] | None = None) -> None:
        self._registry: dict[str, FlangeSpec] = dict(DEFAULT_MOUNT_REGISTRY)
        self._aliases: dict[str, str] = dict(DEFAULT_ALIAS_MAP)
        if mounts_payload:
            self.load_mount_lexicon(mounts_payload)

    def load_mount_lexicon(self, mounts_payload: list[Mapping[str, Any]]) -> None:
        """Load mount specifications and alias bindings from lexicon payload."""
        for row in mounts_payload:
            code = str(row["code"]).upper()
            spec = FlangeSpec(
                mount_code=code,
                ffd_mm=Decimal(str(row["ffd_mm"])),
                throat_mm=Decimal(str(row["throat_mm"])),
                default_circle_mm=Decimal(str(row["default_circle_mm"])),
            )
            self._registry[code] = spec
            self._aliases[code] = code
            for alias in row.get("aliases", []):
                self._aliases[str(alias).strip().upper()] = code
                self._aliases[str(alias).strip()] = code

    def normalize(
        self,
        scan_result: TokenScanResult,
        target_body: Optional[str] = None,
        target_sensor: Optional[str] = None,
        lens_image_circle_mm: Optional[str] = None,
        rear_protrusion_mm: Optional[str] = None,
    ) -> NormalizedOpticQuery:
        """Normalize a scanned query into exact Decimal flange & image-circle specs."""
        return normalize_scanned_query(
            scan_result=scan_result,
            target_body=target_body,
            target_sensor=target_sensor,
            lens_image_circle_mm=lens_image_circle_mm,
            rear_protrusion_mm=rear_protrusion_mm,
            alias_map=self._aliases,
            mount_registry=self._registry,
        )

    def get_mount_spec(self, name: str) -> Optional[FlangeSpec]:
        """Look up a FlangeSpec by canonical code or alias."""
        return resolve_mount_code(name, self._aliases, self._registry)

    def get_sensor_spec(self, sensor_code: str) -> Optional[SensorFormatSpec]:
        """Look up a SensorFormatSpec by code."""
        return SENSOR_FORMATS.get(sensor_code.upper())
