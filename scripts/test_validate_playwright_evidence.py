#!/usr/bin/env python3

from __future__ import annotations

import json
import binascii
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from validate_playwright_evidence import (
    EXPECTED_PROJECTS,
    EXPECTED_TITLES,
    PlaywrightEvidenceError,
    validate_png,
    validate_playwright_evidence,
)


def valid_png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)
        )

    rows = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def build_valid_playwright_fixture(root: Path) -> dict:
    tests = []
    for index, (title, project) in enumerate(
        (pair for title in sorted(EXPECTED_TITLES) for pair in ((title, name) for name in sorted(EXPECTED_PROJECTS)))
    ):
        screenshot = root / "test-results" / "case-{:02d}".format(index) / "test-finished-1.png"
        screenshot.parent.mkdir(parents=True, exist_ok=True)
        dimensions = (1440, 1100) if project == "desktop-1440" else (390, 844)
        screenshot.write_bytes(valid_png(*dimensions))
        tests.append(
            {
                "title": title,
                "ok": True,
                "tests": [
                    {
                        "projectName": project,
                        "expectedStatus": "passed",
                        "annotations": [],
                        "results": [
                            {
                                "status": "passed",
                                "attachments": [
                                    {
                                        "name": "screenshot",
                                        "contentType": "image/png",
                                        "path": str(screenshot),
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
    report = {
        "errors": [],
        "suites": [{"title": "app.spec.ts", "suites": [], "specs": tests}],
        "stats": {"expected": len(tests), "unexpected": 0, "flaky": 0, "skipped": 0},
    }
    (root / "results.json").write_text(json.dumps(report), encoding="utf-8")
    (root / "test-results" / ".last-run.json").write_text(
        json.dumps({"status": "passed", "failedTests": []}), encoding="utf-8"
    )
    return report


class PlaywrightEvidenceTest(unittest.TestCase):
    _png = staticmethod(valid_png)

    def _fixture(self, root: Path) -> dict:
        return build_valid_playwright_fixture(root)

    def test_exact_matrix_and_real_screenshots_pass(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._fixture(root)
            receipt = validate_playwright_evidence(root)
            self.assertEqual(receipt["tests"], 52)
            self.assertEqual(receipt["screenshots"], 52)

    def test_missing_or_reclassified_test_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = self._fixture(root)
            removed = report["suites"][0]["specs"].pop()
            report["stats"]["expected"] -= 1
            Path(removed["tests"][0]["results"][0]["attachments"][0]["path"]).unlink()
            (root / "results.json").write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(PlaywrightEvidenceError, "matrix mismatch"):
                validate_playwright_evidence(root)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = self._fixture(root)
            report["suites"][0]["specs"][0]["tests"][0]["expectedStatus"] = "skipped"
            (root / "results.json").write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(PlaywrightEvidenceError, "skipped or reclassified"):
                validate_playwright_evidence(root)

    def test_fake_missing_or_reused_screenshot_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = self._fixture(root)
            screenshot = Path(
                report["suites"][0]["specs"][0]["tests"][0]["results"][0]["attachments"][0]["path"]
            )
            screenshot.write_bytes(b"not png")
            with self.assertRaisesRegex(PlaywrightEvidenceError, "not a PNG"):
                validate_playwright_evidence(root)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = self._fixture(root)
            first = report["suites"][0]["specs"][0]["tests"][0]["results"][0]["attachments"][0]["path"]
            second_attachment = report["suites"][0]["specs"][2]["tests"][0]["results"][0]["attachments"][0]
            Path(second_attachment["path"]).unlink()
            second_attachment["path"] = first
            (root / "results.json").write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(PlaywrightEvidenceError, "reused"):
                validate_playwright_evidence(root)

    def test_png_parser_rejects_fake_truncated_bad_crc_trailing_and_wrong_dimensions(self) -> None:
        def chunk(kind: bytes, data: bytes) -> bytes:
            return (
                struct.pack(">I", len(data))
                + kind
                + data
                + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)
            )

        good = self._png(390, 844)
        self.assertEqual(validate_png(good), (390, 844))
        corrupt_crc = bytearray(good)
        corrupt_crc[29] ^= 1
        invalid_zlib = good[:33] + chunk(b"IDAT", b"not-zlib") + chunk(b"IEND", b"")
        cases = (
            (b"\x89PNG\r\n\x1a\nfixture", "truncated|chunk"),
            (good[:-5], "truncated|IEND"),
            (bytes(corrupt_crc), "CRC"),
            (good + b"trailing", "trailing"),
            (invalid_zlib, "zlib"),
        )
        for raw, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(PlaywrightEvidenceError, message):
                validate_png(raw)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = self._fixture(root)
            first = report["suites"][0]["specs"][0]["tests"][0]
            first["projectName"] = "desktop-1440"
            screenshot = Path(first["results"][0]["attachments"][0]["path"])
            screenshot.write_bytes(self._png(390, 844))
            (root / "results.json").write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(PlaywrightEvidenceError, "dimensions"):
                validate_playwright_evidence(root)


if __name__ == "__main__":
    unittest.main()
