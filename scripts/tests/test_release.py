import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import release


class ReleasePlanningTests(unittest.TestCase):
    def test_parse_nested_release_selections_for_both_packages(self) -> None:
        body = """## Summary
- [x] unrelated

## Release
- [X] mcp
  - [ ] major
  - [X] minor
  - [ ] patch
- [x] indexer
  - [x] patch

## Testing
- [ ] unrelated
"""

        self.assertEqual(
            {"mcp": "minor", "indexer": "patch"},
            release.parse_release_section(body),
        )

    def test_missing_or_unchecked_release_section_means_no_release(self) -> None:
        self.assertEqual({}, release.parse_release_section("## Summary\n- [x] done\n"))
        self.assertEqual(
            {},
            release.parse_release_section("## Release\n- [ ] mcp\n  - [ ] major\n  - [ ] minor\n  - [ ] patch\n"),
        )

    def test_checked_package_requires_exactly_one_checked_bump(self) -> None:
        for body in (
            "## Release\n- [x] mcp\n  - [ ] major\n  - [ ] minor\n  - [ ] patch\n",
            "## Release\n- [x] mcp\n  - [x] major\n  - [x] patch\n",
        ):
            with self.subTest(body=body), self.assertRaisesRegex(release.ReleaseError, "exactly one"):
                release.parse_release_section(body)

    def test_bump_cannot_be_selected_without_opted_in_package(self) -> None:
        body = "## Release\n- [ ] mcp\n  - [x] minor\n"
        with self.assertRaisesRegex(release.ReleaseError, "Check 'mcp'"):
            release.parse_release_section(body)

    def test_invalid_or_ambiguous_release_section_fails(self) -> None:
        for body, message in (
            ("## Release\n- [x] mcp\n  - [x] patch\n- [ ] mcp\n", "more than once"),
            ("## Release\n- [x] unknown\n", "Unknown checkbox"),
            ("## Release\n- [x] mcp -- optional\n", "Malformed checkbox"),
            ("## Release\n- [x] major\n", "nested under"),
            ("## Release\n- [x] mcp\n## Release\n", "only one"),
        ):
            with self.subTest(body=body), self.assertRaisesRegex(release.ReleaseError, message):
                release.parse_release_section(body)

    def test_release_section_is_case_insensitive_and_stops_at_next_section(self) -> None:
        body = "## release\n- [x] MCP\n  - [x] Major\n## Notes\n- [x] indexer\n"
        self.assertEqual({"mcp": "major"}, release.parse_release_section(body))

    def test_release_parser_ignores_fenced_and_commented_examples(self) -> None:
        for example in (
            "```markdown\n## Release\n- [x] mcp\n  - [x] patch\n```\n",
            "~~~\n## Release\n- [x] mcp\n  - [x] patch\n~~~\n",
            "````\n```\n## Release\n- [x] mcp\n  - [x] patch\n````\n",
            "<!--\n## Release\n- [x] mcp\n  - [x] patch\n-->\n",
        ):
            with self.subTest(example=example):
                self.assertEqual({}, release.parse_release_section(example))
                self.assertEqual(
                    {"indexer": "minor"},
                    release.parse_release_section(example + "## Release\n- [x] indexer\n  - [x] minor\n"),
                )

    def test_release_parser_ignores_hidden_tasks_and_headings_inside_section(self) -> None:
        body = """## Release
<!--
## Notes
- [x] mcp
  - [x] patch
-->
```html
<!-- a comment inside a fence must not hide the rest of the PR
## Notes
- [x] mcp
  - [x] patch
```
- [x] indexer
  - [x] minor
## Notes
- [x] unrelated
"""
        self.assertEqual({"indexer": "minor"}, release.parse_release_section(body))

    def test_inline_code_does_not_start_an_html_comment(self) -> None:
        body = "## Summary\nAn example is `<!--`.\n<!-- real comment -->\n## Release\n- [x] mcp\n  - [x] patch\n"
        self.assertEqual({"mcp": "patch"}, release.parse_release_section(body))

    def test_latest_tag_version_uses_highest_stable_semver(self) -> None:
        tags = [
            "mcp-0.9.9",
            "mcp-1.2.0",
            "mcp-1.10.0",
            "mcp-2.0.0-rc.1",
            "indexer-9.0.0",
            "mcp-١.0.0",
        ]
        self.assertEqual("1.10.0", release.latest_tag_version("mcp", tags))

    def test_latest_tag_version_fails_without_stable_tag(self) -> None:
        with self.assertRaisesRegex(release.ReleaseError, "No stable mcp"):
            release.latest_tag_version("mcp", ["mcp-1.0.0-rc.1"])

    def test_stable_tag_for_commit_supports_idempotent_release_retries(self) -> None:
        commit = "a" * 40
        with patch.object(
            release.subprocess,
            "run",
            side_effect=[
                subprocess.CompletedProcess([], 0, stdout="mcp-1.0.0\nmcp-1.1.0-rc.1\n", stderr=""),
                subprocess.CompletedProcess([], 0, stdout=commit, stderr=""),
            ],
        ) as run:
            version = release.stable_tag_for_commit("mcp", commit)

        self.assertEqual("1.0.0", version)
        self.assertEqual(2, run.call_count)

    def test_next_release_version_reuses_tag_or_bumps_current_latest(self) -> None:
        commit = "b" * 40
        with (
            patch.object(release, "stable_tag_for_commit", return_value="1.2.3"),
            patch.object(release, "_latest_stable_tag") as latest_stable_tag,
        ):
            self.assertEqual("1.2.3", release.next_release_version("mcp", "minor", commit))
        latest_stable_tag.assert_not_called()

        with (
            patch.object(release, "stable_tag_for_commit", return_value=None),
            patch.object(release, "_latest_stable_tag", return_value=("1.2.3", "mcp-1.2.3")),
            patch.object(release.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
        ):
            self.assertEqual("1.3.0", release.next_release_version("mcp", "minor", commit))

    def test_fresh_release_must_contain_latest_stable_tag_commit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:

            def git(*args: str) -> str:
                return subprocess.run(["git", "-C", directory, *args], check=True, text=True, capture_output=True).stdout.strip()

            def commit(message: str) -> str:
                git(
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--allow-empty",
                    "-m",
                    message,
                )
                return git("rev-parse", "HEAD")

            git("init", "-q")
            old = commit("old")
            latest = commit("latest")
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "-c",
                "tag.gpgSign=false",
                "tag",
                "-a",
                "mcp-1.0.1",
                latest,
                "-m",
                "release",
            )
            newer = commit("newer")
            git("checkout", "--detach", old)
            divergent = commit("divergent")

            with patch.object(release, "ROOT", Path(directory)):
                for stale in (old, divergent):
                    with self.subTest(commit=stale), self.assertRaisesRegex(release.ReleaseError, "latest stable"):
                        release.next_release_version("mcp", "patch", stale)
                self.assertEqual("1.0.2", release.next_release_version("mcp", "patch", newer))
                self.assertEqual("1.0.1", release.next_release_version("mcp", "patch", latest))
                with self.assertRaisesRegex(release.ReleaseError, "Could not inspect"):
                    release.next_release_version("mcp", "patch", "f" * 40)

                git("tag", "mcp-1.0.0", old)
                self.assertEqual("1.0.0", release.next_release_version("mcp", "patch", old))
                # Compare with the actual tag name, even when its version has leading zeroes.
                git("tag", "mcp-01.0.2", latest)
                self.assertEqual("1.0.3", release.next_release_version("mcp", "patch", newer))

    def test_bump_versions_and_reject_unknown_type(self) -> None:
        self.assertEqual("2.0.0", release.bumped_version("1.9.9", "major"))
        self.assertEqual("1.3.0", release.bumped_version("1.2.9", "minor"))
        self.assertEqual("1.2.4", release.bumped_version("1.2.3", "patch"))
        with self.assertRaisesRegex(release.ReleaseError, "Unknown release type"):
            release.bumped_version("1.2.3", "other")


