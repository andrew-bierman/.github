#!/usr/bin/env python3
"""Validate App Store fastlane metadata, PrivacyInfo.xcprivacy manifests, and required-reason API usage."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import plistlib
import re
import sys
from typing import Any
import urllib.parse

CANONICAL_PRIVACY_URL = "https://biermancollective.com/privacy-policy"

FIELD_LIMITS: dict[str, int] = {
    "name.txt": 30,
    "subtitle.txt": 30,
    "keywords.txt": 100,
    "promotional_text.txt": 170,
    "description.txt": 4000,
    "release_notes.txt": 4000,
}

REQUIRED_LOCALE_FILES: tuple[str, ...] = (
    "name.txt",
    "subtitle.txt",
    "description.txt",
    "keywords.txt",
    "privacy_url.txt",
    "support_url.txt",
)

URL_FILES: tuple[str, ...] = (
    "privacy_url.txt",
    "support_url.txt",
    "marketing_url.txt",
)

PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("TODO/TBD marker", re.compile(r"\b(?:TODO|TBD|FIXME|XXX)\b")),
    ("need marker", re.compile(r"\[need:", re.IGNORECASE)),
    ("placeholder domain", re.compile(r"https?://(?:www\.)?example\.(?:com|org|net)\b", re.IGNORECASE)),
    ("angle-bracket template", re.compile(r"<(?:your|insert|placeholder|repo|app)[-_a-z0-9 ]*>", re.IGNORECASE)),
)

# Official Apple Required-Reason API categories and valid reason codes:
# https://developer.apple.com/documentation/bundleresources/privacy_manifest_files/describing_use_of_required_reason_api
REQUIRED_REASON_API_REGISTRY: dict[str, frozenset[str]] = {
    "NSPrivacyAccessedAPICategoryFileTimestamp": frozenset(
        {"DDA9.1", "C617.1", "3B52.1", "0A2A.1"}
    ),
    "NSPrivacyAccessedAPICategorySystemBootTime": frozenset(
        {"35F9.1", "8FFB.1", "3D61.1"}
    ),
    "NSPrivacyAccessedAPICategoryDiskSpace": frozenset(
        {"85F4.1", "E174.1", "7D9E.1", "B728.1"}
    ),
    "NSPrivacyAccessedAPICategoryActiveKeyboards": frozenset(
        {"3EC4.1", "54BD.1"}
    ),
    "NSPrivacyAccessedAPICategoryUserDefaults": frozenset(
        {"CA92.1", "1C8F.1", "C56D.1", "AC6B.1"}
    ),
}

# Static source-code heuristics mapping Swift/ObjC API tokens to Apple Required-Reason API categories.
SOURCE_API_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "NSPrivacyAccessedAPICategoryUserDefaults": (
        re.compile(r"\bUserDefaults\b"),
        re.compile(r"\bNSUserDefaults\b"),
        re.compile(r"@AppStorage\b"),
    ),
    "NSPrivacyAccessedAPICategoryFileTimestamp": (
        re.compile(r"\bcreationDateKey\b"),
        re.compile(r"\bcontentModificationDateKey\b"),
        re.compile(r"\bFileAttributeKey\.creationDate\b"),
        re.compile(r"\bFileAttributeKey\.modificationDate\b"),
        re.compile(r"\bNSFileCreationDate\b"),
        re.compile(r"\bNSFileModificationDate\b"),
    ),
    "NSPrivacyAccessedAPICategoryDiskSpace": (
        re.compile(r"\bvolumeAvailableCapacity"),
        re.compile(r"\bvolumeTotalCapacityKey\b"),
        re.compile(r"\bNSFileSystemFreeSize\b"),
        re.compile(r"\bNSFileSystemSize\b"),
        re.compile(r"\bstatfs\s*\("),
    ),
    "NSPrivacyAccessedAPICategorySystemBootTime": (
        re.compile(r"\bProcessInfo\.processInfo\.systemUptime\b"),
        re.compile(r"\bsystemUptime\b"),
        re.compile(r"\bmach_absolute_time\s*\("),
    ),
}

SOURCE_EXTENSIONS: frozenset[str] = frozenset({".swift", ".m", ".mm", ".h"})
SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".build",
        "DerivedData",
        "node_modules",
        "Pods",
        "Carthage",
        "Tests",
        "UITests",
        "Fixtures",
        "__tests__",
    }
)

LOCALE_DIR_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z0-9]{2,8})?$")


@dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }


@dataclass
class ValidationReport:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    checked_locales: list[str] = field(default_factory=list)
    checked_manifests: list[str] = field(default_factory=list)
    detected_api_categories: dict[str, list[str]] = field(default_factory=dict)

    def add_error(self, code: str, path: Path | str, message: str) -> None:
        self.errors.append(Issue("error", code, str(path), message))

    def add_warning(self, code: str, path: Path | str, message: str) -> None:
        self.warnings.append(Issue("warning", code, str(path), message))

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "checked_locales": self.checked_locales,
            "checked_manifests": self.checked_manifests,
            "detected_api_categories": self.detected_api_categories,
            "errors": [item.to_dict() for item in self.errors],
            "warnings": [item.to_dict() for item in self.warnings],
        }


def discover_locale_dirs(metadata_root: Path) -> list[Path]:
    """Find en-US (or other locale) directories directly under metadata_root or under platform subdirs."""
    if not metadata_root.is_dir():
        return []
    found: list[Path] = []
    for child in sorted(metadata_root.iterdir()):
        if not child.is_dir() or child.name in ("review_information", "trade_representative_contact_information"):
            continue
        if LOCALE_DIR_RE.match(child.name):
            found.append(child)
        else:
            for sub in sorted(child.iterdir()):
                if sub.is_dir() and LOCALE_DIR_RE.match(sub.name):
                    found.append(sub)
    return found


def validate_url(raw: str, *, require_https: bool = True) -> str | None:
    text = raw.strip()
    if not text:
        return "URL is empty"
    if "\n" in text or "\r" in text:
        return "URL must be a single line"
    parsed = urllib.parse.urlparse(text)
    if require_https and parsed.scheme != "https":
        return f"URL must use https scheme (got {parsed.scheme!r})"
    if parsed.scheme not in ("http", "https"):
        return f"URL must use http/https scheme (got {parsed.scheme!r})"
    if not parsed.netloc:
        return "URL is missing a host"
    return None


def validate_keywords(raw: str) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for App Store keywords.txt."""
    errors: list[str] = []
    warnings: list[str] = []
    text = raw.strip()
    if not text:
        errors.append("keywords.txt must not be empty")
        return errors, warnings
    if "\n" in text or "\r" in text:
        errors.append("keywords.txt must be a single comma-separated line")
    if len(text) > FIELD_LIMITS["keywords.txt"]:
        errors.append(
            f"keywords.txt exceeds {FIELD_LIMITS['keywords.txt']} chars ({len(text)} chars)"
        )
    if text.startswith(",") or text.endswith(","):
        errors.append("keywords.txt has leading or trailing comma")
    tokens = [tok.strip() for tok in text.split(",")]
    if any(not tok for tok in tokens):
        errors.append("keywords.txt contains an empty keyword between commas")
    seen: set[str] = set()
    dupes: list[str] = []
    for tok in tokens:
        lower = tok.lower()
        if lower and lower in seen:
            dupes.append(tok)
        seen.add(lower)
    if dupes:
        warnings.append(f"keywords.txt contains duplicate keywords: {', '.join(dupes)}")
    if ", " in text:
        warnings.append("keywords.txt uses spaces after commas (wastes part of the 100-char App Store budget)")
    return errors, warnings


