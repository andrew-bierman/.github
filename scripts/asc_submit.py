#!/usr/bin/env python3
"""Update App Store Connect metadata, screenshots and builds, and submit for App Review.

Everything app-specific comes from a JSON config (see README.md, "asc-submit.yml").
A setting that the config leaves out is never written, so whatever App Store Connect
already holds stays as it is.

    asc_submit.py --config .github/asc-submit.json --validate      # offline, no credentials
    asc_submit.py --config .github/asc-submit.json --status-only
    asc_submit.py --config .github/asc-submit.json --platforms ios --submit
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASE_URL = "https://api.appstoreconnect.apple.com/v1"
FREE_PRICE_TERRITORY = "USA"
TOKEN_LIFETIME_SECONDS = 900
MAX_SCREENSHOTS_PER_SET = 10

# platform key -> (ASC platform, label, default {screenshot folder: display type})
PLATFORMS: dict[str, tuple[str, str, dict[str, str]]] = {
    "ios": ("IOS", "iOS", {"iphone-6-9": "APP_IPHONE_67", "ipad-13": "APP_IPAD_PRO_3GEN_129"}),
    "macos": ("MAC_OS", "macOS", {"macos": "APP_DESKTOP"}),
    "tvos": ("TV_OS", "tvOS", {"tvos": "APP_APPLE_TV"}),
}

# metadata key -> App Store Connect character limit (None: no limit checked here)
METADATA_LIMITS: dict[str, int | None] = {
    "subtitle": 30,
    "privacy_url": None,
    "privacy_policy_text": None,
    "promotional_text": 170,
    "keywords": 100,
    "description": 4000,
    "marketing_url": None,
    "support_url": None,
    "whats_new": 4000,
    "copyright": None,
    "review_notes": 4000,
}
APP_LEVEL_METADATA = {"subtitle", "privacy_url", "privacy_policy_text"}
VERSION_LOCALIZATION_ATTRIBUTES = {
    "description": "description",
    "keywords": "keywords",
    "promotional_text": "promotionalText",
    "marketing_url": "marketingUrl",
    "support_url": "supportUrl",
}

CONTENT_RIGHTS_VALUES = ("DOES_NOT_USE_THIRD_PARTY_CONTENT", "USES_THIRD_PARTY_CONTENT")
CONTACT_FIELDS = {
    "first_name": ("contactFirstName", "ASC_REVIEW_FIRST_NAME"),
    "last_name": ("contactLastName", "ASC_REVIEW_LAST_NAME"),
    "email": ("contactEmail", "ASC_REVIEW_EMAIL"),
    "phone": ("contactPhone", "ASC_REVIEW_PHONE"),
}

EDITABLE_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED"}
IN_FLIGHT_STATES = {
    "IN_REVIEW",
    "WAITING_FOR_REVIEW",
    "PENDING_DEVELOPER_RELEASE",
    "PROCESSING_FOR_APP_STORE",
}

# "age_rating": {"preset": "4+"} answers every question with none/no.
AGE_RATING_4_PLUS: dict[str, Any] = {
    **dict.fromkeys(
        (
            "alcoholTobaccoOrDrugUseOrReferences",
            "contests",
            "gamblingSimulated",
            "gunsOrOtherWeapons",
            "horrorOrFearThemes",
            "matureOrSuggestiveThemes",
            "medicalOrTreatmentInformation",
            "profanityOrCrudeHumor",
            "sexualContentGraphicAndNudity",
            "sexualContentOrNudity",
            "violenceCartoonOrFantasy",
            "violenceRealistic",
            "violenceRealisticProlongedGraphicOrSadistic",
        ),
        "NONE",
    ),
    **dict.fromkeys(
        (
            "advertising",
            "ageAssurance",
            "gambling",
            "healthOrWellnessTopics",
            "lootBox",
            "messagingAndChat",
            "parentalControls",
            "socialMedia",
            "unrestrictedWebAccess",
            "userGeneratedContent",
        ),
        False,
    ),
}


# --- Config -----------------------------------------------------------------


class ConfigError(ValueError):
    """The config, or a file it points at, cannot be used."""


@dataclass
class PlatformConfig:
    key: str
    bundle_id: str
    version: str
    metadata: dict[str, str]
    screenshots: list[tuple[Path, str]]

    @property
    def asc_platform(self) -> str:
        return PLATFORMS[self.key][0]

    @property
    def label(self) -> str:
        return PLATFORMS[self.key][1]


@dataclass
class Config:
    platforms: dict[str, PlatformConfig]
    metadata: dict[str, str] = field(default_factory=dict)
    locale: str = "en-US"
    primary_category: str | None = None
    secondary_category: str | None = None
    content_rights: str | None = None
    free_pricing: bool = False
    age_rating: dict[str, Any] = field(default_factory=dict)
    uses_non_exempt_encryption: bool | None = None
    review_contact: dict[str, Any] = field(default_factory=dict)


TOP_LEVEL_KEYS = {
    "$comment",
    "bundle_id",
    "version",
    "locale",
    "metadata_doc",
    "metadata",
    "platforms",
    "screenshots_dir",
    "primary_category",
    "secondary_category",
    "content_rights",
    "free_pricing",
    "age_rating",
    "uses_non_exempt_encryption",
    "review",
}


def _check_keys(where: str, value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be an object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ConfigError(f"{where} has unknown key(s): {', '.join(unknown)}")
    return value


def _read_text(path: Path, where: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{where}: cannot read {path}: {exc}") from exc


def _strip_inline_markdown(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return text.replace("`", "")


def markdown_to_plain(markdown: str) -> str:
    """Turn a Markdown section into App Store plain text.

    Hard-wrapped lines are joined, bullets become "• ", and quote markers, bold,
    code ticks and link targets are dropped. A section that is one fenced block is
    returned verbatim; a fence next to other text is an error, since that text is
    probably a comment that must not reach the store.
    """
    fenced = re.fullmatch(r"\s*(`{3,}|~{3,})[^\n]*\n(.*?)\n?\1\s*", markdown, flags=re.DOTALL)
    if fenced and not re.search(rf"^\s*{fenced.group(1)}", fenced.group(2), flags=re.MULTILINE):
        return fenced.group(2).strip()
    if re.search(r"^\s*(`{3,}|~{3,})", markdown, flags=re.MULTILINE):
        raise ConfigError("a section with a fenced block must contain nothing else")

    lines: list[str] = []
    joinable = False
    for raw in markdown.strip().splitlines():
        line = re.sub(r"^\s*>\s?", "", raw).strip()
        if not line:
            if lines and lines[-1]:
                lines.append("")
            joinable = False
            continue
        heading = re.match(r"#{1,6}\s+(.*)", line)
        bullet = re.match(r"[-*+]\s+(.*)", line)
        if heading:
            lines.append(heading.group(1))
            joinable = False
        elif bullet:
            lines.append(f"• {bullet.group(1)}")
            joinable = True
        elif joinable and not re.match(r"(\d+[.)]\s|•)", line):
            lines[-1] += f" {line}"
        else:
            lines.append(line)
            joinable = True
    return _strip_inline_markdown("\n".join(lines)).strip()


def raw_section(doc: str, title: str) -> str:
    """Return the Markdown under the heading `title`, up to the next heading of its level.

    Headings inside fenced blocks do not count. A repeated heading is an error.
    """
    wanted = title.strip().lower()
    level = 0
    matches = 0
    body: list[str] = []
    fence = ""
    for line in doc.splitlines():
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if marker and not fence:
            fence = marker.group(1)
        elif marker and marker.group(1).startswith(fence):
            fence = ""
        heading = None if fence or marker else re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if heading:
            if heading.group(2).strip().lower() == wanted:
                matches += 1
                if matches == 1:
                    level = len(heading.group(1))
                    continue
            if level and len(heading.group(1)) <= level:
                level = 0
        if level:
            body.append(line)
    if not matches:
        raise ConfigError(f"heading {title!r} not found")
    if matches > 1:
        raise ConfigError(f'heading {title!r} appears {matches} times; narrow it with "within"')
    return "\n".join(body)


def doc_section(doc: str, title: str) -> str:
    return markdown_to_plain(raw_section(doc, title))


def doc_field(doc: str, label: str) -> str:
    """Return a value from a `| label | value |` row or a `**label:** value` line.

    When the value holds a code span, the span alone is the value, so notes such as
    "*(27 chars)*" next to it are ignored. Rows that disagree are an error.
    """
    wanted = label.strip().lower()
    found: list[str] = []
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", stripped.strip("|"))]
            if len(cells) < 2:
                continue
            name, value = cells[:2]
        else:
            match = re.match(r"(?:[-*+]\s+)?\*\*(.+?):?\*\*:?\s+(.+)", stripped)
            if not match:
                continue
            name, value = match.groups()
        if _strip_inline_markdown(name).strip().rstrip(":").lower() != wanted:
            continue
        spans = re.findall(r"`([^`]+)`", value)
        if len(spans) > 1:
            raise ConfigError(f"field {label!r} has several code spans; it must hold one value")
        found.append((spans[0] if spans else _strip_inline_markdown(value)).strip())
    if not found:
        raise ConfigError(f"field {label!r} not found")
    if len(set(found)) > 1:
        raise ConfigError(f'field {label!r} has several values; narrow it with "within"')
    return found[0]


def resolve_text(value: Any, root: Path, metadata_doc: str | None, where: str) -> str:
    """Resolve a metadata value: a string, or {"file": path}, or a doc reference.

    A doc reference is {"field": label} or {"section": heading}, optionally with
    "within" (an enclosing heading) and "doc" (instead of metadata_doc).
    """
    if isinstance(value, str):
        text = value.strip()
    else:
        ref = _check_keys(where, value, {"field", "section", "file", "doc", "within"})
        kinds = [k for k in ("field", "section", "file") if k in ref]
        if len(kinds) != 1:
            raise ConfigError(f"{where} needs exactly one of field, section or file")
        if kinds[0] == "file":
            text = _read_text(root / ref["file"], where).strip()
        else:
            doc_path = ref.get("doc") or metadata_doc
            if not doc_path:
                raise ConfigError(f"{where} refers to a doc but metadata_doc is not set")
            lookup = doc_field if kinds[0] == "field" else doc_section
            try:
                doc = _read_text(root / doc_path, where)
                if "within" in ref:
                    doc = raw_section(doc, ref["within"])
                text = lookup(doc, ref[kinds[0]])
            except ConfigError as exc:
                raise ConfigError(f"{where}: {exc} (doc {doc_path})") from exc
    if not text:
        raise ConfigError(f"{where} is empty")
    return text


def resolve_metadata(raw: Any, root: Path, metadata_doc: str | None, where: str) -> dict[str, str]:
    raw = _check_keys(where, raw, set(METADATA_LIMITS))
    resolved = {}
    for key, value in raw.items():
        text = resolve_text(value, root, metadata_doc, f"{where}.{key}")
        limit = METADATA_LIMITS[key]
        if limit is not None and len(text) > limit:
            raise ConfigError(f"{where}.{key} is {len(text)} characters; the limit is {limit}")
        resolved[key] = text
    return resolved


def read_marketing_version(root: Path, source: Any) -> str:
    """Read the marketing version from a file.

    `source` is a path, or {"file": path, "pattern": regex with one group}. Without a
    pattern the format follows from the file name: package.json, *.plist, or
    MARKETING_VERSION / CFBundleShortVersionString in project.yml, *.pbxproj and
    *.xcconfig (build-setting references are skipped). Differing values in one
    file are an error, because picking one could submit the wrong version.
    """
    if isinstance(source, str):
        source = {"file": source}
    source = _check_keys("version", source, {"file", "pattern"})
    if "file" not in source:
        raise ConfigError("version needs a file")
    path = root / source["file"]
    pattern = source.get("pattern")
    values: list[Any]
    if pattern:
        try:
            compiled = re.compile(pattern, flags=re.MULTILINE)
        except re.error as exc:
            raise ConfigError(f"version.pattern is not a valid regex: {exc}") from exc
        if compiled.groups != 1:
            raise ConfigError("version.pattern needs exactly one capture group")
        values = compiled.findall(_read_text(path, "version"))
    elif path.suffix == ".json":
        try:
            payload = json.loads(_read_text(path, "version"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"version: {path} is not valid JSON: {exc}") from exc
        values = [payload.get("version")] if isinstance(payload, dict) else []
    elif path.suffix == ".plist":
        try:
            values = [plistlib.loads(path.read_bytes()).get("CFBundleShortVersionString")]
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            raise ConfigError(f"version: cannot read {path}: {exc}") from exc
    else:
        values = re.findall(
            r"""^\s*["']?(?:MARKETING_VERSION|CFBundleShortVersionString)["']?\s*[:=]\s*["']?([^"'\s;#$]+)""",
            _read_text(path, "version"),
            flags=re.MULTILINE,
        )
    found = sorted({v.strip() for v in values if isinstance(v, str) and v.strip()})
    if not found:
        raise ConfigError(f"version: no marketing version found in {path}")
    if len(found) > 1:
        raise ConfigError(f"version: {path} holds several versions ({', '.join(found)}); set version.pattern")
    if not re.fullmatch(r"\d+(\.\d+){0,2}", found[0]):
        raise ConfigError(f"version: {found[0]!r} from {path} is not a version like 1.2.3")
    return found[0]


def _resolve_age_rating(raw: Any) -> dict[str, Any]:
    raw = _check_keys("age_rating", raw, {"preset", "answers"})
    preset = raw.get("preset")
    if preset not in (None, "4+"):
        raise ConfigError('age_rating.preset must be "4+"; use age_rating.answers for anything else')
    answers = raw.get("answers", {})
    if not isinstance(answers, dict):
        raise ConfigError("age_rating.answers must be an object")
    return {**(AGE_RATING_4_PLUS if preset else {}), **answers}


def _resolve_review(raw: Any) -> dict[str, Any]:
    raw = _check_keys("review", raw, {"contact", "demo_account_required"})
    contact = _check_keys("review.contact", raw.get("contact", {}), set(CONTACT_FIELDS))
    attrs: dict[str, Any] = {}
    for key, (attribute, env_name) in CONTACT_FIELDS.items():
        value = os.environ.get(env_name, "").strip() or contact.get(key)
        if value:
            attrs[attribute] = value
    if "demo_account_required" in raw:
        attrs["demoAccountRequired"] = _boolean(raw, "demo_account_required")
    return attrs


def _boolean(raw: dict[str, Any], key: str) -> bool:
    if not isinstance(raw[key], bool):
        raise ConfigError(f"{key} must be true or false")
    return raw[key]


def load_config(
    path: Path,
    root: Path,
    *,
    bundle_id: str | None = None,
    version: str | None = None,
    screenshots_dir: str | None = None,
) -> Config:
    """Load and fully resolve the config. Paths inside it are relative to `root`."""
    try:
        raw = json.loads(_read_text(path, "config"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    raw = _check_keys("config", raw, TOP_LEVEL_KEYS)

    metadata_doc = raw.get("metadata_doc")
    metadata = resolve_metadata(raw.get("metadata", {}), root, metadata_doc, "metadata")
    shots_root = root / (screenshots_dir or raw.get("screenshots_dir", "docs/app-store/screenshots"))

    raw_platforms = _check_keys("platforms", raw.get("platforms", {"ios": {}}), set(PLATFORMS))
    if not raw_platforms:
        raise ConfigError("platforms must name at least one platform")
    platforms = {}
    for key in PLATFORMS:  # fixed order, whatever the config's order
        if key not in raw_platforms:
            continue
        where = f"platforms.{key}"
        entry = _check_keys(where, raw_platforms[key], {"bundle_id", "version", "metadata", "screenshots"})
        platform_bundle = bundle_id or entry.get("bundle_id") or raw.get("bundle_id")
        if not platform_bundle:
            raise ConfigError(f"{where} has no bundle_id, and there is no top-level one")
        source = entry.get("version") or raw.get("version")
        if not version and not source:
            raise ConfigError(f"{where} has no version source, and there is no top-level one")
        overrides = resolve_metadata(entry.get("metadata", {}), root, metadata_doc, f"{where}.metadata")
        app_level = sorted(APP_LEVEL_METADATA & set(overrides))
        if app_level:
            raise ConfigError(f"{where}.metadata cannot set app-level key(s): {', '.join(app_level)}")
        if "screenshots" in entry:
            if not isinstance(entry["screenshots"], dict):
                raise ConfigError(f"{where}.screenshots must map a folder to a display type")
            targets = [(shots_root / d, t) for d, t in entry["screenshots"].items()]
        else:
            targets = [(shots_root / d, t) for d, t in PLATFORMS[key][2].items() if (shots_root / d).is_dir()]
        platforms[key] = PlatformConfig(
            key=key,
            bundle_id=platform_bundle,
            version=version or read_marketing_version(root, source),
            metadata={**metadata, **overrides},
            screenshots=targets,
        )

    content_rights = raw.get("content_rights")
    if content_rights not in (None, *CONTENT_RIGHTS_VALUES):
        raise ConfigError(f"content_rights must be one of {', '.join(CONTENT_RIGHTS_VALUES)}")
    return Config(
        platforms=platforms,
        metadata=metadata,
        locale=raw.get("locale", "en-US"),
        primary_category=raw.get("primary_category"),
        secondary_category=raw.get("secondary_category"),
        content_rights=content_rights,
        free_pricing=_boolean(raw, "free_pricing") if "free_pricing" in raw else False,
        age_rating=_resolve_age_rating(raw.get("age_rating", {})),
        uses_non_exempt_encryption=(
            _boolean(raw, "uses_non_exempt_encryption") if "uses_non_exempt_encryption" in raw else None
        ),
        review_contact=_resolve_review(raw.get("review", {})),
    )


def select_platforms(config: Config, requested: str) -> list[PlatformConfig]:
    """Map "ios", "ios,tvos", "both" (iOS + macOS) or "all" (every configured one) to configs."""
    if requested == "all":
        return list(config.platforms.values())
    keys = ["ios", "macos"] if requested == "both" else [p.strip() for p in requested.split(",") if p.strip()]
    missing = [k for k in keys if k not in config.platforms]
    if missing or not keys:
        raise ConfigError(
            f"platform(s) {', '.join(missing) or '(none)'} not configured; "
            f"this app has: {', '.join(config.platforms)}"
        )
    return [config.platforms[k] for k in dict.fromkeys(keys)]


def screenshot_files(platform: PlatformConfig) -> list[tuple[str, list[Path]]]:
    """Return (display type, PNGs) per target. Raises before anything is uploaded or deleted."""
    if not platform.screenshots:
        raise ConfigError(f"{platform.label} has no screenshot folders to upload")
    sets = []
    for folder, display_type in platform.screenshots:
        pngs = sorted(folder.glob("*.png"))
        if not pngs:
            raise ConfigError(f"no PNG screenshots in {folder}")
        if len(pngs) > MAX_SCREENSHOTS_PER_SET:
            raise ConfigError(f"{folder} has {len(pngs)} PNGs; App Store Connect takes {MAX_SCREENSHOTS_PER_SET}")
        sets.append((display_type, pngs))
    return sets


def print_config(config: Config, platforms: list[PlatformConfig]) -> None:
    for platform in platforms:
        print(f"{platform.label}: {platform.bundle_id} {platform.version}")
        for key, text in platform.metadata.items():
            print(f"  {key} ({len(text)} chars): {text.splitlines()[0][:80]}")
        for folder, display_type in platform.screenshots:
            print(f"  screenshots {display_type}: {len(list(folder.glob('*.png')))} in {folder}")
    unset = [
        name
        for name, is_set in (
            ("primary_category", config.primary_category),
            ("content_rights", config.content_rights),
            ("free_pricing", config.free_pricing),
            ("age_rating", config.age_rating),
            ("uses_non_exempt_encryption", config.uses_non_exempt_encryption is not None),
            ("review contact", any(k.startswith("contact") for k in config.review_contact)),
        )
        if not is_set
    ]
    if unset:
        print(f"Left as they are in App Store Connect: {', '.join(unset)}")


# --- App Store Connect ------------------------------------------------------


def make_token(key_id: str, issuer_id: str, private_key: str) -> str:
    import jwt  # Imported lazily so everything else runs on the stdlib only.

    now = int(time.time())
    payload = {"iss": issuer_id, "iat": now, "exp": now + TOKEN_LIFETIME_SECONDS, "aud": "appstoreconnect-v1"}
    return jwt.encode(payload, private_key, algorithm="ES256", headers={"kid": key_id})


class ASCHttpError(RuntimeError):
    def __init__(self, status: int, method: str, url: str, detail: str) -> None:
        super().__init__(f"ASC {method} {url} -> HTTP {status}: {detail}")
        self.status = status
        self.method = method
        self.url = url
        self.detail = detail


def is_state_error(detail: str) -> bool:
    return "STATE_ERROR" in detail


def is_transient_http_status(status: int) -> bool:
    return status == 429 or 500 <= status < 600


class ASCClient:
    def __init__(self, key_id: str, issuer_id: str, private_key: str) -> None:
        self._credentials = (key_id, issuer_id, private_key)
        self._token = ""
        self._token_made = 0.0

    def token(self) -> str:
        # Screenshot uploads can outlast one token, so renew well before it expires.
        if not self._token or time.time() - self._token_made > TOKEN_LIFETIME_SECONDS / 2:
            self._token = make_token(*self._credentials)
            self._token_made = time.time()
        return self._token

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{BASE_URL}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token()}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(3):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as err:
                detail = err.read().decode("utf-8", errors="replace")
                if is_transient_http_status(err.code) and not is_state_error(detail) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise ASCHttpError(err.code, method, url, detail) from err
            except urllib.error.URLError:
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        return {}


def patch(client: ASCClient, kind: str, item_id: str, **data: Any) -> dict[str, Any]:
    """PATCH one resource; pass attributes= and/or relationships=."""
    return client.request("PATCH", f"/{kind}/{item_id}", {"data": {"type": kind, "id": item_id, **data}})


def upload_screenshots(
    client: ASCClient,
    localization_id: str,
    pngs: list[Path],
    display_type: str,
) -> None:
    """Replace the localization's screenshots of one display type."""
    sets_resp = client.request(
        "GET",
        f"/appStoreVersionLocalizations/{localization_id}/appScreenshotSets",
    )
    set_id = None
    for item in sets_resp.get("data", []):
        if item.get("attributes", {}).get("screenshotDisplayType") == display_type:
            set_id = item["id"]
            break

    if not set_id:
        created = client.request(
            "POST",
            "/appScreenshotSets",
            {
                "data": {
                    "type": "appScreenshotSets",
                    "attributes": {"screenshotDisplayType": display_type},
                    "relationships": {
                        "appStoreVersionLocalization": {
                            "data": {
                                "type": "appStoreVersionLocalizations",
                                "id": localization_id,
                            }
                        }
                    },
                }
            },
        )
        set_id = created["data"]["id"]
        print(f"Created {display_type} screenshot set: {set_id}")
    else:
        existing = client.request("GET", f"/appScreenshotSets/{set_id}/appScreenshots")
        for shot in existing.get("data", []):
            client.request("DELETE", f"/appScreenshots/{shot['id']}")
        print(f"Cleared {len(existing.get('data', []))} existing screenshots in {set_id}")

    for png in pngs:
        payload_bytes = png.read_bytes()
        md5_hex = hashlib.md5(payload_bytes).hexdigest()
        reserve = client.request(
            "POST",
            "/appScreenshots",
            {
                "data": {
                    "type": "appScreenshots",
                    "attributes": {
                        "fileName": png.name,
                        "fileSize": len(payload_bytes),
                    },
                    "relationships": {
                        "appScreenshotSet": {
                            "data": {"type": "appScreenshotSets", "id": set_id}
                        }
                    },
                }
            },
        )
        shot_id = reserve["data"]["id"]
        for op in reserve["data"]["attributes"]["uploadOperations"]:
            offset = op["offset"]
            length = op["length"]
            chunk = payload_bytes[offset : offset + length]
            headers = {h["name"]: h["value"] for h in op["requestHeaders"]}
            req = urllib.request.Request(
                op["url"], data=chunk, headers=headers, method=op["method"]
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"Chunk upload failed for {png.name}: {resp.status}")

        client.request(
            "PATCH",
            f"/appScreenshots/{shot_id}",
            {
                "data": {
                    "type": "appScreenshots",
                    "id": shot_id,
                    "attributes": {
                        "sourceFileChecksum": md5_hex,
                        "uploaded": True,
                    },
                }
            },
        )
        print(f"Uploaded screenshot: {png.name} ({len(payload_bytes)} bytes)")


def ensure_content_rights(client: ASCClient, app: dict[str, Any], declaration: str) -> None:
    if (app.get("attributes") or {}).get("contentRightsDeclaration") == declaration:
        print(f"contentRightsDeclaration already set to {declaration}")
        return
    patch(client, "apps", app["id"], attributes={"contentRightsDeclaration": declaration})
    print(f"Set contentRightsDeclaration = {declaration}")


def _is_free_price_point(item: dict[str, Any]) -> bool:
    raw_price = (item.get("attributes") or {}).get("customerPrice")
    if raw_price is None:
        return False
    try:
        return float(raw_price) == 0.0
    except (TypeError, ValueError):
        return False


def ensure_free_pricing(client: ASCClient, app_id: str) -> None:
    """Ensure a $0 USA base-territory appPriceSchedule exists."""
    existing: dict[str, Any] | None = None
    try:
        existing = client.request("GET", f"/apps/{app_id}/appPriceSchedule").get("data")
    except ASCHttpError as err:
        if err.status != 404:
            raise

    if existing:
        schedule_id = existing.get("id") or app_id
        manual_prices: list[dict[str, Any]] = []
        try:
            manual_prices = client.request(
                "GET", f"/appPriceSchedules/{schedule_id}/manualPrices"
            ).get("data", [])
        except ASCHttpError as err:
            if err.status != 404:
                raise
        if manual_prices:
            print(
                f"App price schedule already has {len(manual_prices)} manual price(s) ({schedule_id})"
            )
            return
        print(
            f"App price schedule {schedule_id} has no manual prices; setting Free ($0 {FREE_PRICE_TERRITORY})..."
        )

    next_path: str | None = (
        f"/apps/{app_id}/appPricePoints?filter[territory]={FREE_PRICE_TERRITORY}&limit=20"
    )
    free_point: dict[str, Any] | None = None
    while next_path and not free_point:
        resp = client.request("GET", next_path)
        free_point = next(
            (item for item in resp.get("data", []) if _is_free_price_point(item)),
            None,
        )
        next_path = (resp.get("links") or {}).get("next")

    if not free_point:
        raise RuntimeError(
            f"Unable to locate $0 {FREE_PRICE_TERRITORY} appPricePoint for app {app_id}"
        )

    created = client.request(
        "POST",
        "/appPriceSchedules",
        {
            "data": {
                "type": "appPriceSchedules",
                "relationships": {
                    "app": {"data": {"type": "apps", "id": app_id}},
                    "baseTerritory": {
                        "data": {"type": "territories", "id": FREE_PRICE_TERRITORY}
                    },
                    "manualPrices": {
                        "data": [{"type": "appPrices", "id": "${price-free}"}]
                    },
                },
            },
            "included": [
                {
                    "type": "appPrices",
                    "id": "${price-free}",
                    "attributes": {"startDate": None, "endDate": None},
                    "relationships": {
                        "appPricePoint": {
                            "data": {"type": "appPricePoints", "id": free_point["id"]}
                        }
                    },
                }
            ],
        },
    )
    schedule_id = (created.get("data") or {}).get("id", "unknown")
    print(f"Created Free ($0 {FREE_PRICE_TERRITORY}) appPriceSchedule ({schedule_id})")


def ensure_age_rating(client: ASCClient, app_info_id: str, answers: dict[str, Any]) -> None:
    """Apply the configured ageRatingDeclaration answers; others keep their values."""
    declaration = client.request("GET", f"/appInfos/{app_info_id}/ageRatingDeclaration").get("data")
    if not declaration:
        raise RuntimeError(f"No ageRatingDeclaration returned for appInfo {app_info_id}")
    current = declaration.get("attributes") or {}
    if all(k in current and current[k] == v for k, v in answers.items()):
        print("ageRatingDeclaration already up to date")
        return
    patch(client, "ageRatingDeclarations", declaration["id"], attributes=answers)
    print(f"Updated ageRatingDeclaration ({len(answers)} answers)")


def ensure_review_detail(client: ASCClient, version_id: str, attrs: dict[str, Any]) -> None:
    """Create or update the App Review contact and notes, writing only configured fields."""
    if not attrs:
        return
    detail: dict[str, Any] | None = None
    try:
        detail = client.request("GET", f"/appStoreVersions/{version_id}/appStoreReviewDetail").get("data")
    except ASCHttpError as err:
        if err.status != 404:
            raise
    if detail:
        current = detail.get("attributes") or {}
        if all(current.get(k) == v for k, v in attrs.items()):
            print("appStoreReviewDetail already up to date")
            return
        patch(client, "appStoreReviewDetails", detail["id"], attributes=attrs)
        print("Updated appStoreReviewDetail")
        return
    client.request(
        "POST",
        "/appStoreReviewDetails",
        {
            "data": {
                "type": "appStoreReviewDetails",
                "attributes": attrs,
                "relationships": {
                    "appStoreVersion": {"data": {"type": "appStoreVersions", "id": version_id}}
                },
            }
        },
    )
    print("Created appStoreReviewDetail")


def find_localization(items: list[dict[str, Any]], locale: str) -> dict[str, Any]:
    """Return the localization for `locale`; never fall back to another language."""
    for item in items:
        if (item.get("attributes") or {}).get("locale") == locale:
            return item
    available = ", ".join(str((i.get("attributes") or {}).get("locale")) for i in items) or "none"
    raise RuntimeError(f"No {locale} localization in App Store Connect (available: {available})")


def print_status(client: ASCClient, app_id: str, platforms: list[PlatformConfig]) -> None:
    versions = client.request("GET", f"/apps/{app_id}/appStoreVersions").get("data", [])
    print(f"=== appStoreVersions ({len(versions)}) ===")
    for v in versions:
        a = v.get("attributes", {})
        print(f"  {a.get('platform')} {a.get('versionString')} state={a.get('appStoreState')} id={v['id']}")
    drift = version_string_drift(versions)
    if drift:
        listed = ", ".join(f"{platform}={version}" for platform, version in sorted(drift.items()))
        print(f"NOTE: the platforms' newest version strings differ ({listed}).")

    subs = client.request("GET", f"/apps/{app_id}/reviewSubmissions").get("data", [])
    print(f"=== reviewSubmissions ({len(subs)}) ===")
    for s in subs:
        a = s.get("attributes", {})
        print(f"  {a.get('platform')} state={a.get('state')} submitted={a.get('submittedDate')} id={s['id']}")

    for platform in platforms:
        builds = client.request(
            "GET",
            f"/builds?filter[app]={app_id}&filter[preReleaseVersion.platform]={platform.asc_platform}"
            "&include=preReleaseVersion&sort=-uploadedDate&limit=5",
        )
        names = {i["id"]: (i.get("attributes") or {}).get("version") for i in builds.get("included", [])}
        print(f"=== builds {platform.asc_platform} (config version {platform.version}) ===")
        for b in builds.get("data", []):
            a = b.get("attributes", {})
            rel = ((b.get("relationships") or {}).get("preReleaseVersion") or {}).get("data") or {}
            print(
                f"  {names.get(rel.get('id'))} ({a.get('version')}) state={a.get('processingState')} "
                f"enc={a.get('usesNonExemptEncryption')} id={b['id']}"
            )

    groups = client.request("GET", f"/apps/{app_id}/betaGroups").get("data", [])
    print(f"=== betaGroups ({len(groups)}) ===")
    for g in groups:
        a = g.get("attributes", {})
        print(f"  {a.get('name')} internal={a.get('isInternalGroup')} allBuilds={a.get('hasAccessToAllBuilds')}")


def _numeric_parts(value: str | None) -> tuple[int, ...]:
    """Parse a dotted version like "1.0.15" into (1, 0, 15); non-numeric parts become 0."""
    if not value:
        return ()
    parts: list[int] = []
    for piece in str(value).split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def select_latest_build(
    builds_resp: dict[str, Any],
) -> tuple[dict[str, Any], str | None] | None:
    """Return (build, marketing_version) for the newest build in a /builds response.

    Ranks by numeric marketing version (preReleaseVersion), then numeric build
    number, then uploadedDate, so build "16" of 1.0.15 beats stale build "211" of 1.0.0.
    """
    builds = builds_resp.get("data", [])
    if not builds:
        return None
    pre_release_versions = {
        item["id"]: item.get("attributes", {}).get("version")
        for item in builds_resp.get("included", [])
        if item.get("type") == "preReleaseVersions"
    }

    def marketing_version(build: dict[str, Any]) -> str | None:
        rel = (build.get("relationships", {}).get("preReleaseVersion", {}) or {}).get("data") or {}
        return pre_release_versions.get(rel.get("id"))

    def sort_key(build: dict[str, Any]) -> tuple[tuple[int, ...], tuple[int, ...], str]:
        attrs = build.get("attributes", {})
        return (
            _numeric_parts(marketing_version(build)),
            _numeric_parts(attrs.get("version")),
            attrs.get("uploadedDate") or "",
        )

    best = max(builds, key=sort_key)
    return best, marketing_version(best)


def select_build_for_version(
    builds_resp: dict[str, Any],
    target_version: str,
) -> tuple[dict[str, Any], str] | None:
    """Return (build, target_version) for the newest build whose marketing version is the target.

    Builds of any other marketing version are ignored, so a platform that has not
    been uploaded at the canonical version yields None instead of an older build.
    """
    pre_release_versions = {
        item["id"]: item.get("attributes", {}).get("version")
        for item in builds_resp.get("included", [])
        if item.get("type") == "preReleaseVersions"
    }
    matching = [
        build
        for build in builds_resp.get("data", [])
        if pre_release_versions.get(
            ((build.get("relationships", {}).get("preReleaseVersion", {}) or {}).get("data") or {}).get("id")
        )
        == target_version
    ]
    selected = select_latest_build({"data": matching, "included": builds_resp.get("included", [])})
    if not selected:
        return None
    return selected[0], target_version


def version_string_drift(versions: list[dict[str, Any]]) -> dict[str, str] | None:
    """Return {platform: versionString} of each platform's newest appStoreVersion when they differ."""
    latest: dict[str, str] = {}
    for v in versions:
        attrs = v.get("attributes", {})
        platform = attrs.get("platform")
        version_string = attrs.get("versionString")
        if not platform or not version_string:
            continue
        if platform not in latest or _numeric_parts(version_string) > _numeric_parts(latest[platform]):
            latest[platform] = version_string
    if len(set(latest.values())) > 1:
        return latest
    return None


def update_app_info(client: ASCClient, app_id: str, config: Config) -> None:
    """Update category, subtitle, privacy URL and age rating on the editable appInfo."""
    localized = {
        attribute: config.metadata[key]
        for key, attribute in (
            ("subtitle", "subtitle"),
            ("privacy_url", "privacyPolicyUrl"),
            ("privacy_policy_text", "privacyPolicyText"),
        )
        if key in config.metadata
    }
    categories = {
        relationship: {"data": {"type": "appCategories", "id": category}}
        for relationship, category in (
            ("primaryCategory", config.primary_category),
            ("secondaryCategory", config.secondary_category),
        )
        if category
    }
    if not (localized or categories or config.age_rating):
        return

    infos = client.request("GET", f"/apps/{app_id}/appInfos").get("data", [])
    info = next(
        (i for i in infos if (i.get("attributes") or {}).get("appStoreState") in EDITABLE_STATES), None
    )
    if not info:
        states = ", ".join(str((i.get("attributes") or {}).get("appStoreState")) for i in infos) or "none"
        print(f"Skipping AppInfo update (no editable appInfo; current states: {states})")
        return

    if categories:
        patch(client, "appInfos", info["id"], relationships=categories)
        print(f"Set categories: {', '.join(c['data']['id'] for c in categories.values())}")
    if localized:
        items = client.request("GET", f"/appInfos/{info['id']}/appInfoLocalizations").get("data", [])
        localization = find_localization(items, config.locale)
        try:
            patch(client, "appInfoLocalizations", localization["id"], attributes=localized)
            print(f"Updated AppInfo localization ({', '.join(localized)})")
        except ASCHttpError as exc:
            if exc.status != 409:
                raise
            print(f"Skipping AppInfo localization update (locked in current state): {exc}")
    if config.age_rating:
        ensure_age_rating(client, info["id"], config.age_rating)


def attach_build(
    client: ASCClient, version_id: str, build: dict[str, Any], platform: PlatformConfig, config: Config
) -> None:
    build_id = build["id"]
    number = (build.get("attributes") or {}).get("version")
    if (
        config.uses_non_exempt_encryption is not None
        and (build.get("attributes") or {}).get("usesNonExemptEncryption") is None
    ):
        patch(
            client,
            "builds",
            build_id,
            attributes={"usesNonExemptEncryption": config.uses_non_exempt_encryption},
        )
    current: dict[str, Any] | None = None
    try:
        current = client.request("GET", f"/appStoreVersions/{version_id}/build").get("data")
    except ASCHttpError as exc:
        if exc.status != 404:
            raise
    if current and current.get("id") == build_id:
        print(f"{platform.label} build {platform.version} ({number}) already attached")
        return
    client.request(
        "PATCH",
        f"/appStoreVersions/{version_id}/relationships/build",
        {"data": {"type": "builds", "id": build_id}},
    )
    print(f"Attached {platform.label} build {platform.version} ({number}) id={build_id}")


PENDING_CANCEL_STATES = {"READY_FOR_REVIEW", "UNRESOLVED_ISSUES", "CANCELING"}


def _wait_for_submission_canceled(
    client: ASCClient,
    submission_id: str,
    platform: PlatformConfig,
    *,
    timeout: float = 60.0,
    poll_interval: float = 2.0,
) -> None:
    """Poll a reviewSubmission until ASC finishes canceling it and releases its items."""
    deadline = time.monotonic() + timeout
    while True:
        current = client.request("GET", f"/reviewSubmissions/{submission_id}").get("data") or {}
        state = (current.get("attributes") or {}).get("state")
        if state not in PENDING_CANCEL_STATES:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Timed out waiting for {platform.label} reviewSubmission {submission_id} to cancel (state={state})"
            )
        time.sleep(poll_interval)


def submit_for_review(client: ASCClient, app_id: str, version_id: str, platform: PlatformConfig) -> None:
    """Cancel this platform's unsent or unresolved submissions, then submit the version."""
    existing = client.request(
        "GET", f"/apps/{app_id}/reviewSubmissions?filter[platform]={platform.asc_platform}"
    ).get("data", [])
    reusable: dict[str, Any] | None = None
    for old in existing:
        state = (old.get("attributes") or {}).get("state")
        if state not in PENDING_CANCEL_STATES:
            continue
        if state != "CANCELING":
            try:
                resp = patch(client, "reviewSubmissions", old["id"], attributes={"canceled": True})
                print(f"Cleared stale {platform.label} reviewSubmission {old['id']} ({state})")
                state = ((resp.get("data") or {}).get("attributes") or {}).get("state")
            except ASCHttpError as exc:
                if exc.status not in (409, 422):
                    raise
                print(f"Could not clear stale {platform.label} reviewSubmission {old['id']}: {exc}")
                if state == "READY_FOR_REVIEW" and reusable is None:
                    reusable = old
                continue
        if state in PENDING_CANCEL_STATES:
            _wait_for_submission_canceled(client, old["id"], platform)

    if reusable is not None:
        print(f"Reusing existing {platform.label} READY_FOR_REVIEW submission {reusable['id']}")
        submission = reusable
    else:
        submission = client.request(
            "POST",
            "/reviewSubmissions",
            {
                "data": {
                    "type": "reviewSubmissions",
                    "attributes": {"platform": platform.asc_platform},
                    "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
                }
            },
        )["data"]
    try:
        for attempt in range(4):
            try:
                client.request(
                    "POST",
                    "/reviewSubmissionItems",
                    {
                        "data": {
                            "type": "reviewSubmissionItems",
                            "relationships": {
                                "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": submission["id"]}},
                                "appStoreVersion": {"data": {"type": "appStoreVersions", "id": version_id}},
                            },
                        }
                    },
                )
                break
            except ASCHttpError as exc:
                if is_state_error(exc.detail):
                    raise ASCHttpError(
                        exc.status,
                        exc.method,
                        exc.url,
                        f"[STATE_ERROR: fail-fast, not retrying] {exc.detail}",
                    ) from exc
                if exc.status == 409 and "ITEM_PART_OF_ANOTHER_SUBMISSION" in exc.detail and attempt < 3:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise
        patch(client, "reviewSubmissions", submission["id"], attributes={"submitted": True})
    except Exception:
        try:
            patch(client, "reviewSubmissions", submission["id"], attributes={"canceled": True})
        except ASCHttpError:
            pass
        raise
    print(f"Submitted {platform.label} {platform.version} for App Review (submission {submission['id']})")


