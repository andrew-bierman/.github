# Bierman Collective — Apple Store, Privacy, Accessibility & Liquid Glass Standards

Canonical release standards shared across all Bierman Collective Apple apps (`miradita`, `OpenScreen`, `shale`, `Prysm`, `cirque`, `perdiem`, `nova`, `fantasma`, `abacus`, `ficha`, `talus`, `beadlane`, `Groundwork`).

## 1. Canonical Store Metadata (`fastlane/metadata/` & `asc-submit.json`)

Every App Store target maintains deterministic, version-controlled store copy under `fastlane/metadata/` (either `en-US/` for universal apps or `<platform>/en-US/` for distinct App Store Connect app records such as `ios/en-US/` + `tvos/en-US/`).

| File | Limit | Rule |
| --- | --- | --- |
| `name.txt` | ≤ 30 chars | Single line, matches App Store Connect listing name |
| `subtitle.txt` | ≤ 30 chars | Single line, benefit-focused without repeating `name.txt` |
| `keywords.txt` | ≤ 100 chars | Single comma-separated line, no spaces after commas, no duplicate tokens |
| `promotional_text.txt` | ≤ 170 chars | Updatable without a new binary build |
| `description.txt` | ≤ 4000 chars | Plain text, no unresolved placeholders (`TODO`, `TBD`, `[need:`) |
| `release_notes.txt` | ≤ 4000 chars | Concise user-facing changelog for "What's New in This Version" |
| `privacy_url.txt` | HTTPS URL | Always `https://biermancollective.com/privacy-policy` |
| `support_url.txt` | HTTPS URL | Always `https://github.com/andrew-bierman/<repo>/issues` |
| `review_information/notes.txt` | Non-empty | Explains zero-login demo/offline flows so App Review never stalls |

### Version Synchronization Policy

Cross-device apps must keep `MARKETING_VERSION` and App Store Connect `versionString` synchronized across every platform (`iOS`, `iPadOS`, `macOS`, `tvOS`, `watchOS`, `visionOS`). Automated version bumps flow through `.github/workflows/version.yml` from `0.0.0` branch placeholders onto annotated `vX.Y.Z` tags.

## 2. Signing & TestFlight Policy

- **Automatic ASC API signing only** via `.github/workflows/apple-testflight.yml@main`:
  - Archive unsigned (`CODE_SIGNING_ALLOWED=NO`) on iOS/tvOS or ad-hoc (`CODE_SIGN_STYLE=Manual CODE_SIGN_IDENTITY="-"`) on macOS.
  - NEVER pass `-allowProvisioningUpdates` during `xcodebuild archive` on ephemeral runners (prevents orphaned `Apple Development: Created via API` certificate leaks).
  - Pass `-allowProvisioningUpdates` ONLY during `xcodebuild -exportArchive` with `destination: upload`, `method: app-store-connect`, `signingStyle: automatic`.
- **Export compliance:** Every app target must set `ITSAppUsesNonExemptEncryption = false` (or `INFOPLIST_KEY_ITSAppUsesNonExemptEncryption = NO`) unless custom cryptography is added.

## 3. Privacy Manifest (`PrivacyInfo.xcprivacy`) & App Privacy

Bierman Collective apps follow a strict **Data Not Collected** baseline (`NSPrivacyTracking = false`, `NSPrivacyTrackingDomains = []`, `NSPrivacyCollectedDataTypes = []`).

Every app bundle and every embedded app extension (WidgetKit, Quick Look, Safari Web Extension, Share Extension, watchOS companion) must declare every Apple Required-Reason API category it calls:

| Category | Common Swift/ObjC Triggers | Standard Reason Code |
| --- | --- | --- |
| `NSPrivacyAccessedAPICategoryUserDefaults` | `UserDefaults`, `@AppStorage`, `NSUserDefaults` | `CA92.1` (app-only) or `1C8F.1` (App Group shared with extensions/widgets) |
| `NSPrivacyAccessedAPICategoryFileTimestamp` | `creationDateKey`, `contentModificationDateKey`, `FileAttributeKey.modificationDate` | `C617.1` (inside app container) or `DDA9.1` (displayed to user) |
| `NSPrivacyAccessedAPICategoryDiskSpace` | `volumeAvailableCapacity*`, `NSFileSystemFreeSize`, `statfs` | `E174.1` (check space before writing/downloading) or `85F4.1` (display storage to user) |
| `NSPrivacyAccessedAPICategorySystemBootTime` | `ProcessInfo.processInfo.systemUptime`, `mach_absolute_time` | `35F9.1` (elapsed time / rate limiting / debounce inside app) |

Run automated validation locally or in CI with:

```sh
python3 scripts/validate_apple_metadata.py \
  --metadata-dir fastlane/metadata \
  --privacy-manifest App/PrivacyInfo.xcprivacy \
  --scan-sources Sources \
  --repo andrew-bierman/<repo>
```

## 4. Liquid Glass & Accessibility Release Bar

1. **Liquid Glass (iOS 26 / iPadOS 26 / macOS 26 / tvOS 26 / visionOS 26):**
   - Apply glass materials exclusively to floating navigation chrome, toolbars, mini-players, and transient control overlays — never behind dense scrollable text or data tables.
   - Group adjacent glass pills/controls in `GlassEffectContainer` so optical refraction merges cleanly and GPU passes stay bounded.
   - Always honor `@Environment(\.accessibilityReduceTransparency)` (solid elevated semantic surface fallback) and `@Environment(\.accessibilityReduceMotion)` (crossfade/instant transitions).
2. **Accessibility (VoiceOver, Focus, Dynamic Type, Contrast):**
   - Every icon-only control carries an explicit `.accessibilityLabel` and `.accessibilityHint`; numeric status indicators include spoken units and state words (never color-only status).
   - Data charts expose `AXChartDescriptor` Audio Graphs; Markdown/chat/Kanban views expose custom `.accessibilityRotor` entries for fast traversal.
   - Support Dynamic Type up to `.accessibilityExtraExtraExtraLarge` using `@ScaledMetric` and `ViewThatFits` / adaptive `AnyLayout` reflows without text clipping.
   - tvOS & macOS keyboard workflows verify complete Focus Engine traversal without pointer reliance.

## 5. Extensions, Widgets, Live Activities & App Intents

- Share read-only state between host apps and WidgetKit / watchOS / Live Activities via an App Group container (`group.com.biermancollective.<app>` or `group.com.andrewbierman.<app>`), declaring `1C8F.1` in `PrivacyInfo.xcprivacy` for shared `UserDefaults(suiteName:)`.
- Keep widget timelines lightweight (`< 30 MB` RSS budget) using pre-computed Codable snapshots written by the main app or background refresh tasks.
- Expose core user actions through `AppIntents` (`AppShortcutsProvider`, Spotlight `IndexedEntity`, Control Center `ControlWidget`) so interactive widgets, Siri, and Shortcuts share one typed execution path.
