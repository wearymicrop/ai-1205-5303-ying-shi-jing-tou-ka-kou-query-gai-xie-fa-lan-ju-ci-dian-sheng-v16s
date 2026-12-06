"""Unit tests for M2 flange_unit_norm covering Decimal flange and optical coverage math."""

from __future__ import annotations

import unittest
from decimal import Decimal

from lens_mount_query.flange_unit_norm import FlangeUnitNormService
from lens_mount_query.optic_token_scanner import OpticTokenScannerService


class TestFlangeUnitNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.scanner = OpticTokenScannerService()
        self.norm = FlangeUnitNormService()

    def test_decimal_flange_delta_precision(self) -> None:
        scan = self.scanner.scan("PL头 35mm T1.4 S35 转 E卡口")
        nq = self.norm.normalize(scan)
        self.assertIsNotNone(nq.source_mount)
        self.assertIsNotNone(nq.target_mount)
        self.assertEqual(nq.source_mount.mount_code, "ARRI_PL")  # type: ignore[union-attr]
        self.assertEqual(nq.target_mount.mount_code, "SONY_E")  # type: ignore[union-attr]
        self.assertEqual(nq.flange_delta_mm(), Decimal("34.00"))
        self.assertEqual(nq.focal_mm, Decimal("35.00"))
        self.assertEqual(nq.t_stop, Decimal("1.40"))

    def test_centimeter_to_millimeter_focal_conversion(self) -> None:
        scan = self.scanner.scan("佳能EF 5cm FF 转 尼康Z")
        nq = self.norm.normalize(scan)
        self.assertEqual(nq.focal_mm, Decimal("50.00"))
        self.assertEqual(nq.sensor_format.format_code, "FF")
        self.assertEqual(nq.flange_delta_mm(), Decimal("28.00"))

    def test_mft_exact_fractional_flange_depth(self) -> None:
        scan = self.scanner.scan("PL口 50定 转 M43")
        nq = self.norm.normalize(scan)
        self.assertEqual(nq.target_mount.ffd_mm, Decimal("19.25"))  # type: ignore[union-attr]
        self.assertEqual(nq.flange_delta_mm(), Decimal("32.75"))

    def test_coverage_ratio_and_vignette_flag(self) -> None:
        scan = self.scanner.scan("PL口 28mm 无暗角")
        nq = self.norm.normalize(scan, target_body="SONY_E", target_sensor="VV", lens_image_circle_mm="28.20")
        self.assertTrue(nq.require_no_vignette)
        self.assertEqual(nq.coverage_ratio(), Decimal("0.6089"))

    def test_anamorphic_squeeze_and_rear_protrusion(self) -> None:
        scan = self.scanner.scan("LPL 75mm 2.0x变形宽银幕 深后组21.5mm 转 E卡口")
        nq = self.norm.normalize(scan)
        self.assertEqual(nq.squeeze_factor, Decimal("2.00"))
        self.assertEqual(nq.rear_protrusion_mm, Decimal("21.50"))

    def test_custom_lexicon_load_and_unknown_warnings(self) -> None:
        self.norm.load_mount_lexicon(
            [{"code": "FUJI_G", "ffd_mm": "26.70", "throat_mm": "65.00", "default_circle_mm": "55.00", "aliases": ["GFX", "G卡口"]}]
        )
        spec = self.norm.get_mount_spec("GFX")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.ffd_mm, Decimal("26.70"))  # type: ignore[union-attr]
        scan = self.scanner.scan("PL头 35mm")
        nq = self.norm.normalize(scan, target_body="UNKNOWN_X", target_sensor="CUSTOM_99")
        codes = {w.code for w in nq.warnings}
        self.assertEqual(codes, {"UNKNOWN_TARGET_BODY", "UNKNOWN_SENSOR"})


if __name__ == "__main__":
    unittest.main()
