import subprocess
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
            patch.object(release, "latest_tag_version") as latest_tag_version,
        ):
            self.assertEqual("1.2.3", release.next_release_version("mcp", "minor", commit))
        latest_tag_version.assert_not_called()

        with (
            patch.object(release, "stable_tag_for_commit", return_value=None),
            patch.object(release, "latest_tag_version", return_value="1.2.3"),
        ):
            self.assertEqual("1.3.0", release.next_release_version("mcp", "minor", commit))

    def test_bump_versions_and_reject_unknown_type(self) -> None:
        self.assertEqual("2.0.0", release.bumped_version("1.9.9", "major"))
        self.assertEqual("1.3.0", release.bumped_version("1.2.9", "minor"))
        self.assertEqual("1.2.4", release.bumped_version("1.2.3", "patch"))
        with self.assertRaisesRegex(release.ReleaseError, "Unknown release type"):
            release.bumped_version("1.2.3", "other")


class ReleasePlanTests(unittest.TestCase):
    def test_merged_pull_request_plans_each_selected_package_from_its_latest_tag(self) -> None:
        merge_sha = "a" * 40
        event = {
            "action": "closed",
            "pull_request": {
                "merged": True,
                "base": {"ref": "main"},
                "merge_commit_sha": merge_sha,
                "body": "## Release\n- [x] mcp\n  - [x] minor\n- [x] indexer\n  - [x] patch\n",
            },
        }
        with patch.object(release, "latest_tag_version", side_effect=["1.4.2", "0.9.8"]):
            plan = release.create_release_plan("pull_request_target", event)

        self.assertEqual(
            [
                {"package": "mcp", "release_type": "minor", "commit": merge_sha},
                {"package": "indexer", "release_type": "patch", "commit": merge_sha},
            ],
            plan,
        )

    def test_unmerged_pull_request_is_no_op(self) -> None:
        self.assertEqual(
            [],
            release.create_release_plan(
                "pull_request_target",
                {"action": "closed", "pull_request": {"merged": False}},
            ),
        )

    def test_merged_pull_request_without_release_section_is_no_op(self) -> None:
        event = {
            "action": "closed",
            "pull_request": {
                "merged": True,
                "base": {"ref": "main"},
                "merge_commit_sha": "b" * 40,
                "body": "## Summary\nNo release requested.\n",
            },
        }
        with patch.object(release, "latest_tag_version") as latest_tag_version:
            self.assertEqual([], release.create_release_plan("pull_request_target", event))
        latest_tag_version.assert_not_called()

    def test_automatic_release_rejects_non_main_base_and_invalid_sha(self) -> None:
        event = {
            "action": "closed",
            "pull_request": {
                "merged": True,
                "base": {"ref": "release"},
                "merge_commit_sha": "c" * 40,
                "body": "## Release\n- [x] mcp\n  - [x] patch\n",
            },
        }
        with self.assertRaisesRegex(release.ReleaseError, "only supported.*main"):
            release.create_release_plan("pull_request_target", event)

        event["pull_request"]["base"]["ref"] = "main"
        event["pull_request"]["merge_commit_sha"] = "not-a-sha"
        with patch.object(release, "latest_tag_version", return_value="1.0.0"):
            with self.assertRaisesRegex(release.ReleaseError, "full Git commit SHA"):
                release.create_release_plan("pull_request_target", event)

    def test_manual_release_preserves_prerelease_support_and_requires_main_head(self) -> None:
        sha = "d" * 40
        plan = release.create_release_plan(
            "workflow_dispatch",
            {},
            manual_package="mcp",
            manual_version="1.2.3-rc.1",
            manual_commit=sha,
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
                manual_commit=sha,
                workflow_ref="refs/heads/feature",
                workflow_sha=sha,
            )

    def test_manual_release_requires_valid_version_and_current_main_commit(self) -> None:
        sha = "e" * 40
        with self.assertRaisesRegex(release.ReleaseError, "semantic version"):
            release.create_release_plan(
                "workflow_dispatch",
                {},
                manual_package="mcp",
                manual_version="1.2.3-foo",
                manual_commit=sha,
                workflow_ref="refs/heads/main",
                workflow_sha=sha,
            )
        with self.assertRaisesRegex(release.ReleaseError, "must match"):
            release.create_release_plan(
                "workflow_dispatch",
                {},
                manual_package="mcp",
                manual_version="1.2.3",
                manual_commit=sha,
                workflow_ref="refs/heads/main",
                workflow_sha="f" * 40,
            )


class ReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[2]
        cls.workflow = (cls.root / ".github/workflows/release.yml").read_text(encoding="utf-8")

    def test_workflow_runs_only_for_merged_prs_and_keeps_manual_dispatch(self) -> None:
        self.assertIn("pull_request_target:", self.workflow)
        self.assertIn("types: [closed]", self.workflow)
        self.assertIn("github.event.pull_request.merged == true", self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("release-commit:", self.workflow)

    def test_workflow_serializes_releases_and_publishes_the_planned_commit(self) -> None:
        self.assertIn("group: release-${{ matrix.release.package }}", self.workflow)
        self.assertIn("queue: max", self.workflow)
        self.assertIn("max-parallel: 2", self.workflow)
        self.assertIn("ref: ${{ matrix.release.commit }}", self.workflow)
        self.assertIn('--release-type "$RELEASE_TYPE" --commit "$RELEASE_COMMIT"', self.workflow)
        self.assertIn('--target "${RELEASE_COMMIT}"', self.workflow)
        self.assertIn("org.opencontainers.image.revision=${{ matrix.release.commit }}", self.workflow)
        self.assertIn("type=raw,value=sha-${{ matrix.release.commit }}", self.workflow)

    def test_workflow_uses_write_permissions_only_for_publication(self) -> None:
        self.assertIn("contents: read", self.workflow)
        self.assertIn("contents: write", self.workflow)
        self.assertIn("packages: write", self.workflow)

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
