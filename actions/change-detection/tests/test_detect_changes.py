# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "detect_changes.py"
GROUPS = {"application": ["src/**", "global.json"], "infrastructure": ["infra/**"]}


class DetectChangesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repository = self.root / "repository with spaces"
        self.repository.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Change detection tests")
        self.git("config", "user.email", "changes@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.write("src/application.txt", "initial\n")
        self.write("infra/stack.txt", "initial\n")
        self.write("global.json", "{}\n")
        self.base = self.commit("Initial files")
        self.output = self.root / "output"

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=self.repository, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def write(self, name: str, contents: str = "changed\n") -> None:
        path = self.repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def commit(self, message: str) -> str:
        self.git("add", "--all")
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run_action(self, event_name: str, event: dict[str, object], groups: str | None = None) -> subprocess.CompletedProcess[str]:
        event_path = self.root / "event.json"
        event_path.write_text(json.dumps(event))
        environment = os.environ | {
            "GITHUB_EVENT_NAME": event_name,
            "GITHUB_EVENT_PATH": str(event_path),
            "GITHUB_OUTPUT": str(self.output),
            "CHANGE_GROUPS": json.dumps(GROUPS) if groups is None else groups,
        }
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)], cwd=self.repository,
            env=environment, capture_output=True, text=True, timeout=30,
        )

    def run_pr(self, head: str, groups: str | None = None) -> subprocess.CompletedProcess[str]:
        return self.run_action("pull_request", {
            "pull_request": {"base": {"sha": self.base}, "head": {"sha": head}},
        }, groups)

    def selection(self, result: subprocess.CompletedProcess[str]) -> dict[str, bool]:
        result.check_returncode()
        line = self.output.read_text().strip()
        self.assertTrue(line.startswith("changes="), line)
        return json.loads(line.removeprefix("changes="))

    def test_only_the_group_with_changed_paths_is_selected(self) -> None:
        self.write("src/application.txt")
        result = self.run_pr(self.commit("Change application"))
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_a_group_can_match_a_root_file_as_well_as_a_directory(self) -> None:
        self.write("global.json")
        result = self.run_pr(self.commit("Change SDK configuration"))
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_overlapping_groups_are_selected_independently(self) -> None:
        self.write("src/application.txt")
        result = self.run_pr(self.commit("Change application"), json.dumps({
            "application": ["src/**"], "packaging": ["src/**", "global.json"],
        }))
        self.assertEqual({"application": True, "packaging": True}, self.selection(result))

    def test_a_group_can_match_several_directories(self) -> None:
        self.write("infra/stack.txt")
        result = self.run_pr(self.commit("Change stack"), "combined: [src/, infra/]\n")
        self.assertEqual({"combined": True}, self.selection(result))

    def test_unrelated_changes_select_no_groups(self) -> None:
        self.write("notes.txt")
        result = self.run_pr(self.commit("Add unrelated file"))
        self.assertEqual({"application": False, "infrastructure": False}, self.selection(result))

    def test_added_files_are_detected(self) -> None:
        self.write("infra/new-stack.txt")
        result = self.run_pr(self.commit("Add stack"))
        self.assertEqual({"application": False, "infrastructure": True}, self.selection(result))

    def test_deleted_files_are_detected(self) -> None:
        (self.repository / "src/application.txt").unlink()
        result = self.run_pr(self.commit("Delete application file"))
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_a_rename_selects_the_source_and_destination_groups(self) -> None:
        self.git("mv", "src/application.txt", "infra/application.txt")
        result = self.run_pr(self.commit("Move application file"))
        self.assertEqual({"application": True, "infrastructure": True}, self.selection(result))

    def test_pr_comparison_excludes_changes_only_on_the_base_branch(self) -> None:
        self.git("switch", "-c", "pull-request")
        self.write("src/application.txt")
        head = self.commit("Change application")
        self.git("switch", "main")
        self.write("infra/stack.txt")
        self.base = self.commit("Advance target stack")
        result = self.run_pr(head)
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_pr_comparison_uses_the_event_head_instead_of_the_checkout(self) -> None:
        self.write("src/application.txt")
        head = self.commit("Change application")
        self.write("infra/stack.txt")
        self.commit("Later checkout change")
        result = self.run_pr(head)
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_a_push_compares_all_commits_in_the_push(self) -> None:
        self.write("src/application.txt")
        self.commit("Change application")
        self.write("infra/stack.txt")
        head = self.commit("Change stack")
        result = self.run_action("push", {"before": self.base, "after": head})
        self.assertEqual({"application": True, "infrastructure": True}, self.selection(result))

    def test_a_new_branch_push_compares_against_an_empty_tree(self) -> None:
        result = self.run_action("push", {"before": "0" * 40, "after": self.base})
        self.assertEqual({"application": True, "infrastructure": True}, self.selection(result))

    def test_a_push_with_no_net_changes_selects_no_groups(self) -> None:
        result = self.run_action("push", {"before": self.base, "after": self.base})
        self.assertEqual({"application": False, "infrastructure": False}, self.selection(result))

    def test_manual_runs_select_every_group(self) -> None:
        result = self.run_action("workflow_dispatch", {})
        self.assertEqual({"application": True, "infrastructure": True}, self.selection(result))

    def test_git_exclusion_pathspecs_can_omit_files_from_a_group(self) -> None:
        self.write("src/tests/test.txt")
        result = self.run_pr(self.commit("Add test fixture"), json.dumps({
            "production": ["src/**", ":(exclude)src/tests/**"],
        }))
        self.assertEqual({"production": False}, self.selection(result))

    def test_filenames_with_spaces_and_newlines_are_detected(self) -> None:
        self.write("src/file with\na newline.txt")
        result = self.run_pr(self.commit("Add unusual filename"))
        self.assertEqual({"application": True, "infrastructure": False}, self.selection(result))

    def test_an_invalid_comparison_fails_without_writing_outputs(self) -> None:
        result = self.run_action("push", {"before": "missing-commit", "after": self.base})
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.output.exists())

    def test_an_unsupported_event_fails_without_writing_outputs(self) -> None:
        result = self.run_action("schedule", {})
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.output.exists())

    def test_a_scalar_instead_of_a_pattern_list_is_rejected(self) -> None:
        result = self.run_action("workflow_dispatch", {}, "application: src/**\n")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.output.exists())

    def test_an_empty_pattern_list_is_rejected(self) -> None:
        result = self.run_action("workflow_dispatch", {}, "application: []\n")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
