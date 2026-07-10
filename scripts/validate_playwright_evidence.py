#!/usr/bin/env python3
"""Fail closed unless the complete mETF Playwright matrix produced real evidence."""

from __future__ import annotations

import binascii
import json
from pathlib import Path
import struct
import sys
from typing import Dict, Iterable, Mapping, Optional, Sequence, Set, Tuple
import zlib


EXPECTED_PROJECTS = {"desktop-1440", "mobile-390"}
PROJECT_DIMENSIONS = {
    "desktop-1440": (1440, 1100),
    "mobile-390": (390, 844),
}
EXPECTED_TITLES = {
    "disconnected wallet connects without fallback live data",
    "wrong-chain wallet switches to the receipt chain",
    "connected state is receipt- and runtime-verified",
    "accessibility gate rejects serious violations",
    "a live wallet RPC outage remains distinct from disconnect",
    "stale quote blocks writes and requires refresh",
    "missing complete route evidence blocks writes without fake output",
    "buy selects the canonical pool winner and requires UNAUDITED confirmation",
    "buy selects the five-leg Zap winner",
    "pool sell confirms both approvals, requotes, then executes",
    "sell selects the five-leg Zap winner",
    "in-kind redeem shows five independent minima and executes without an ETH quote",
    "Genesis state 0 renders exactly as Configured",
    "Genesis state 1 renders exactly as Open",
    "Genesis state 2 renders exactly as Committed",
    "Genesis state 3 renders exactly as Executing",
    "Genesis state 4 renders exactly as LiquidityPending",
    "Genesis state 5 renders exactly as Finalized",
    "Genesis state 6 renders exactly as Refund",
    "Genesis state 7 renders exactly as Recovery",
    "mint and redeem pauses block only their relevant write paths",
    "quarantine is visible and the resulting mint freeze blocks Zap buy",
    "partial deferred claim executes and leaves remaining units visible",
    "deferred claim unit race invalidates review before any wallet transaction",
    "Recovery exposes only the trustworthy Zap-out path",
    "Genesis runtime degradation preserves only the independently verified pool exit",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PlaywrightEvidenceError(RuntimeError):
    pass


def validate_png(raw: bytes) -> Tuple[int, int]:
    """Parse one complete PNG and return its declared dimensions.

    Signature-only checks accept arbitrary files.  This parser binds every
    chunk length and CRC, enforces the mandatory chunk order, validates IHDR,
    requires image data and rejects bytes after IEND.
    """

    if not isinstance(raw, bytes) or not raw.startswith(PNG_SIGNATURE):
        raise PlaywrightEvidenceError("Playwright screenshot is not a PNG")
    cursor = len(PNG_SIGNATURE)
    chunks: list[bytes] = []
    width = height = 0
    bit_depth = color_type = 0
    saw_idat = False
    ended_idat = False
    idat_parts: list[bytes] = []
    while cursor < len(raw):
        if len(raw) - cursor < 12:
            raise PlaywrightEvidenceError("PNG chunk is truncated")
        length = struct.unpack(">I", raw[cursor : cursor + 4])[0]
        kind = raw[cursor + 4 : cursor + 8]
        cursor += 8
        if not all(65 <= byte <= 90 or 97 <= byte <= 122 for byte in kind):
            raise PlaywrightEvidenceError("PNG chunk type is invalid")
        if length > 64 * 1024 * 1024 or cursor + length + 4 > len(raw):
            raise PlaywrightEvidenceError("PNG chunk data is truncated or oversized")
        data = raw[cursor : cursor + length]
        expected_crc = struct.unpack(">I", raw[cursor + length : cursor + length + 4])[0]
        actual_crc = binascii.crc32(kind + data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise PlaywrightEvidenceError("PNG chunk CRC mismatch")
        cursor += length + 4

        if not chunks:
            if kind != b"IHDR" or length != 13:
                raise PlaywrightEvidenceError("PNG must begin with a 13-byte IHDR")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", data
            )
            valid_depths = {
                0: {1, 2, 4, 8, 16},
                2: {8, 16},
                3: {1, 2, 4, 8},
                4: {8, 16},
                6: {8, 16},
            }
            if (
                width <= 0
                or height <= 0
                or width > 100_000
                or height > 100_000
                or color_type not in valid_depths
                or bit_depth not in valid_depths[color_type]
                or compression != 0
                or filtering != 0
                or interlace != 0
            ):
                raise PlaywrightEvidenceError("PNG IHDR is invalid")
        elif kind == b"IHDR":
            raise PlaywrightEvidenceError("PNG contains more than one IHDR")

        if kind == b"IDAT":
            if ended_idat:
                raise PlaywrightEvidenceError("PNG IDAT chunks are not consecutive")
            saw_idat = True
            idat_parts.append(data)
        elif saw_idat and kind != b"IEND":
            ended_idat = True

        chunks.append(kind)
        if kind == b"IEND":
            if length != 0 or not saw_idat:
                raise PlaywrightEvidenceError("PNG IEND or image data is invalid")
            if cursor != len(raw):
                raise PlaywrightEvidenceError("PNG contains trailing bytes after IEND")
            break

    if not chunks or chunks[-1] != b"IEND":
        raise PlaywrightEvidenceError("PNG is missing a complete IEND")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    row_bytes = (width * channels * bit_depth + 7) // 8
    expected_size = height * (row_bytes + 1)
    try:
        decompressor = zlib.decompressobj()
        decoded = decompressor.decompress(b"".join(idat_parts), expected_size + 1)
    except zlib.error as exc:
        raise PlaywrightEvidenceError("PNG image data is not a valid zlib stream") from exc
    if (
        len(decoded) != expected_size
        or not decompressor.eof
        or decompressor.unused_data
        or decompressor.unconsumed_tail
    ):
        raise PlaywrightEvidenceError("PNG decoded image size is invalid")
    stride = row_bytes + 1
    if any(decoded[offset] > 4 for offset in range(0, expected_size, stride)):
        raise PlaywrightEvidenceError("PNG scanline filter is invalid")
    return width, height


def _specs(suites: Sequence[Mapping[str, object]]) -> Iterable[Mapping[str, object]]:
    for suite in suites:
        nested = suite.get("suites", [])
        specs = suite.get("specs", [])
        if not isinstance(nested, list) or not isinstance(specs, list):
            raise PlaywrightEvidenceError("Playwright suite shape is malformed")
        for spec in specs:
            if not isinstance(spec, dict):
                raise PlaywrightEvidenceError("Playwright spec shape is malformed")
            yield spec
        yield from _specs(nested)


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _attachment_path(raw: str, evidence_root: Path, project: str) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = evidence_root / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise PlaywrightEvidenceError("Playwright screenshot is missing") from exc
    test_results = (evidence_root / "test-results").resolve(strict=True)
    if not _inside(resolved, test_results) or not resolved.is_file():
        raise PlaywrightEvidenceError("Playwright screenshot escaped test-results")
    dimensions = validate_png(resolved.read_bytes())
    expected_dimensions = PROJECT_DIMENSIONS.get(project)
    if expected_dimensions is None or dimensions != expected_dimensions:
        raise PlaywrightEvidenceError(
            "Playwright screenshot dimensions differ for {}: expected {}, observed {}".format(
                project, expected_dimensions, dimensions
            )
        )
    return resolved


def validate_playwright_evidence(evidence_root: Path) -> Dict[str, object]:
    evidence_root = evidence_root.resolve(strict=True)
    report_path = evidence_root / "results.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlaywrightEvidenceError("Playwright JSON report is missing or malformed") from exc
    if not isinstance(report, dict):
        raise PlaywrightEvidenceError("Playwright JSON report root is malformed")
    if report.get("errors") != []:
        raise PlaywrightEvidenceError("Playwright report contains top-level errors")
    suites = report.get("suites")
    if not isinstance(suites, list) or not suites:
        raise PlaywrightEvidenceError("Playwright report contains no suites")

    observed: Set[Tuple[str, str]] = set()
    screenshot_paths: Set[Path] = set()
    for spec in _specs(suites):
        title = spec.get("title")
        tests = spec.get("tests")
        if not isinstance(title, str) or not isinstance(tests, list):
            raise PlaywrightEvidenceError("Playwright spec is missing title or tests")
        if spec.get("ok") is not True:
            raise PlaywrightEvidenceError("Playwright spec did not pass: {}".format(title))
        for test in tests:
            if not isinstance(test, dict):
                raise PlaywrightEvidenceError("Playwright test shape is malformed")
            project = test.get("projectName")
            key = (title, project) if isinstance(project, str) else (title, "")
            if key in observed:
                raise PlaywrightEvidenceError("duplicate Playwright test: {}".format(key))
            observed.add(key)
            if test.get("expectedStatus") != "passed" or test.get("annotations") not in ([], None):
                raise PlaywrightEvidenceError("Playwright test was skipped or reclassified: {}".format(key))
            results = test.get("results")
            if not isinstance(results, list) or len(results) != 1:
                raise PlaywrightEvidenceError("Playwright test has retry or missing result: {}".format(key))
            result = results[0]
            if not isinstance(result, dict) or result.get("status") != "passed":
                raise PlaywrightEvidenceError("Playwright test result did not pass: {}".format(key))
            attachments = result.get("attachments")
            if not isinstance(attachments, list):
                raise PlaywrightEvidenceError("Playwright attachments are malformed: {}".format(key))
            screenshots = [
                item
                for item in attachments
                if isinstance(item, dict)
                and item.get("name") == "screenshot"
                and item.get("contentType") == "image/png"
                and isinstance(item.get("path"), str)
            ]
            if len(screenshots) != 1:
                raise PlaywrightEvidenceError("Playwright test lacks exactly one screenshot: {}".format(key))
            screenshot = _attachment_path(str(screenshots[0]["path"]), evidence_root, key[1])
            if screenshot in screenshot_paths:
                raise PlaywrightEvidenceError("Playwright screenshot path is reused")
            screenshot_paths.add(screenshot)

    expected = {(title, project) for title in EXPECTED_TITLES for project in EXPECTED_PROJECTS}
    if observed != expected:
        raise PlaywrightEvidenceError(
            "Playwright matrix mismatch: missing={}, unexpected={}".format(
                sorted(expected - observed), sorted(observed - expected)
            )
        )
    all_pngs = {
        path.resolve()
        for path in (evidence_root / "test-results").rglob("*.png")
        if path.is_file()
    }
    if all_pngs != screenshot_paths:
        raise PlaywrightEvidenceError("Playwright screenshot inventory does not match the report")
    last_run_path = evidence_root / "test-results" / ".last-run.json"
    try:
        last_run = json.loads(last_run_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlaywrightEvidenceError("Playwright last-run marker is missing or malformed") from exc
    if last_run != {"status": "passed", "failedTests": []}:
        raise PlaywrightEvidenceError("Playwright last-run marker is not clean")

    stats = report.get("stats")
    if not isinstance(stats, dict):
        raise PlaywrightEvidenceError("Playwright stats are missing")
    expected_count = len(expected)
    if (
        stats.get("expected") != expected_count
        or stats.get("unexpected") != 0
        or stats.get("flaky") != 0
        or stats.get("skipped") != 0
    ):
        raise PlaywrightEvidenceError("Playwright aggregate counters are inconsistent")
    return {
        "status": "PASS",
        "tests": expected_count,
        "scenarios": len(EXPECTED_TITLES),
        "projects": sorted(EXPECTED_PROJECTS),
        "screenshots": len(screenshot_paths),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("usage: validate_playwright_evidence.py EVIDENCE_ROOT", file=sys.stderr)
        return 2
    try:
        receipt = validate_playwright_evidence(Path(arguments[0]))
    except (PlaywrightEvidenceError, OSError, ValueError) as exc:
        print("Playwright evidence failed: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