def process_platform(
    client: ASCClient,
    app_id: str,
    platform: PlatformConfig,
    config: Config,
    *,
    upload: bool,
    submit: bool,
) -> bool:
    """Update one platform's version. Returns False, having changed nothing, if it cannot ship."""
    label, target = platform.label, platform.version
    versions = client.request(
        "GET", f"/apps/{app_id}/appStoreVersions?filter[platform]={platform.asc_platform}"
    ).get("data", [])

    def state(version: dict[str, Any]) -> str | None:
        return (version.get("attributes") or {}).get("appStoreState")

    version = next((v for v in versions if state(v) in EDITABLE_STATES), None)
    if not version:
        in_flight = next((v for v in versions if state(v) in IN_FLIGHT_STATES), None)
        if in_flight:
            print(f"Skipping {label}: {in_flight['attributes'].get('versionString')} is already {state(in_flight)}.")
            return True

    # Require a VALID build at the target version before changing anything, and never
    # fall back to an older one. ASC sorts build numbers as strings ("211" above "16"),
    # so fetch by upload date and rank numerically here.
    selected = select_build_for_version(
        client.request(
            "GET",
            f"/builds?filter[app]={app_id}&filter[processingState]=VALID"
            f"&filter[preReleaseVersion.platform]={platform.asc_platform}"
            f"&filter[preReleaseVersion.version]={urllib.parse.quote(target)}"
            "&include=preReleaseVersion&sort=-uploadedDate&limit=25",
        ),
        target,
    )
    if not selected:
        print(f"Error: no VALID {label} build of {target}. Upload one to TestFlight, then rerun.", file=sys.stderr)
        return False

    is_update = any(state(v) == "READY_FOR_SALE" for v in versions)
    if is_update and submit and "whats_new" not in platform.metadata:
        print(f"Error: {label} already has a live version, so submitting needs metadata.whats_new.", file=sys.stderr)
        return False

    if not version:
        version = client.request(
            "POST",
            "/appStoreVersions",
            {
                "data": {
                    "type": "appStoreVersions",
                    "attributes": {"platform": platform.asc_platform, "versionString": target},
                    "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
                }
            },
        )["data"]
        print(f"Created {label} appStoreVersion {target}")
    version_id = version["id"]
    print(f"Using {label} version {version['attributes'].get('versionString')} ({version_id}, state={state(version)})")

    version_attrs = {}
    if version["attributes"].get("versionString") != target:
        version_attrs["versionString"] = target
    if "copyright" in platform.metadata:
        version_attrs["copyright"] = platform.metadata["copyright"]
    if version_attrs:
        patch(client, "appStoreVersions", version_id, attributes=version_attrs)
        print(f"Updated {label} version ({', '.join(version_attrs)})")

    localized = {a: platform.metadata[k] for k, a in VERSION_LOCALIZATION_ATTRIBUTES.items() if k in platform.metadata}
    if is_update and "whats_new" in platform.metadata:
        localized["whatsNew"] = platform.metadata["whats_new"]
    if localized or upload:
        items = client.request("GET", f"/appStoreVersions/{version_id}/appStoreVersionLocalizations").get("data", [])
        localization = find_localization(items, config.locale)
        if localized:
            patch(client, "appStoreVersionLocalizations", localization["id"], attributes=localized)
            print(f"Updated {label} localization ({', '.join(localized)})")
        if upload:
            for display_type, pngs in screenshot_files(platform):
                upload_screenshots(client, localization["id"], pngs, display_type)

    review_attrs = dict(config.review_contact)
    if "review_notes" in platform.metadata:
        review_attrs["notes"] = platform.metadata["review_notes"]
    ensure_review_detail(client, version_id, review_attrs)

    attach_build(client, version_id, selected[0], platform, config)
    if submit:
        submit_for_review(client, app_id, version_id, platform)
    return True