def validate_metadata_tree(
    metadata_root: Path,
    report: ValidationReport,
    *,
    canonical_privacy_url: str | None = CANONICAL_PRIVACY_URL,
    expected_repo: str | None = None,
) -> None:
    """Validate a fastlane/metadata directory tree."""
    if not metadata_root.is_dir():
        report.add_error("metadata.missing_dir", metadata_root, "Metadata directory does not exist")
        return

    locale_dirs = discover_locale_dirs(metadata_root)
    if not locale_dirs:
        report.add_error(
            "metadata.no_locales",
            metadata_root,
            "No locale directories (e.g. en-US or ios/en-US) found under metadata root",
        )
        return

    for locale_dir in locale_dirs:
        report.checked_locales.append(str(locale_dir))
        for req in REQUIRED_LOCALE_FILES:
            fpath = locale_dir / req
            if not fpath.is_file():
                report.add_error("metadata.missing_file", fpath, f"Missing required metadata file {req}")
                continue
            content = fpath.read_text(encoding="utf-8").strip()
            if not content:
                report.add_error("metadata.empty_file", fpath, f"{req} must not be empty")

        for filename, limit in FIELD_LIMITS.items():
            fpath = locale_dir / filename
            if not fpath.is_file():
                continue
            raw = fpath.read_text(encoding="utf-8").strip()
            if filename == "keywords.txt":
                kw_errs, kw_warns = validate_keywords(raw)
                for err in kw_errs:
                    report.add_error("metadata.keywords", fpath, err)
                for warn in kw_warns:
                    report.add_warning("metadata.keywords", fpath, warn)
            else:
                if len(raw) > limit:
                    report.add_error(
                        "metadata.char_limit",
                        fpath,
                        f"{filename} exceeds {limit} chars ({len(raw)} chars)",
                    )
                if filename in ("name.txt", "subtitle.txt") and ("\n" in raw or "\r" in raw):
                    report.add_error("metadata.multiline", fpath, f"{filename} must be a single line")

            for label, pattern in PLACEHOLDER_PATTERNS:
                if pattern.search(raw):
                    report.add_error(
                        "metadata.placeholder",
                        fpath,
                        f"{filename} contains unresolved placeholder ({label})",
                    )

        for url_file in URL_FILES:
            fpath = locale_dir / url_file
            if not fpath.is_file():
                continue
            raw = fpath.read_text(encoding="utf-8").strip()
            if not raw and url_file == "marketing_url.txt":
                continue
            err = validate_url(raw)
            if err:
                report.add_error("metadata.invalid_url", fpath, f"{url_file}: {err}")
                continue
            if url_file == "privacy_url.txt" and canonical_privacy_url and raw != canonical_privacy_url:
                report.add_warning(
                    "metadata.noncanonical_privacy_url",
                    fpath,
                    f"privacy_url.txt is {raw!r}; canonical Bierman Collective URL is {canonical_privacy_url!r}",
                )
            if url_file == "support_url.txt" and expected_repo:
                expected_support = f"https://github.com/{expected_repo}/issues"
                if raw != expected_support:
                    report.add_warning(
                        "metadata.noncanonical_support_url",
                        fpath,
                        f"support_url.txt is {raw!r}; canonical repo issues URL is {expected_support!r}",
                    )

        # Check review_information/notes.txt at either metadata_root or platform sibling level
        review_candidates = (
            locale_dir.parent / "review_information" / "notes.txt",
            metadata_root / "review_information" / "notes.txt",
        )
        review_notes = next((p for p in review_candidates if p.is_file()), None)
        if review_notes is None:
            report.add_warning(
                "metadata.missing_review_notes",
                locale_dir.parent / "review_information" / "notes.txt",
                "Missing review_information/notes.txt for App Review walkthrough",
            )
        else:
            notes_text = review_notes.read_text(encoding="utf-8").strip()
            if not notes_text:
                report.add_error("metadata.empty_file", review_notes, "review_information/notes.txt must not be empty")
            for label, pattern in PLACEHOLDER_PATTERNS:
                if pattern.search(notes_text):
                    report.add_error(
                        "metadata.placeholder",
                        review_notes,
                        f"review_information/notes.txt contains unresolved placeholder ({label})",
                    )


