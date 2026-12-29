#!/usr/bin/env python3
"""App Store Connect upload cooldown and already-uploaded idempotency guard."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PLATFORM_MAP = {
    "ios": "IOS",
    "macos": "MAC_OS",
    "tvos": "TV_OS",
}


def make_asc_token(key_id: str, issuer_id: str, key_pem: bytes) -> str:
    import jwt

    now = int(time.time())
    return jwt.encode(
        {"iss": issuer_id, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"},
        key_pem,
        algorithm="ES256",
        headers={"kid": key_id},
    )


def parse_iso8601(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def evaluate_upload_guard(
    *,
    builds: list[dict[str, Any]],
    pre_release_platforms: dict[str, str],
    platform: str,
    cooldown_minutes: int,
    version: str | None = None,
    build_number: str | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> tuple[bool, str, str]:
    """Returns (skip_upload, reason, message)."""
    if force:
        return False, "forced", "force_upload=true; bypassing upload cooldown and already-uploaded guards."

    asc_platform = PLATFORM_MAP.get(platform.lower())
    if not asc_platform:
        raise ValueError(f"Unsupported platform {platform!r}; expected one of {', '.join(PLATFORM_MAP)}")

    now_dt = now or datetime.now(timezone.utc)
    latest_uploaded: datetime | None = None

    for build in builds:
        attrs = build.get("attributes") or {}
        rel = ((build.get("relationships") or {}).get("preReleaseVersion") or {}).get("data") or {}
        prv_id = rel.get("id")
        prv_attrs_platform = pre_release_platforms.get(prv_id) if prv_id else None
        if prv_attrs_platform and prv_attrs_platform != asc_platform:
            continue

        b_num = str(attrs.get("version") or "").strip()
        # preReleaseVersion carries CFBundleShortVersionString when available, stored in pre_release_versions map if needed,
        # while build.attributes.version carries CFBundleVersion.
        if build_number and b_num == build_number.strip():
            return (
                True,
                "already_uploaded",
                f"Build {build_number} for {platform} is already present in App Store Connect; skipping upload.",
            )

        uploaded_at = parse_iso8601(attrs.get("uploadedDate"))
        if uploaded_at and (latest_uploaded is None or uploaded_at > latest_uploaded):
            latest_uploaded = uploaded_at

    if cooldown_minutes > 0 and latest_uploaded is not None:
        elapsed_seconds = (now_dt - latest_uploaded).total_seconds()
        if 0 <= elapsed_seconds < cooldown_minutes * 60:
            elapsed_mins = int(elapsed_seconds // 60)
            remaining_mins = max(1, int((cooldown_minutes * 60 - elapsed_seconds + 59) // 60))
            return (
                True,
                "cooldown",
                (
                    f"Cooldown active for {platform}: last build uploaded {elapsed_mins}m ago "
                    f"({latest_uploaded.isoformat()}); wait {remaining_mins}m or pass force_upload=true."
                ),
            )

    return False, "ok", f"Upload guard passed for {platform} (version={version or 'n/a'}, build={build_number or 'n/a'})."


def evaluate_version_uploaded(
    *,
    builds: list[dict[str, Any]],
    pre_release_versions: dict[str, tuple[str, str]],
    platform: str,
    version: str | None,
    build_number: str | None,
    force: bool = False,
) -> tuple[bool, str, str] | None:
    """Checks if an exact (platform, marketing_version, build_number) or (platform, marketing_version) is already in ASC."""
    if force or not version:
        return None
    asc_platform = PLATFORM_MAP.get(platform.lower())
    if not asc_platform:
        return None
    for build in builds:
        attrs = build.get("attributes") or {}
        rel = ((build.get("relationships") or {}).get("preReleaseVersion") or {}).get("data") or {}
        prv_id = rel.get("id")
        if not prv_id or prv_id not in pre_release_versions:
            continue
        prv_platform, prv_ver = pre_release_versions[prv_id]
        if prv_platform != asc_platform or prv_ver != version.strip():
            continue
        b_num = str(attrs.get("version") or "").strip()
        if build_number and b_num != build_number.strip():
            continue
        return (
            True,
            "already_uploaded",
            f"Version {version} (build {b_num or 'unknown'}) for {platform} is already in App Store Connect; skipping upload.",
        )
    return None


def fetch_asc_builds(
    *,
    bundle_id: str,
    key_id: str,
    issuer_id: str,
    key_pem: bytes,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, tuple[str, str]]]:
    token = make_asc_token(key_id, issuer_id, key_pem)

    def get_json(url: str) -> dict[str, Any]:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    apps_resp = get_json(
        f"https://api.appstoreconnect.apple.com/v1/apps?filter[bundleId]={urllib.parse.quote(bundle_id)}"
    )
    app = next(
        (a for a in apps_resp.get("data", []) if (a.get("attributes") or {}).get("bundleId") == bundle_id),
        None,
    )
    if not app:
        raise SystemExit(f"App {bundle_id} not found in App Store Connect")

    resp = get_json(
        f"https://api.appstoreconnect.apple.com/v1/builds?filter[app]={app['id']}&include=preReleaseVersion&sort=-uploadedDate&limit=50"
    )
    builds = resp.get("data", [])
    prv_platforms: dict[str, str] = {}
    prv_versions: dict[str, tuple[str, str]] = {}
    for inc in resp.get("included", []):
        if inc.get("type") != "preReleaseVersions":
            continue
        attrs = inc.get("attributes") or {}
        plat = str(attrs.get("platform") or "").strip()
        ver = str(attrs.get("version") or "").strip()
        if plat:
            prv_platforms[inc["id"]] = plat
            prv_versions[inc["id"]] = (plat, ver)
    return builds, prv_platforms, prv_versions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", required=True)
    parser.add_argument("--platform", required=True, choices=sorted(PLATFORM_MAP))
    parser.add_argument("--cooldown-minutes", type=int, default=60)
    parser.add_argument("--version", default="")
    parser.add_argument("--build-number", default="")
    parser.add_argument("--force", default="false")
    args = parser.parse_args()

    force = str(args.force).strip().lower() in ("1", "true", "yes")
    if force:
        skip, reason, message = False, "forced", "force_upload=true; bypassing upload cooldown and already-uploaded guards."
    else:
        key_id = os.environ["ASC_KEY_ID"].strip()
        issuer_id = os.environ["ASC_ISSUER_ID"].strip()
        key_b64 = os.environ.get("ASC_KEY_B64", "").strip()
        if key_b64:
            key_pem = base64.b64decode("".join(key_b64.split()))
        else:
            key_path = os.environ["ASC_KEY_PATH"]
            with open(key_path, "rb") as fh:
                key_pem = fh.read()

        builds, prv_platforms, prv_versions = fetch_asc_builds(
            bundle_id=args.bundle_id,
            key_id=key_id,
            issuer_id=issuer_id,
            key_pem=key_pem,
        )
        ver_match = evaluate_version_uploaded(
            builds=builds,
            pre_release_versions=prv_versions,
            platform=args.platform,
            version=args.version or None,
            build_number=args.build_number or None,
            force=force,
        )
        if ver_match is not None:
            skip, reason, message = ver_match
        else:
            skip, reason, message = evaluate_upload_guard(
                builds=builds,
                pre_release_platforms=prv_platforms,
                platform=args.platform,
                cooldown_minutes=args.cooldown_minutes,
                version=args.version or None,
                build_number=args.build_number or None,
                force=force,
            )

    print(message)
    github_output = os.environ.get("GITHUB_OUTPUT", "")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"skip_upload={'true' if skip else 'false'}\n")
            fh.write(f"reason={reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
