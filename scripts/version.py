#!/usr/bin/env python3
"""Pick, stamp and tag the next version of a repository from the commits merged since the last tag.

The git tag is the version. On branches every declared version field reads 0.0.0; the tag points
at a child commit, outside the branch, whose fields carry the number. The branch itself is never
written to. The fields are declared in .github/version.json (see README.md, "version.yml"). With no
fields, the tag points at the merged commit itself.

    version.py check                # every declared field reads 0.0.0
    version.py check 1.2.3          # every declared field reads 1.2.3, for use on a tag
    version.py next                 # print the next version, or nothing
    version.py stamp 1.2.3          # write 1.2.3 into the working tree
    version.py release              # build the stamped commit, print it as JSON, push nothing
    version.py release --push       # also tag it and push the tag
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

CONFIG = ".github/version.json"
PLACEHOLDER = (0, 0, 0)
PUSH_ATTEMPTS = 5
BOT = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"

NONE, PATCH, MINOR, BREAKING = range(4)
LEVEL_NAMES = ("none", "patch", "minor", "breaking")

NONE_TYPES = {"docs", "test", "ci", "style"}
NONE_EMOJI = set("📝✅🧪👷💚📸💡📄🔖🙈")
SHORTCODES = {
    ":boom:": "💥",
    ":sparkles:": "✨",
    ":memo:": "📝",
    ":white_check_mark:": "✅",
    ":test_tube:": "🧪",
    ":construction_worker:": "👷",
    ":green_heart:": "💚",
    ":camera_flash:": "📸",
    ":bulb:": "💡",
    ":page_facing_up:": "📄",
    ":bookmark:": "🔖",
    ":see_no_evil:": "🙈",
}

Version = tuple[int, int, int]
VERSION_RE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)
HEAD_RE = re.compile(r"(?::\w+:|[^\w\s]|\s)*")
TYPE_RE = re.compile(r"([A-Za-z]+)(?:\([^)]*\))?(!)?:")
BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:(?=\s|\Z)", re.MULTILINE)


class VersionError(Exception):
    """A problem the person running this has to fix."""


def parse_version(text: str) -> Version:
    match = VERSION_RE.fullmatch(text)
    if not match:
        raise VersionError(f"{text!r} is not a version like 1.2.3")
    return (int(match[1]), int(match[2]), int(match[3]))


def show(version: Version) -> str:
    return ".".join(map(str, version))


def android_code(version: Version) -> str:
    major, minor, patch = version
    if minor > 999 or patch > 999:
        raise VersionError(f"{show(version)} does not fit an Android versionCode: minor and patch stop at 999")
    return str(major * 1_000_000 + minor * 1_000 + patch)


# --- commit messages -------------------------------------------------------


def commit_level(message: str) -> int:
    """How far one commit moves the version, from its gitmoji, its conventional type, or both."""
    subject = message.strip().partition("\n")[0].replace("\N{VARIATION SELECTOR-16}", "")
    head = HEAD_RE.match(subject)[0]
    for code, emoji in SHORTCODES.items():
        head = head.replace(code, emoji)
    match = TYPE_RE.match(subject, HEAD_RE.match(subject).end())
    kind, bang = (match[1].lower(), match[2]) if match else ("", None)

    if "💥" in head or bang or BREAKING_FOOTER_RE.search(message):
        return BREAKING
    if kind in NONE_TYPES:
        return NONE
    if kind == "feat" or "✨" in head:
        return MINOR
    # `chore` says nothing about what changed, so the emoji decides.
    if kind in ("", "chore") and NONE_EMOJI & set(head):
        return NONE
    return PATCH


def plain(text: str) -> str:
    """Text from a commit, made safe to print: a runner obeys commands it finds in the log."""
    return re.sub(r"[\x00-\x1f\x7f]", " ", text).replace("##[", "## [")


# --- configuration ---------------------------------------------------------


@dataclass(frozen=True)
class Field:
    file: str
    match: re.Pattern[str]
    android: bool

    def value(self, version: Version) -> str:
        return android_code(version) if self.android else show(version)

    def spans(self, text: str) -> list[tuple[int, int]]:
        spans = [found.span(1) for found in self.match.finditer(text)]
        if not spans:
            raise VersionError(f"{CONFIG}: {self.match.pattern!r} matches nothing in {self.file}")
        if (-1, -1) in spans:
            raise VersionError(f"{CONFIG}: {self.match.pattern!r} matches {self.file} without its group")
        return spans

    def write(self, text: str, version: Version) -> str:
        value = self.value(version)
        for start, end in reversed(self.spans(text)):
            text = text[:start] + value + text[end:]
        return text


@dataclass(frozen=True)
class Dispatch:
    workflow: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    kind: str
    start: Version
    fields: tuple[Field, ...]
    ships: tuple[str, ...]
    dispatch: tuple[Dispatch, ...]


def _keys(value: Any, where: str, required: set[str], optional: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise VersionError(f"{CONFIG}: {where} must be an object")
    if unknown := value.keys() - required - optional:
        raise VersionError(f"{CONFIG}: {where} has unknown keys: {', '.join(sorted(unknown))}")
    if missing := required - value.keys():
        raise VersionError(f"{CONFIG}: {where} needs: {', '.join(sorted(missing))}")
    return value


def _list(value: Any, where: str, empty: bool = False) -> list[Any]:
    if empty and value == []:
        return []
    if not isinstance(value, list) or not value:
        raise VersionError(f"{CONFIG}: {where} must be a list with at least one entry")
    return value


def _globs(value: Any, where: str) -> tuple[str, ...]:
    return tuple(_text(item, where) for item in _list(value, where))


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise VersionError(f"{CONFIG}: {where} must be text")
    return value


def _field(value: Any, where: str) -> Field:
    raw = _keys(value, where, {"file", "match"}, {"as"})
    file = _text(raw["file"], f"{where}.file")
    path = PurePosixPath(file)
    if path.is_absolute() or ".." in path.parts:
        raise VersionError(f"{CONFIG}: {where}.file must be a path inside the repository")
    try:
        pattern = re.compile(_text(raw["match"], f"{where}.match"), re.MULTILINE)
    except re.error as error:
        raise VersionError(f"{CONFIG}: {where}.match is not a valid pattern: {error}") from None
    if pattern.groups != 1:
        raise VersionError(f"{CONFIG}: {where}.match needs exactly one capture group, not {pattern.groups}")
    if raw.get("as", "android-code") != "android-code":
        raise VersionError(f'{CONFIG}: {where}.as can only be "android-code"')
    return Field(str(path), pattern, "as" in raw)


def _dispatch(value: Any, where: str) -> Dispatch:
    raw = _keys(value, where, {"workflow"}, {"paths"})
    workflow = _text(raw["workflow"], f"{where}.workflow")
    if not re.fullmatch(r"\w[\w.-]*\.ya?ml", workflow, re.ASCII):
        raise VersionError(f"{CONFIG}: {where}.workflow must be a workflow file name")
    return Dispatch(workflow, _globs(raw["paths"], f"{where}.paths") if "paths" in raw else ())


def parse_config(text: str) -> Config:
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise VersionError(f"{CONFIG} is not valid JSON: {error}") from None
    raw = _keys(raw, "the file", {"kind", "start", "files"}, {"ships", "dispatch"})
    if raw["kind"] not in ("app", "package"):
        raise VersionError(f'{CONFIG}: kind must be "app" or "package"')
    start = parse_version(_text(raw["start"], "start"))
    if start == PLACEHOLDER:
        raise VersionError(f"{CONFIG}: start must be above 0.0.0")
    return Config(
        kind=raw["kind"],
        start=start,
        fields=tuple(_field(item, f"files[{i}]") for i, item in enumerate(_list(raw["files"], "files", empty=True))),
        ships=_globs(raw["ships"], "ships") if "ships" in raw else (),
        dispatch=tuple(
            _dispatch(item, f"dispatch[{i}]")
            for i, item in enumerate(_list(raw["dispatch"], "dispatch") if "dispatch" in raw else [])
        ),
    )


# --- git -------------------------------------------------------------------


@dataclass(frozen=True)
class Tag:
    version: Version
    commit: str
    stamped_on: str | None  # the parent, when this script made the commit

    @property
    def name(self) -> str:
        return f"v{show(self.version)}"


class Repo:
    def __init__(self, root: Path, branch: str | None = None) -> None:
        self.root = root
        if branch is None:
            head = self.git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
            branch = head.stdout.decode().strip().removeprefix("origin/") or "main"
        self.branch = branch

    def git(self, *args: str, check: bool = True, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(["git", *args], cwd=self.root, capture_output=True, **kwargs)
        if check and result.returncode:
            raise VersionError(f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
        return result

    def out(self, *args: str, **kwargs: Any) -> str:
        return self.git(*args, **kwargs).stdout.decode(errors="replace").strip()

    def is_ancestor(self, older: str, newer: str) -> bool:
        result = self.git("merge-base", "--is-ancestor", older, newer, check=False)
        if result.returncode > 1:
            raise VersionError(f"git merge-base failed: {result.stderr.decode(errors='replace').strip()}")
        return result.returncode == 0

    def tags(self, *filters: str) -> list[Tag]:
        """The vX.Y.Z tags, highest first."""
        fields = ("refname:strip=2", "objectname", "parent", "contents:subject", "*objectname", "*parent", "*contents:subject")
        form = "%00".join(f"%({field})" for field in fields)
        found = []
        for line in self.out("for-each-ref", f"--format={form}", *filters, "refs/tags/v*").splitlines():
            name, *direct, commit, parents, subject = line.split("\0")
            if not (match := VERSION_RE.fullmatch(name[1:])):
                continue
            if not commit:  # a lightweight tag
                commit, parents, subject = direct
            stamped = subject == f"🔖 {name}" and parents and " " not in parents
            found.append(Tag(parse_version(match[0]), commit, parents if stamped else None))
        return sorted(found, key=lambda tag: tag.version, reverse=True)

    def base(self, tag: Tag, tip: str) -> str | None:
        """The commit on tip's history that the tag released, or None when it belongs elsewhere."""
        for commit in (tag.commit, tag.stamped_on):
            if commit and self.is_ancestor(commit, tip):
                return commit
        return None

    def changed(self, base: str | None, target: str, globs: tuple[str, ...]) -> bool:
        base = base or self.out("hash-object", "-t", "tree", "--stdin", input=b"")
        return bool(self.out("diff", "--name-only", base, target, "--", *(f":(glob){glob}" for glob in globs)))

    def read(self, commit: str, file: str) -> tuple[str, bytes]:
        entry = self.out("ls-tree", commit, "--", file)
        mode = entry.partition(" ")[0]
        if mode not in ("100644", "100755"):
            raise VersionError(f"{file} is not a file in {commit[:9]}")
        return mode, self.git("cat-file", "blob", f"{commit}:{file}").stdout


