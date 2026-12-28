"""Bump package versions and dispatch the GitHub Actions release workflow."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("indexer", "mcp")
STABLE_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
RELEASE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-(?:a|alpha|b|beta|c|pre|preview|rc|dev)[.-]?[0-9]+)?$")


class ReleaseError(RuntimeError):
    """An expected precondition or release command failed."""


def run(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=ROOT,
            check=True,
            text=True,
            capture_output=capture,
        )
    except FileNotFoundError as error:
        raise ReleaseError(f"Required command not found: {command[0]}") from error
    except subprocess.CalledProcessError as error:
        details = (error.stderr or error.stdout or "").strip()
        message = f"Command failed ({error.returncode}): {' '.join(command)}"
        if details:
            message += f"\n{details}"
        raise ReleaseError(message) from error


def origin_repository() -> str:
    remote_url = run(
        ["git", "remote", "get-url", "origin"],
        capture=True,
    ).stdout.strip()
    if "://" in remote_url:
        parsed_url = urlsplit(remote_url)
        host = parsed_url.hostname
        path = parsed_url.path
    else:
        scp_remote = re.fullmatch(r"(?:[^@/:]+@)?([^:]+):(.+)", remote_url)
        if scp_remote is None:
            raise ReleaseError("Could not determine the GitHub repository from origin.")
        host, path = scp_remote.groups()

    parts = path.strip("/").removesuffix(".git").split("/")
    if not host or len(parts) != 2 or not all(parts):
        raise ReleaseError("Could not determine the GitHub repository from origin.")

    owner, repository = parts
    if host.lower() in {"github.com", "www.github.com"}:
        return f"github.com/{owner}/{repository}"
    return f"{host}/{owner}/{repository}"


def check_preconditions() -> str:
    for command in ("git", "gh", "uv"):
        if shutil.which(command) is None:
            raise ReleaseError(f"Required command not found on PATH: {command}")

    repository = origin_repository()
    run(["gh", "auth", "status"])

    branch = run(["git", "branch", "--show-current"], capture=True).stdout.strip()
    if branch != "main":
        raise ReleaseError(f"Release from main only (current branch: {branch or 'detached HEAD'}).")

    if run(["git", "status", "--porcelain"], capture=True).stdout.strip():
        raise ReleaseError("Working tree must be clean before starting a release.")

    run(["git", "fetch", "origin", "--tags"])
    local = run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
    remote = run(["git", "rev-parse", "origin/main"], capture=True).stdout.strip()
    if local != remote:
        raise ReleaseError("main must match origin/main. Pull or push your changes, then retry.")
    return repository


def latest_tag_version(package: str) -> str:
    tags = run(["git", "tag", "--list", f"{package}-*"], capture=True).stdout.splitlines()
    versions: list[tuple[tuple[int, int, int], str]] = []
    for tag in tags:
        match = STABLE_VERSION.fullmatch(tag.removeprefix(f"{package}-"))
        if match:
            numbers = tuple(map(int, match.groups()))
            versions.append((numbers, ".".join(map(str, numbers))))
    if not versions:
        raise ReleaseError(f"No stable {package}-X.Y.Z release tag was found.")
    return max(versions)[1]


def bumped_version(version: str, release_type: str) -> str:
    major, minor, patch = map(int, version.split("."))
    if release_type == "major":
        return f"{major + 1}.0.0"
    if release_type == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def project_version(package: str) -> str:
    with (ROOT / package / "pyproject.toml").open("rb") as project_file:
        return tomllib.load(project_file)["project"]["version"]


def choose(prompt: str, choices: tuple[str, ...]) -> str:
    while True:
        print(prompt)
        for number, choice in enumerate(choices, start=1):
            print(f"  {number}) {choice}")
        answer = input("> ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]
        print("Choose one of the listed numbers.\n")


def choose_version(package: str, current: str, proposed: str) -> str:
    while True:
        answer = input(f"{package}: {current} -> {proposed}. Enter to accept, a custom version, or 'q' to cancel: ").strip()
        version = proposed if not answer else answer
        if version.lower() == "q":
            raise ReleaseError("Release cancelled.")
        if not RELEASE_VERSION.fullmatch(version):
            print("Enter a version like 1.2.3 or 1.2.3-rc.1.")
            continue
        current_base = tuple(map(int, current.split(".")))
        candidate_base = tuple(map(int, version.split("-", maxsplit=1)[0].split(".")))
        if candidate_base <= current_base:
            print(f"Version must be greater than the latest stable version, {current}.")
            continue
        existing_tag = f"{package}-{version}"
        tags = run(["git", "tag", "--list", existing_tag], capture=True).stdout.splitlines()
        if tags:
            print(f"Tag {existing_tag} already exists; choose another version.")
            continue
        return version


def update_project_version(package: str, version: str) -> None:
    project_file = ROOT / package / "pyproject.toml"
    with project_file.open(encoding="utf-8", newline="") as project:
        text = project.read()
    project_section = re.search(r"(?ms)^\[project\]\s*\n(.*?)(?=^\[|\Z)", text)
    if project_section is None:
        raise ReleaseError(f"No [project] section found in {project_file}.")
    updated_section, count = re.subn(
        r'(?m)^version[ \t]*=[ \t]*"[^"]+"[ \t]*\r?$',
        f'version = "{version}"',
        project_section.group(1),
        count=1,
    )
    if count != 1:
        raise ReleaseError(f"No project version field found in {project_file}.")
    text = text[: project_section.start(1)] + updated_section + text[project_section.end(1) :]
    project_file.write_text(text, encoding="utf-8", newline="")


def dispatch_release(
    package: str,
    version: str,
    *,
    repository: str,
    release_commit: str,
    watch: bool,
) -> None:
    result = run(
        [
            "gh",
            "workflow",
            "run",
            "release.yml",
            "--repo",
            repository,
            "--ref",
            "main",
            "-f",
            f"app-path={package}",
            "-f",
            f"release-version={version}",
            "-f",
            f"release-commit={release_commit}",
        ],
        capture=True,
    )
    output = result.stdout.strip()
    if output:
        print(output)
    run_id_match = re.search(r"/actions/runs/(\d+)", output)
    if watch and run_id_match:
        run(
            [
                "gh",
                "run",
                "watch",
                run_id_match.group(1),
                "--repo",
                repository,
                "--exit-status",
            ]
        )
    elif watch:
        raise ReleaseError(
            f"Could not identify the dispatched workflow run; check it with: gh run list --repo {repository} --workflow release.yml"
        )


def prepare_versions(releases: dict[str, str]) -> None:
    files = [ROOT / package / filename for package in releases for filename in ("pyproject.toml", "uv.lock")]
    snapshots = {file_path: file_path.read_bytes() for file_path in files}
    # Restore before re-raising any failure, including an interrupt during preparation.
    try:
        for package, version in releases.items():
            update_project_version(package, version)
            run(["uv", "lock", "--project", package])
    except BaseException:
        for file_path, contents in snapshots.items():
            file_path.write_bytes(contents)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="wait for each release workflow to finish")
    args = parser.parse_args()

    try:
        repository = check_preconditions()
        selected = choose("Which package do you want to release?", ("indexer", "mcp", "both"))
        packages = PACKAGES if selected == "both" else (selected,)
        release_type = choose("Release type?", ("major", "minor", "patch"))

        releases: dict[str, str] = {}
        for package in packages:
            current = latest_tag_version(package)
            proposed = bumped_version(current, release_type)
            print(f"{package} pyproject.toml currently says {project_version(package)}.")
            releases[package] = choose_version(package, current, proposed)

        print("\nRelease summary:")
        for package, version in releases.items():
            print(f"  {package}: {version}")
        if input("Update versions, push, and create the release(s)? [y/N] ").strip().lower() not in {
            "y",
            "yes",
        }:
            print("Release cancelled.")
            return 0

        prepare_versions(releases)

        changed_files = [f"{package}/{file}" for package in releases for file in ("pyproject.toml", "uv.lock")]
        run(["git", "add", "--", *changed_files])
        staged_files = run(
            ["git", "diff", "--cached", "--name-only"],
            capture=True,
        ).stdout.strip()
        if staged_files:
            summary = " and ".join(f"{package} {version}" for package, version in releases.items())
            run(["git", "commit", "-m", f"release: {summary}"])
            run(["git", "push", "origin", "main"])
        release_commit = run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()

        for package, version in releases.items():
            dispatch_release(
                package,
                version,
                repository=repository,
                release_commit=release_commit,
                watch=args.watch,
            )

    except (ReleaseError, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            print("\nRelease cancelled.", file=sys.stderr)
        else:
            print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
