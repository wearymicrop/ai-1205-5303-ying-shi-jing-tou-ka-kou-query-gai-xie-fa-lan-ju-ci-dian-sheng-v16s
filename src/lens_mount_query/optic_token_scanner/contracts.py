"""Contracts for cinema optical token scanning and character/byte offset alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

TokenKind = Literal[
    "MOUNT",
    "FOCAL",
    "TSTOP",
    "FORMAT",
    "ANAMORPHIC",
    "REAR_DEPTH",
    "ACTION",
    "MODIFIER",
    "UNKNOWN",
]


@dataclass(frozen=True)
class CharSpan:
    """Exact alignment span mapping normalized token back to raw input slices."""

    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    raw_surface: str

    def slice_matches(self, source_text: str) -> bool:
        """Verify that raw source slicing equals raw_surface."""
        return source_text[self.char_start : self.char_end] == self.raw_surface

    def to_dict(self) -> dict[str, object]:
        return {
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "raw_surface": self.raw_surface,
        }


@dataclass(frozen=True)
class MountToken:
    """Classified optical query token with canonical surface and exact span."""

    token_id: int
    kind: TokenKind
    normalized_text: str
    span: CharSpan
    confidence: float

    def to_dict(self) -> dict[str, object]:
        return {
            "token_id": self.token_id,
            "kind": self.kind,
            "normalized_text": self.normalized_text,
            "span": self.span.to_dict(),
            "confidence": round(self.confidence, 4),
        }


@dataclass(frozen=True)
class ScanAnomaly:
    """Anomaly emitted when zero-width, emoji, or non-ASCII separators are encountered."""

    code: str
    char_index: int
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "char_index": self.char_index,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class TokenScanResult:
    """Output bundle from scanning a raw cinema lens query."""

    raw_query: str
    normalized_query: str
    tokens: tuple[MountToken, ...]
    anomalies: tuple[ScanAnomaly, ...] = field(default_factory=tuple)
    optic_token_coverage: float = 0.0
    alignment_verified: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "anomalies": [item.to_dict() for item in self.anomalies],
            "optic_token_coverage": round(self.optic_token_coverage, 4),
            "alignment_verified": self.alignment_verified,
        }
