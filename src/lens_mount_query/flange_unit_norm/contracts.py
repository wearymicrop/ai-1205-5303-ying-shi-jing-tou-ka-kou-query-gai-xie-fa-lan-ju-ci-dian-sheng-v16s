"""Data contracts for Decimal-exact flange focal distance and optical circle specs."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class FlangeSpec:
    """Canonical mount specification with exact Decimal flange focal distance."""

    mount_code: str
    ffd_mm: Decimal
    throat_mm: Decimal
    default_circle_mm: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "mount_code": self.mount_code,
            "ffd_mm": str(self.ffd_mm),
            "throat_mm": str(self.throat_mm),
            "default_circle_mm": str(self.default_circle_mm),
        }


@dataclass(frozen=True)
class SensorFormatSpec:
    """Target cinema sensor format with diagonal image circle requirement."""

    format_code: str
    width_mm: Decimal
    height_mm: Decimal
    diagonal_mm: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "format_code": self.format_code,
            "width_mm": str(self.width_mm),
            "height_mm": str(self.height_mm),
            "diagonal_mm": str(self.diagonal_mm),
        }


@dataclass(frozen=True)
class UnitWarning:
    """Warning raised when an optical unit or mount alias falls back or is ambiguous."""

    code: str
    raw_value: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "raw_value": self.raw_value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class NormalizedOpticQuery:
    """Canonicalized optical query representation ready for mount graph expansion."""

    raw_query: str
    source_mount: Optional[FlangeSpec]
    target_mount: Optional[FlangeSpec]
    sensor_format: SensorFormatSpec
    focal_mm: Optional[Decimal]
    t_stop: Optional[Decimal]
    squeeze_factor: Decimal
    lens_image_circle_mm: Decimal
    rear_protrusion_mm: Decimal
    require_no_vignette: bool
    optic_token_coverage: float
    warnings: tuple[UnitWarning, ...] = field(default_factory=tuple)

    def flange_delta_mm(self) -> Optional[Decimal]:
        """Return exact (source_ffd - target_ffd) in millimeters."""
        if self.source_mount is None or self.target_mount is None:
            return None
        return (self.source_mount.ffd_mm - self.target_mount.ffd_mm).quantize(Decimal("0.01"))

    def coverage_ratio(self) -> Decimal:
        """Return lens_image_circle / sensor_diagonal rounded to 4 decimal places."""
        if self.sensor_format.diagonal_mm <= Decimal("0"):
            return Decimal("0.0000")
        return (self.lens_image_circle_mm / self.sensor_format.diagonal_mm).quantize(Decimal("0.0001"))

    def to_dict(self) -> dict[str, object]:
        delta = self.flange_delta_mm()
        return {
            "raw_query": self.raw_query,
            "source_mount": self.source_mount.to_dict() if self.source_mount else None,
            "target_mount": self.target_mount.to_dict() if self.target_mount else None,
            "sensor_format": self.sensor_format.to_dict(),
            "focal_mm": str(self.focal_mm) if self.focal_mm is not None else None,
            "t_stop": str(self.t_stop) if self.t_stop is not None else None,
            "squeeze_factor": str(self.squeeze_factor),
            "lens_image_circle_mm": str(self.lens_image_circle_mm),
            "rear_protrusion_mm": str(self.rear_protrusion_mm),
            "flange_delta_mm": str(delta) if delta is not None else None,
            "coverage_ratio": str(self.coverage_ratio()),
            "require_no_vignette": self.require_no_vignette,
            "optic_token_coverage": round(self.optic_token_coverage, 4),
            "warnings": [w.to_dict() for w in self.warnings],
        }