# --- the next version ------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    version: Version | None
    reason: str
    base: str | None = None
    tag: Tag | None = None  # set when the target itself is already released


def plan(repo: Repo, target: str, config: Config) -> Plan:
    if repo.out("rev-parse", "--is-shallow-repository") == "true":
        raise VersionError("this is a shallow clone; fetch the full history and the tags first")

    remote_tip = f"refs/remotes/origin/{repo.branch}"
    tip = remote_tip if repo.git("rev-parse", "-q", "--verify", remote_tip, check=False).returncode == 0 else target
    for tag in repo.tags(f"--contains={target}"):
        base = repo.base(tag, tip)
        if base == target:
            return Plan(None, f"{target[:9]} is already released as {tag.name}", tag=tag)
        if base and repo.is_ancestor(target, base):
            return Plan(None, f"{target[:9]} is already covered by {tag.name}")

    last, base = last_release(repo, target)
    since = f"since {last.name}" if last else "in a repository without a version tag"
    commits = repo.git("log", "-z", "--no-merges", "--format=%h%n%B", f"{base}..{target}" if base else target)
    level, reason = NONE, ""
    for entry in filter(None, commits.stdout.decode(errors="replace").split("\0")):
        sha, _, message = entry.partition("\n")
        if (found := commit_level(message)) > level:
            level, reason = found, f"{sha} {plain(message.strip().partition(chr(10))[0])}"
    if level == NONE and config.ships and repo.changed(base, target, config.ships):
        level, reason = PATCH, "a file listed under ships changed"
    if level == NONE and last and config.start > last.version:
        return Plan(config.start, f"start in {CONFIG} is above {last.name}", base)
    if level == NONE:
        return Plan(None, f"nothing that ships was merged {since}", base)

    reason = f"{LEVEL_NAMES[level]} {since}: {reason}"
    if last is None or config.start > last.version:
        return Plan(config.start, f"start in {CONFIG}; {reason}", base)
    major, minor, patch = last.version
    if level == PATCH:
        return Plan((major, minor, patch + 1), reason, base)
    if level == BREAKING and config.kind == "package" and major >= 1:
        raise VersionError(
            f"{reason}. A breaking change in a published package needs a person to choose the number: "
            f'set "start" in {CONFIG} to {major + 1}.0.0, or to the version you want, in a pull request.'
        )
    return Plan((major, minor + 1, 0), reason, base)


