"""Unit tests for asc_submit. Stdlib only, no network.

Run: python3 -m unittest discover -s scripts -p 'test_*.py'
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import asc_submit

DOC = """# Listing

| Field | Value | Notes |
| --- | --- | --- |
| Subtitle | `Do things` | 9 / 30 |

- **Keywords (short):** `a,b` *(3 chars)*

## Description

First line wraps
onto a second.

- **Bold.** Point one
  continues.
- Point [two](https://example.com)

### Nested

Still included.

## Notes

> Quoted `code`
> text.
>
> 1. Step one
> 2. Step two

## Fenced

```
# kept
**as is**
```

## iOS

| Name | Phone app |

## tvOS

| Name | TV app |
"""


def builds_resp(*builds: tuple[str, str, str, str]) -> dict:
    """Build a fake /builds?include=preReleaseVersion response.

    Each build is (build_id, build_number, marketing_version, uploaded_date).
    """
    data = []
    included = {}
    for build_id, number, marketing, uploaded in builds:
        prv_id = f"prv-{marketing}"
        included[prv_id] = {"type": "preReleaseVersions", "id": prv_id, "attributes": {"version": marketing}}
        data.append(
            {
                "type": "builds",
                "id": build_id,
                "attributes": {"version": number, "uploadedDate": uploaded},
                "relationships": {"preReleaseVersion": {"data": {"type": "preReleaseVersions", "id": prv_id}}},
            }
        )
    return {"data": data, "included": list(included.values())}


class SelectBuildForVersionTest(unittest.TestCase):
    def test_picks_newest_build_at_target_even_when_newer_marketing_version_exists(self) -> None:
        resp = builds_resp(
            ("old", "211", "1.5.20", "2026-12-01T00:00:00Z"),
            ("target-low", "3", "1.5.21", "2026-12-02T00:00:00Z"),
            ("target-high", "12", "1.5.21", "2026-12-03T00:00:00Z"),
            ("newer", "1", "1.5.22", "2026-12-04T00:00:00Z"),
        )
        build, version = asc_submit.select_build_for_version(resp, "1.5.21")
        self.assertEqual(build["id"], "target-high")
        self.assertEqual(version, "1.5.21")

    def test_returns_none_instead_of_falling_back_to_older_build(self) -> None:
        resp = builds_resp(
            ("old-a", "40", "1.0.2", "2026-11-01T00:00:00Z"),
            ("old-b", "41", "1.5.20", "2026-12-01T00:00:00Z"),
        )
        self.assertIsNone(asc_submit.select_build_for_version(resp, "1.5.21"))

    def test_returns_none_for_empty_response(self) -> None:
        self.assertIsNone(asc_submit.select_build_for_version({"data": [], "included": []}, "1.5.21"))

    def test_ignores_builds_without_pre_release_version(self) -> None:
        resp = builds_resp(("ok", "2", "1.5.21", "2026-12-02T00:00:00Z"))
        resp["data"].append({"type": "builds", "id": "orphan", "attributes": {"version": "99"}, "relationships": {}})
        build, _ = asc_submit.select_build_for_version(resp, "1.5.21")
        self.assertEqual(build["id"], "ok")


class VersionStringDriftTest(unittest.TestCase):
    @staticmethod
    def version(platform: str, version_string: str) -> dict:
        return {"attributes": {"platform": platform, "versionString": version_string}}

    def test_reports_drift_between_latest_versions(self) -> None:
        versions = [
            self.version("IOS", "1.0.33"),
            self.version("IOS", "1.0.34"),
            self.version("MAC_OS", "1.0.2"),
        ]
        self.assertEqual(asc_submit.version_string_drift(versions), {"IOS": "1.0.34", "MAC_OS": "1.0.2"})

    def test_no_drift_when_latest_versions_match(self) -> None:
        versions = [
            self.version("IOS", "1.0.34"),
            self.version("IOS", "1.5.21"),
            self.version("MAC_OS", "1.5.21"),
        ]
        self.assertIsNone(asc_submit.version_string_drift(versions))


class DocTest(unittest.TestCase):
    def test_section_becomes_plain_text_and_keeps_subsections(self) -> None:
        self.assertEqual(
            asc_submit.doc_section(DOC, "description"),
            "First line wraps onto a second.\n\n• Bold. Point one continues.\n• Point two\n\nNested\n\nStill included.",
        )

    def test_blockquote_with_numbered_list(self) -> None:
        self.assertEqual(asc_submit.doc_section(DOC, "Notes"), "Quoted code text.\n\n1. Step one\n2. Step two")

    def test_fenced_section_is_verbatim(self) -> None:
        self.assertEqual(asc_submit.doc_section(DOC, "Fenced"), "# kept\n**as is**")

    def test_fence_next_to_other_text_is_an_error(self) -> None:
        for doc in ("# A\n```\nx\n```\nInternal note.", "# A\nNote:\n```\nx\n```", "# A\n```\nx\n```\n```\ny\n```"):
            with self.subTest(doc), self.assertRaisesRegex(asc_submit.ConfigError, "nothing else"):
                asc_submit.doc_section(doc, "A")

    def test_field_from_table_and_bold_line(self) -> None:
        self.assertEqual(asc_submit.doc_field(DOC, "Subtitle"), "Do things")
        self.assertEqual(asc_submit.doc_field(DOC, "Keywords (short)"), "a,b")

    def test_conflicting_fields_need_within(self) -> None:
        with self.assertRaisesRegex(asc_submit.ConfigError, "within"):
            asc_submit.doc_field(DOC, "Name")
        self.assertEqual(asc_submit.doc_field(asc_submit.raw_section(DOC, "tvOS"), "Name"), "TV app")

    def test_repeated_heading_and_missing_names_are_errors(self) -> None:
        with self.assertRaisesRegex(asc_submit.ConfigError, "2 times"):
            asc_submit.raw_section("# A\nx\n# A\ny", "A")
        with self.assertRaisesRegex(asc_submit.ConfigError, "not found"):
            asc_submit.doc_section(DOC, "Nope")
        with self.assertRaisesRegex(asc_submit.ConfigError, "not found"):
            asc_submit.doc_field(DOC, "Nope")

    def test_field_with_several_code_spans_is_an_error(self) -> None:
        with self.assertRaisesRegex(asc_submit.ConfigError, "several code spans"):
            asc_submit.doc_field("| URLs | `a` and `b` |", "URLs")


class TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for _, name in asc_submit.CONTACT_FIELDS.values():
            os.environ.pop(name, None)

    def write(self, name: str, text: str) -> str:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return name

    def load(self, raw: dict, **overrides: str) -> asc_submit.Config:
        self.write("config.json", json.dumps(raw))
        return asc_submit.load_config(self.root / "config.json", self.root, **overrides)


class VersionTest(TempDirTest):
    def version(self, name: str, text: str, pattern: str | None = None) -> str:
        self.write(name, text)
        return asc_submit.read_marketing_version(self.root, {"file": name, **({"pattern": pattern} if pattern else {})})

    def test_formats(self) -> None:
        self.assertEqual(self.version("package.json", '{"version": "1.2.3"}'), "1.2.3")
        self.assertEqual(self.version("project.yml", 'settings:\n  MARKETING_VERSION: "1.4.0" # x\n'), "1.4.0")
        self.assertEqual(self.version("a.pbxproj", "\t\tMARKETING_VERSION = 0.1.0;\n\t\tMARKETING_VERSION = 0.1.0;\n"), "0.1.0")
        self.assertEqual(self.version("a.xcconfig", "MARKETING_VERSION = 2.0\n"), "2.0")
        plist = "<plist><dict><key>CFBundleShortVersionString</key><string>3.1</string></dict></plist>"
        self.assertEqual(self.version("Info.plist", plist), "3.1")

    def test_short_version_string_reference_is_skipped(self) -> None:
        text = "  CFBundleShortVersionString: $(MARKETING_VERSION)\n  MARKETING_VERSION: 1.0.0\n"
        self.assertEqual(self.version("project.yml", text), "1.0.0")

    def test_differing_versions_need_a_pattern(self) -> None:
        text = "APP: 1.0.0\nMARKETING_VERSION: 1.0.0\nMARKETING_VERSION: 2.0.0\n"
        with self.assertRaisesRegex(asc_submit.ConfigError, "several versions"):
            self.version("project.yml", text)
        self.assertEqual(self.version("project.yml", text, r"^APP: (\S+)"), "1.0.0")

    def test_missing_or_malformed_version(self) -> None:
        for name, text in (("package.json", "{}"), ("a.yml", "x: 1"), ("package.json", '{"version": "1.0-beta"}')):
            with self.assertRaises(asc_submit.ConfigError):
                self.version(name, text)


BASE = {"bundle_id": "com.example.app", "version": "package.json"}


class ConfigTest(TempDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.write("package.json", '{"version": "1.0.0"}')
        self.write("doc.md", DOC)

    def test_minimal_config_sets_nothing_in_app_store_connect(self) -> None:
        config = self.load(BASE)
        self.assertEqual(list(config.platforms), ["ios"])
        self.assertEqual(
            (config.metadata, config.age_rating, config.content_rights, config.free_pricing), ({}, {}, None, False)
        )
        self.assertEqual((config.uses_non_exempt_encryption, config.review_contact), (None, {}))

    def test_doc_references_and_platform_overrides(self) -> None:
        config = self.load(
            {
                **BASE,
                "metadata_doc": "doc.md",
                "metadata": {"subtitle": {"field": "Subtitle"}, "keywords": "x"},
                "platforms": {"tvos": {"metadata": {"keywords": {"field": "Name", "within": "tvOS"}}}, "ios": {}},
            }
        )
        self.assertEqual(config.metadata["subtitle"], "Do things")
        self.assertEqual(config.platforms["ios"].metadata["keywords"], "x")
        self.assertEqual(config.platforms["tvos"].metadata["keywords"], "TV app")

    def test_rejects_bad_configs(self) -> None:
        bad = {
            "unknown key": {"bundel_id": "x"},
            "limit is 30": {"metadata": {"subtitle": "x" * 31}},
            "app-level": {"platforms": {"ios": {"metadata": {"subtitle": "x"}}}},
            "metadata_doc is not set": {"metadata": {"keywords": {"field": "Keywords"}}},
            "exactly one": {"metadata": {"keywords": {"within": "x"}}},
            "is empty": {"metadata": {"keywords": " "}},
            "platforms has unknown": {"platforms": {"watchos": {}}},
            "true or false": {"free_pricing": "yes"},
            "content_rights must": {"content_rights": "NO"},
            "preset must": {"age_rating": {"preset": "17+"}},
        }
        for message, extra in bad.items():
            with self.subTest(message), self.assertRaisesRegex(asc_submit.ConfigError, message):
                self.load({**BASE, **extra})

    def test_requires_bundle_id(self) -> None:
        with self.assertRaisesRegex(asc_submit.ConfigError, "bundle_id"):
            self.load({"version": "package.json"})
        self.assertEqual(self.load({}, bundle_id="com.x", version="9.0").platforms["ios"].version, "9.0")

    def test_age_rating_answers_extend_the_preset(self) -> None:
        answers = self.load(
            {**BASE, "age_rating": {"preset": "4+", "answers": {"unrestrictedWebAccess": True}}}
        ).age_rating
        self.assertIs(answers["unrestrictedWebAccess"], True)
        self.assertEqual(answers["contests"], "NONE")

    def test_review_contact_environment_wins(self) -> None:
        os.environ["ASC_REVIEW_PHONE"] = "+1"
        review = {"contact": {"email": "a@example.com", "phone": "0"}, "demo_account_required": False}
        self.assertEqual(
            self.load({**BASE, "review": review}).review_contact,
            {"contactEmail": "a@example.com", "contactPhone": "+1", "demoAccountRequired": False},
        )

    def test_select_platforms(self) -> None:
        config = self.load({**BASE, "platforms": {"macos": {}, "tvos": {}, "ios": {}}})
        for requested, expected in {
            "ios": ["ios"],
            "both": ["ios", "macos"],
            "tvos, ios": ["tvos", "ios"],
            "all": ["ios", "macos", "tvos"],
        }.items():
            self.assertEqual([p.key for p in asc_submit.select_platforms(config, requested)], expected)
        for requested in ("", "both"):
            with self.assertRaises(asc_submit.ConfigError):
                asc_submit.select_platforms(self.load(BASE), requested)

    def test_screenshot_targets(self) -> None:
        self.write("docs/app-store/screenshots/iphone-6-9/1.png", "x")
        found = self.load(BASE).platforms["ios"]
        self.assertEqual([t for t, _ in asc_submit.screenshot_files(found)], ["APP_IPHONE_67"])
        missing = self.load({**BASE, "platforms": {"ios": {"screenshots": {"nope": "APP_IPHONE_67"}}}})
        with self.assertRaisesRegex(asc_submit.ConfigError, "no PNG"):
            asc_submit.screenshot_files(missing.platforms["ios"])
        with self.assertRaisesRegex(asc_submit.ConfigError, "no screenshot folders"):
            asc_submit.screenshot_files(self.load({**BASE, "platforms": {"macos": {}}}).platforms["macos"])

    def test_validate_needs_no_credentials(self) -> None:
        self.write("config.json", json.dumps({**BASE, "metadata": {"keywords": "a,b"}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asc_submit.main(["--config", str(self.root / "config.json"), "--root", str(self.root), "--validate"])
        self.assertEqual(code, 0)
        self.assertIn("com.example.app 1.0.0", out.getvalue())
        self.assertIn("age_rating", out.getvalue())

    def test_the_placeholder_version_is_refused_before_anything_is_written(self) -> None:
        self.write("package.json", '{"version": "0.0.0"}')
        self.load(BASE)
        base = ["--config", str(self.root / "config.json"), "--root", str(self.root)]
        credentials = {"APP_STORE_CONNECT_API_KEY_ID": "k", "APP_STORE_CONNECT_ISSUER_ID": "i", "ASC_KEY_PATH": os.devnull}
        for flags, code, runs in (
            ([], 2, 0),
            (["--submit"], 2, 0),
            (["--status-only"], 0, 1),
            (["--validate"], 0, 0),
            (["--version", "1.2.3"], 0, 1),
        ):
            with (
                self.subTest(flags),
                mock.patch.dict(os.environ, credentials),
                mock.patch.object(asc_submit, "run", return_value=0) as run,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(asc_submit.main([*base, *flags]), code)
                self.assertEqual(run.call_count, runs)
                self.assertEqual("on a version tag" in err.getvalue(), code == 2)

    def test_config_error_exit_code(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = asc_submit.main(["--config", str(self.root / "missing.json"), "--validate"])
        self.assertEqual(code, 2)
        self.assertIn("Config error", err.getvalue())


class FakeClient:
    """Answers GETs from a {path prefix: data} table and records every write."""

    def __init__(self, gets: dict[str, object]) -> None:
        self.gets = gets
        self.writes: list[tuple[str, str, dict]] = []

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        if method == "GET":
            for prefix in sorted(self.gets, key=len, reverse=True):
                if path.startswith(prefix):
                    value = self.gets[prefix]
                    return value if isinstance(value, dict) and "data" in value else {"data": value}
            raise asc_submit.ASCHttpError(404, method, path, "not found")
        self.writes.append((method, path, body or {}))
        return {"data": {"id": f"new-{len(self.writes)}", "attributes": {}}}

    def attributes(self, path: str) -> dict:
        return next(b["data"]["attributes"] for _, p, b in self.writes if p == path)

    def paths(self) -> list[str]:
        return [p for _, p, _ in self.writes]


def version(version_id: str, state: str, number: str = "1.0.0") -> dict:
    return {"id": version_id, "attributes": {"appStoreState": state, "versionString": number, "platform": "IOS"}}


def localization(loc_id: str, locale: str = "en-US") -> dict:
    return {"id": loc_id, "attributes": {"locale": locale}}


class RunTest(unittest.TestCase):
    def client(self, *versions: dict, build_version: str = "1.0.0", **extra: object) -> FakeClient:
        gets = {
            "/apps?": [
                {"id": "other", "attributes": {"bundleId": "com.example.app.beta"}},
                {"id": "app", "attributes": {"bundleId": "com.example.app"}},
            ],
            "/apps/app/appStoreVersions": list(versions),
            "/builds?": builds_resp(("b1", "7", build_version, "2026-12-01T00:00:00Z")),
            "/appStoreVersions/v1/appStoreVersionLocalizations": [localization("loc")],
            "/apps/app/reviewSubmissions": [],
        }
        return FakeClient({**gets, **extra})

    def run_app(self, client: FakeClient, metadata: dict | None = None, *flags: str, **config: object) -> int:
        platform = asc_submit.PlatformConfig("ios", "com.example.app", "1.0.0", metadata or {}, [])
        full = asc_submit.Config(platforms={"ios": platform}, metadata=metadata or {}, **config)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return asc_submit.run(client, full, [platform], asc_submit.parse_args(list(flags)))

    def test_unset_settings_are_never_written(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION"))
        self.assertEqual(self.run_app(client), 0)
        self.assertEqual(client.paths(), ["/appStoreVersions/v1/relationships/build"])

    def test_status_only_writes_nothing(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION"), **{"/apps/app/betaGroups": []})
        self.assertEqual(self.run_app(client, {"keywords": "x"}, "--status-only", "--submit", free_pricing=True), 0)
        self.assertEqual(client.writes, [])

    def test_unknown_app_fails(self) -> None:
        client = self.client()
        client.gets["/apps?"] = client.gets["/apps?"][:1]
        self.assertEqual(self.run_app(client), 1)
        self.assertEqual(client.writes, [])

    def test_no_build_at_target_version_changes_nothing(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION"), build_version="0.9.0")
        self.assertEqual(self.run_app(client, {"keywords": "x"}, "--submit"), 1)
        self.assertEqual(client.writes, [])

    def test_version_in_review_is_left_alone(self) -> None:
        client = self.client(version("v1", "IN_REVIEW"))
        self.assertEqual(self.run_app(client, {"keywords": "x"}, "--submit"), 0)
        self.assertEqual(client.writes, [])

    def test_first_release_omits_whats_new(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION", "0.9.0"))
        self.run_app(client, {"keywords": "x", "whats_new": "New", "copyright": "2026 X"})
        self.assertEqual(client.attributes("/appStoreVersionLocalizations/loc"), {"keywords": "x"})
        self.assertEqual(
            client.attributes("/appStoreVersions/v1"), {"versionString": "1.0.0", "copyright": "2026 X"}
        )

    def test_update_sends_whats_new_and_requires_it_to_submit(self) -> None:
        versions = (version("v1", "PREPARE_FOR_SUBMISSION"), version("v0", "READY_FOR_SALE", "0.9.0"))
        client = self.client(*versions)
        self.assertEqual(self.run_app(client, {"whats_new": "New"}, "--submit"), 0)
        self.assertEqual(client.attributes("/appStoreVersionLocalizations/loc"), {"whatsNew": "New"})
        client = self.client(*versions)
        self.assertEqual(self.run_app(client, {}, "--submit"), 1)
        self.assertEqual(client.writes, [])

    def test_other_language_is_never_overwritten(self) -> None:
        client = self.client(
            version("v1", "PREPARE_FOR_SUBMISSION"),
            **{"/appStoreVersions/v1/appStoreVersionLocalizations": [localization("de", "de-DE")]},
        )
        with self.assertRaisesRegex(RuntimeError, "available: de-DE"):
            self.run_app(client, {"keywords": "x"})
        self.assertEqual(client.writes, [])

    def test_submit_cancels_only_unsent_submissions(self) -> None:
        submissions = [
            {"id": "stale", "attributes": {"state": "UNRESOLVED_ISSUES"}},
            {"id": "done", "attributes": {"state": "COMPLETE"}},
        ]
        client = self.client(
            version("v1", "PREPARE_FOR_SUBMISSION"), **{"/apps/app/reviewSubmissions": submissions}
        )
        self.assertEqual(self.run_app(client, {}, "--submit"), 0)
        self.assertEqual(client.attributes("/reviewSubmissions/stale"), {"canceled": True})
        self.assertNotIn("/reviewSubmissions/done", client.paths())
        self.assertEqual(client.writes[-1][2]["data"]["attributes"], {"submitted": True})

    def test_submit_waits_for_canceling_submission_to_complete(self) -> None:
        submissions = [
            {"id": "stale", "attributes": {"state": "UNRESOLVED_ISSUES"}},
            {"id": "in-progress", "attributes": {"state": "CANCELING"}},
        ]
        client = self.client(
            version("v1", "PREPARE_FOR_SUBMISSION"), **{"/apps/app/reviewSubmissions": submissions}
        )
        poll_states = iter(["CANCELING", "COMPLETE", "COMPLETE"])
        orig_request = client.request

        def request(method: str, path: str, body: dict | None = None) -> dict:
            if method == "PATCH" and path == "/reviewSubmissions/stale":
                orig_request(method, path, body)
                return {"data": {"id": "stale", "attributes": {"state": "CANCELING"}}}
            if method == "GET" and path in ("/reviewSubmissions/stale", "/reviewSubmissions/in-progress"):
                return {"data": {"id": path.rsplit("/", 1)[-1], "attributes": {"state": next(poll_states)}}}
            return orig_request(method, path, body)

        client.request = request  # type: ignore[method-assign]
        with mock.patch.object(asc_submit.time, "sleep"):
            self.assertEqual(self.run_app(client, {}, "--submit"), 0)
        self.assertEqual(client.attributes("/reviewSubmissions/stale"), {"canceled": True})
        self.assertEqual(client.writes[-1][2]["data"]["attributes"], {"submitted": True})

    def test_submit_retries_item_conflict_and_cleans_up_on_permanent_failure(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION"))
        orig_request = client.request
        attempts = 0

        def transient_conflict(method: str, path: str, body: dict | None = None) -> dict:
            nonlocal attempts
            if method == "POST" and path == "/reviewSubmissionItems":
                attempts += 1
                if attempts == 1:
                    raise asc_submit.ASCHttpError(409, method, path, "ITEM_PART_OF_ANOTHER_SUBMISSION")
            return orig_request(method, path, body)

        client.request = transient_conflict  # type: ignore[method-assign]
        with mock.patch.object(asc_submit.time, "sleep"):
            self.assertEqual(self.run_app(client, {}, "--submit"), 0)
        self.assertEqual(attempts, 2)

        client2 = self.client(version("v1", "PREPARE_FOR_SUBMISSION"))
        orig_request2 = client2.request

        def permanent_conflict(method: str, path: str, body: dict | None = None) -> dict:
            if method == "POST" and path == "/reviewSubmissionItems":
                raise asc_submit.ASCHttpError(409, method, path, "ITEM_PART_OF_ANOTHER_SUBMISSION")
            return orig_request2(method, path, body)

        client2.request = permanent_conflict  # type: ignore[method-assign]
        with mock.patch.object(asc_submit.time, "sleep"), self.assertRaises(asc_submit.ASCHttpError):
            self.run_app(client2, {}, "--submit")
        self.assertEqual(client2.writes[-1], ("PATCH", "/reviewSubmissions/new-2", {"data": {"type": "reviewSubmissions", "id": "new-2", "attributes": {"canceled": True}}}))

    def test_without_submit_flag_nothing_is_submitted(self) -> None:
        client = self.client(version("v1", "PREPARE_FOR_SUBMISSION"))
        self.run_app(client, {"keywords": "x"})
        self.assertFalse([p for p in client.paths() if "reviewSubmission" in p])

    def test_app_level_settings(self) -> None:
        client = self.client(
            version("v1", "PREPARE_FOR_SUBMISSION"),
            **{
                "/apps/app/appInfos": [{"id": "info", "attributes": {"appStoreState": "PREPARE_FOR_SUBMISSION"}}],
                "/appInfos/info/appInfoLocalizations": [localization("iloc")],
                "/appInfos/info/ageRatingDeclaration": {"data": {"id": "age", "attributes": {}}},
            },
        )
        self.run_app(
            client,
            {"subtitle": "Sub", "review_notes": "Hi"},
            primary_category="PRODUCTIVITY",
            content_rights="DOES_NOT_USE_THIRD_PARTY_CONTENT",
            age_rating={"gambling": False},
            uses_non_exempt_encryption=False,
        )
        self.assertEqual(client.attributes("/appInfoLocalizations/iloc"), {"subtitle": "Sub"})
        self.assertEqual(client.attributes("/ageRatingDeclarations/age"), {"gambling": False})
        self.assertEqual(client.attributes("/builds/b1"), {"usesNonExemptEncryption": False})
        self.assertEqual(client.attributes("/appStoreReviewDetails"), {"notes": "Hi"})
        self.assertIn("/apps/app", client.paths())

    def test_state_error_fails_fast_without_retrying(self) -> None:
        self.assertTrue(asc_submit.is_state_error('{"errors":[{"code":"STATE_ERROR.ENTITY_STATE_INVALID"}]}'))
        self.assertFalse(asc_submit.is_transient_http_status(409))
        self.assertTrue(asc_submit.is_transient_http_status(503))


if __name__ == "__main__":
    unittest.main()
