# Reusable GitHub Actions Workflows & Org Defaults

Shared `workflow_call` templates and default community-health files for `andrew-bierman` repositories. Contains no secrets or account-specific values.

## Reusable Workflow Catalog

| Workflow | Caller `uses:` reference | Purpose | Key inputs |
| --- | --- | --- | --- |
| [`reusable-python-unittest.yml`](#reusable-python-unittestyml) | `uses: andrew-bierman/.github/.github/workflows/reusable-python-unittest.yml@main` | Run Python `unittest` discovery | `python-version`, `working-directory`, `test-dir`, `pattern` |
| [`reusable-shellcheck.yml`](#reusable-shellcheckyml) | `uses: andrew-bierman/.github/.github/workflows/reusable-shellcheck.yml@main` | Lint shell scripts with ShellCheck | `paths`, `severity`, `exclude`, `shell` |
| [`reusable-gitmoji-pr-title.yml`](#reusable-gitmoji-pr-titleyml) | `uses: andrew-bierman/.github/.github/workflows/reusable-gitmoji-pr-title.yml@main` | Enforce a leading Gitmoji on PR titles | `allow-shortcodes`, `allow-revert`, `extra-gitmojis`, `ignore-authors` |
| [`reusable-actionlint.yml`](#reusable-actionlintyml) | `uses: andrew-bierman/.github/.github/workflows/reusable-actionlint.yml@main` | Lint GitHub Actions workflows with `actionlint` | `version`, `working-directory`, `config-file`, `ignore` |
| [`version.yml`](#versionyml) | `uses: andrew-bierman/.github/.github/workflows/version.yml@main` | Semver tagging from merged commits | `wait_for` |
| [`apple-testflight.yml`](#apple-testflightyml) | `uses: andrew-bierman/.github/.github/workflows/apple-testflight.yml@main` | Archive and upload Apple builds to TestFlight | `platform`, `project`/`workspace`, `scheme`, `export_options_plist`, `team_id` |
| [`asc-submit.yml`](#asc-submityml) | `uses: andrew-bierman/.github/.github/workflows/asc-submit.yml@main` | Sync App Store Connect metadata/screenshots and submit | `platforms`, `status_only`, `upload_screenshots`, `submit_for_review` |

## `reusable-python-unittest.yml`

Runs `python3 -m unittest discover` with pinned actions and least-privilege `contents: read` permissions.

```yaml
jobs:
  python-tests:
    uses: andrew-bierman/.github/.github/workflows/reusable-python-unittest.yml@main
    with:
      python-version: "3.13"
      working-directory: "."
      test-dir: tests
      pattern: "test_*.py"
```

| Input | Type | Default | Description |
| --- | --- | --- | --- |
| `python-version` | string | `"3.13"` | Python version installed by `actions/setup-python`. |
| `working-directory` | string | `"."` | Directory relative to repo root where dependencies and tests run. |
| `test-dir` | string | `"tests"` | Start directory passed to `unittest discover -s`. |
| `pattern` | string | `"test*.py"` | Filename glob passed to `unittest discover -p`. |
| `top-level-dir` | string | `""` | Optional top-level directory passed to `unittest discover -t`. |
| `requirements-file` | string | `""` | Optional pip requirements file installed into an isolated venv before running tests. |
| `extra-packages` | string | `""` | Optional space-separated pip specs installed into an isolated venv. |
| `verbose` | boolean | `true` | Pass `-v` to `unittest discover`. |
| `runner` | string | `"ubuntu-latest"` | Runner label. |
| `timeout-minutes` | number | `15` | Job timeout in minutes. |

## `reusable-shellcheck.yml`

Discovers shell scripts (`*.sh`, `*.bash`, `*.ksh`, `*.dash`, plus extensionless files with a POSIX/`bash`/`dash`/`ksh`/`ash` shebang) and lints them with ShellCheck.

```yaml
jobs:
  shellcheck:
    uses: andrew-bierman/.github/.github/workflows/reusable-shellcheck.yml@main
    with:
      paths: "scripts bin"
      severity: warning
```

| Input | Type | Default | Description |
| --- | --- | --- | --- |
| `paths` | string | `"."` | Space-separated files or directories to scan. |
| `severity` | string | `"warning"` | Minimum severity (`error`, `warning`, `info`, or `style`). |
| `exclude` | string | `""` | Optional comma-separated ShellCheck codes to exclude (e.g. `SC1091,SC2034`). |
| `shell` | string | `""` | Optional dialect override (`sh`, `bash`, `dash`, or `ksh`). |
| `format` | string | `"gcc"` | Output format (`gcc`, `tty`, `checkstyle`, `diff`, `json`, `json1`, `quiet`). |
| `external-sources` | boolean | `true` | Pass `-x` so ShellCheck follows sourced files. |
| `ignore-paths` | string | `".git node_modules .venv venv dist build"` | Space-separated directory names skipped during recursive search. |
| `fail-on-empty` | boolean | `false` | Fail when no shell scripts are found under `paths`. |
| `runner` | string | `"ubuntu-latest"` | Runner label. |
| `timeout-minutes` | number | `10` | Job timeout in minutes. |

## `reusable-gitmoji-pr-title.yml`

Validates that pull request titles begin with a recognized Gitmoji followed by a space and subject (powered by [`scripts/check_gitmoji_title.py`](scripts/check_gitmoji_title.py)). Include `edited` in the caller's `pull_request` trigger types so renaming a PR re-runs the check.

```yaml
on:
  pull_request:
    types: [opened, edited, reopened, synchronize]

jobs:
  pr-title:
    uses: andrew-bierman/.github/.github/workflows/reusable-gitmoji-pr-title.yml@main
    with:
      allow-shortcodes: true
      ignore-authors: "dependabot[bot],renovate[bot]"
```

| Input | Type | Default | Description |
| --- | --- | --- | --- |
| `allow-shortcodes` | boolean | `true` | Accept `:shortcode:` Gitmoji prefixes in addition to Unicode emoji. |
| `allow-revert` | boolean | `true` | Accept GitHub `Revert "..."` PR titles. |
| `extra-gitmojis` | string | `""` | Optional comma- or whitespace-separated extra allowed Unicode emoji or `:shortcodes:`. |
| `ignore-authors` | string | `"dependabot[bot],renovate[bot]"` | Author logins exempt from the title check. |
| `title` | string | `""` | Optional explicit title override (defaults to `github.event.pull_request.title`). |
| `runner` | string | `"ubuntu-latest"` | Runner label. |

Check a title locally:

```sh
python3 scripts/check_gitmoji_title.py "✨ Add reusable workflows"
python3 scripts/check_gitmoji_title.py --list
```

## `reusable-actionlint.yml`

Downloads a SHA-256 verified [`rhysd/actionlint`](https://github.com/rhysd/actionlint) release binary (or uses a matching pre-installed binary) and lints `.github/workflows`.

```yaml
jobs:
  actionlint:
    uses: andrew-bierman/.github/.github/workflows/reusable-actionlint.yml@main
    with:
      version: "1.7.12"
```

| Input | Type | Default | Description |
| --- | --- | --- | --- |
| `version` | string | `"1.7.12"` | `actionlint` release version without leading `v`. |
| `working-directory` | string | `"."` | Directory containing `.github/workflows`. |
| `config-file` | string | `""` | Optional path to an `actionlint` config file (defaults to `.github/actionlint.yaml` if present). |
| `ignore` | string | `""` | Optional newline-separated regular expressions passed to `actionlint -ignore`. |
| `shellcheck` | boolean | `true` | Enable ShellCheck integration inside `actionlint`. |
| `pyflakes` | boolean | `false` | Enable `pyflakes` integration inside `actionlint`. |
| `runner` | string | `"ubuntu-latest"` | Runner label. |
| `timeout-minutes` | number | `10` | Job timeout in minutes. |

## Org Community-Health Defaults

GitHub automatically applies these default files to `andrew-bierman` repositories that do not define their own local overrides:

- [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md) — standard PR description and verification checklist.
- [`.github/ISSUE_TEMPLATE/`](.github/ISSUE_TEMPLATE/) — YAML issue forms for bug reports (`bug_report.yml`), feature requests (`feature_request.yml`), and chooser config (`config.yml`).
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Gitmoji + imperative commit/PR conventions and contribution workflow.
- [`SECURITY.md`](SECURITY.md) — private vulnerability reporting policy.

## `apple-testflight.yml`

Archives unsigned (iOS/tvOS) or ad-hoc (macOS) and exports/uploads using an App Store Connect API key (`secrets: APP_STORE_CONNECT_API_KEY_ID`, `APP_STORE_CONNECT_ISSUER_ID`, `APP_STORE_CONNECT_API_KEY_BASE64`).

```yaml
jobs:
  upload:
    uses: andrew-bierman/.github/.github/workflows/apple-testflight.yml@main
    with:
      platform: macos # ios | tvos | macos
      project: MyApp.xcodeproj
      scheme: MyApp
      export_options_plist: App/ExportOptions-AppStore.plist
      team_id: YOUR_TEAM_ID
      xcode_version: latest-27 # optional: unset (highest numeric Xcode*.app), 'latest-27', or exact version
      min_ios_sdk: "27.2" # optional: fail fast if active iphoneos SDK is below this version
    secrets: inherit
```

iOS/tvOS archives are unsigned, so export only grants the entitlements already in the archive's signatures. An app with entitlements such as App Groups must ad-hoc sign them in `post_archive_cmd` (nested bundles first):

```yaml
      post_archive_cmd: |
        APP="$ARCHIVE_PATH/Products/Applications/MyApp.app"
        codesign --force --sign - --entitlements Widget/Widget.entitlements "$APP/PlugIns/MyWidget.appex"
        codesign --force --sign - --entitlements App/App.entitlements "$APP"
```

## `asc-submit.yml`

Updates App Store Connect metadata, screenshots and the attached build, and optionally submits for App Review. It uses the same three secrets as above. The review contact can come from the optional secrets `ASC_REVIEW_FIRST_NAME`, `ASC_REVIEW_LAST_NAME`, `ASC_REVIEW_EMAIL` and `ASC_REVIEW_PHONE`.

```yaml
jobs:
  asc-submit:
    uses: andrew-bierman/.github/.github/workflows/asc-submit.yml@main
    with:
      platforms: ios # ios | macos | tvos | a comma list | both (ios,macos) | all
      status_only: true # print App Store Connect state, change nothing
      upload_screenshots: false
      submit_for_review: false
      config_path: .github/asc-submit.json
    secrets: inherit
```

The app's config is JSON. **Anything it leaves out is never written**, so App Store Connect keeps its value.

```json
{
  "bundle_id": "com.example.app",
  "version": "project.yml",
  "metadata_doc": "docs/app-store-listing.md",
  "metadata": {
    "subtitle": { "field": "Subtitle" },
    "description": { "section": "Description" },
    "support_url": "https://example.com/support"
  },
  "primary_category": "PRODUCTIVITY",
  "platforms": {
    "ios": { "screenshots": { "iphone-6-9": "APP_IPHONE_67" } },
    "macos": {}
  }
}
```

| Key | Meaning |
| --- | --- |
| `bundle_id`, `version` | Required, here or per platform. `version` is a path (`package.json`, `*.plist`, `project.yml`, `*.pbxproj`, `*.xcconfig`) or `{"file", "pattern"}` with a one-group regex. A `VALID` build of that version must exist. `0.0.0` is refused unless `status_only` is set: with [`version.yml`](#versionyml), start the submit on a tag (`gh workflow run asc-submit.yml --ref vX.Y.Z`). |
| `platforms` | `ios`, `macos`, `tvos`; default `ios` only. Each may set `bundle_id`, `version`, `metadata` and `screenshots` (folder to display type). |
| `screenshots_dir` | Default `docs/app-store/screenshots`. Without a `screenshots` map, the folders `iphone-6-9`, `ipad-13`, `macos` and `tvos` are used if present. |
| `metadata` | `subtitle`, `privacy_url` (both app-level), `promotional_text`, `keywords`, `description`, `marketing_url`, `support_url`, `whats_new`, `copyright`, `review_notes`. |
| `locale` | Default `en-US`. |
| `primary_category`, `secondary_category` | App Store Connect category IDs. |
| `content_rights` | `DOES_NOT_USE_THIRD_PARTY_CONTENT` or `USES_THIRD_PARTY_CONTENT`. |
| `free_pricing` | `true` sets a $0 price if the app has no price yet. |
| `age_rating` | `{"preset": "4+", "answers": {...}}`; `answers` are `ageRatingDeclarations` attributes. |
| `uses_non_exempt_encryption` | Answer for builds that do not declare it themselves. |
| `review` | `{"contact": {"first_name", "last_name", "email", "phone"}, "demo_account_required"}`. |

A metadata value is a string, `{"file": path}`, or a reference into `metadata_doc`: `{"field": label}` reads a table row or `**Label:**` line, and `{"section": heading}` reads the text under a heading as plain text (a fenced block is kept verbatim, and must then be all the section holds). Add `"within": heading` when a label repeats, or `"doc": path` for another file.

Check a config offline, without credentials:

```sh
python3 scripts/asc_submit.py --root ../app --config ../app/.github/asc-submit.json --platforms all --validate
```

## App Store screenshots (`scripts/frame_asc_screenshots.py`)

Turns raw simulator captures into framed App Store Connect screenshots: backdrop gradient, caption, device bezel, at the exact display size, RGB without alpha. Shared from Cirque's framer. Each app keeps a `screenshots.json` ([example](scripts/screenshots.example.json)):

| Key | Meaning |
| --- | --- |
| `app.name` | Names the cache folder `~/.cache/asc-screenshots/<app>/`. |
| `raw_dir`, `output_dir` | Relative to the spec file. Default `~/.cache/asc-screenshots/<app>/raw` and `/framed`. Point `output_dir` at the folder `asc-submit` uploads (default `docs/app-store/screenshots`). |
| `background.gradient` | Backdrop stops, top to bottom. |
| `targets.<folder>` | `width`, `height`, `device_family` (`iphone`, `ipad`, `mac`), `corner_radius`, `bezel_width`, optional `slides` (ids this target carries). The key is the folder name, so use the names in the app's `asc-submit.json`. |
| `slides[]` | `id`, `filename`, `title`, `subtitle`, `accent`; `"quality": "map"` adds the blank-map check. |

The raw capture for a slide is `<raw_dir>/<target>/<filename>`. A missing capture, or one that is a flat blank screen, fails the run (`--skip-quality-check` overrides the blank checks).

```sh
SHARED=~/.cache/asc-screenshots/shared
git -C "$SHARED" pull -q --ff-only 2>/dev/null ||
  git clone -q --depth 1 https://github.com/andrew-bierman/.github "$SHARED"
"$SHARED/scripts/frame_screenshots.sh" path/to/screenshots.json   # frame, then --asc check
python3 scripts/check_screenshot_quality.py --asc docs/app-store/screenshots
python3 scripts/frame_asc_screenshots.py --spec path/to/screenshots.json --self-test
```

`frame_screenshots.sh` finds a Python with Pillow or makes `~/.cache/asc-screenshots/venv`. Capturing stays in each app: drive the simulator with demo data and save PNGs into `raw_dir`.

## `version.yml`

Bumps the version on merge. Nobody edits a version number: a merge to the default branch works out the next one from its commits and pushes it as an annotated tag `vX.Y.Z`. Nothing is committed to the default branch, and no release is published.

On branches every version field reads `0.0.0`. The tag points at a child of the merged commit in which the same fields hold the real number, so a build, an installer or a package made **from the tag** is right. A build that shows `0.0.0` is a development build.

Add `.github/workflows/version.yml`:

```yaml
name: version
on:
  pull_request:
  push:
    branches: [main]
  workflow_run: # only with wait_for: runs this again when one of them finishes
    workflows: ["CI"] # their `name:`, one for each file in wait_for
    types: [completed]
    branches: [main]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  version:
    permissions:
      contents: write # push the tag
      actions: write # read the runs in wait_for, start the workflows under dispatch
    uses: andrew-bierman/.github/.github/workflows/version.yml@main
    with:
      wait_for: ci.yml # optional: must pass on a commit before it is tagged
```

and `.github/version.json`. For an app:

```json
{
  "kind": "app",
  "start": "1.0.4",
  "files": [
    { "file": "project.yml", "match": "MARKETING_VERSION: '([^']+)'" },
    { "file": "app/build.gradle", "match": "versionCode (\\d+)", "as": "android-code" }
  ],
  "ships": ["App/**", "Sources/**"],
  "dispatch": [{ "workflow": "testflight.yml", "paths": ["App/**", "Sources/**"] }]
}
```

For a package:

```json
{
  "kind": "package",
  "start": "0.1.0",
  "files": [
    { "file": "package.json", "match": "^  \"version\": \"([^\"]+)\"" },
    { "file": "Cargo.lock", "match": "name = \"my-crate\"\\nversion = \"([^\"]+)\"" }
  ]
}
```

| Key | Meaning |
| --- | --- |
| `kind` | `app` or `package`. From 1.0.0 on, a breaking change in a `package` stops the run until a person sets `start`; in an `app` it raises the minor number. |
| `start` | The lowest next version. While it is above the last tag, the next tag is exactly `start`. **To choose a number yourself, raise it in a pull request.** Once the repository has a version tag, merging that tags it, even from a docs commit. |
| `files` | Every place that holds the version, lock files included. `match` is a Python regular expression with one capture group (`^` matches at each line), and every match in the file is replaced. Use `[]` for a tool that reads its version from the tag, such as a Go module: the tag then points at the merged commit itself. `"as": "android-code"` writes `major*1000000 + minor*1000 + patch`. |
| `ships` | Optional path globs. A change there raises at least the patch number, whatever the commit says. |
| `dispatch` | Optional workflows to start on the new tag, each with optional `paths` that must have changed. They need `on: workflow_dispatch`. |

The bump comes from every non-merge commit since the last tag, and the highest wins:

| Bump | Commits |
| --- | --- |
| Breaking | `💥`, `type!:`, a `BREAKING CHANGE:` footer. Minor below 1.0.0 and in apps |
| Minor | `✨`, `feat` |
| None | `docs`, `test`, `ci`, `style`; `📝 ✅ 🧪 👷 💚 📸 💡 📄 🔖 🙈` alone or with `chore` |
| Patch | everything else |

Merges that land close together share one run, so one tag can cover several.

- A tag pushed by a workflow does not start `on: push: tags` workflows. List what should run under `dispatch`. If one cannot be started, the run fails and prints the command to start it by hand; rerunning the job also works until the next merge.
- `git describe` on the default branch does not see these tags. Use `git tag --sort=-v:refname`.
- `wait_for` holds no runner. The job looks once; while a workflow in it is queued or running, the job ends without a tag, and the `workflow_run` trigger starts it again. It tags the newest commit since the last tag on which all of them passed, so a later merge that is still running does not hold back an earlier one.
- Without a `workflow_run` entry for each workflow in `wait_for` (by its `name:`), the run fails when it would have to wait, and says what to add.
- A run fails when a required workflow failed on the branch head and no newer commit since the last tag passed. A workflow that finishes without success starts nothing.
- If a wake-up is lost, `gh workflow run version.yml` looks again.

By hand, from any clone with the full history:

```sh
python3 scripts/version.py --root ../app next            # the next number and why; reads HEAD
python3 scripts/version.py --root ../app check           # every field reads 0.0.0
python3 scripts/version.py --root ../app stamp 1.2.3     # write a number into the working tree
python3 scripts/version.py --root ../app release --push  # what the workflow does after a merge
```

Run the tests with `python3 -m unittest discover -s scripts`.

## `github-release.yml`

Creates a GitHub Release for an existing tag. Callers must grant `contents: write` on the calling job. It only releases a tag that already exists, so pair it with [`version.yml`](#versionyml), whose `dispatch` can start the caller.

```yaml
jobs:
  release:
    if: github.ref_type == 'tag'
    permissions:
      contents: write # create the GitHub Release
    uses: andrew-bierman/.github/.github/workflows/github-release.yml@main
    with:
      title: My App ${{ github.ref_name }}
      prerelease: auto # auto | true | false
```

| Input | Type | Default | Meaning |
| --- | --- | --- | --- |
| `tag` | string | `""` | Existing tag to release; defaults to the tag ref the run is on. |
| `title` | string | `""` | Release title; defaults to the generated title or the tag name. |
| `prerelease` | string | `auto` | `auto` marks a tag containing `-` as a prerelease; `true` or `false` forces it. |
| `notes` | string | `""` | Release notes text. |
| `generate_notes` | boolean | `true` | Generate release notes automatically. |
| `draft` | boolean | `false` | Save the release as a draft instead of publishing it. |
| `dry_run` | boolean | `false` | Validate the inputs and print the `gh release create` command without creating the release. |

Set `dry_run: true` to check a caller end to end (tag lookup, permissions, resolved flags) without creating a release.