def run(client: ASCClient, config: Config, platforms: list[PlatformConfig], args: argparse.Namespace) -> int:
    ok = True
    # Platforms usually share one app record, but may have a bundle ID each.
    for bundle_id in dict.fromkeys(p.bundle_id for p in platforms):
        members = [p for p in platforms if p.bundle_id == bundle_id]
        found = client.request("GET", f"/apps?filter[bundleId]={urllib.parse.quote(bundle_id)}").get("data", [])
        # The filter also returns bundle IDs that merely start with this one.
        app = next((a for a in found if (a.get("attributes") or {}).get("bundleId") == bundle_id), None)
        if not app:
            print(f"App {bundle_id} not found in App Store Connect.", file=sys.stderr)
            ok = False
            continue
        print(f"Found app {bundle_id}: {app['id']}")
        if args.status_only:
            print_status(client, app["id"], members)
            continue
        if config.content_rights:
            ensure_content_rights(client, app, config.content_rights)
        if config.free_pricing:
            ensure_free_pricing(client, app["id"])
        update_app_info(client, app["id"], config)
        for platform in members:
            shipped = process_platform(
                client, app["id"], platform, config, upload=args.upload_screenshots, submit=args.submit
            )
            ok = shipped and ok
    return 0 if ok else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Update and submit an app in App Store Connect.")
    parser.add_argument("--config", type=Path, default=Path(".github/asc-submit.json"), help="JSON config file")
    parser.add_argument("--root", type=Path, default=Path("."), help="folder that paths in the config are relative to")
    parser.add_argument(
        "--platforms", default="ios", help="ios, macos, tvos, a comma list, both (ios,macos) or all (default: ios)"
    )
    parser.add_argument("--upload-screenshots", action="store_true", help="replace the store screenshots")
    parser.add_argument("--submit", action="store_true", help="submit the version(s) for App Review")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status-only", action="store_true", help="print App Store Connect state, change nothing")
    mode.add_argument("--validate", action="store_true", help="check the config offline, without credentials")
    parser.add_argument("--bundle-id", help="override bundle_id for every platform")
    parser.add_argument("--version", help="override the marketing version for every platform")
    parser.add_argument("--screenshots-dir", help="override screenshots_dir")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = load_config(
            args.config,
            args.root,
            bundle_id=args.bundle_id,
            version=args.version,
            screenshots_dir=args.screenshots_dir,
        )
        platforms = select_platforms(config, args.platforms)
        if args.upload_screenshots and not args.status_only:
            for platform in platforms:
                screenshot_files(platform)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    if args.validate:
        print_config(config, platforms)
        return 0
    if not args.status_only and any(not any(_numeric_parts(p.version)) for p in platforms):
        # Repos that use version.yml keep 0.0.0 on their branches; only a tag holds the real number.
        print("Config error: the version is 0.0.0, so this is not a released tree. Run this on a version tag.", file=sys.stderr)
        return 2

    client = ASCClient(
        os.environ["APP_STORE_CONNECT_API_KEY_ID"],
        os.environ["APP_STORE_CONNECT_ISSUER_ID"],
        Path(os.environ["ASC_KEY_PATH"]).read_text(encoding="utf-8"),
    )
    return run(client, config, platforms, args)


if __name__ == "__main__":
    raise SystemExit(main())