def last_release(repo: Repo, target: str, below: Version | None = None) -> tuple[Tag | None, str | None]:
    for tag in repo.tags():
        if (below is None or tag.version < below) and (base := repo.base(tag, target)):
            return tag, base
    return None, None


# --- commands --------------------------------------------------------------


def problems(config: Config, version: Version, read: Any) -> list[str]:
    """Every declared field that does not hold the version."""
    found = []
    for field in config.fields:
        text, want = read(field.file), field.value(version)
        wrong = {text[start:end] for start, end in field.spans(text)} - {want}
        found += [f"{field.file} says {value}, not {want}" for value in sorted(wrong)]
    return found


def read_file(root: Path, file: str) -> str:
    try:
        return (root / file).read_bytes().decode()
    except OSError as error:
        raise VersionError(f"cannot read {file}: {error.strerror}") from None


def check(root: Path, version: Version) -> None:
    config = parse_config(read_file(root, CONFIG))
    if wrong := problems(config, version, lambda file: read_file(root, file)):
        fix = (
            f"Put 0.0.0 back: the number is chosen when a pull request merges. "
            f'To choose the next one yourself, edit "start" in {CONFIG}.'
            if version == PLACEHOLDER
            else "The tag and its files must agree."
        )
        raise VersionError(f"{'; '.join(wrong)}. {fix}")
    if version == PLACEHOLDER:  # find a pattern that cannot hold a real number now, not after the merge
        for sample in (config.start, (10, 20, 30)):
            stamped(config, sample, lambda file: read_file(root, file))


