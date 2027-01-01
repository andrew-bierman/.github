#!/usr/bin/env python3
"""Validate that a pull request title starts with a recognized Gitmoji.

Examples:
    check_gitmoji_title.py "✨ Add reusable CI workflows"
    check_gitmoji_title.py "🐛 fix(asc): reuse ready submission"
    PR_TITLE="📝 Update README" check_gitmoji_title.py
    check_gitmoji_title.py --list
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass

VARIATION_SELECTOR_16 = "\N{VARIATION SELECTOR-16}"

# Official gitmoji.dev catalog plus org-standard additions (shield, broom, gear).
GITMOJIS: tuple[tuple[str, str, str], ...] = (
    ("🎨", ":art:", "Improve structure / format of the code"),
    ("⚡️", ":zap:", "Improve performance"),
    ("🔥", ":fire:", "Remove code or files"),
    ("🐛", ":bug:", "Fix a bug"),
    ("🚑️", ":ambulance:", "Critical hotfix"),
    ("✨", ":sparkles:", "Introduce new features"),
    ("📝", ":memo:", "Add or update documentation"),
    ("🚀", ":rocket:", "Deploy stuff"),
    ("💄", ":lipstick:", "Add or update the UI and style files"),
    ("🎉", ":tada:", "Begin a project"),
    ("✅", ":white_check_mark:", "Add, update, or pass tests"),
    ("🔒️", ":lock:", "Fix security or privacy issues"),
    ("🔐", ":closed_lock_with_key:", "Add or update secrets"),
    ("🔖", ":bookmark:", "Release / version tags"),
    ("🚨", ":rotating_light:", "Fix compiler / linter warnings"),
    ("🚧", ":construction:", "Work in progress"),
    ("💚", ":green_heart:", "Fix CI build"),
    ("⬇️", ":arrow_down:", "Downgrade dependencies"),
    ("⬆️", ":arrow_up:", "Upgrade dependencies"),
    ("📌", ":pushpin:", "Pin dependencies to specific versions"),
    ("👷", ":construction_worker:", "Add or update CI build system"),
    ("📈", ":chart_with_upwards_trend:", "Add or update analytics or track code"),
    ("♻️", ":recycle:", "Refactor code"),
    ("➕", ":heavy_plus_sign:", "Add a dependency"),
    ("➖", ":heavy_minus_sign:", "Remove a dependency"),
    ("🔧", ":wrench:", "Add or update configuration files"),
    ("🔨", ":hammer:", "Add or update development scripts"),
    ("🌐", ":globe_with_meridians:", "Internationalization and localization"),
    ("✏️", ":pencil2:", "Fix typos"),
    ("💩", ":poop:", "Write bad code that needs to be improved"),
    ("⏪️", ":rewind:", "Revert changes"),
    ("🔀", ":twisted_rightwards_arrows:", "Merge branches"),
    ("📦️", ":package:", "Add or update compiled files or packages"),
    ("👽️", ":alien:", "Update code due to external API changes"),
    ("🚚", ":truck:", "Move or rename resources"),
    ("📄", ":page_facing_up:", "Add or update license"),
    ("💥", ":boom:", "Introduce breaking changes"),
    ("🍱", ":bento:", "Add or update assets"),
    ("♿️", ":wheelchair:", "Improve accessibility"),
    ("💡", ":bulb:", "Add or update comments in source code"),
    ("🍻", ":beers:", "Write code drunkenly"),
    ("💬", ":speech_balloon:", "Add or update text and literals"),
    ("🗃️", ":card_file_box:", "Perform database related changes"),
    ("🔊", ":loud_sound:", "Add or update logs"),
    ("🔇", ":mute:", "Remove logs"),
    ("👥", ":busts_in_silhouette:", "Add or update contributor(s)"),
    ("🚸", ":children_crossing:", "Improve user experience / usability"),
    ("🏗️", ":building_construction:", "Make architectural changes"),
    ("📱", ":iphone:", "Work on responsive design"),
    ("🤡", ":clown_face:", "Mock things"),
    ("🥚", ":egg:", "Add or update an easter egg"),
    ("🙈", ":see_no_evil:", "Add or update a .gitignore file"),
    ("📸", ":camera_flash:", "Add or update snapshots"),
    ("⚗️", ":alembic:", "Perform experiments"),
    ("🔍️", ":mag:", "Improve SEO"),
    ("🏷️", ":label:", "Add or update types"),
    ("🌱", ":seedling:", "Add or update seed files"),
    ("🚩", ":triangular_flag_on_post:", "Add, update, or remove feature flags"),
    ("🥅", ":goal_net:", "Catch errors"),
    ("💫", ":dizzy:", "Add or update animations and transitions"),
    ("🗑️", ":wastebasket:", "Deprecate code that needs to be cleaned up"),
    ("🛂", ":passport_control:", "Work on authorization, roles, and permissions"),
    ("🩹", ":adhesive_bandage:", "Simple fix for a non-critical issue"),
    ("🧐", ":monocle_face:", "Data exploration / inspection"),
    ("⚰️", ":coffin:", "Remove dead code"),
    ("🧪", ":test_tube:", "Add a failing test"),
    ("👔", ":necktie:", "Add or update business logic"),
    ("🩺", ":stethoscope:", "Add or update healthcheck"),
    ("🧱", ":bricks:", "Infrastructure related changes"),
    ("🧑‍💻", ":technologist:", "Improve developer experience"),
    ("💸", ":money_with_wings:", "Add sponsorships or money related infrastructure"),
    ("🧵", ":thread:", "Add or update multithreading or concurrency code"),
    ("🦺", ":safety_vest:", "Add or update validation code"),
    ("✈️", ":airplane:", "Improve offline support"),
    ("🛡️", ":shield:", "Add security guards or defensive hardening"),
    ("🧹", ":broom:", "Clean up or tidy repository"),
    ("⚙️", ":gear:", "Update settings or runtime configuration"),
)

SHORTCODE_PREFIX_RE = re.compile(r"^(:[A-Za-z0-9_+-]+:)(.*)$")
SHORTCODE_TOKEN_RE = re.compile(r"^:[A-Za-z0-9_+-]+:$")
REVERT_TITLE_RE = re.compile(r'^Revert "(.+)"$')


@dataclass(frozen=True)
class TitleCheckResult:
    valid: bool
    reason: str
    gitmoji: str | None = None
    subject: str = ""
    skipped: bool = False


def normalize_emoji(text: str) -> str:
    """Strip Unicode variation selector-16 so presentation variants match identically."""
    return text.replace(VARIATION_SELECTOR_16, "")


def plain(text: str) -> str:
    """Sanitize untrusted text before printing to GitHub Actions logs."""
    return re.sub(r"[\x00-\x1f\x7f]", " ", text).replace("##[", "## [")


def parse_token_list(raw: str) -> tuple[str, ...]:
    """Split a comma- or whitespace-separated list of tokens."""
    if not raw or not raw.strip():
        return ()
    return tuple(token for token in re.split(r"[\s,]+", raw.strip()) if token)


def _compile_emoji_pattern(emojis: Iterable[str]) -> re.Pattern[str]:
    normalized = sorted({normalize_emoji(emoji) for emoji in emojis if normalize_emoji(emoji)}, key=len, reverse=True)
    parts = [
        "".join(f"{re.escape(ch)}{re.escape(VARIATION_SELECTOR_16)}?" for ch in emoji)
        for emoji in normalized
    ]
    return re.compile(rf"^({'|'.join(parts)})(.*)$")


DEFAULT_EMOJIS: frozenset[str] = frozenset(normalize_emoji(emoji) for emoji, _, _ in GITMOJIS)
DEFAULT_SHORTCODES: frozenset[str] = frozenset(code.lower() for _, code, _ in GITMOJIS)
DEFAULT_EMOJI_RE = _compile_emoji_pattern(DEFAULT_EMOJIS)


def check_title(
    title: str,
    *,
    allow_shortcodes: bool = True,
    allow_revert: bool = True,
    extra_gitmojis: Iterable[str] = (),
    author: str = "",
    ignore_authors: Iterable[str] = (),
) -> TitleCheckResult:
    """Check whether a PR title begins with a valid Gitmoji followed by a subject."""
    clean_author = author.strip().lower()
    ignored = {entry.strip().lower() for entry in ignore_authors if entry and entry.strip()}
    if clean_author and clean_author in ignored:
        return TitleCheckResult(
            valid=True,
            skipped=True,
            reason=f"Skipped Gitmoji title check for ignored author '{author.strip()}'.",
        )

    if "\n" in title or "\r" in title:
        return TitleCheckResult(valid=False, reason="PR title must be a single line.")

    raw = title.strip()
    if not raw:
        return TitleCheckResult(valid=False, reason="PR title is empty.")

    if allow_revert and (revert_match := REVERT_TITLE_RE.fullmatch(raw)):
        subject = revert_match.group(1).strip()
        if subject:
            return TitleCheckResult(valid=True, reason="Allowed GitHub revert PR title.", subject=subject)

    extra_emojis: set[str] = set()
    extra_shortcodes: set[str] = set()
    for token in extra_gitmojis:
        cleaned = token.strip()
        if not cleaned:
            continue
        if SHORTCODE_TOKEN_RE.fullmatch(cleaned):
            extra_shortcodes.add(cleaned.lower())
        else:
            extra_emojis.add(normalize_emoji(cleaned))

    allowed_shortcodes = DEFAULT_SHORTCODES | extra_shortcodes

    if shortcode_match := SHORTCODE_PREFIX_RE.match(raw):
        code, remainder = shortcode_match.group(1), shortcode_match.group(2)
        if not allow_shortcodes:
            return TitleCheckResult(
                valid=False,
                reason=f"Gitmoji shortcodes are disabled; use a Unicode Gitmoji instead of '{code}'.",
            )
        if code.lower() not in allowed_shortcodes:
            return TitleCheckResult(
                valid=False,
                reason=f"Unknown Gitmoji shortcode '{code}'. Use a standard Gitmoji (for example: '✨ Add feature').",
            )
        return _validate_remainder(code, remainder)

    emoji_re = _compile_emoji_pattern(DEFAULT_EMOJIS | extra_emojis) if extra_emojis else DEFAULT_EMOJI_RE
    if emoji_match := emoji_re.match(raw):
        emoji, remainder = emoji_match.group(1), emoji_match.group(2)
        return _validate_remainder(emoji, remainder)

    return TitleCheckResult(
        valid=False,
        reason=(
            "PR title must start with a Gitmoji followed by a space and subject "
            "(for example: '✨ Add feature' or '🐛 Fix crash')."
        ),
    )


def _validate_remainder(prefix: str, remainder: str) -> TitleCheckResult:
    if not remainder.strip():
        return TitleCheckResult(
            valid=False,
            reason=f"PR title is missing a description after Gitmoji '{prefix}'.",
        )
    if not remainder[0].isspace():
        return TitleCheckResult(
            valid=False,
            reason=f"Add a space between Gitmoji '{prefix}' and the PR title subject.",
        )
    subject = remainder.strip()
    return TitleCheckResult(
        valid=True,
        reason=f"Valid Gitmoji PR title ({prefix}).",
        gitmoji=prefix,
        subject=subject,
    )


def format_gitmoji_list() -> str:
    return "\n".join(f"{emoji}  {code:<28} {desc}" for emoji, code, desc in GITMOJIS)


def _parse_bool_flag(parser: argparse.ArgumentParser, name: str, default: bool, help_text: str) -> None:
    parser.add_argument(
        f"--{name}",
        dest=name.replace("-", "_"),
        action=argparse.BooleanOptionalAction,
        default=default,
        help=help_text,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate that a pull request title starts with a recognized Gitmoji.",
    )
    parser.add_argument(
        "title",
        nargs="?",
        default=None,
        help="PR title to validate (defaults to the PR_TITLE environment variable when omitted)",
    )
    _parse_bool_flag(parser, "allow-shortcodes", True, "Accept :shortcode: Gitmoji prefixes (default: true)")
    _parse_bool_flag(parser, "allow-revert", True, 'Accept GitHub \'Revert "..."\' PR titles (default: true)')
    parser.add_argument(
        "--extra-gitmojis",
        default="",
        help="Comma- or whitespace-separated extra allowed Unicode emoji or :shortcodes:",
    )
    parser.add_argument(
        "--author",
        default=os.environ.get("PR_AUTHOR", ""),
        help="PR author login (defaults to PR_AUTHOR environment variable)",
    )
    parser.add_argument(
        "--ignore-authors",
        default="",
        help="Comma- or whitespace-separated author logins to exempt from the check",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print the built-in Gitmoji catalog and exit",
    )

    args = parser.parse_args(argv)
    if args.list:
        print(format_gitmoji_list())
        return 0

    title = args.title if args.title is not None else os.environ.get("PR_TITLE", "")
    result = check_title(
        title,
        allow_shortcodes=args.allow_shortcodes,
        allow_revert=args.allow_revert,
        extra_gitmojis=parse_token_list(args.extra_gitmojis),
        author=args.author,
        ignore_authors=parse_token_list(args.ignore_authors),
    )

    if result.valid:
        print(plain(result.reason))
        return 0

    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "check_gitmoji_title.py: "
    print(f"{prefix}{plain(result.reason)} (got: {plain(title)!r})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
