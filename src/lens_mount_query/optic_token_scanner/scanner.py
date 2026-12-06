"""Offset-preserving tokenizer for mixed CJK/ASCII cinema lens shorthand queries."""

from __future__ import annotations

import re
import unicodedata

from .contracts import CharSpan, MountToken, ScanAnomaly, TokenKind, TokenScanResult

ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"})

MOUNT_PATTERN = re.compile(
    r"^(?:ARRI\s*LPL|ARRI\s*PL|PANAVISION\s*XPL|LEICA\s*M|CANON\s*(?:EF|RF)|"
    r"SONY\s*E|NIKON\s*Z|EOS\s*EF|LPL口?|XPL|PL口|PL卡口|PL头|PL|"
    r"EF口|EF卡口|EF|RF口|RF卡口|RF|E卡口|E口|FE|Z口|Z卡口|M口|徕卡M|佳能EF|佳能RF|尼康Z|M43|MFT|微四三)$",
    re.IGNORECASE,
)
FOCAL_PATTERN = re.compile(r"^\d+(?:\.\d+)?\s*(?:mm|cm|定焦|定)$", re.IGNORECASE)
TSTOP_PATTERN = re.compile(r"^[TF]\s*\d+(?:\.\d+)?$", re.IGNORECASE)
FORMAT_PATTERN = re.compile(r"^(?:S35|SUPER\s*35|FF|FULL\s*FRAME|全画幅|VV|LF|大画幅|MFT|M43|APS-C)$", re.IGNORECASE)
ANAMORPHIC_PATTERN = re.compile(r"^(?:\d+(?:\.\d+)?[xX]变形宽银幕|\d+(?:\.\d+)?[xX]|变形宽银幕|ANAMORPHIC)$", re.IGNORECASE)
REAR_PATTERN = re.compile(r"^深后组\d+(?:\.\d+)?\s*mm$", re.IGNORECASE)
ACTION_PATTERN = re.compile(r"^(?:转接|转|挂|上|适配|TO)$", re.IGNORECASE)
MODIFIER_PATTERN = re.compile(r"^(?:无暗角|微距|MACRO|电影头|镜头|机身)$", re.IGNORECASE)

SEGMENT_RE = re.compile(
    r"深后组\d+(?:\.\d+)?\s*mm|"
    r"\d+(?:\.\d+)?[xX]变形宽银幕|"
    r"ARRI\s*LPL|ARRI\s*PL|PANAVISION\s*XPL|LEICA\s*M|CANON\s*(?:EF|RF)|SONY\s*E|NIKON\s*Z|EOS\s*EF|"
    r"\d+(?:\.\d+)?\s*(?:mm|cm|定焦|定)|"
    r"[TF]\s*\d+(?:\.\d+)?|"
    r"\d+(?:\.\d+)?[xX]|"
    r"PL卡口|PL口|PL头|LPL口|EF卡口|EF口|RF卡口|RF口|E卡口|E口|Z卡口|Z口|M口|"
    r"徕卡M|佳能EF|佳能RF|尼康Z|微四三|全画幅|大画幅|变形宽银幕|无暗角|"
    r"[A-Za-z0-9]+(?:[-.][A-Za-z0-9]+)*|"
    r"[\u4e00-\u9fff]+"
)


def _char_to_byte_offsets(text: str) -> list[int]:
    """Build exact mapping from Unicode character index i in [0, len(text)] to UTF-8 byte offset."""
    offsets = [0] * (len(text) + 1)
    running = 0
    for idx, ch in enumerate(text):
        running += len(ch.encode("utf-8"))
        offsets[idx + 1] = running
    return offsets


def _normalize_keeping_map(raw_text: str) -> tuple[str, list[int], list[ScanAnomaly]]:
    """NFKC-normalize characters while keeping exact mapping to original codepoint indices."""
    norm_chars: list[str] = []
    origin_indices: list[int] = []
    anomalies: list[ScanAnomaly] = []

    for idx, ch in enumerate(raw_text):
        if ch in ZERO_WIDTH_CHARS:
            anomalies.append(ScanAnomaly(code="ZERO_WIDTH_REMOVED", char_index=idx, detail=f"U+{ord(ch):04X}"))
            continue
        cat = unicodedata.category(ch)
        if cat == "So":
            anomalies.append(ScanAnomaly(code="SYMBOL_EMOJI_SKIPPED", char_index=idx, detail=ch))
            continue
        if cat == "Mn":
            anomalies.append(ScanAnomaly(code="COMBINING_MARK_SKIPPED", char_index=idx, detail=f"U+{ord(ch):04X}"))
            continue

        folded = unicodedata.normalize("NFKC", ch)
        if folded != ch:
            anomalies.append(ScanAnomaly(code="NFKC_FOLDED", char_index=idx, detail=f"{ch}->{folded}"))
        for sub_ch in folded:
            norm_chars.append(sub_ch)
            origin_indices.append(idx)

    return "".join(norm_chars), origin_indices, anomalies


def _classify_segment(text: str) -> tuple[TokenKind, float]:
    if REAR_PATTERN.match(text):
        return "REAR_DEPTH", 0.96
    if MOUNT_PATTERN.match(text):
        return "MOUNT", 0.97
    if FOCAL_PATTERN.match(text):
        return "FOCAL", 0.95
    if TSTOP_PATTERN.match(text):
        return "TSTOP", 0.94
    if FORMAT_PATTERN.match(text):
        return "FORMAT", 0.95
    if ANAMORPHIC_PATTERN.match(text):
        return "ANAMORPHIC", 0.93
    if ACTION_PATTERN.match(text):
        return "ACTION", 0.92
    if MODIFIER_PATTERN.match(text):
        return "MODIFIER", 0.88
    return "UNKNOWN", 0.35


def scan_optic_query(raw_query: str) -> TokenScanResult:
    """Tokenize raw cinema query and guarantee exact [char_start, char_end) raw slicing."""
    if not raw_query:
        return TokenScanResult(raw_query="", normalized_query="", tokens=(), anomalies=(), optic_token_coverage=0.0)

    byte_offsets = _char_to_byte_offsets(raw_query)
    norm_text, origin_map, anomalies = _normalize_keeping_map(raw_query)

    tokens: list[MountToken] = []
    known_count = 0
    for token_idx, match in enumerate(SEGMENT_RE.finditer(norm_text), start=1):
        n_start, n_end = match.span()
        if n_start >= n_end:
            continue
        raw_start = origin_map[n_start]
        raw_end = origin_map[n_end - 1] + 1
        raw_surface = raw_query[raw_start:raw_end]
        span = CharSpan(
            char_start=raw_start,
            char_end=raw_end,
            byte_start=byte_offsets[raw_start],
            byte_end=byte_offsets[raw_end],
            raw_surface=raw_surface,
        )
        segment = match.group(0).strip()
        kind, conf = _classify_segment(segment)
        if kind != "UNKNOWN":
            known_count += 1
        tokens.append(
            MountToken(
                token_id=token_idx,
                kind=kind,
                normalized_text=segment.upper() if segment.isascii() else segment,
                span=span,
                confidence=conf,
            )
        )

    coverage = (known_count / len(tokens)) if tokens else 0.0
    verified = all(tok.span.slice_matches(raw_query) for tok in tokens)
    return TokenScanResult(
        raw_query=raw_query,
        normalized_query=" ".join(tok.normalized_text for tok in tokens),
        tokens=tuple(tokens),
        anomalies=tuple(anomalies),
        optic_token_coverage=coverage,
        alignment_verified=verified,
    )
