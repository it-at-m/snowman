"""Plan releases from a merged pull request or a manual workflow dispatch."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("mcp", "indexer")
STABLE_VERSION = re.compile(r"^([0-9]+)\.([0-9]+)\.([0-9]+)$")
RELEASE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-(?:a|alpha|b|beta|c|pre|preview|rc|dev)[.-]?[0-9]+)?$")
COMMIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$", re.IGNORECASE)
RELEASE_HEADING = re.compile(r"^##[ \t]+release[ \t]*$", re.IGNORECASE)
NEXT_SECTION = re.compile(r"^##[ \t]+")
TASK = re.compile(r"^(?P<indent>[ \t]*)[-*][ \t]+\[(?P<checked>[ xX])\][ \t]+(?P<label>[A-Za-z][A-Za-z0-9_-]*)[ \t]*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
BACKTICKS = re.compile(r"`+")


class ReleaseError(RuntimeError):
    """An invalid release request or a failed release-planning command."""


def _comment_start(line: str) -> int:
    """Find an HTML comment outside matched inline-code spans."""
    position = 0
    while (comment := line.find("<!--", position)) >= 0:
        opening = BACKTICKS.search(line, position, comment)
        if opening is None:
            return comment
        closing = next(
            (match for match in BACKTICKS.finditer(line, opening.end()) if match.group() == opening.group()),
            None,
        )
        position = closing.end() if closing else opening.end()
    return -1


def visible_release_lines(body: str) -> list[str]:
    """Exclude fenced examples and HTML comments from release selections."""
    lines: list[str] = []
    in_comment = False
    fence = ""
    for line in body.splitlines():
        match = FENCE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = ""
            continue
        # A fence's contents, including its info string, cannot start an HTML comment.
        if not in_comment and match and (match.group(1)[0] != "`" or "`" not in match.group(2)):
            fence = match.group(1)
            continue

        visible = ""
        while line:
            if in_comment:
                end = line.find("-->")
                if end < 0:
                    break
                line = line[end + 3 :]
                in_comment = False
            else:
                start = _comment_start(line)
                if start < 0:
                    visible += line
                    break
                visible += line[:start]
                line = line[start + 4 :]
                in_comment = True
        lines.append(visible)
    return lines


def parse_release_section(body: str) -> dict[str, str]:
    """Return package-to-bump selections from the PR's Release section.

    A missing section means no release was requested. If a section is present,
    selections must use the documented nested package/type checkbox structure.
    """
    lines = visible_release_lines(body)
    headings = [index for index, line in enumerate(lines) if RELEASE_HEADING.fullmatch(line)]
    if not headings:
        return {}
    if len(headings) > 1:
        raise ReleaseError("The PR description must contain only one '## Release' section.")

    start = headings[0] + 1
    end = next((index for index in range(start, len(lines)) if NEXT_SECTION.match(lines[index])), len(lines))
    selections: dict[str, str] = {}
    seen_packages: set[str] = set()
    current_package: str | None = None
    package_checked = False
    package_indent = -1
    checked_types: list[str] = []
    found_package = False

    def finish_package() -> None:
        if current_package is None:
            return
        if package_checked:
            if len(checked_types) != 1:
                raise ReleaseError(f"Select exactly one of major, minor, or patch under '{current_package}'.")
            selections[current_package] = checked_types[0]
        elif checked_types:
            raise ReleaseError(f"Check '{current_package}' to opt in to its release.")

    for line in lines[start:end]:
        task = TASK.fullmatch(line)
        if task is None:
            if re.match(r"^[ \t]*[-*][ \t]+\[[ xX]\]", line):
                raise ReleaseError(f"Malformed checkbox in the Release section: {line.strip()}")
            continue
        label = task.group("label").lower()
        checked = task.group("checked").lower() == "x"
        indent = len(task.group("indent").expandtabs(4))

        if label in PACKAGES:
            finish_package()
            found_package = True
            if indent != 0:
                raise ReleaseError(f"Package checkbox '{label}' must not be indented.")
            if label in seen_packages:
                raise ReleaseError(f"Package '{label}' appears more than once in the Release section.")
            seen_packages.add(label)
            current_package = label
            package_checked = checked
            package_indent = indent
            checked_types = []
        elif label in {"major", "minor", "patch"}:
            if current_package is None or indent <= package_indent:
                raise ReleaseError(f"Bump checkbox '{label}' must be nested under a package checkbox.")
            if checked:
                checked_types.append(label)
        else:
            raise ReleaseError(f"Unknown checkbox '{label}' in the Release section.")

    finish_package()
    if not found_package:
        raise ReleaseError("The Release section must contain mcp and/or indexer package checkboxes.")
    return selections


def _latest_stable_tag(package: str, tags: list[str] | None = None) -> tuple[str, str]:
    """Return the highest stable version and its actual Git tag."""
    if package not in PACKAGES:
        raise ReleaseError(f"Unknown package: {package}")
    if tags is None:
        try:
            result = subprocess.run(
                ["git", "tag", "--list", f"{package}-*"],
                cwd=ROOT,
                check=True,
                text=True,
                capture_output=True,
            )
        except (FileNotFoundError, subprocess.CalledProcessError) as error:
            raise ReleaseError(f"Could not list {package} release tags.") from error
        tags = result.stdout.splitlines()

    versions: list[tuple[tuple[int, int, int], str, str]] = []
    prefix = f"{package}-"
    for tag in tags:
        if not tag.startswith(prefix):
            continue
        match = STABLE_VERSION.fullmatch(tag.removeprefix(prefix))
        if match:
            parts = tuple(map(int, match.groups()))
            versions.append((parts, ".".join(map(str, parts)), tag))
    if not versions:
        raise ReleaseError(f"No stable {package}-X.Y.Z release tag was found.")
    _, version, tag = max(versions)
    return version, tag


def latest_tag_version(package: str, tags: list[str] | None = None) -> str:
    """Return the highest stable X.Y.Z version for a package."""
    return _latest_stable_tag(package, tags)[0]


def bumped_version(version: str, release_type: str) -> str:
    if release_type not in {"major", "minor", "patch"}:
        raise ReleaseError(f"Unknown release type: {release_type}")
    major, minor, patch = map(int, version.split("."))
    if release_type == "major":
        return f"{major + 1}.0.0"
    if release_type == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def stable_tag_for_commit(package: str, commit: str) -> str | None:
    """Find the stable package tag for a commit, supporting safe release retries."""
    if package not in PACKAGES:
        raise ReleaseError(f"Unknown package: {package}")
    try:
        result = subprocess.run(
            ["git", "tag", "--list", f"{package}-*"],
            cwd=ROOT,
            check=True,
            text=True,
            capture_output=True,
        )
        tags = result.stdout.splitlines()
        prefix = f"{package}-"
        versions: list[str] = []
        for tag in tags:
            version = tag.removeprefix(prefix)
            if not tag.startswith(prefix) or not STABLE_VERSION.fullmatch(version):
                continue
            target = subprocess.run(
                ["git", "rev-parse", "--verify", f"{tag}^{{commit}}"],
                cwd=ROOT,
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            if target.lower() == commit.lower():
                versions.append(version)
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise ReleaseError(f"Could not inspect {package} release tags.") from error

    if len(versions) > 1:
        raise ReleaseError(f"Multiple stable {package} tags point to commit {commit}; recover this release manually.")
    return versions[0] if versions else None


def next_release_version(package: str, release_type: str, commit: str) -> str:
    """Reuse a tag for this commit on retry; otherwise bump the latest stable tag."""
    existing = stable_tag_for_commit(package, commit)
    if existing is not None:
        return existing
    version, tag = _latest_stable_tag(package)
    try:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", f"refs/tags/{tag}", commit],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
    except FileNotFoundError as error:
        raise ReleaseError(f"Could not inspect the latest stable {package} tag.") from error
    if result.returncode == 1:
        raise ReleaseError(f"Release commit does not contain the latest stable {package} tag {tag}.")
    if result.returncode != 0:
        raise ReleaseError(f"Could not inspect the latest stable {package} tag {tag}.")
    return bumped_version(version, release_type)


def _validate_commit(commit: Any) -> str:
    if not isinstance(commit, str) or not COMMIT_SHA.fullmatch(commit):
        raise ReleaseError("The release commit must be a full Git commit SHA.")
    return commit.lower()


def create_release_plan(
    event_name: str,
    event: dict[str, Any],
    *,
    associated_pull_requests: list[dict[str, Any]] | None = None,
    manual_package: str = "",
    manual_version: str = "",
    workflow_ref: str = "",
    workflow_sha: str = "",
) -> list[dict[str, str]]:
    """Create matrix entries for automatic merged-PR or manual releases."""
    if event_name == "push":
        if event.get("ref") != "refs/heads/main" or event.get("deleted") is True:
            return []
        if associated_pull_requests is None:
            raise ReleaseError("Pull requests associated with the main commit were not provided.")
        merged_pull_requests = [
            pull_request
            for pull_request in associated_pull_requests
            if pull_request.get("state") == "closed"
            and pull_request.get("merged_at")
            and (pull_request.get("base") or {}).get("ref") == "main"
        ]
        if not merged_pull_requests:
            return []
        if len(merged_pull_requests) != 1:
            raise ReleaseError("Could not identify a unique merged PR for this main commit; recover manually.")

        pull_request = merged_pull_requests[0]
        body = pull_request.get("body") or ""
        if not isinstance(body, str):
            raise ReleaseError("The associated PR description is not valid text.")
        selections = parse_release_section(body)
        if not selections:
            return []
        commit = _validate_commit(event.get("after"))
        return [
            {
                "package": package,
                "release_type": selections[package],
                "commit": commit,
            }
            for package in PACKAGES
            if package in selections
        ]

    if event_name == "workflow_dispatch":
        if workflow_ref != "refs/heads/main":
            raise ReleaseError("Manual releases must be dispatched from main.")
        if manual_package not in PACKAGES:
            raise ReleaseError(f"Unknown package: {manual_package}")
        if not RELEASE_VERSION.fullmatch(manual_version):
            raise ReleaseError("Release version must be a semantic version like 1.2.3 or 1.2.3-rc.1.")
        commit = _validate_commit(workflow_sha)
        return [{"package": manual_package, "version": manual_version, "commit": commit}]

    raise ReleaseError(f"Unsupported release event: {event_name or '(empty)'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("plan", help="plan releases from the current GitHub event")
    version_parser = subparsers.add_parser("version", help="calculate the next package version")
    version_parser.add_argument("--package", choices=PACKAGES, required=True)
    version_parser.add_argument("--release-type", choices=("major", "minor", "patch"), required=True)
    version_parser.add_argument("--commit", required=True)
    args = parser.parse_args()

    try:
        if args.command == "version":
            commit = _validate_commit(args.commit)
            print(next_release_version(args.package, args.release_type, commit))
        else:
            event_path = os.environ.get("GITHUB_EVENT_PATH", "")
            with Path(event_path).open(encoding="utf-8") as event_file:
                event = json.load(event_file)
            associated_pull_requests = None
            if os.environ.get("GITHUB_EVENT_NAME", "") == "push":
                pull_requests_path = os.environ.get("RELEASE_PULL_REQUESTS_FILE", "")
                if not pull_requests_path:
                    raise ReleaseError("Associated PR data was not provided for the main push.")
                with Path(pull_requests_path).open(encoding="utf-8") as pull_requests_file:
                    associated_pull_requests = json.load(pull_requests_file)
                if not isinstance(associated_pull_requests, list):
                    raise ReleaseError("Associated PR data must be a JSON array.")
            releases = create_release_plan(
                os.environ.get("GITHUB_EVENT_NAME", ""),
                event,
                associated_pull_requests=associated_pull_requests,
                manual_package=os.environ.get("RELEASE_PACKAGE", ""),
                manual_version=os.environ.get("RELEASE_VERSION", ""),
                workflow_ref=os.environ.get("GITHUB_REF", ""),
                workflow_sha=os.environ.get("GITHUB_SHA", ""),
            )
            print(json.dumps(releases, separators=(",", ":")))
    except (OSError, json.JSONDecodeError, ReleaseError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