def validate_privacy_manifest(
    manifest_path: Path,
    report: ValidationReport,
    *,
    expect_no_tracking: bool = True,
    expect_no_collected_data: bool = True,
) -> set[str]:
    """Validate a PrivacyInfo.xcprivacy plist and return the set of declared Required-Reason API categories."""
    declared_categories: set[str] = set()
    report.checked_manifests.append(str(manifest_path))

    if not manifest_path.is_file():
        report.add_error("privacy.missing_file", manifest_path, "PrivacyInfo.xcprivacy does not exist")
        return declared_categories

    try:
        data = plistlib.loads(manifest_path.read_bytes())
    except Exception as exc:
        report.add_error("privacy.invalid_plist", manifest_path, f"Invalid XML plist: {exc}")
        return declared_categories

    if not isinstance(data, dict):
        report.add_error("privacy.root_type", manifest_path, "PrivacyInfo.xcprivacy root must be a <dict>")
        return declared_categories

    required_keys: dict[str, type] = {
        "NSPrivacyTracking": bool,
        "NSPrivacyTrackingDomains": list,
        "NSPrivacyCollectedDataTypes": list,
        "NSPrivacyAccessedAPITypes": list,
    }
    for key, expected_type in required_keys.items():
        if key not in data:
            report.add_error("privacy.missing_key", manifest_path, f"Missing required top-level key {key}")
        elif not isinstance(data[key], expected_type):
            report.add_error(
                "privacy.wrong_type",
                manifest_path,
                f"Key {key} must be {expected_type.__name__}, got {type(data[key]).__name__}",
            )

    if expect_no_tracking and data.get("NSPrivacyTracking") is True:
        report.add_warning(
            "privacy.tracking_enabled",
            manifest_path,
            "NSPrivacyTracking is true (Bierman Collective standard is Data Not Collected / false)",
        )
    if expect_no_tracking and isinstance(data.get("NSPrivacyTrackingDomains"), list) and data["NSPrivacyTrackingDomains"]:
        report.add_warning(
            "privacy.tracking_domains",
            manifest_path,
            "NSPrivacyTrackingDomains is non-empty while expecting no tracking",
        )
    if (
        expect_no_collected_data
        and isinstance(data.get("NSPrivacyCollectedDataTypes"), list)
        and data["NSPrivacyCollectedDataTypes"]
    ):
        report.add_warning(
            "privacy.collected_data",
            manifest_path,
            "NSPrivacyCollectedDataTypes is non-empty (verify against App Privacy 'Data Not Collected' policy)",
        )

    api_types = data.get("NSPrivacyAccessedAPITypes")
    if isinstance(api_types, list):
        for idx, entry in enumerate(api_types):
            if not isinstance(entry, dict):
                report.add_error(
                    "privacy.api_entry_type",
                    manifest_path,
                    f"NSPrivacyAccessedAPITypes[{idx}] must be a dict",
                )
                continue
            category = entry.get("NSPrivacyAccessedAPIType")
            reasons = entry.get("NSPrivacyAccessedAPITypeReasons")
            if not isinstance(category, str) or not category:
                report.add_error(
                    "privacy.api_category_missing",
                    manifest_path,
                    f"NSPrivacyAccessedAPITypes[{idx}] missing NSPrivacyAccessedAPIType string",
                )
                continue
            if category not in REQUIRED_REASON_API_REGISTRY:
                report.add_error(
                    "privacy.unknown_api_category",
                    manifest_path,
                    f"Unknown NSPrivacyAccessedAPIType {category!r}",
                )
                continue
            declared_categories.add(category)
            if not isinstance(reasons, list) or not reasons:
                report.add_error(
                    "privacy.api_reasons_empty",
                    manifest_path,
                    f"{category} must declare at least one NSPrivacyAccessedAPITypeReasons code",
                )
                continue
            valid_reasons = REQUIRED_REASON_API_REGISTRY[category]
            for reason in reasons:
                if not isinstance(reason, str) or reason not in valid_reasons:
                    report.add_error(
                        "privacy.invalid_reason_code",
                        manifest_path,
                        f"Invalid reason code {reason!r} for {category}; allowed: {sorted(valid_reasons)}",
                    )

    return declared_categories


