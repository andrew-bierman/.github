"""Tests for the inline Xcode selector and min_ios_sdk guard in apple-testflight.yml."""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW_PATH = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "apple-testflight.yml"


def _extract_step_python(step_name: str) -> str:
    content = WORKFLOW_PATH.read_text(encoding="utf-8")
    pattern = (
        rf"- name: {re.escape(step_name)}\n"
        rf".*?python3 - <<'PY'\n"
        rf"(.*?)\n\s+PY"
    )
    match = re.search(pattern, content, flags=re.DOTALL)
    if not match:
        raise AssertionError(f"Could not extract inline python block for step {step_name!r}")
    return textwrap.dedent(match.group(1))


def _make_fake_xcode(root: Path, bundle_name: str, version: str) -> Path:
    app = root / bundle_name
    (app / "Contents" / "Developer").mkdir(parents=True, exist_ok=True)
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": version}, fh)
    return app


class AppleTestFlightXcodeSelectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.selector_script = _extract_step_python("Select Xcode (numeric selector)")
        cls.sdk_guard_script = _extract_step_python("Enforce minimum iOS SDK")

    def _run_selector(self, search_root: Path, xcode_version: str = "") -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.NamedTemporaryFile("w+", delete=False) as env_file:
            env_path = Path(env_file.name)
        try:
            env = {
                **os.environ,
                "XCODE_VERSION_INPUT": xcode_version,
                "XCODE_SEARCH_ROOT": str(search_root),
                "GITHUB_ENV": str(env_path),
            }
            proc = subprocess.run(
                [sys.executable, "-c", self.selector_script],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            written = env_path.read_text(encoding="utf-8")
            return proc, written
        finally:
            env_path.unlink(missing_ok=True)

    def _run_sdk_guard(self, actual_sdk: str, min_sdk: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "ACTUAL_IOS_SDK": actual_sdk,
            "MIN_IOS_SDK": min_sdk,
            "DEVELOPER_DIR": "/Applications/Xcode_27.3.app/Contents/Developer",
        }
        return subprocess.run(
            [sys.executable, "-c", self.sdk_guard_script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_picks_highest_numeric_xcode_over_sort_v_and_unnumbered_xcode_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_xcode(root, "Xcode_26.6.app", "26.6")
            _make_fake_xcode(root, "Xcode_27.0.app", "27.0")
            _make_fake_xcode(root, "Xcode_27.2.app", "27.2")
            target = _make_fake_xcode(root, "Xcode.app", "27.3")

            proc, written = self._run_selector(root, xcode_version="")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"DEVELOPER_DIR={target}/Contents/Developer", written)

    def test_numeric_minor_version_handles_double_digit_minor_and_prefers_stable_over_beta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_xcode(root, "Xcode_27.2.app", "27.2")
            _make_fake_xcode(root, "Xcode_27.10_beta.app", "27.10")
            stable = _make_fake_xcode(root, "Xcode_27.10.app", "27.10")

            proc, written = self._run_selector(root, xcode_version="latest-27")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"DEVELOPER_DIR={stable}/Contents/Developer", written)

    def test_latest_27_ignores_xcode_28_and_selects_highest_27(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_xcode(root, "Xcode_27.0.app", "27.0")
            target = _make_fake_xcode(root, "Xcode_27.3.app", "27.3")
            _make_fake_xcode(root, "Xcode_28.0.app", "28.0")

            proc, written = self._run_selector(root, xcode_version="latest-27")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"DEVELOPER_DIR={target}/Contents/Developer", written)

    def test_latest_27_fails_fast_when_only_xcode_26_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_xcode(root, "Xcode_26.6.app", "26.6")

            proc, written = self._run_selector(root, xcode_version="latest-27")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("No Xcode 27.x installation found", proc.stderr)
            self.assertEqual(written, "")

    def test_deduplicates_symlinks_pointing_to_same_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = _make_fake_xcode(root, "Xcode_27.3.app", "27.3")
            (root / "Xcode.app").symlink_to(real)

            proc, written = self._run_selector(root, xcode_version="")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"DEVELOPER_DIR={root / 'Xcode.app'}/Contents/Developer", written)

    def test_min_ios_sdk_allows_equal_or_higher_and_rejects_lower(self) -> None:
        self.assertEqual(self._run_sdk_guard("27.2", "27.2").returncode, 0)
        self.assertEqual(self._run_sdk_guard("27.3", "27.2").returncode, 0)
        self.assertEqual(self._run_sdk_guard("27.10", "27.2").returncode, 0)

        below_major = self._run_sdk_guard("26.5", "27.2")
        self.assertNotEqual(below_major.returncode, 0)
        self.assertIn("below required min_ios_sdk 27.2", below_major.stderr)

        below_minor = self._run_sdk_guard("27.0", "27.2")
        self.assertNotEqual(below_minor.returncode, 0)
        self.assertIn("below required min_ios_sdk 27.2", below_minor.stderr)

        bad_input = self._run_sdk_guard("27.3", "not-a-version")
        self.assertNotEqual(bad_input.returncode, 0)
        self.assertIn("Invalid min_ios_sdk value", bad_input.stderr)


if __name__ == "__main__":
    unittest.main()
