"""Tests for scripts/validate_apple_metadata.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_apple_metadata import (
    CANONICAL_PRIVACY_URL,
    main,
    scan_sources_for_required_reason_apis,
    validate_all,
    validate_keywords,
)


def _write_valid_locale(locale_dir: Path, *, repo: str = "andrew-bierman/demo") -> None:
    locale_dir.mkdir(parents=True, exist_ok=True)
    (locale_dir / "name.txt").write_text("Demo App\n", encoding="utf-8")
    (locale_dir / "subtitle.txt").write_text("Fast local utility\n", encoding="utf-8")
    (locale_dir / "description.txt").write_text("A native Apple app with zero tracking.\n", encoding="utf-8")
    (locale_dir / "keywords.txt").write_text("utility,local,swiftui,native\n", encoding="utf-8")
    (locale_dir / "promotional_text.txt").write_text("Now built with Liquid Glass.\n", encoding="utf-8")
    (locale_dir / "release_notes.txt").write_text("Initial App Store release.\n", encoding="utf-8")
    (locale_dir / "privacy_url.txt").write_text(f"{CANONICAL_PRIVACY_URL}\n", encoding="utf-8")
    (locale_dir / "support_url.txt").write_text(f"https://github.com/{repo}/issues\n", encoding="utf-8")
    review_dir = locale_dir.parent / "review_information"
    review_dir.mkdir(parents=True, exist_ok=True)
    (review_dir / "notes.txt").write_text("No login required; sample data loads immediately.\n", encoding="utf-8")


def _write_privacy_manifest(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(payload, fmt=plistlib.FMT_XML))


def _valid_privacy_payload(api_types: list[dict] | None = None) -> dict:
    return {
        "NSPrivacyTracking": False,
        "NSPrivacyTrackingDomains": [],
        "NSPrivacyCollectedDataTypes": [],
        "NSPrivacyAccessedAPITypes": api_types
        if api_types is not None
        else [
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryUserDefaults",
                "NSPrivacyAccessedAPITypeReasons": ["CA92.1"],
            }
        ],
    }


class ValidateAppleMetadataTests(unittest.TestCase):
    def _tmp_root(self) -> tempfile.TemporaryDirectory[str]:
        cache_tmp = Path.home() / ".cache" / "andrew-bierman-github" / "tmp"
        cache_tmp.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=str(cache_tmp))

    def test_valid_single_platform_metadata_and_privacy_manifest(self) -> None:
        with self._tmp_root() as tmp:
            root = Path(tmp)
            meta = root / "fastlane" / "metadata"
            _write_valid_locale(meta / "en-US", repo="andrew-bierman/miradita")
            manifest = root / "App" / "PrivacyInfo.xcprivacy"
            _write_privacy_manifest(manifest, _valid_privacy_payload())

            report = validate_all(
                metadata_dirs=[meta],
                privacy_manifests=[manifest],
                source_dirs=[],
                expected_repo="andrew-bierman/miradita",
                strict_warnings=True,
            )
            self.assertTrue(report.ok, report.to_dict())
            self.assertEqual(len(report.checked_locales), 1)
            self.assertEqual(len(report.checked_manifests), 1)

    def test_multiplatform_metadata_tree_ios_and_tvos(self) -> None:
        with self._tmp_root() as tmp:
            root = Path(tmp)
            meta = root / "fastlane" / "metadata"
            _write_valid_locale(meta / "ios" / "en-US", repo="andrew-bierman/OpenScreen")
            _write_valid_locale(meta / "tvos" / "en-US", repo="andrew-bierman/OpenScreen")

            report = validate_all(
                metadata_dirs=[meta],
                privacy_manifests=[],
                source_dirs=[],
                expected_repo="andrew-bierman/OpenScreen",
            )
            self.assertTrue(report.ok, report.to_dict())
            self.assertEqual(len(report.checked_locales), 2)

    def test_character_limits_and_placeholders_fail(self) -> None:
        with self._tmp_root() as tmp:
            root = Path(tmp)
            meta = root / "fastlane" / "metadata"
            locale = meta / "en-US"
            _write_valid_locale(locale)
            (locale / "name.txt").write_text("A" * 31, encoding="utf-8")
            (locale / "subtitle.txt").write_text("Line 1\nLine 2", encoding="utf-8")
            (locale / "description.txt").write_text("Great app TODO finish copy", encoding="utf-8")

            report = validate_all(metadata_dirs=[meta], privacy_manifests=[], source_dirs=[])
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("metadata.char_limit", codes)
            self.assertIn("metadata.multiline", codes)
            self.assertIn("metadata.placeholder", codes)

    def test_keywords_validation_rules(self) -> None:
        errs, warns = validate_keywords("alpha, beta, alpha,")
        self.assertTrue(any("trailing comma" in e for e in errs))
        self.assertTrue(any("duplicate" in w for w in warns))
        self.assertTrue(any("spaces after commas" in w for w in warns))

        errs_long, _ = validate_keywords(",".join(f"kw{i:02d}" for i in range(30)))
        self.assertTrue(any("exceeds 100 chars" in e for e in errs_long))

    def test_privacy_manifest_rejects_invalid_reason_and_unknown_category(self) -> None:
        with self._tmp_root() as tmp:
            manifest = Path(tmp) / "PrivacyInfo.xcprivacy"
            _write_privacy_manifest(
                manifest,
                _valid_privacy_payload(
                    [
                        {
                            "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryUserDefaults",
                            "NSPrivacyAccessedAPITypeReasons": ["BAD.9"],
                        },
                        {
                            "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFake",
                            "NSPrivacyAccessedAPITypeReasons": ["CA92.1"],
                        },
                    ]
                ),
            )
            report = validate_all(metadata_dirs=[], privacy_manifests=[manifest], source_dirs=[])
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("privacy.invalid_reason_code", codes)
            self.assertIn("privacy.unknown_api_category", codes)

    def test_source_scanner_flags_undeclared_required_reason_api(self) -> None:
        with self._tmp_root() as tmp:
            root = Path(tmp)
            src = root / "Sources" / "App"
            src.mkdir(parents=True)
            (src / "Settings.swift").write_text(
                "import SwiftUI\nstruct Settings { @AppStorage(\"theme\") var theme = \"auto\" }\n",
                encoding="utf-8",
            )
            (src / "DiskCheck.swift").write_text(
                "import Foundation\nlet cap = try url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])\n",
                encoding="utf-8",
            )
            # Comments and Tests directory must be ignored.
            tests = root / "Tests" / "AppTests"
            tests.mkdir(parents=True)
            (tests / "BootTests.swift").write_text(
                "let up = ProcessInfo.processInfo.systemUptime\n", encoding="utf-8"
            )

            hits = scan_sources_for_required_reason_apis([root])
            self.assertIn("NSPrivacyAccessedAPICategoryUserDefaults", hits)
            self.assertIn("NSPrivacyAccessedAPICategoryDiskSpace", hits)
            self.assertNotIn("NSPrivacyAccessedAPICategorySystemBootTime", hits)

            manifest = root / "PrivacyInfo.xcprivacy"
            _write_privacy_manifest(manifest, _valid_privacy_payload())  # Only UserDefaults, missing DiskSpace
            report = validate_all(metadata_dirs=[], privacy_manifests=[manifest], source_dirs=[root])
            self.assertFalse(report.ok)
            self.assertTrue(
                any(
                    e.code == "privacy.undeclared_required_reason_api" and "DiskSpace" in e.message
                    for e in report.errors
                )
            )

    def test_cli_json_output_and_exit_code(self) -> None:
        with self._tmp_root() as tmp:
            root = Path(tmp)
            meta = root / "fastlane" / "metadata"
            _write_valid_locale(meta / "en-US")
            manifest = root / "PrivacyInfo.xcprivacy"
            _write_privacy_manifest(manifest, _valid_privacy_payload())

            rc = main(
                [
                    "--metadata-dir",
                    str(meta),
                    "--privacy-manifest",
                    str(manifest),
                    "--repo",
                    "andrew-bierman/demo",
                    "--strict-warnings",
                    "--json",
                ]
            )
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
