"""Unit tests for M1 optic_token_scanner covering  offset alignment."""

from __future__ import annotations

import unittest

from lens_mount_query.optic_token_scanner import OpticTokenScannerService


class TestOpticTokenScanner(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = OpticTokenScannerService()

    def test_cjk_emoji_and_zwsp_offset_preservation(self) -> None:
        """CJK, emoji, and zero-width characters must not shift raw char/byte offsets."""
        raw = "PL口 🎬 50定\u200b转 M43 深后组21mm"
        res = self.svc.scan(raw)
        self.assertTrue(res.alignment_verified)
        self.assertTrue(self.svc.verify_alignment(res))
        surfaces = [t.span.raw_surface for t in res.tokens]
        self.assertEqual(surfaces, ["PL口", "50定", "转", "M43", "深后组21mm"])
        for tok in res.tokens:
            self.assertEqual(raw[tok.span.char_start : tok.span.char_end], tok.span.raw_surface)
            raw_bytes = raw.encode("utf-8")
            self.assertEqual(
                raw_bytes[tok.span.byte_start : tok.span.byte_end].decode("utf-8"),
                tok.span.raw_surface,
            )

    def test_fullwidth_nfkc_keeps_raw_surface(self) -> None:
        """Full-width ASCII characters normalize while raw_surface preserves full-width text."""
        raw = "ＥＦ口 50定 ＦＦ 转 ＲＦ口"
        res = self.svc.scan(raw)
        self.assertTrue(res.alignment_verified)
        ef_tok = res.tokens[0]
        self.assertEqual(ef_tok.kind, "MOUNT")
        self.assertEqual(ef_tok.span.raw_surface, "ＥＦ口")
        self.assertEqual(raw[ef_tok.span.char_start : ef_tok.span.char_end], "ＥＦ口")
        self.assertTrue(any(a.code == "NFKC_FOLDED" for a in res.anomalies))

    def test_combining_diacritic_and_byte_offsets(self) -> None:
        """Combining marks are logged as anomalies while downstream offsets remain exact."""
        raw = "A\u0301RRI PL 35mm T1.4"
        res = self.svc.scan(raw)
        self.assertTrue(res.alignment_verified)
        self.assertTrue(any(a.code == "COMBINING_MARK_SKIPPED" for a in res.anomalies))
        self.assertEqual(res.tokens[-1].kind, "TSTOP")
        self.assertEqual(res.tokens[-1].span.raw_surface, "T1.4")

    def test_anamorphic_and_modifier_classification(self) -> None:
        raw = "LPL 75mm 2.0x变形宽银幕 无暗角 转 E卡口"
        res = self.svc.scan(raw)
        kinds = [t.kind for t in res.tokens]
        self.assertIn("ANAMORPHIC", kinds)
        self.assertIn("MODIFIER", kinds)
        self.assertGreater(res.optic_token_coverage, 0.9)

    def test_empty_and_non_optic_ood_coverage(self) -> None:
        empty = self.svc.scan("")
        self.assertEqual(empty.tokens, ())
        self.assertEqual(empty.optic_token_coverage, 0.0)
        noise = self.svc.scan("意式咖啡机 磨豆机 300W 不锈钢")
        self.assertLess(noise.optic_token_coverage, 0.2)

    def test_batch_scan_and_summary_counts(self) -> None:
        batch = self.svc.scan_batch(["PL头 35mm", "RF口 85mm T2"])
        self.assertEqual(len(batch), 2)
        summary = self.svc.summarize_scan(batch[0])
        self.assertEqual(summary["token_count"], 2)
        self.assertTrue(summary["alignment_verified"])
        mounts = self.svc.extract_tokens_by_kind(batch[1], "MOUNT")
        self.assertEqual(len(mounts), 1)


if __name__ == "__main__":
    unittest.main()
