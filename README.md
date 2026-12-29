# snow-search

This repository contains two Python projects and shared repository-level tooling.

## Repository Layout

| Path | Purpose |
| --- | --- |
| `indexer/` | Source-independent indexing pipeline for canonical documents, with ServiceNow as an example adapter. |
| `mcp/` | Python project for the MCP server used for retrieval over Qdrant. |
| `.pre-commit-config.yaml` | Repository-level pre-commit hook configuration. |
| `ruff.toml` | Shared Ruff linting and formatting configuration for both Python projects. |
| `pyproject.toml` | Root uv project for shared development tooling only. It is not an application package. |


Both Python projects keep their standard utility modules for logging, environment variable handling, and version reporting inside their own package:

- `indexer/src/utils/`
- `mcp/src/utils/`

## Python Environments

Both application projects have their own `pyproject.toml` and should be treated as separate Python environments. Keep project-specific `.env` files inside the relevant project directory and use the matching `.env.example` as the template.

Create or sync the indexer environment:

```bash
uv sync --project indexer
```

Create or sync the MCP environment:

```bash
uv sync --project mcp
```

Run the indexer project entry point:

```bash
uv run --directory indexer python -m src.main
```

Run the MCP project entry point:

```bash
uv run --project mcp python -m src.main
```

## Shared Tooling

Repository-level tooling remains at the repository root because it applies to both Python projects.

Sync the root tooling environment:

```bash
uv sync
```

Install pre-commit hooks:

```bash
uv run pre-commit install
```

Run pre-commit manually:

```bash
uv run pre-commit run --all-files
```

## Releases

To release a package when merging a pull request into `main`, check the package and exactly one bump type in the PR's **Release** section. On the resulting push to `main`, the release workflow finds the PR associated with that commit, calculates the next version from the package's latest stable Git tag, builds the image from the pushed commit, and creates the GitHub release and tag. Stable releases also update the image's `latest` tag. Direct pushes without an associated merged PR and PRs with unchecked release boxes do not trigger a release.

Releases for the same package are serialized; MCP and indexer releases can run independently. GitHub Actions keeps at most one pending job per concurrency group, so a later same-package release may replace an earlier pending run. Check workflow runs after busy merge periods. To recover a canceled release with manual dispatch, verify that the current selected `main` commit is the intended code and explicitly choose a `release-version` based on the package's latest stable tag and intended bump. Manual dispatch does not reproduce the canceled run's commit. The workflow does not push commits to `main` or change `pyproject.toml` or `uv.lock`; release tags and image versions are independent of those project metadata versions.

If a release fails, inspect the `release` workflow run before using **Re-run jobs**. An older run may use an older workflow and planner; do not rerun it if a newer release has already been published. If the workflow reports a tag without a GitHub release, it will not recover that partial release automatically:

1. Inspect the failed run and verify that the existing package tag points to the intended commit. Check that the version and SHA image tags exist and point to the intended image; for a stable release, also check `latest`.
2. If the tag and images are correct, create a GitHub release for the existing tag, with the appropriate title, notes, and prerelease status. Do not create or move the tag.
3. If the tag or images are missing or incorrect, stop and coordinate manual recovery with a maintainer; do not blindly delete or move tags or republish an older image as `latest`.

Run Ruff linting:

```bash
uv run ruff check .
```

Run Ruff formatting:

```bash
uv run ruff format .
```

[uv]: https://docs.astral.sh/uv/
[ruff]: https://docs.astral.sh/ruff/
[pre-commit]: https://pre-commit.com/
