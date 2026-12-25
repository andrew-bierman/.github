# Reusable GitHub Actions Workflows

Shared `workflow_call` templates. Contains no secrets or account-specific values.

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
    secrets: inherit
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
| `bundle_id`, `version` | Required, here or per platform. `version` is a path (`package.json`, `*.plist`, `project.yml`, `*.pbxproj`, `*.xcconfig`) or `{"file", "pattern"}` with a one-group regex. A `VALID` build of that version must exist. |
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

Run the tests with `python3 -m unittest discover -s scripts`.
