# Shared GitHub Actions Workflows (`andrew-bierman/.github`)

Canonical reusable workflows for `andrew-bierman` repositories. Contains **zero secrets**.

## `apple-testflight.yml` (Zero-Cert-Leak ASC API Signing)

Archives **unsigned** (iOS/tvOS) or **ad-hoc** (macOS) with **no** `-allowProvisioningUpdates` so ephemeral GitHub Actions runners never mint and leak new `Apple Development` certificates, then exports and uploads to App Store Connect / TestFlight using Apple Cloud-Managed automatic distribution signing (`destination: upload`, `method: app-store-connect`, `signingStyle: automatic`).

### Required Repository Secrets

Sync from `~/.config/apple-release/` using `apple-signing` (in `andrew-bierman/dotfiles`):

```sh
apple-signing sync andrew-bierman/<repo>
# Or for direct Developer ID macOS distribution + notarization:
apple-signing sync --direct-dist andrew-bierman/<repo>
```

### Example Caller

```yaml
name: TestFlight

on:
  workflow_dispatch:

jobs:
  upload:
    uses: andrew-bierman/.github/.github/workflows/apple-testflight.yml@main
    with:
      platform: macos # ios | tvos | macos
      project: MyApp.xcodeproj
      scheme: MyApp
      export_options_plist: App/ExportOptions-AppStore.plist
    secrets: inherit
```
