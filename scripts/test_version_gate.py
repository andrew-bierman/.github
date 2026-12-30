"""Tests for version_gate.py, against real temporary git repositories. Stdlib only, no network."""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import version
import version_gate
from test_version import RepoCase, git

CALLER = ".github/workflows/version.yml"
WIRED = """name: Version
on:
  push:
    branches: [main]
  # wake up
  workflow_run:
    workflows: ["CI", "Pixel UI (Bun + PixelGUI)"] # names, not files
    types: [completed]
    branches: [main]
  workflow_dispatch:
"""
UNWIRED = "name: Version\non:\n  push:\n    branches: [main]\n"
BOTH = ["ci.yml", "pixel.yml"]


class WokenByTest(unittest.TestCase):
    def test_both_list_styles(self) -> None:
        block = "on:\n  workflow_run:\n    types: [completed]\n    workflows:\n      - CI\n      - 'E2E' # slow\n"
        self.assertEqual(version_gate.woken_by(block), {"CI", "E2E"})
        self.assertEqual(version_gate.woken_by(WIRED), {"CI", "Pixel UI (Bun + PixelGUI)"})

    def test_nothing_listed(self) -> None:
        self.assertEqual(version_gate.woken_by(UNWIRED), set())
        other = "on:\n  workflow_run:\n    types: [completed]\n  other:\n    workflows: [CI]\n"
        self.assertEqual(version_gate.woken_by(other), set())


class GateTest(RepoCase):
    def setUp(self) -> None:
        super().setUp()
        self.write(CALLER, WIRED)
        self.write(".github/workflows/ci.yml", "name: CI\non: push\n")
        self.write(".github/workflows/pixel.yml", 'name: "Pixel UI (Bun + PixelGUI)"\non: push\n')
        self.adopted = self.commit("👷 ci: add workflows")
        self.push()
        self.release()
        self.runs: dict[str, list[dict[str, Any]]] = {workflow: [] for workflow in BOTH}

    def merge(self, message: str = "🐛 fix: x") -> str:
        sha = self.commit(message)
        self.push()
        return sha

    def ran(self, sha: str, conclusion: str | None = "success", workflows: list[str] = BOTH, event: str = "push") -> None:
        for workflow in workflows:
            status = "completed" if conclusion else "queued"
            run = {"headSha": sha, "status": status, "conclusion": conclusion or "", "event": event}
            self.runs[workflow].insert(0, run)

    def gate(self, include_released: bool = False) -> tuple[str | None, str]:
        err = io.StringIO()
        with mock.patch.object(version_gate, "list_runs", lambda workflow, _: self.runs[workflow]):
            with contextlib.redirect_stderr(err):
                sha = version_gate.gate(version.Repo(self.repo), CALLER, BOTH, include_released)
        return sha, err.getvalue()

    def test_pending_runs_end_the_job_without_a_commit(self) -> None:
        sha = self.merge()
        self.assertIn("ci.yml (missing)", self.gate()[1])
        self.ran(sha, None)
        self.assertEqual(self.gate()[0], None)
        self.ran(sha, workflows=["ci.yml"])
        found, said = self.gate()
        self.assertEqual(found, None)
        self.assertIn("Waiting for pixel.yml (pending)", said)

    def test_the_head_is_picked_once_every_workflow_passed(self) -> None:
        sha = self.merge()
        self.ran(sha)
        self.assertEqual(self.gate()[0], sha)

    def test_a_passed_commit_is_not_held_back_by_a_newer_one(self) -> None:
        first = self.merge()
        second = self.merge()
        self.ran(first)
        self.ran(second, None)
        self.assertEqual(self.gate()[0], first)
        git(self.repo, "checkout", "--quiet", "--detach", first)
        self.assertEqual(self.release()["tag"], "v0.1.1")

    def test_the_newest_passing_commit_covers_the_ones_before_it(self) -> None:
        first = self.merge()
        second = self.merge()
        self.ran(first)
        self.ran(second)
        self.assertEqual(self.gate()[0], second)

    def test_a_commit_that_did_not_pass_is_never_picked(self) -> None:
        cancelled = self.merge()
        self.ran(cancelled, "cancelled")
        head = self.merge()
        self.ran(head, None)
        self.assertEqual(self.gate()[0], None)

    def test_a_released_commit_is_picked_again_only_on_a_rerun(self) -> None:
        first = self.merge()
        self.ran(first)
        git(self.repo, "checkout", "--quiet", "--detach", first)
        self.release()
        git(self.repo, "checkout", "--quiet", "main")
        self.ran(self.merge(), None)
        self.assertEqual(self.gate()[0], None)
        self.assertEqual(self.gate(include_released=True)[0], first)

    def test_pull_request_runs_do_not_count(self) -> None:
        self.ran(self.merge(), event="pull_request")
        self.assertEqual(self.gate()[0], None)

    def test_the_newest_run_of_a_commit_decides(self) -> None:
        sha = self.merge()
        self.ran(sha, "failure")
        self.ran(sha, event="workflow_dispatch")
        self.assertEqual(self.gate()[0], sha)

    def test_a_failed_head_fails(self) -> None:
        sha = self.merge()
        self.ran(sha, "failure", ["ci.yml"])
        with self.assertRaisesRegex(version.VersionError, "ci.yml ended with 'failure'"):
            self.gate()

    def test_waiting_for_ever_is_an_error(self) -> None:
        self.write(CALLER, UNWIRED)
        sha = self.merge()
        self.ran(sha, None)
        with self.assertRaisesRegex(version.VersionError, "nothing would run this again"):
            self.gate()
        self.ran(sha)
        found, said = self.gate()
        self.assertEqual(found, sha)
        self.assertIn("::warning::", said)

    def test_a_renamed_or_unknown_workflow_is_noticed(self) -> None:
        self.write(".github/workflows/ci.yml", "name: Checks\non: push\n")
        self.merge()
        with self.assertRaisesRegex(version.VersionError, r'workflows \["Checks"\]'):
            self.gate()
        (self.repo / ".github/workflows/ci.yml").unlink()
        with self.assertRaisesRegex(version.VersionError, "not in .github/workflows"):
            self.gate()

    def test_main_prints_the_commit(self) -> None:
        sha = self.merge()
        self.ran(sha)
        out = io.StringIO()
        with mock.patch.object(version_gate, "list_runs", lambda workflow, _: self.runs[workflow]):
            with contextlib.redirect_stdout(out):
                code = version_gate.main(["--root", str(self.repo), "--caller", CALLER, *BOTH])
        self.assertEqual((code, out.getvalue()), (0, f"{sha}\n"))


if __name__ == "__main__":
    unittest.main()