def scan_sources_for_required_reason_apis(source_dirs: list[Path]) -> dict[str, list[str]]:
    """Scan Swift/ObjC source files and return {category: [path:line, ...]}."""
    hits: dict[str, list[str]] = {}
    for root in source_dirs:
        if not root.exists():
            continue
        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file() or file_path.suffix not in SOURCE_EXTENSIONS:
                continue
            if any(part in SKIP_DIR_NAMES or part.endswith("Tests") for part in file_path.parts):
                continue
            try:
                lines = file_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for line_no, line in enumerate(lines, start=1):
                stripped = line.lstrip()
                if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
                    continue
                for category, patterns in SOURCE_API_PATTERNS.items():
                    if any(pat.search(line) for pat in patterns):
                        hits.setdefault(category, []).append(f"{file_path}:{line_no}")
                        break
    return hits


def validate_all(
    *,
    metadata_dirs: list[Path],
    privacy_manifests: list[Path],
    source_dirs: list[Path],
    canonical_privacy_url: str | None = CANONICAL_PRIVACY_URL,
    expected_repo: str | None = None,
    strict_warnings: bool = False,
) -> ValidationReport:
    report = ValidationReport()

    for mdir in metadata_dirs:
        validate_metadata_tree(
            mdir,
            report,
            canonical_privacy_url=canonical_privacy_url,
            expected_repo=expected_repo,
        )

    declared_union: set[str] = set()
    for manifest in privacy_manifests:
        declared_union |= validate_privacy_manifest(manifest, report)

    if source_dirs:
        detected = scan_sources_for_required_reason_apis(source_dirs)
        report.detected_api_categories = {k: v[:5] for k, v in detected.items()}
        if privacy_manifests:
            for category, locations in sorted(detected.items()):
                if category not in declared_union:
                    sample = ", ".join(locations[:3])
                    report.add_error(
                        "privacy.undeclared_required_reason_api",
                        sample,
                        f"Source code uses {category} ({len(locations)} hit(s), e.g. {sample}) "
                        "but no PrivacyInfo.xcprivacy manifest declares it",
                    )

    if strict_warnings and report.warnings:
        for warn in report.warnings:
            report.errors.append(
                Issue("error", warn.code, warn.path, f"[strict-warnings] {warn.message}")
            )

    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate App Store fastlane metadata and PrivacyInfo.xcprivacy manifests."
    )
    parser.add_argument(
        "--metadata-dir",
        action="append",
        default=[],
        help="Path to a fastlane/metadata directory (repeatable).",
    )
    parser.add_argument(
        "--privacy-manifest",
        action="append",
        default=[],
        help="Path to a PrivacyInfo.xcprivacy plist (repeatable).",
    )
    parser.add_argument(
        "--scan-sources",
        action="append",
        default=[],
        help="Directory of Swift/ObjC sources to cross-check against PrivacyInfo.xcprivacy (repeatable).",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="Expected GitHub owner/repo slug (e.g. andrew-bierman/miradita) for canonical support URL checks.",
    )
    parser.add_argument(
        "--privacy-url",
        default=CANONICAL_PRIVACY_URL,
        help=f"Canonical privacy URL (default: {CANONICAL_PRIVACY_URL}; pass empty string to skip).",
    )
    parser.add_argument(
        "--strict-warnings",
        action="store_true",
        help="Treat warnings as errors.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON report to stdout.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.metadata_dir and not args.privacy_manifest:
        print(
            "Provide at least one --metadata-dir or --privacy-manifest to validate.",
            file=sys.stderr,
        )
        return 2

    report = validate_all(
        metadata_dirs=[Path(p) for p in args.metadata_dir],
        privacy_manifests=[Path(p) for p in args.privacy_manifest],
        source_dirs=[Path(p) for p in args.scan_sources],
        canonical_privacy_url=args.privacy_url or None,
        expected_repo=args.repo,
        strict_warnings=args.strict_warnings,
    )

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for warn in report.warnings:
            print(f"WARN  [{warn.code}] {warn.path}: {warn.message}")
        for err in report.errors:
            print(f"ERROR [{err.code}] {err.path}: {err.message}", file=sys.stderr)
        status = "OK" if report.ok else "FAILED"
        print(
            f"{status}: checked {len(report.checked_locales)} locale(s), "
            f"{len(report.checked_manifests)} privacy manifest(s), "
            f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)."
        )

    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
