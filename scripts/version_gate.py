#!/usr/bin/env python3
"""Pick the commit that may be tagged: the newest one since the last release whose required workflows passed.

It looks once and never waits, so no runner is held. The caller's `workflow_run` trigger runs it
again when a required workflow finishes (see README.md, "version.yml").

    version_gate.py --caller .github/workflows/version.yml ci.yml e2e.yml

Prints the commit, or nothing while the runs are still going. Fails when the branch head's run
failed, and when waiting would be for ever.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import version

PASSED, PENDING, MISSING = "success", "pending", "missing"
# How many runs are read per workflow, and so how far back a passing commit is looked for.
LOOK_BACK = 100
LIST_ATTEMPTS = 3


def unquote(text: str) -> str:
    text = text.strip()
    if text[:1] in ('"', "'"):
        return text[1:].partition(text[0])[0]
    return text.partition(" #")[0].strip()


def display_name(root: Path, workflow: str) -> str:
    """The name GitHub knows a workflow by, which is what `workflow_run` matches."""
    path = f".github/workflows/{workflow}"
    found = re.search(r"^name:[ \t]*(\S.*)$", version.read_file(root, path), re.MULTILINE)
    return unquote(found[1]) if found else path


def woken_by(caller: str) -> set[str]:
    """The names under on.workflow_run.workflows, read without a YAML library."""
    block = re.search(r"^([ \t]+)workflow_run:.*\n((?:(?:\1[ \t]+.*|[ \t]*(?:#.*)?)\n)+)", caller + "\n", re.MULTILINE)
    listed = block and re.search(
        r"^[ \t]*workflows:[ \t]*(?:\[(.*)\].*|(?:#.*)?((?:\n[ \t]*-.*)+))", block[2], re.MULTILINE
    )
    if not listed:
        return set()
    if listed[1] is not None:
        return {unquote(item) for item in re.findall(r""""[^"]*"|'[^']*'|[^,\s][^,]*""", listed[1])}
    return {unquote(line.strip().removeprefix("-")) for line in listed[2].split("\n") if line.strip()}


def not_woken(root: Path, caller: str, workflows: list[str]) -> list[str]:
    listed = woken_by(version.read_file(root, caller))
    return [name for name in (display_name(root, workflow) for workflow in workflows) if name not in listed]


def list_runs(workflow: str, branch: str) -> list[dict[str, Any]]:
    """The newest runs of a workflow on a branch, newest first."""
    command = ["gh", "run", "list", "--workflow", workflow, "--branch", branch, "--limit", str(LOOK_BACK)]
    command += ["--json", "headSha,status,conclusion,event"]
    for attempt in range(1, LIST_ATTEMPTS + 1):
        result = subprocess.run(command, capture_output=True, text=True)
        if not result.returncode:
            return json.loads(result.stdout)
        if attempt < LIST_ATTEMPTS:
            time.sleep(10 * attempt)
    raise version.VersionError(f"cannot list the runs of {workflow}: {version.plain(result.stderr.strip())}")


def states(runs: list[dict[str, Any]]) -> dict[str, str]:
    """For each commit, how its newest branch run stands."""
    found: dict[str, str] = {}
    for run in runs:
        # A pull request can have run on the same commit, against another base: only branch runs count.
        if run["event"] in ("push", "workflow_dispatch"):
            found.setdefault(run["headSha"], run["conclusion"] if run["status"] == "completed" else PENDING)
    return found


def candidates(repo: version.Repo, include_released: bool) -> list[str]:
    """The branch's commits that no release covers yet, newest first."""
    head = repo.out("rev-parse", "--verify", "HEAD^{commit}")
    _, base = version.last_release(repo, head)
    span = f"{base}..{head}" if base else head
    found = repo.out("rev-list", "--first-parent", f"--max-count={LOOK_BACK}", span).split()
    if include_released and base:  # a rerun: the release is reported again, so its follow-ups can start
        found.append(base)
    return found


def gate(repo: version.Repo, caller: str, workflows: list[str], include_released: bool = False) -> str | None:
    for workflow in workflows:
        if not (repo.root / ".github/workflows" / workflow).is_file():
            raise version.VersionError(f"wait_for names {workflow}, which is not in .github/workflows")
    unlisted = not_woken(repo.root, caller, workflows)
    commits = candidates(repo, include_released)
    by_workflow = {workflow: states(list_runs(workflow, repo.branch)) for workflow in workflows}
    ready = next(
        (commit for commit in commits if all(found.get(commit) == PASSED for found in by_workflow.values())), None
    )
    how = (
        f"Add to {caller}: on.workflow_run with workflows {json.dumps(unlisted)}, types [completed] "
        f"and branches [{repo.branch}]."
    )
    if ready:
        if unlisted:
            print(f"::warning::Nothing runs this again when a required workflow finishes. {how}", file=sys.stderr)
        return ready
    head = repo.out("rev-parse", "--verify", "HEAD^{commit}")
    waiting = []
    for workflow, found in by_workflow.items():
        state = found.get(head, MISSING)
        if state not in (PASSED, PENDING, MISSING):
            raise version.VersionError(f"{workflow} ended with '{state}' on {head}. Nothing was tagged.")
        if state != PASSED:
            waiting.append(f"{workflow} ({state})")
    if unlisted:
        raise version.VersionError(f"{head[:9]} cannot be tagged yet, and nothing would run this again. {how}")
    print(f"::notice::Not tagged yet. Waiting for {', '.join(waiting)} on {head[:9]}.", file=sys.stderr)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("."), help="the repository (default: here)")
    parser.add_argument("--branch", help="the default branch (default: what origin/HEAD names, or main)")
    parser.add_argument("--caller", required=True, help="the workflow file that calls version.yml")
    parser.add_argument("--include-released", action="store_true", help="allow the last released commit again")
    parser.add_argument("workflows", nargs="+", help="workflow files that must pass")
    args = parser.parse_args(argv)
    try:
        repo = version.Repo(args.root, args.branch)
        repo.root = Path(repo.out("rev-parse", "--show-toplevel"))
        if commit := gate(repo, args.caller, args.workflows, args.include_released):
            print(commit)
    except version.VersionError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