def stamp(root: Path, version: Version) -> None:
    refuse_placeholder(version)
    config = parse_config(read_file(root, CONFIG))
    for file, text in stamped(config, version, lambda file: read_file(root, file)).items():
        (root / file).write_bytes(text.encode())


def refuse_placeholder(version: Version) -> None:
    if version == PLACEHOLDER:
        raise VersionError("0.0.0 marks a development build and is never released")


def stamped(config: Config, version: Version, read: Any) -> dict[str, str]:
    """The declared files with the version written in, checked again after writing."""
    texts: dict[str, str] = {}
    for field in config.fields:
        texts[field.file] = field.write(texts.get(field.file) or read(field.file), version)
    if wrong := problems(config, version, texts.__getitem__):
        raise VersionError(f"stamping did not take: {'; '.join(wrong)}")
    return texts


def stamped_commit(repo: Repo, target: str, config: Config, version: Version, identity: dict[str, str]) -> str:
    """Commit the stamped files as a child of target, without touching the checkout or its index."""
    modes: dict[str, str] = {}

    def read(file: str) -> str:
        modes[file], content = repo.read(target, file)
        return content.decode()

    texts = stamped(config, version, read)
    index = repo.out("rev-parse", "--path-format=absolute", "--git-path", f"version-index-{os.getpid()}")
    env = {**os.environ, **identity, "GIT_INDEX_FILE": index}
    try:
        repo.git("read-tree", target, env=env)
        for file, text in texts.items():
            blob = repo.out("hash-object", "-w", "--stdin", input=text.encode())
            repo.git("update-index", "--cacheinfo", f"{modes[file]},{blob},{file}", env=env)
        tree = repo.out("write-tree", env=env)
    finally:
        Path(index).unlink(missing_ok=True)
    return repo.out("commit-tree", tree, "-p", target, input=f"🔖 v{show(version)}\n".encode(), env=env)


