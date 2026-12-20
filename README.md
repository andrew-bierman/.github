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
