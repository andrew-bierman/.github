"""Tests for scripts/apple_upload_guard.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apple_upload_guard import evaluate_upload_guard, evaluate_version_uploaded


class AppleUploadGuardTests(unittest.TestCase):
    def test_cooldown_blocks_recent_same_platform_upload(self) -> None:
        now = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
        builds = [
            {
                "attributes": {"version": "12", "uploadedDate": (now - timedelta(minutes=15)).isoformat()},
                "relationships": {"preReleaseVersion": {"data": {"id": "prv-ios"}}},
            }
        ]
        skip, reason, msg = evaluate_upload_guard(
            builds=builds,
            pre_release_platforms={"prv-ios": "IOS"},
            platform="ios",
            cooldown_minutes=60,
            build_number="13",
            now=now,
        )
        self.assertTrue(skip)
        self.assertEqual(reason, "cooldown")
        self.assertIn("force_upload=true", msg)

    def test_cooldown_is_scoped_per_platform(self) -> None:
        now = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
        builds = [
            {
                "attributes": {"version": "12", "uploadedDate": (now - timedelta(minutes=10)).isoformat()},
                "relationships": {"preReleaseVersion": {"data": {"id": "prv-ios"}}},
            }
        ]
        skip, reason, _ = evaluate_upload_guard(
            builds=builds,
            pre_release_platforms={"prv-ios": "IOS"},
            platform="macos",
            cooldown_minutes=60,
            build_number="13",
            now=now,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, "ok")

    def test_force_upload_bypasses_cooldown_and_already_uploaded(self) -> None:
        now = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
        builds = [
            {
                "attributes": {"version": "12", "uploadedDate": (now - timedelta(minutes=5)).isoformat()},
                "relationships": {"preReleaseVersion": {"data": {"id": "prv-ios"}}},
            }
        ]
        skip, reason, _ = evaluate_upload_guard(
            builds=builds,
            pre_release_platforms={"prv-ios": "IOS"},
            platform="ios",
            cooldown_minutes=60,
            build_number="12",
            force=True,
            now=now,
        )
        self.assertFalse(skip)
        self.assertEqual(reason, "forced")

    def test_already_uploaded_build_or_version_skips(self) -> None:
        builds = [
            {
                "attributes": {"version": "42", "uploadedDate": "2026-12-28T00:00:00Z"},
                "relationships": {"preReleaseVersion": {"data": {"id": "prv-1"}}},
            }
        ]
        match = evaluate_version_uploaded(
            builds=builds,
            pre_release_versions={"prv-1": ("IOS", "1.4.2")},
            platform="ios",
            version="1.4.2",
            build_number="42",
        )
        self.assertIsNotNone(match)
        assert match is not None
        self.assertTrue(match[0])
        self.assertEqual(match[1], "already_uploaded")


if __name__ == "__main__":
    unittest.main()
