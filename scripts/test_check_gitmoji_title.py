"""Unit tests for scripts/check_gitmoji_title.py. Stdlib only, no network.

Run: python3 -m unittest scripts/test_check_gitmoji_title.py
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_gitmoji_title as gitmoji

REPO_ROOT = Path(__file__).resolve().parent.parent


class CheckTitleTest(unittest.TestCase):
    def test_accepts_unicode_gitmojis_with_conventional_and_plain_subjects(self) -> None:
        valid_titles = [
            "✨ Add reusable CI workflows",
            "✨ feat(ci): add reusable workflow suite",
            "🐛 fix(asc): reuse un-cancellable READY_FOR_REVIEW reviewSubmission",
            "🛡️ fix(asc): add upload cooldown guards",
            "📝 docs: update README usage table",
            "✅ test: cover gitmoji title validation",
            "👷 ci: run actionlint on pull requests",
            "♻️ refactor(parser): simplify token matching",
            "💥 feat!: drop deprecated input format",
            "🧹 chore: clean up stale templates",
            "⚙️ config: tune default workflow timeout",
            "🧑‍💻 Improve developer experience with reusable checks",
        ]
        for title in valid_titles:
            with self.subTest(title=title):
                result = gitmoji.check_title(title)
                self.assertTrue(result.valid, result.reason)
                self.assertIsNotNone(result.gitmoji)
                self.assertTrue(result.subject)

    def test_accepts_variation_selector_variants(self) -> None:
        pairs = [
            ("🛡️ Harden upload guard", "🛡 Harden upload guard"),
            ("⚡️ Speed up test discovery", "⚡ Speed up test discovery"),
            ("♻️ Refactor workflow helpers", "♻ Refactor workflow helpers"),
            ("🔒️ Restrict token permissions", "🔒 Restrict token permissions"),
            ("✏️ Fix typo in README", "✏ Fix typo in README"),
            ("🗑️ Deprecate legacy input", "🗑 Deprecate legacy input"),
            ("🏗️ Restructure workflows", "🏗 Restructure workflows"),
            ("🏷️ Tighten input types", "🏷 Tighten input types"),
            ("✨\N{VARIATION SELECTOR-16} Add feature", "✨ Add feature"),
        ]
        for with_vs16, without_vs16 in pairs:
            for title in (with_vs16, without_vs16):
                with self.subTest(title=title):
                    result = gitmoji.check_title(title)
                    self.assertTrue(result.valid, result.reason)

    def test_accepts_shortcodes_by_default_and_can_disable_them(self) -> None:
        for title in (":sparkles: Add feature", ":bug: Fix crash", ":shield: Add guard", ":SPARKLES: Case-insensitive"):
            with self.subTest(title=title):
                result = gitmoji.check_title(title, allow_shortcodes=True)
                self.assertTrue(result.valid, result.reason)

                strict = gitmoji.check_title(title, allow_shortcodes=False)
                self.assertFalse(strict.valid)
                self.assertIn("shortcodes are disabled", strict.reason)

    def test_rejects_missing_or_invalid_gitmoji_prefixes(self) -> None:
        invalid_titles = [
            "",
            "   ",
            "Add reusable workflows",
            "feat: add reusable workflows",
            "fix(ci): repair check",
            "WIP: ✨ add feature",
            "feat: ✨ add feature",
            ":not_a_gitmoji: Add feature",
            "🦄 Add unsupported emoji",
            "✨\nSecond line",
        ]
        for title in invalid_titles:
            with self.subTest(title=title):
                result = gitmoji.check_title(title)
                self.assertFalse(result.valid)

    def test_requires_space_and_non_empty_subject_after_gitmoji(self) -> None:
        missing_space = ["✨Add feature", "🐛fix: crash", ":sparkles:Add feature", "🛡Harden"]
        for title in missing_space:
            with self.subTest(title=title):
                result = gitmoji.check_title(title)
                self.assertFalse(result.valid)
                self.assertIn("Add a space", result.reason)

        missing_subject = ["✨", "✨   ", ":bug:", ":bug:   "]
        for title in missing_subject:
            with self.subTest(title=title):
                result = gitmoji.check_title(title)
                self.assertFalse(result.valid)
                self.assertIn("missing a description", result.reason)

    def test_revert_titles_respect_allow_revert_flag(self) -> None:
        title = 'Revert "✨ Add reusable CI workflows"'
        allowed = gitmoji.check_title(title, allow_revert=True)
        self.assertTrue(allowed.valid, allowed.reason)
        self.assertEqual(allowed.subject, "✨ Add reusable CI workflows")

        disallowed = gitmoji.check_title(title, allow_revert=False)
        self.assertFalse(disallowed.valid)

        empty_revert = 'Revert "   "'
        self.assertFalse(gitmoji.check_title(empty_revert, allow_revert=True).valid)

    def test_extra_gitmojis_supports_custom_unicode_and_shortcodes(self) -> None:
        self.assertFalse(gitmoji.check_title("🦄 Add custom mascot").valid)
        self.assertTrue(gitmoji.check_title("🦄 Add custom mascot", extra_gitmojis=["🦄"]).valid)
        self.assertTrue(
            gitmoji.check_title(":unicorn: Add custom mascot", extra_gitmojis=[":unicorn:"]).valid
        )

    def test_ignore_authors_exempts_matching_bots_case_insensitively(self) -> None:
        title = "Bump actions/checkout from 6 to 7"
        self.assertFalse(gitmoji.check_title(title, author="dependabot[bot]").valid)
        result = gitmoji.check_title(
            title,
            author="Dependabot[bot]",
            ignore_authors=["dependabot[bot]", "renovate[bot]"],
        )
        self.assertTrue(result.valid)
        self.assertTrue(result.skipped)


class CliTest(unittest.TestCase):
    def _run(self, argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        patch_env = {} if env is None else env
        with mock.patch.dict(os.environ, patch_env, clear=True):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = gitmoji.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_reads_positional_and_env_title(self) -> None:
        code, out, err = self._run(["✨ Add workflow"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Valid Gitmoji PR title", out)

        code, out, err = self._run([], env={"PR_TITLE": "🐛 Fix bug"})
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Valid Gitmoji PR title", out)

    def test_cli_emits_github_actions_error_and_sanitizes_runner_commands(self) -> None:
        code, out, err = self._run(
            [],
            env={"GITHUB_ACTIONS": "true", "PR_TITLE": "bad title ##[add-mask]secret"},
        )
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("::error::"))
        self.assertNotIn("##[", err)

    def test_cli_flags_for_shortcodes_revert_extra_and_authors(self) -> None:
        code, _, err = self._run(["--no-allow-shortcodes", ":sparkles: Add"])
        self.assertEqual(code, 1)
        self.assertIn("shortcodes are disabled", err)

        code, _, _ = self._run(["--no-allow-revert", 'Revert "✨ Add"'])
        self.assertEqual(code, 1)

        code, _, _ = self._run(["--extra-gitmojis", "🦄,:custom:", "🦄 Add"])
        self.assertEqual(code, 0)

        code, out, _ = self._run(
            ["--ignore-authors", "dependabot[bot],renovate[bot]", "Bump dep"],
            env={"PR_AUTHOR": "dependabot[bot]"},
        )
        self.assertEqual(code, 0)
        self.assertIn("Skipped", out)

    def test_cli_list_outputs_catalog(self) -> None:
        code, out, err = self._run(["--list"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn(":sparkles:", out)
        self.assertIn(":shield:", out)


class ReusableWorkflowPresenceTest(unittest.TestCase):
    def test_reusable_workflows_exist_and_declare_workflow_call(self) -> None:
        workflows = (
            "reusable-python-unittest.yml",
            "reusable-shellcheck.yml",
            "reusable-gitmoji-pr-title.yml",
            "reusable-actionlint.yml",
        )
        for name in workflows:
            path = REPO_ROOT / ".github" / "workflows" / name
            with self.subTest(workflow=name):
                self.assertTrue(path.is_file(), f"Missing reusable workflow: {path}")
                text = path.read_text(encoding="utf-8")
                self.assertIn("workflow_call:", text)
                self.assertIn("permissions:", text)


if __name__ == "__main__":
    unittest.main()