class ReleasePlanTests(unittest.TestCase):
    def test_main_push_plans_each_selected_package_from_associated_merged_pr(self) -> None:
        merge_sha = "a" * 40
        event = {"ref": "refs/heads/main", "after": merge_sha, "deleted": False}
        pull_requests = [
            {
                "state": "closed",
                "merged_at": "2026-01-01T00:00:00Z",
                "base": {"ref": "main"},
                "body": "## Release\n- [x] mcp\n  - [x] minor\n- [x] indexer\n  - [x] patch\n",
            }
        ]
        plan = release.create_release_plan("push", event, associated_pull_requests=pull_requests)

        self.assertEqual(
            [
                {"package": "mcp", "release_type": "minor", "commit": merge_sha},
                {"package": "indexer", "release_type": "patch", "commit": merge_sha},
            ],
            plan,
        )

    def test_main_push_without_associated_merged_pr_is_no_op(self) -> None:
        self.assertEqual(
            [],
            release.create_release_plan(
                "push",
                {"ref": "refs/heads/main", "after": "a" * 40},
                associated_pull_requests=[],
            ),
        )

    def test_associated_merged_pr_without_release_section_is_no_op(self) -> None:
        event = {"ref": "refs/heads/main", "after": "b" * 40}
        pull_requests = [
            {
                "state": "closed",
                "merged_at": "2026-01-01T00:00:00Z",
                "base": {"ref": "main"},
                "body": "## Summary\nNo release requested.\n",
            }
        ]
        with patch.object(release, "latest_tag_version") as latest_tag_version:
            self.assertEqual(
                [],
                release.create_release_plan("push", event, associated_pull_requests=pull_requests),
            )
        latest_tag_version.assert_not_called()

    def test_automatic_release_rejects_non_main_push_and_invalid_sha(self) -> None:
        event = {"ref": "refs/heads/release", "after": "c" * 40}
        associated_pull_requests = [
            {
                "state": "closed",
                "merged_at": "2026-01-01T00:00:00Z",
                "base": {"ref": "main"},
                "body": "## Release\n- [x] mcp\n  - [x] patch\n",
            }
        ]
        self.assertEqual(
            [],
            release.create_release_plan(
                "push",
                event,
                associated_pull_requests=associated_pull_requests,
            ),
        )

        event["ref"] = "refs/heads/main"
        event["after"] = "not-a-sha"
        with patch.object(release, "latest_tag_version", return_value="1.0.0"):
            with self.assertRaisesRegex(release.ReleaseError, "full Git commit SHA"):
                release.create_release_plan(
                    "push",
                    event,
                    associated_pull_requests=associated_pull_requests,
                )

    def test_manual_release_preserves_prerelease_support_and_uses_main_commit(self) -> None:
        sha = "d" * 40
        plan = release.create_release_plan(
            "workflow_dispatch",
            {},
            manual_package="mcp",
            manual_version="1.2.3-rc.1",
            workflow_ref="refs/heads/main",
            workflow_sha=sha,
        )
        self.assertEqual([{"package": "mcp", "version": "1.2.3-rc.1", "commit": sha}], plan)

        with self.assertRaisesRegex(release.ReleaseError, "dispatched from main"):
            release.create_release_plan(
                "workflow_dispatch",
                {},
                manual_package="mcp",
                manual_version="1.2.3",
                workflow_ref="refs/heads/feature",
                workflow_sha=sha,
            )

    def test_manual_release_requires_valid_version_and_main_commit_sha(self) -> None:
        sha = "e" * 40
        with self.assertRaisesRegex(release.ReleaseError, "semantic version"):
            release.create_release_plan(
                "workflow_dispatch",
                {},
                manual_package="mcp",
                manual_version="1.2.3-foo",
                workflow_ref="refs/heads/main",
                workflow_sha=sha,
            )
        with self.assertRaisesRegex(release.ReleaseError, "full Git commit SHA"):
            release.create_release_plan(
                "workflow_dispatch",
                {},
                manual_package="mcp",
                manual_version="1.2.3",
                workflow_ref="refs/heads/main",
                workflow_sha="not-a-sha",
            )


class ReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[2]
        cls.workflow = (cls.root / ".github/workflows/release.yml").read_text(encoding="utf-8")

    def test_workflow_uses_main_push_and_keeps_manual_dispatch(self) -> None:
        self.assertIn("push:", self.workflow)
        self.assertIn("branches: [main]", self.workflow)
        self.assertNotIn("pull_request_target:", self.workflow)
        self.assertIn("commits/${GITHUB_SHA}/pulls", self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("release-version:", self.workflow)

    def test_workflow_serializes_releases_and_publishes_the_planned_commit(self) -> None:
        self.assertIn("group: release-${{ matrix.release.package }}", self.workflow)
        self.assertIn("cancel-in-progress: false", self.workflow)
        self.assertIn("max-parallel: 2", self.workflow)
        self.assertNotIn("ref: ${{ matrix.release.commit }}", self.workflow)
        self.assertIn('actual_commit="$(git rev-parse HEAD)"', self.workflow)
        self.assertIn('--release-type "$RELEASE_TYPE" --commit "$RELEASE_COMMIT"', self.workflow)
        self.assertIn('--target "${RELEASE_COMMIT}"', self.workflow)
        self.assertIn("org.opencontainers.image.revision=${{ matrix.release.commit }}", self.workflow)
        self.assertIn("type=raw,value=sha-${{ matrix.release.commit }}", self.workflow)

    def test_workflow_uses_write_permissions_only_for_publication(self) -> None:
        self.assertIn("contents: read", self.workflow)
        self.assertIn("contents: write", self.workflow)
        self.assertIn("packages: write", self.workflow)

    def test_image_uses_resolved_version(self) -> None:
        self.assertIn("type=raw,value=${{ env.RELEASE_VERSION }}", self.workflow)
        self.assertIn("type=raw,value=latest,enable=${{ !contains(env.RELEASE_VERSION, '-') }}", self.workflow)
        self.assertIn("org.opencontainers.image.version=${{ env.RELEASE_VERSION }}", self.workflow)
        self.assertNotIn("type=raw,value=${{ matrix.release.version }}", self.workflow)

    def test_artifacts_can_be_replaced_on_rerun(self) -> None:
        upload = self.workflow.split("- name: Upload Docker artifact", 1)[1].split("- name:", 1)[0]
        self.assertIn("overwrite: true", upload)

    def test_template_documents_nested_package_bump_checkboxes(self) -> None:
        template = (self.root / ".github/pull_request_template.md").read_text(encoding="utf-8")
        for expected in (
            "- [ ] mcp",
            "  - [ ] major",
            "  - [ ] minor",
            "  - [ ] patch",
            "- [ ] indexer",
        ):
            self.assertIn(expected, template)


if __name__ == "__main__":
    unittest.main()
