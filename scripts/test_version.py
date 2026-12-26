"""Tests for version.py, against real temporary git repositories. Stdlib only, no network.

Run: python3 -m unittest discover -s scripts -p 'test_*.py'
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import version
from version import BREAKING, MINOR, NONE, PATCH, VersionError

SCRIPT = Path(version.__file__).resolve()
GIT_ENV = {
    **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Dev",
    "GIT_AUTHOR_EMAIL": "dev@example.com",
    "GIT_COMMITTER_NAME": "Dev",
    "GIT_COMMITTER_EMAIL": "dev@example.com",
}
CONFIG = {
    "kind": "package",
    "start": "0.1.0",
    "files": [{"file": "package.json", "match": r'"version": "([^"]+)"'}],
}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


class RepoCase(unittest.TestCase):
    """A bare remote and a clone of it whose first commit adopts version.json."""

    config: dict[str, Any] = CONFIG

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        environment = mock.patch.dict(os.environ, GIT_ENV, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.scratch = Path(scratch.name)
        git(self.scratch, "init", "--quiet", "--bare", "-b", "main", "remote.git")
        self.repo = self.clone("work")
        self.write("package.json", '{\n  "name": "demo",\n  "version": "0.0.0"\n}\n')
        self.configure()
        self.commit("🎉 start")
        self.push()

    def clone(self, name: str) -> Path:
        git(self.scratch, "clone", "--quiet", "remote.git", name)
        return self.scratch / name

    def write(self, file: str, text: str, repo: Path | None = None) -> None:
        path = (repo or self.repo) / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def configure(self, **changes: Any) -> None:
        self.write(".github/version.json", json.dumps({**self.config, **changes}))

    def commit(self, message: str, repo: Path | None = None) -> str:
        repo = repo or self.repo
        git(repo, "add", "-A")
        git(repo, "commit", "--quiet", "--allow-empty", "-m", message)
        return git(repo, "rev-parse", "HEAD")

    def push(self, repo: Path | None = None) -> None:
        git(repo or self.repo, "push", "--quiet", "origin", "HEAD:main")

    def ship(self, message: str) -> dict[str, Any]:
        self.commit(message)
        self.push()
        return self.release()

    def release(self, repo: Path | None = None, push: bool = True) -> dict[str, Any]:
        return version.release(version.Repo(repo or self.repo), "HEAD", push)

    def remote_tags(self) -> list[str]:
        return git(self.scratch / "remote.git", "tag").splitlines()

    def run_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = version.main(["--root", str(self.repo), *args])
        return code, out.getvalue(), err.getvalue()


class CommitLevelTest(unittest.TestCase):
    def test_every_rule(self) -> None:
        cases = {
            BREAKING: [
                "💥 drop v1", ":boom: drop v1", "feat!: drop v1", "fix(api)!: drop v1", "✨ feat(api)!: drop v1",
                "♻️ refactor: move\n\nBREAKING CHANGE: moved", "docs: x\n\nBREAKING-CHANGE: moved",
                "feat: x\n\nBREAKING CHANGE:\n- removed foo",
            ],
            MINOR: ["✨ add", ":sparkles: add", "feat: add", "feat(ui): add", "✨ feat: add", "📝 feat: add", "✨feat: add"],
            NONE: [
                *(f"{emoji} words" for emoji in ("📝", "✅", "🧪", "👷", "💚", "📸", "💡", "📄", "🔖", "🙈")),
                *(f"{code} words" for code in version.SHORTCODES if code not in (":boom:", ":sparkles:")),
                *(f"{kind}: words" for kind in ("docs", "test", "ci", "style", "docs(readme)", "Docs")),
                "📝 docs: words", "🔧 ci: pin actions", "🐛 test: fix a flaky test", "🔖 chore(release): v1.0.0",
            ],
            PATCH: [
                "🐛 fix", "⚡️ faster", "⚡ faster", "🔒️ lock", "fix: x", "perf: x", "chore: x", "🔧 chore: x", "📝 fix: x",
                ":zap: faster", ":unknown: x", "no convention at all", 'Revert "✨ add"', "",
                "🐛 fix: say why\n\nThis is not a BREAKING CHANGE: it only looks like one",
            ],
        }  # fmt: skip
        for level, messages in cases.items():
            for message in messages:
                with self.subTest(message):
                    self.assertEqual(version.commit_level(message), level)

    def test_variation_selector_is_ignored(self) -> None:
        self.assertEqual(version.commit_level("✅\N{VARIATION SELECTOR-16} words"), NONE)
        self.assertEqual(version.commit_level("✨\N{VARIATION SELECTOR-16} words"), MINOR)


class ConfigTest(unittest.TestCase):
    def test_mistakes_are_named(self) -> None:
        one = CONFIG["files"][0]
        cases = {
            "unknown keys: startt": {**CONFIG, "startt": "1.0.0"},
            "needs: start": {key: value for key, value in CONFIG.items() if key != "start"},
            "kind must be": {**CONFIG, "kind": "library"},
            "not a version": {**CONFIG, "start": "1.0"},
            "above 0.0.0": {**CONFIG, "start": "0.0.0"},
            "files must be a list": {**CONFIG, "files": None},
            "ships must be a list with at least one entry": {**CONFIG, "ships": []},
            "files[0] has unknown keys: regex": {**CONFIG, "files": [{**one, "regex": "x"}]},
            "inside the repository": {**CONFIG, "files": [{**one, "file": "../package.json"}]},
            "exactly one capture group, not 0": {**CONFIG, "files": [{**one, "match": "version"}]},
            "exactly one capture group, not 2": {**CONFIG, "files": [{**one, "match": "(a)(b)"}]},
            "not a valid pattern": {**CONFIG, "files": [{**one, "match": "("}]},
            "android-code": {**CONFIG, "files": [{**one, "as": "android"}]},
            "workflow file name": {**CONFIG, "dispatch": [{"workflow": "../x.yml"}]},
        }
        for message, config in cases.items():
            with self.subTest(message), self.assertRaisesRegex(VersionError, version.re.escape(message)):
                version.parse_config(json.dumps(config))
        with self.assertRaisesRegex(VersionError, "not valid JSON"):
            version.parse_config("{")

    def test_android_code(self) -> None:
        self.assertEqual(version.android_code((1, 2, 3)), "1002003")
        self.assertEqual(version.android_code((0, 0, 0)), "0")
        with self.assertRaisesRegex(VersionError, "999"):
            version.android_code((1, 1000, 0))


class ReleaseTest(RepoCase):
    def test_a_fix_is_tagged_and_the_branch_is_untouched(self) -> None:
        self.assertEqual(self.release()["version"], "0.1.0")
        self.commit("📝 docs: explain")
        head = self.commit("🐛 fix: crash")
        self.push()
        self.write("untracked.txt", "work in progress")
        self.write("package.json", '{"version": "0.0.0", "edited": true}')
        before = (git(self.repo, "status", "--porcelain"), git(self.repo, "diff"), git(self.repo, "log", "--format=%H"))

        result = self.release()

        self.assertEqual((result["version"], result["created"]), ("0.1.1", True))
        self.assertIn("patch since v0.1.0", result["reason"])
        remote = self.scratch / "remote.git"
        self.assertEqual(git(remote, "rev-parse", "main"), head)
        self.assertEqual(git(remote, "cat-file", "-t", "v0.1.1"), "tag")
        self.assertEqual(git(remote, "rev-parse", "v0.1.1^{commit}^"), head)
        self.assertEqual(git(remote, "log", "-1", "--format=%s|%an", "v0.1.1"), "🔖 v0.1.1|github-actions[bot]")
        self.assertEqual(json.loads(git(remote, "show", "v0.1.1:package.json"))["version"], "0.1.1")
        self.assertEqual(git(remote, "diff", "--name-only", head, "v0.1.1"), "package.json")
        after = (git(self.repo, "status", "--porcelain"), git(self.repo, "diff"), git(self.repo, "log", "--format=%H"))
        self.assertEqual(before, after)

    def test_a_docs_merge_tags_nothing_and_says_why(self) -> None:
        self.release()
        result = self.ship("📝 docs: explain")
        self.assertIsNone(result["version"])
        self.assertIn("nothing that ships was merged since v0.1.0", result["reason"])
        self.assertEqual(self.remote_tags(), ["v0.1.0"])
        self.assertEqual(self.run_main("next"), (0, "", result["reason"] + "\n"))

    def test_the_highest_commit_wins_and_a_merge_title_is_ignored(self) -> None:
        self.release()
        git(self.repo, "checkout", "--quiet", "-b", "topic")
        self.commit("✨ feat: add")
        self.commit("🐛 fix: repair")
        git(self.repo, "checkout", "--quiet", "main")
        git(self.repo, "merge", "--quiet", "--no-ff", "-m", "💥 feat!: a title that is wrong", "topic")
        self.push()
        self.assertEqual(self.release()["version"], "0.2.0")

    def test_a_commit_cannot_put_a_runner_command_in_the_log(self) -> None:
        self.assertNotIn("##[", self.ship("🐛 fix: ##[add-mask]x")["reason"] + self.ship("🐛 ##[add-mask]y")["reason"])

    def test_ships_makes_a_docs_commit_count(self) -> None:
        self.configure(ships=["src/**"])
        self.assertEqual(self.ship("🐛 fix: adopt")["version"], "0.1.0")
        self.write("docs/src/a.md", "x")
        self.assertIsNone(self.ship("📝 docs: outside")["version"])
        self.write("src/deep/a.txt", "x")
        self.assertEqual(self.ship("📝 docs: inside")["version"], "0.1.1")

    def test_start_chooses_the_next_number(self) -> None:
        self.release()
        self.configure(start="1.5.0")
        self.assertEqual(self.ship("🔧 chore: choose 1.5.0")["version"], "1.5.0")
        self.assertEqual(self.ship("🐛 fix: x")["version"], "1.5.1")
        self.assertEqual(self.ship("✨ feat: x")["version"], "1.6.0")

    def test_a_raised_start_is_tagged_even_from_a_docs_commit(self) -> None:
        self.release()
        self.configure(start="1.5.0")
        self.assertEqual(self.ship("📝 docs: write the 1.5.0 notes")["version"], "1.5.0")
        self.assertIsNone(self.ship("📝 docs: more")["version"])

    def test_a_breaking_change(self) -> None:
        self.release()
        self.assertEqual(self.ship("💥 feat!: below 1.0.0")["version"], "0.2.0")
        self.configure(start="1.0.0")
        self.ship("🔧 chore: 1.0.0")
        with self.assertRaisesRegex(VersionError, r'published package.*"start".*2\.0\.0'):
            self.ship("💥 feat!: remove")
        self.assertNotIn("v1.1.0", self.remote_tags())
        self.configure(start="2.0.0")
        self.assertEqual(self.ship("🔧 chore: 2.0.0")["version"], "2.0.0")
        self.configure(kind="app")
        self.assertEqual(self.ship("💥 feat!: remove")["version"], "2.1.0")

    def test_a_rerun_repeats_the_release_without_a_new_tag(self) -> None:
        self.configure(dispatch=[{"workflow": "app.yml", "paths": ["app/**"]}, {"workflow": "all.yml"}])
        self.ship("🐛 fix: adopt")
        self.write("app/a", "x")
        first = self.ship("🐛 fix: app")
        self.assertEqual(first["dispatch"], ["app.yml", "all.yml"])
        again = self.release()
        self.assertEqual((again["created"], again["reason"][-6:]), (False, "v0.1.1"))
        for key in ("version", "tag", "commit", "dispatch"):
            self.assertEqual(again[key], first[key])
        self.assertEqual(self.ship("🐛 fix: elsewhere")["dispatch"], ["all.yml"])

    def test_without_push_nothing_is_tagged(self) -> None:
        result = self.release(push=False)
        self.assertEqual((result["version"], result["created"]), ("0.1.0", False))
        self.assertIn('"0.1.0"', git(self.repo, "show", f"{result['commit']}:package.json"))
        self.assertEqual(git(self.repo, "tag") + "".join(self.remote_tags()), "")

    def test_only_merged_commits_are_pushed(self) -> None:
        self.commit("🐛 fix: not merged")
        with self.assertRaisesRegex(VersionError, "not on origin/main"):
            self.release()
        self.assertEqual(self.remote_tags(), [])

    def test_a_shallow_clone_is_refused(self) -> None:
        self.commit("🐛 fix: x")
        self.push()
        git(self.scratch, "clone", "--quiet", "--depth=1", f"file://{self.scratch}/remote.git", "shallow")
        with self.assertRaisesRegex(VersionError, "shallow"):
            self.release(self.scratch / "shallow")


class TagOnlyTest(RepoCase):
    """A tool that reads its version from the tag declares no files."""

    config = {**CONFIG, "files": [], "dispatch": [{"workflow": "release.yml"}]}

    def test_the_merged_commit_is_tagged(self) -> None:
        self.assertEqual(self.run_main("check")[0], 0)
        first = self.release()
        merged = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual((first["tag"], first["commit"], first["created"]), ("v0.1.0", merged, True))
        self.assertEqual(git(self.repo, "cat-file", "-t", "v0.1.0"), "tag")
        self.assertEqual(git(self.repo, "describe"), "v0.1.0")

        again = self.release()
        self.assertEqual((again["tag"], again["created"], again["dispatch"]), ("v0.1.0", False, ["release.yml"]))
        self.assertIsNone(self.ship("📝 docs")["tag"])
        self.assertEqual(self.ship("🐛 fix")["tag"], "v0.1.1")
        self.assertEqual(self.remote_tags(), ["v0.1.0", "v0.1.1"])


class TagTest(RepoCase):
    def test_old_and_new_tags_count_and_others_do_not(self) -> None:
        git(self.repo, "tag", "v1.0.0")  # an old scheme's lightweight tag, on the branch
        self.assertEqual(self.ship("🐛 fix: x")["version"], "1.0.1")
        git(self.repo, "tag", "-a", "v1.9.0-rc.1", "-m", "a pre-release")
        git(self.repo, "checkout", "--quiet", "-b", "side")
        self.commit("🐛 fix: on another branch")
        git(self.repo, "tag", "-a", "v7.0.0", "-m", "v7.0.0")
        git(self.repo, "checkout", "--quiet", "main")
        self.assertEqual(self.ship("🐛 fix: y")["version"], "1.0.2")

    def test_a_moved_major_tag_does_not_stop_the_release(self) -> None:
        git(self.repo, "tag", "v1")
        git(self.repo, "push", "--quiet", "origin", "v1")
        other = self.clone("other")
        self.commit("🐛 fix: x")
        self.push()
        git(self.repo, "tag", "--force", "v1")
        git(self.repo, "push", "--quiet", "--force", "origin", "v1")
        git(other, "reset", "--quiet", "--hard", "HEAD")
        self.assertIn("v0.1.0", self.release()["tag"])
        self.assertIn("covered by v0.1.0", self.release(other)["reason"])

    def test_a_number_taken_elsewhere_is_reported(self) -> None:
        self.release()
        git(self.repo, "checkout", "--quiet", "-b", "side")
        self.commit("🐛 fix: on another branch")
        git(self.repo, "tag", "v0.1.1")
        git(self.repo, "checkout", "--quiet", "main")
        with self.assertRaisesRegex(VersionError, "v0.1.1 already exists on a commit outside this branch"):
            self.ship("🐛 fix: x")

    def test_an_older_commit_is_covered_by_a_newer_tag(self) -> None:
        self.release()
        old = self.commit("🐛 fix: first")
        self.ship("✨ feat: second")
        git(self.repo, "checkout", "--quiet", old)
        self.assertIn("already covered by v0.2.0", self.release()["reason"])
        self.assertEqual(self.remote_tags(), ["v0.1.0", "v0.2.0"])


class RaceTest(RepoCase):
    def setUp(self) -> None:
        super().setUp()
        self.release()
        self.commit("🐛 fix: first")
        self.push()
        self.other = self.clone("other")

    def lose_the_race(self, loser: Path, winner: Path) -> dict[str, Any]:
        """Let the winner release after the loser has chosen its number and before it pushes."""
        push_tag = version.push_tag

        def late(*args: Any) -> bool:
            version.push_tag = push_tag
            self.release(winner)
            return push_tag(*args)

        with mock.patch.object(version, "push_tag", late):
            return self.release(loser)

    def test_the_later_commit_takes_the_next_number(self) -> None:
        self.commit("🐛 fix: second", self.other)
        self.push(self.other)
        result = self.lose_the_race(loser=self.other, winner=self.repo)
        self.assertEqual((result["version"], result["created"]), ("0.1.2", True))
        self.assertEqual(self.remote_tags(), ["v0.1.0", "v0.1.1", "v0.1.2"])

    def test_the_earlier_commit_is_covered(self) -> None:
        self.commit("🐛 fix: second", self.other)
        self.push(self.other)
        result = self.lose_the_race(loser=self.repo, winner=self.other)
        self.assertIsNone(result["version"])
        self.assertIn("covered by v0.1.1", result["reason"])
        self.assertEqual(self.remote_tags(), ["v0.1.0", "v0.1.1"])

    def test_two_processes_at_once(self) -> None:
        self.commit("🐛 fix: second", self.other)
        self.push(self.other)
        command = [sys.executable, str(SCRIPT), "release", "--push"]
        runs = [subprocess.Popen(command, cwd=repo, stdout=subprocess.PIPE) for repo in (self.repo, self.other)]
        created = [json.loads(run.communicate()[0])["tag"] for run in runs]
        self.assertEqual([run.returncode for run in runs], [0, 0])
        self.assertEqual(sorted(filter(None, created)), self.remote_tags()[1:])
        newest = self.remote_tags()[-1]
        remote = self.scratch / "remote.git"
        self.assertEqual(git(remote, "rev-parse", f"{newest}^{{commit}}^"), git(remote, "rev-parse", "main"))

    def test_a_push_that_fails_for_another_reason_is_an_error(self) -> None:
        hook = self.scratch / "remote.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho no tags today >&2\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(VersionError, "cannot push v0.1.1.*no tags today"):
            self.release()


class FilesTest(RepoCase):
    config = {
        "kind": "app",
        "start": "1.2.3",
        "files": [
            {"file": "package.json", "match": r'"version": "([^"]+)"'},
            {"file": "Cargo.lock", "match": r'name = "demo"\nversion = "([^"]+)"'},
            {"file": "App.xcodeproj/project.pbxproj", "match": r"MARKETING_VERSION = ([^;]+);"},
            {"file": "build.gradle", "match": r'versionName "([^"]+)"'},
            {"file": "build.gradle", "match": r"versionCode (\d+)", "as": "android-code"},
        ],
    }
    lock = '[[package]]\nname = "demo"\nversion = "{0}"\n\n[[package]]\nname = "demo-dep"\nversion = "4.5.6"\n'
    gradle = 'versionCode {0}\r\nversionName "{1}"\r\n'

    def configure(self, **changes: Any) -> None:
        super().configure(**changes)
        self.write("Cargo.lock", self.lock.format("0.0.0"))
        self.write("App.xcodeproj/project.pbxproj", "Debug MARKETING_VERSION = 0.0.0;\nRelease MARKETING_VERSION = 0.0.0;\n")
        (self.repo / "build.gradle").write_bytes(self.gradle.format("0", "0.0.0").encode())

    def assert_stamped(self, read: Any) -> None:
        self.assertEqual(read("Cargo.lock"), self.lock.format("1.2.3"))
        self.assertEqual(read("App.xcodeproj/project.pbxproj").count("MARKETING_VERSION = 1.2.3;"), 2)
        self.assertEqual(read("build.gradle"), self.gradle.format("1002003", "1.2.3"))

    def test_the_tag_holds_the_number_everywhere(self) -> None:
        (self.repo / "package.json").chmod(0o755)
        tag = self.ship("🐛 fix: mode")["tag"]
        self.assert_stamped(
            lambda file: subprocess.check_output(["git", "show", f"{tag}:{file}"], cwd=self.repo).decode()
        )
        self.assertTrue(git(self.repo, "ls-tree", tag, "package.json").startswith("100755 "))
        self.assertEqual(self.run_main("check")[0], 0)
        git(self.repo, "checkout", "--quiet", tag)
        self.assertEqual(self.run_main("check", tag)[0], 0)
        self.assertIn("The tag and its files must agree", self.run_main("check", "v1.2.4")[2])

    def test_stamp_writes_the_working_tree(self) -> None:
        self.assertEqual(self.run_main("stamp", "1.2.3")[0], 0)
        self.assert_stamped(lambda file: (self.repo / file).read_bytes().decode())
        self.assertIn("never released", self.run_main("stamp", "0.0.0")[2])

    def test_a_hand_edited_version_is_refused(self) -> None:
        self.write("package.json", '{"version": "0.4.0"}')
        code, _, message = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("package.json says 0.4.0, not 0.0.0", message)
        self.assertIn('edit "start" in .github/version.json', message)

    def test_one_field_of_several_is_noticed(self) -> None:
        self.write("App.xcodeproj/project.pbxproj", "MARKETING_VERSION = 0.0.0;\nMARKETING_VERSION = 1.0;\n")
        self.assertIn("says 1.0, not 0.0.0", self.run_main("check")[2])

    def test_a_pattern_that_cannot_hold_a_real_number_is_found_early(self) -> None:
        for match in (r'"version": "(0\.0\.0)"', r'"version": "(\d\.\d\.\d)"'):
            with self.subTest(match):
                self.write(".github/version.json", json.dumps({**CONFIG, "files": [{"file": "package.json", "match": match}]}))
                self.assertIn("matches nothing in package.json", self.run_main("check")[2])

    def test_the_same_file_under_two_spellings_keeps_both_changes(self) -> None:
        first, second = self.config["files"][3:]
        self.configure(files=[first, {**second, "file": "./build.gradle"}])
        self.assertEqual(self.run_main("stamp", "1.2.3")[0], 0)
        self.assertEqual((self.repo / "build.gradle").read_bytes().decode(), self.gradle.format("1002003", "1.2.3"))

    def test_a_missing_file_or_match_is_an_error(self) -> None:
        self.write("package.json", "{}")
        self.assertIn("matches nothing in package.json", self.run_main("check")[2])
        (self.repo / "package.json").unlink()
        self.assertIn("cannot read package.json", self.run_main("check")[2])
        with self.assertRaisesRegex(VersionError, "package.json is not a file"):
            self.ship("🐛 fix: x")


if __name__ == "__main__":
    unittest.main()
