"""Public service facade for cinema optical token scanning."""

from __future__ import annotations

from collections import Counter
from typing import Iterable

from .contracts import MountToken, TokenScanResult
from .scanner import scan_optic_query


class OpticTokenScannerService:
    """Stateless service wrapping Unicode-safe cinema lens query tokenization."""

    def scan(self, raw_query: str) -> TokenScanResult:
        """Scan a single query and return aligned tokens with anomalies."""
        return scan_optic_query(raw_query)

    def scan_batch(self, queries: Iterable[str]) -> list[TokenScanResult]:
        """Scan multiple queries sequentially while preserving per-query alignment."""
        return [scan_optic_query(item) for item in queries]

    def verify_alignment(self, result: TokenScanResult) -> bool:
        """Independently verify that every token span slices back to raw_surface."""
        if not result.tokens:
            return True
        return all(tok.span.slice_matches(result.raw_query) for tok in result.tokens)

    def extract_tokens_by_kind(self, result: TokenScanResult, kind: str) -> list[MountToken]:
        """Filter scanned tokens matching a requested semantic token kind."""
        return [tok for tok in result.tokens if tok.kind == kind]

    def summarize_scan(self, result: TokenScanResult) -> dict[str, object]:
        """Summarize kind distribution, anomaly counts, and alignment integrity."""
        counts = Counter(tok.kind for tok in result.tokens)
        return {
            "token_count": len(result.tokens),
            "kind_counts": dict(sorted(counts.items())),
            "anomaly_count": len(result.anomalies),
            "optic_token_coverage": round(result.optic_token_coverage, 4),
            "alignment_verified": self.verify_alignment(result),
        }