def push_tag(repo: Repo, name: str, commit: str, tagger: str) -> bool:
    """Push an annotated tag. False when the name was taken in the meantime."""
    body = f"object {commit}\ntype commit\ntag {name}\ntagger {tagger}\n\n{name}\n"
    tag = repo.out("mktag", input=body.encode())
    ref = f"refs/tags/{name}"
    pushed = repo.git("push", "--quiet", "--no-verify", "origin", f"{tag}:{ref}", check=False)
    if pushed.returncode:
        remote = repo.out("ls-remote", "origin", ref).partition("\t")[0]
        if not remote:
            raise VersionError(f"cannot push {name}: {pushed.stderr.decode(errors='replace').strip()}")
        if remote != tag:
            return False
    repo.git("update-ref", ref, tag)
    return True


def release(repo: Repo, target: str, push: bool) -> dict[str, Any]:
    target = repo.out("rev-parse", "--verify", f"{target}^{{commit}}")
    config = parse_config(repo.read(target, CONFIG)[1].decode())
    for _ in range(PUSH_ATTEMPTS):
        if push:
            # Forced, so a moved tag such as v1 cannot stop the fetch: the remote's tags are the ones that count.
            branch = f"+refs/heads/{repo.branch}:refs/remotes/origin/{repo.branch}"
            repo.git("fetch", "--quiet", "--no-tags", "origin", branch, "+refs/tags/v*:refs/tags/v*")
            if not repo.is_ancestor(target, f"refs/remotes/origin/{repo.branch}"):
                raise VersionError(f"{target[:9]} is not on origin/{repo.branch}; only merged commits are released")
        chosen = plan(repo, target, config)
        result: dict[str, Any] = {"version": None, "tag": None, "commit": None, "created": False, "dispatch": []}
        result["reason"] = chosen.reason
        if chosen.tag:  # a rerun: report the release again, so its follow-ups can still be started
            _, base = last_release(repo, target, below=chosen.tag.version)
            result.update(version=show(chosen.tag.version), tag=chosen.tag.name, commit=chosen.tag.commit)
        elif chosen.version:
            refuse_placeholder(chosen.version)
            base, name = chosen.base, f"v{show(chosen.version)}"
            if any(tag.name == name for tag in repo.tags()):
                raise VersionError(f"{name} already exists on a commit outside this branch. Raise start in {CONFIG}.")
            now = f"{int(time.time())} +0000"
            identity = {
                f"GIT_{role}_{key}": value
                for role in ("AUTHOR", "COMMITTER")
                for key, value in (("NAME", BOT), ("EMAIL", BOT_EMAIL), ("DATE", now))
            }
            # Without fields there is nothing to stamp, so the merged commit itself is tagged.
            commit = stamped_commit(repo, target, config, chosen.version, identity) if config.fields else target
            if push and not push_tag(repo, name, commit, f"{BOT} <{BOT_EMAIL}> {now}"):
                continue
            result.update(version=show(chosen.version), tag=name, commit=commit, created=push)
        else:
            return result
        result["dispatch"] = [
            item.workflow for item in config.dispatch if not item.paths or repo.changed(base, target, item.paths)
        ]
        return result
    raise VersionError(f"another release took the tag {PUSH_ATTEMPTS} times in a row; run this again")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("."), help="a folder in the repository (default: here)")
    parser.add_argument("--branch", help="the default branch (default: what origin/HEAD names, or main)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next", help="print the next version, or nothing")
    commands.add_parser("check", help="check the declared fields").add_argument("version", nargs="?", default="0.0.0")
    commands.add_parser("stamp", help="write a version into the working tree").add_argument("version")
    commands.add_parser("release", help="build the release commit").add_argument(
        "--push", action="store_true", help="tag it and push the tag"
    )
    args = parser.parse_args(argv)
    try:
        repo = Repo(args.root, args.branch)
        repo.root = Path(repo.out("rev-parse", "--show-toplevel"))
        if args.command == "check":
            check(repo.root, parse_version(args.version.removeprefix("v")))
        elif args.command == "stamp":
            stamp(repo.root, parse_version(args.version.removeprefix("v")))
        elif args.command == "next":
            head = repo.out("rev-parse", "--verify", "HEAD^{commit}")
            chosen = plan(repo, head, parse_config(repo.read(head, CONFIG)[1].decode()))
            print(chosen.reason, file=sys.stderr)
            if chosen.version:
                print(show(chosen.version))
        else:
            print(json.dumps(release(repo, "HEAD", args.push), ensure_ascii=False, indent=2))
    except VersionError as error:
        prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "version.py: "
        print(prefix + plain(str(error)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
