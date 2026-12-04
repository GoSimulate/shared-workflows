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
MARKER = "<!-- gosim-conventional-commits -->"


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
        self.comments: list[dict[str, object]] = []
        self.mutations: list[tuple[str, str, object]] = []
        self.comment_status = 200
        self.title_after_commits: str | None = None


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
            if self.server.title_after_commits is not None:
                self.server.title = self.server.title_after_commits
        elif self.path.startswith("/repos/GoSimulate/example/issues/1/comments?per_page=100&page="):
            page = int(self.path.rsplit("=", 1)[1])
            response = self.server.comments[(page - 1) * 100:page * 100]
        else:
            response = {"error": "Unexpected API request"}
        self.wfile.write(json.dumps(response).encode())

    def mutate(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length)) if length else None
        self.server.mutations.append((self.command, self.path, body))
        self.send_response(204 if self.command == "DELETE" else self.server.comment_status)
        self.end_headers()
        if self.command != "DELETE":
            self.wfile.write(b'{"id": 1}')

    do_POST = mutate
    do_PATCH = mutate
    do_DELETE = mutate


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
        output = self.root / "check-output"
        output.write_text("")
        environment = os.environ | {
            "GITHUB_EVENT_NAME": event,
            "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_API_URL": f"http://127.0.0.1:{self.api.server_port}",
            "GITHUB_REPOSITORY": "GoSimulate/example",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(self.root),
        }
        result = subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root, env=environment,
                                capture_output=True, text=True, timeout=10)
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        if "operation" not in values:
            return result
        comment = subprocess.run(
            [sys.executable, str(SCRIPT.parents[1] / "bot-comment/bot_comment.py")],
            env=environment | {"BOT_COMMENT_KEY": "gosim-conventional-commits",
                               "BOT_COMMENT_OPERATION": values["operation"],
                               "BOT_COMMENT_CONTENT_PATH": values["content-path"]},
            capture_output=True, text=True, timeout=10,
        )
        return subprocess.CompletedProcess(result.args, result.returncode or comment.returncode,
                                           result.stdout + comment.stdout, result.stderr + comment.stderr)

    def test_valid_title_and_commits_pass_without_a_checkout(self) -> None:
        result = self.run_check()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Checked the PR title and 1 commit(s)", result.stdout)
        self.assertTrue(all(value == "Bearer test-token" for value in self.api.authorisations))
        self.assertEqual([], self.api.mutations)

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
        self.assertIn("403", result.stdout + result.stderr)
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

    def test_failure_comment_lists_title_and_invalid_commit_subjects(self) -> None:
        self.api.title = "Bad PR title"
        self.api.commits = [commit("first-sha", "Bad subject\n\nBody must not appear"),
                            commit("good-sha", "fix: correct the model"),
                            commit("head-sha", "Another bad subject")]
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertEqual(1, len(self.api.mutations))
        method, path, payload = self.api.mutations[0]
        self.assertEqual(("POST", "/repos/GoSimulate/example/issues/1/comments"), (method, path))
        body = payload["body"]
        self.assertIn(MARKER, body)
        self.assertIn("PR title: <code>Bad PR title</code>", body)
        self.assertIn("Commit <code>first-sha</code>: <code>Bad subject</code>", body)
        self.assertIn("Commit <code>head-sha</code>: <code>Another bad subject</code>", body)
        self.assertNotIn("good-sha", body)
        self.assertNotIn("Body must not appear", body)

    def test_invalid_title_alone_creates_a_comment(self) -> None:
        self.api.title = "Bad PR title"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        body = self.api.mutations[0][2]["body"]
        self.assertIn("PR title: <code>Bad PR title</code>", body)
        self.assertNotIn("- Commit", body)

    def test_failure_updates_existing_comment_without_duplicating_it(self) -> None:
        self.api.comments = [{"id": 42, "user": {"login": "github-actions[bot]"}, "body": MARKER}]
        self.api.commits = [commit("head-sha", "Bad commit")]
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertEqual(1, len(self.api.mutations))
        self.assertEqual(("PATCH", "/repos/GoSimulate/example/issues/comments/42"), self.api.mutations[0][:2])
        self.assertIn("Bad commit", self.api.mutations[0][2]["body"])

    def test_recovery_deletes_only_matching_bot_comments_on_all_pages(self) -> None:
        self.api.comments = [
            {"id": index, "user": {"login": "contributor"}, "body": MARKER}
            for index in range(100)
        ] + [
            {"id": 101, "user": {"login": "github-actions[bot]"}, "body": "Other check"},
            {"id": 102, "user": {"login": "github-actions[bot]"}, "body": MARKER},
            {"id": 103, "user": {"login": "github-actions[bot]"}, "body": MARKER},
        ]
        result = self.run_check()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual([
            ("DELETE", "/repos/GoSimulate/example/issues/comments/102", None),
            ("DELETE", "/repos/GoSimulate/example/issues/comments/103", None),
        ], self.api.mutations)

    def test_comment_content_escapes_html_and_mentions(self) -> None:
        self.api.title = "Bad <img src=x> @someone `title`"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        body = self.api.mutations[0][2]["body"]
        self.assertIn("<code>Bad &lt;img src=x&gt; @someone `title`</code>", body)
        self.assertNotIn("<img", body)

    def test_comment_permission_failure_fails_the_check(self) -> None:
        self.api.title = "Bad title"
        self.api.comment_status = 403
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("403", result.stdout + result.stderr)

    def test_changed_title_does_not_publish_stale_results(self) -> None:
        self.api.title = "Bad title"
        self.api.title_after_commits = "fix: corrected title"
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertIn("changed during validation", result.stdout)
        self.assertEqual([], self.api.mutations)

    def test_comment_at_the_length_limit_keeps_the_details(self) -> None:
        self.api.title = "Bad title"
        self.run_check()
        initial_length = len(self.api.mutations.pop()[2]["body"])
        self.api.title += "x" * (65_536 - initial_length)
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        body = self.api.mutations[0][2]["body"]
        self.assertEqual(65_536, len(body))
        self.assertIn(self.api.title, body)

    def test_oversized_comment_posts_a_summary_and_keeps_details_in_the_log(self) -> None:
        self.api.title = "Bad title"
        self.run_check()
        initial_length = len(self.api.mutations.pop()[2]["body"])
        self.api.title += "x" * (65_537 - initial_length)
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        method, path, payload = self.api.mutations[0]
        self.assertEqual(("POST", "/repos/GoSimulate/example/issues/1/comments"), (method, path))
        body = payload["body"]
        self.assertLessEqual(len(body), 65_536)
        self.assertIn(MARKER, body)
        self.assertIn("violations were found", body)
        self.assertIn("Check the action log", body)
        self.assertIn(f"Invalid PR title: {self.api.title}", result.stdout)

    def test_oversized_commit_details_update_the_existing_comment_with_a_summary(self) -> None:
        self.api.comments = [{"id": 42, "user": {"login": "github-actions[bot]"}, "body": MARKER}]
        subject = "Bad commit " + "x" * 65_536
        self.api.commits = [commit("head-sha", subject)]
        result = self.run_check()
        self.assertEqual(1, result.returncode)
        self.assertEqual(1, len(self.api.mutations))
        self.assertEqual(("PATCH", "/repos/GoSimulate/example/issues/comments/42"), self.api.mutations[0][:2])
        body = self.api.mutations[0][2]["body"]
        self.assertLessEqual(len(body), 65_536)
        self.assertIn(MARKER, body)
        self.assertIn("Check the action log", body)
        self.assertIn(f"Invalid commit head-sha: {subject}", result.stdout)


if __name__ == "__main__":
    unittest.main()
