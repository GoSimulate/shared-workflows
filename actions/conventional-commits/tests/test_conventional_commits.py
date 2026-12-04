import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SCRIPT = Path(__file__).resolve().parents[1] / "conventional_commits.py"
VALID_MESSAGE = runpy.run_path(str(SCRIPT))["valid_message"]


def commit(sha: str, message: str) -> dict[str, object]:
    return {"sha": sha, "commit": {"message": message}}


class PullRequestApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), PullRequestHandler)
        self.title = "feat: add the check"
        self.commits = [commit("head-sha", "fix(GOS-199): correct the calculation")]
        self.head = "head-sha"
        self.count: int | None = None
        self.status = 200
        self.requests: list[str] = []
        self.authorisations: list[str | None] = []


class PullRequestHandler(BaseHTTPRequestHandler):
    server: PullRequestApi

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.server.requests.append(self.path)
        self.server.authorisations.append(self.headers.get("Authorization"))
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if self.path == "/repos/GoSimulate/example/pulls/1":
            response: object = {
                "title": self.server.title,
                "head": {"sha": self.server.head},
                "commits": self.server.count if self.server.count is not None else len(self.server.commits),
            }
        elif self.path.startswith("/repos/GoSimulate/example/pulls/1/commits?per_page=100&page="):
            page = int(self.path.rsplit("=", 1)[1])
            response = self.server.commits[(page - 1) * 100:page * 100]
        else:
            response = {"error": "Unexpected API request"}
        self.wfile.write(json.dumps(response).encode())


class ConventionalMessageTests(unittest.TestCase):
    def test_agreed_types_allow_optional_scopes_and_breaking_changes(self) -> None:
        for kind in ("feat", "fix", "perf", "refactor", "docs", "test", "build", "ci", "style", "chore", "revert"):
            for suffix in (": describe the change", "(GOS-199): describe the change",
                           "!: remove the old interface", "(core)!: remove the old interface"):
                with self.subTest(message=kind + suffix):
                    self.assertTrue(VALID_MESSAGE(kind + suffix))

    def test_commit_bodies_and_breaking_footers_are_allowed(self) -> None:
        self.assertTrue(VALID_MESSAGE("refactor(core): change the interface\n\nBREAKING CHANGE: callers must pass a model."))
        self.assertTrue(VALID_MESSAGE("fix: handle the input\n\nExplain the fix.\n\nRefs: GOS-199"))

    def test_invalid_headers_are_rejected(self) -> None:
        for message in ("", "fix", "Fix: describe the change", "feature: describe the change",
                        "fix:missing space", "fix: ", "fix(): describe the change", "fix( ): describe the change",
                        "fix(core)(api): describe the change", "fix(core: describe the change",
                        "fix!!: describe the change", " fix: describe the change",
                        "\nfix: describe the change", "Merge branch 'main'", "Revert something"):
            with self.subTest(message=message):
                self.assertFalse(VALID_MESSAGE(message))


class ConventionalCommitsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.event = self.root / "event.json"
        self.event.write_text(json.dumps({
            "number": 1, "pull_request": {"head": {"sha": "head-sha"}},
        }))
        self.api = PullRequestApi()
        self.addCleanup(self.api.server_close)
        thread = threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.api.shutdown)

    def run_check(self, event: str = "pull_request") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT)], cwd=self.root,
            env=os.environ | {
                "GITHUB_EVENT_NAME": event,
                "GITHUB_EVENT_PATH": str(self.event),
                "GITHUB_API_URL": f"http://127.0.0.1:{self.api.server_port}",
                "GITHUB_REPOSITORY": "GoSimulate/example",
                "GITHUB_TOKEN": "test-token",
            }, capture_output=True, text=True, timeout=10,
        )

    def test_valid_title_and_commits_pass_without_a_checkout(self) -> None:
        result = self.run_check()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Checked the PR title and 1 commit(s)", result.stdout)
        self.assertEqual(["Bearer test-token", "Bearer test-token"], self.api.authorisations)

    def test_pull_request_target_is_supported(self) -> None:
        result = self.run_check("pull_request_target")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_title_edits_use_the_current_api_title(self) -> None:
        self.api.title = "Unconventional title"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("Invalid PR title: Unconventional title", result.stdout)
        self.assertIn("Checked the PR title and 1 commit(s)", result.stdout)

    def test_all_invalid_messages_are_reported(self) -> None:
        self.api.title = "Bad title"
        self.api.commits = [commit("first-sha", "Bad commit"), commit("head-sha", "Another bad commit")]
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("Invalid commit first-sha: Bad commit", result.stdout)
        self.assertIn("Invalid commit head-sha: Another bad commit", result.stdout)
        self.assertIn("found 3 invalid message(s)", result.stdout)

    def test_invalid_commit_on_a_later_page_fails(self) -> None:
        self.api.commits = [commit(f"sha-{index}", "test: add coverage") for index in range(100)]
        self.api.commits.append(commit("head-sha", "Bad last commit"))
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("Invalid commit head-sha", result.stdout)
        self.assertIn("/repos/GoSimulate/example/pulls/1/commits?per_page=100&page=2", self.api.requests)

    def test_changed_head_fails(self) -> None:
        self.api.head = "new-head"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("pull request head changed", result.stdout)

    def test_truncated_commit_list_fails(self) -> None:
        self.api.count = 2
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("did not return all pull request commits", result.stdout)

    def test_commit_list_from_a_different_head_fails(self) -> None:
        self.api.commits = [commit("new-head", "fix: update the model")]
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("commit list changed or is incomplete", result.stdout)

    def test_api_errors_fail_the_check(self) -> None:
        self.api.status = 403
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("403", result.stdout)
        self.assertNotIn("test-token", result.stdout + result.stderr)

    def test_annotations_escape_untrusted_titles(self) -> None:
        self.api.title = "Bad%title\n::warning::injected"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("Bad%25title%0A::warning::injected", result.stdout)
        self.assertNotIn("\n::warning::injected", result.stdout)

    def test_other_events_fail_without_calling_the_api(self) -> None:
        result = self.run_check("push")
        self.assertEqual(1, result.returncode)
        self.assertEqual([], self.api.requests)


if __name__ == "__main__":
    unittest.main()
