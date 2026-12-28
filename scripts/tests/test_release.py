import re
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import release


class ReleaseHelperTests(unittest.TestCase):
    def test_release_version_grammar_matches_workflow_and_project_versions(self) -> None:
        workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        workflow_pattern_match = re.search(
            r'if \[\[ ! "\$RELEASE_VERSION" =~ (.+) \]\]; then',
            workflow,
        )
        self.assertIsNotNone(workflow_pattern_match)
        workflow_pattern = re.compile(workflow_pattern_match.group(1))

        for version in ("1.2.3", "1.2.3-rc.1", "1.2.3-alpha.1", "1.2.3-dev.1"):
            with self.subTest(version=version):
                self.assertRegex(version, release.RELEASE_VERSION)
                self.assertRegex(version, workflow_pattern)

        for version in ("١.2.3", "1.2.3-foo", "1.2.3-rc.foo"):
            with self.subTest(version=version):
                self.assertNotRegex(version, release.RELEASE_VERSION)
                self.assertNotRegex(version, workflow_pattern)

    def test_choose_version_reprompts_for_unparseable_prerelease(self) -> None:
        with (
            patch("builtins.input", side_effect=["1.2.3-foo", "1.2.3-rc.1"]),
            patch.object(
                release,
                "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            ),
        ):
            version = release.choose_version("mcp", "1.2.2", "1.2.3")

        self.assertEqual("1.2.3-rc.1", version)

    def test_origin_repository_supports_https_and_ssh_remote_urls(self) -> None:
        for remote_url in (
            "https://github.com/it-at-m/snowman.git",
            "git@github.com:it-at-m/snowman.git",
            "ssh://git@github.com/it-at-m/snowman.git",
        ):
            with self.subTest(remote_url=remote_url):
                with patch.object(
                    release,
                    "run",
                    return_value=subprocess.CompletedProcess([], 0, stdout=remote_url, stderr=""),
                ) as run:
                    self.assertEqual("github.com/it-at-m/snowman", release.origin_repository())

                run.assert_called_once_with(["git", "remote", "get-url", "origin"], capture=True)

    def test_origin_repository_preserves_enterprise_host(self) -> None:
        remote_url = "git@github.example.com:it-at-m/snowman.git"
        with patch.object(
            release,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=remote_url, stderr=""),
        ):
            self.assertEqual("github.example.com/it-at-m/snowman", release.origin_repository())

    def test_dispatch_uses_origin_repo_commit_and_watches_that_repo(self) -> None:
        dispatch = subprocess.CompletedProcess(
            [],
            0,
            stdout="https://github.com/it-at-m/snowman/actions/runs/12345",
            stderr="",
        )
        watched = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(release, "run", side_effect=[dispatch, watched]) as run:
            release.dispatch_release(
                "mcp",
                "1.2.3",
                repository="github.com/it-at-m/snowman",
                release_commit="abc123",
                watch=True,
            )

        dispatch_command = run.call_args_list[0].args[0]
        watch_command = run.call_args_list[1].args[0]
        self.assertIn("--repo", dispatch_command)
        self.assertIn("github.com/it-at-m/snowman", dispatch_command)
        self.assertIn("release-commit=abc123", dispatch_command)
        self.assertIn("--repo", watch_command)
        self.assertIn("github.com/it-at-m/snowman", watch_command)

    def test_watch_fails_when_dispatch_does_not_identify_a_run(self) -> None:
        dispatch = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(release, "run", return_value=dispatch) as run:
            with self.assertRaisesRegex(release.ReleaseError, "Could not identify"):
                release.dispatch_release(
                    "mcp",
                    "1.2.3",
                    repository="it-at-m/snowman",
                    release_commit="abc123",
                    watch=True,
                )

        run.assert_called_once()

    def test_failed_command_without_captured_output_raises_release_error(self) -> None:
        failure = subprocess.CalledProcessError(1, ["git", "push"], output=None, stderr=None)
        with patch.object(release.subprocess, "run", side_effect=failure):
            with self.assertRaisesRegex(release.ReleaseError, "Command failed"):
                release.run(["git", "push"])

    def test_failed_version_preparation_restores_all_selected_files(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            original_files: dict[Path, bytes] = {}
            for package in release.PACKAGES:
                package_directory = root / package
                package_directory.mkdir()
                project_file = package_directory / "pyproject.toml"
                lock_file = package_directory / "uv.lock"
                project_file.write_text(
                    '[project]\nname = "test"\nversion = "1.0.0"\n',
                    encoding="utf-8",
                )
                lock_file.write_text(f"lock for {package}\n", encoding="utf-8")
                original_files[project_file] = project_file.read_bytes()
                original_files[lock_file] = lock_file.read_bytes()

            def run_command(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
                if command == ["uv", "lock", "--project", "mcp"]:
                    raise release.ReleaseError("simulated lock failure")
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch.object(release, "ROOT", root),
                patch.object(release, "check_preconditions", return_value="it-at-m/snowman"),
                patch.object(release, "choose", side_effect=["both", "patch"]),
                patch.object(release, "latest_tag_version", return_value="1.0.0"),
                patch.object(release, "project_version", return_value="1.0.0"),
                patch.object(release, "choose_version", side_effect=["1.0.1", "1.0.1"]),
                patch("builtins.input", return_value="yes"),
                patch.object(release, "run", side_effect=run_command),
                patch("sys.argv", ["release.py"]),
            ):
                self.assertEqual(1, release.main())

            for file_path, contents in original_files.items():
                with self.subTest(file_path=file_path):
                    self.assertEqual(contents, file_path.read_bytes())

    def test_retry_dispatches_when_requested_release_is_already_committed(self) -> None:
        def run_command(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
            if command[:3] == ["git", "diff", "--cached"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            if command[:2] == ["git", "commit"]:
                raise release.ReleaseError("nothing to commit")
            if command[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(command, 0, stdout="abc123", stderr="")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with (
            patch.object(release, "check_preconditions", return_value="it-at-m/snowman"),
            patch.object(release, "choose", side_effect=["indexer", "patch"]),
            patch.object(release, "latest_tag_version", return_value="1.0.0"),
            patch.object(release, "project_version", return_value="1.0.1"),
            patch.object(release, "choose_version", return_value="1.0.1"),
            patch.object(release, "update_project_version"),
            patch.object(release, "run", side_effect=run_command) as run,
            patch.object(release, "dispatch_release") as dispatch,
            patch("builtins.input", return_value="yes"),
            patch("sys.argv", ["release.py"]),
        ):
            self.assertEqual(0, release.main())

        self.assertFalse(any(call.args[0][:2] == ["git", "commit"] for call in run.call_args_list))
        dispatch.assert_called_once()

    def test_release_workflow_uses_environment_input_and_checks_pushed_commit(self) -> None:
        workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        validation = workflow.split("- name: Validate release version", maxsplit=1)[1].split("- name:", maxsplit=1)[0]
        self.assertIn('"$RELEASE_VERSION"', validation)
        self.assertNotIn("${{ inputs.release-version }}", validation)
        self.assertIn("release-commit:", workflow)
        self.assertIn('[[ "$GITHUB_SHA" != "$RELEASE_COMMIT" ]]', workflow)

    def test_release_workflow_serializes_and_skips_existing_releases(self) -> None:
        workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
        workflow = workflow_path.read_text(encoding="utf-8")

        self.assertIn("group: release-${{ inputs.app-path }}-${{ inputs.release-version }}", workflow)
        self.assertIn("cancel-in-progress: false", workflow)

        check_start = workflow.index("- name: Check for existing release")
        build_start = workflow.index("- name: Build and push image")
        self.assertLess(check_start, build_start)
        check_step = workflow[check_start : workflow.index("- name:", check_start + 1)]
        self.assertIn('gh api --include --silent "repos/${GITHUB_REPOSITORY}/releases/tags/${RELEASE_TAG}"', check_step)
        self.assertIn("HTTP/[0-9.]+[[:space:]]404", check_step)

        for step_name in ("Build and push image", "Create GitHub release"):
            step_start = workflow.index(f"- name: {step_name}")
            step_end = workflow.find("- name:", step_start + 1)
            step = workflow[step_start : step_end if step_end >= 0 else None]
            self.assertIn("if: steps.check-release.outputs.exists != 'true'", step)


if __name__ == "__main__":
    unittest.main()
