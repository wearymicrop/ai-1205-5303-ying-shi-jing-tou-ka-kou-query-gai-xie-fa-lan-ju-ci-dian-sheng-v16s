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


def lexicon_maps_from_payload(
    mounts_payload: list[Mapping[str, Any]],
) -> tuple[dict[str, FlangeSpec], dict[str, str]]:
    """Build a fresh mount registry and alias map from ONE edition payload.

    Unlike the service's persistent overlay registry this starts empty, so a
    query evaluated inside an edition's effective window can never recall
    aliases/specs belonging to another (out-of-window) generation.
    """
    registry: dict[str, FlangeSpec] = {}
    aliases: dict[str, str] = {}
    for row in mounts_payload or []:
        code = str(row["code"]).upper()
        registry[code] = FlangeSpec(
            mount_code=code,
            ffd_mm=Decimal(str(row["ffd_mm"])),
            throat_mm=Decimal(str(row["throat_mm"])),
            default_circle_mm=Decimal(str(row["default_circle_mm"])),
        )
        aliases[code] = code
        for alias in row.get("aliases", []):
            aliases[str(alias).strip().upper()] = code
            aliases[str(alias).strip()] = code
    return registry, aliases


class FlangeUnitNormService:
    """Service maintaining mount flange specs and normalizing scanned queries."""

    def __init__(
        self,
        mounts_payload: list[Mapping[str, Any]] | None = None,
        release_service: Any | None = None,
    ) -> None:
        self._registry: dict[str, FlangeSpec] = dict(DEFAULT_MOUNT_REGISTRY)
        self._aliases: dict[str, str] = dict(DEFAULT_ALIAS_MAP)
        self._release_service = release_service
        if mounts_payload:
            self.load_mount_lexicon(mounts_payload)

    def bind_release_service(self, release_service: Any) -> None:
        """Bind the WAL release facade so ``normalize(..., query_time=...)`` can resolve windows."""
        self._release_service = release_service

    def load_mount_lexicon(self, mounts_payload: list[Mapping[str, Any]]) -> None:
        """Load mount specifications and alias bindings from lexicon payload (overlay)."""
        registry, aliases = lexicon_maps_from_payload(mounts_payload)
        self._registry.update(registry)
        self._aliases.update(aliases)

    def maps_for_payload(
        self, mounts_payload: list[Mapping[str, Any]]
    ) -> tuple[dict[str, FlangeSpec], dict[str, str]]:
        """Return isolated (registry, aliases) maps for a window-resolved edition."""
        return lexicon_maps_from_payload(mounts_payload)

    def _window_scoped_maps(
        self, query_time: Any
    ) -> tuple[Optional[Mapping[str, FlangeSpec]], Optional[Mapping[str, str]]]:
        """Resolve the edition at ``query_time`` and return its isolated maps.

        Returns ``(None, None)`` when no release facade is bound (caller keeps
        the service lexicon); returns empty maps when no edition window covers
        the instant so out-of-window dictionaries cannot respond.
        """
        if self._release_service is None:
            return None, None
        edition = self._release_service.resolve_edition_at(query_time)
        if edition is None:
            return {}, {}
        registry, aliases = self.maps_for_payload(edition.payload.get("mounts", []))
        return registry, aliases

    def normalize(
        self,
        scan_result: TokenScanResult,
        target_body: Optional[str] = None,
        target_sensor: Optional[str] = None,
        lens_image_circle_mm: Optional[str] = None,
        rear_protrusion_mm: Optional[str] = None,
        alias_map: Optional[Mapping[str, str]] = None,
        mount_registry: Optional[Mapping[str, FlangeSpec]] = None,
        query_time: Any = None,
        at: Any = None,
    ) -> NormalizedOpticQuery:
        """Normalize a scanned query into exact Decimal flange & image-circle specs.

        When ``alias_map``/``mount_registry`` are supplied (typically the fresh
        maps of the edition valid at the query time), recall is strictly scoped
        to that effective window.  Alternatively, when the service is bound to a
        release facade and ``query_time``/``at`` is given, the serving edition
        is resolved here.  Otherwise the service's loaded lexicon is used.
        """
        if alias_map is None and mount_registry is None:
            time_arg = query_time if query_time is not None else at
            if time_arg is not None:
                scoped_registry, scoped_aliases = self._window_scoped_maps(time_arg)
                if scoped_registry is not None:
                    mount_registry = scoped_registry
                    alias_map = scoped_aliases
        return normalize_scanned_query(
            scan_result=scan_result,
            target_body=target_body,
            target_sensor=target_sensor,
            lens_image_circle_mm=lens_image_circle_mm,
            rear_protrusion_mm=rear_protrusion_mm,
            alias_map=self._aliases if alias_map is None else alias_map,
            mount_registry=self._registry if mount_registry is None else mount_registry,
        )

    def get_mount_spec(self, name: str) -> Optional[FlangeSpec]:
        """Look up a FlangeSpec by canonical code or alias."""
        return resolve_mount_code(name, self._aliases, self._registry)

    def get_sensor_spec(self, sensor_code: str) -> Optional[SensorFormatSpec]:
        """Look up a SensorFormatSpec by code."""
        return SENSOR_FORMATS.get(sensor_code.upper())
