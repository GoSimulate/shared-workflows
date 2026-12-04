# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SCRIPT = Path(__file__).resolve().parents[1] / "canonical_file_guard.py"
MARKER = "<!-- gosim-canonical-file-guard -->"


class CommentApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), CommentHandler)
        self.comments: list[dict] = []
        self.later_comments: list[dict] = []
        self.mutations: list[tuple[str, str, dict | None]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class CommentHandler(BaseHTTPRequestHandler):
    server: CommentApi

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        later_page = self.path.endswith("page=2")
        comments = self.server.later_comments if later_page else self.server.comments
        if self.server.later_comments and not later_page:
            comments = comments + [{"id": 1000 + index, "user": {"login": "unrelated"}, "body": ""} for index in range(100 - len(comments))]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if self.server.later_comments and not later_page:
            self.send_header("Link", f'<{self.server.url}/comments?page=2>; rel="next"')
        self.end_headers()
        self.wfile.write(json.dumps(comments).encode())

    def _mutate(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length)) if length else None
        self.server.mutations.append((self.command, self.path, body))
        self.send_response(204 if self.command == "DELETE" else 200)
        self.end_headers()
        if self.command != "DELETE":
            self.wfile.write(b'{"id": 1}')

    do_POST = _mutate
    do_PATCH = _mutate
    do_DELETE = _mutate


def comment(identifier: int, login: str = "github-actions[bot]", body: str = MARKER) -> dict:
    return {"id": identifier, "user": {"login": login}, "body": body}


class CanonicalFileGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repository = self.root / "repository"
        self.repository.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Guard tests")
        self.git("config", "user.email", "guard@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        (self.repository / ".gitattributes").write_text("/canonical.txt gosim-canonical\n")
        (self.repository / "canonical.txt").write_text("original\n")
        (self.repository / "ordinary.txt").write_text("original\n")
        self.base = self.commit("Initial files")
        self.git("clone", "--bare", str(self.repository), str(self.root / "origin.git"))
        self.git("remote", "add", "origin", str(self.root / "origin.git"))
        self.git("switch", "-c", "pull-request")
        self.api = CommentApi()
        self.addCleanup(self.api.server_close)
        thread = threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.api.shutdown)

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=self.repository, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "--all")
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")

    def change(self, path: str) -> str:
        (self.repository / path).write_text("changed\n")
        return self.commit(f"Change {path}")

    def run_guard(self, head: str, expected_head: str | None = None) -> subprocess.CompletedProcess[str]:
        self.git("push", "origin", f"{head}:refs/pull/1/head")
        self.git("checkout", "--detach", self.base)
        environment = os.environ | {
            "BASE_SHA": self.base,
            "HEAD_SHA": expected_head or head,
            "PR_NUMBER": "1",
            "GITHUB_API_URL": self.api.url,
            "GITHUB_REPOSITORY": "GoSimulate/example",
            "GITHUB_TOKEN": "local-test-token",
            "RUNNER_TEMP": str(self.root),
        }
        output = self.root / "check-output"
        output.write_text("")
        event = self.root / "event.json"
        event.write_text(json.dumps({"number": 1, "pull_request": {"head": {"sha": head}}}))
        environment |= {"GITHUB_OUTPUT": str(output), "GITHUB_EVENT_PATH": str(event)}
        result = subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)], cwd=self.repository, env=environment,
            capture_output=True, text=True, timeout=10,
        )
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        if "operation" not in values:
            return result
        comment_result = subprocess.run(
            ["uv", "run", "--script", str(SCRIPT.parents[1] / "bot-comment/bot_comment.py")],
            env=environment | {"BOT_COMMENT_KEY": "gosim-canonical-file-guard",
                               "BOT_COMMENT_OPERATION": values["operation"],
                               "BOT_COMMENT_CONTENT_PATH": values["content-path"]},
            capture_output=True, text=True, timeout=10,
        )
        return subprocess.CompletedProcess(result.args, result.returncode or comment_result.returncode,
                                           result.stdout + comment_result.stdout, result.stderr + comment_result.stderr)

    def test_ordinary_change_passes_without_posting_a_comment(self) -> None:
        result = self.run_guard(self.change("ordinary.txt"))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)

    def test_canonical_change_fails_and_posts_ownership_comment(self) -> None:
        result = self.run_guard(self.change("canonical.txt"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("::error::Canonical file changed: canonical.txt.", result.stdout)
        self.assertEqual(1, len(self.api.mutations))
        method, path, payload = self.api.mutations[0]
        self.assertEqual(("POST", "/repos/GoSimulate/example/issues/1/comments"), (method, path))
        self.assertIn(MARKER, payload["body"])
        self.assertIn("- `canonical.txt`", payload["body"])
        self.assertIn("https://github.com/GoSimulate/github-infra", payload["body"])

    def test_deleting_a_canonical_file_fails(self) -> None:
        (self.repository / "canonical.txt").unlink()
        result = self.run_guard(self.commit("Delete canonical file"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("Canonical file changed: canonical.txt.", result.stdout)

    def test_renaming_a_canonical_file_fails(self) -> None:
        self.git("mv", "canonical.txt", "renamed.txt")
        result = self.run_guard(self.commit("Rename canonical file"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("Canonical file changed: canonical.txt.", result.stdout)

    def test_removing_the_attribute_in_the_pr_does_not_bypass_the_guard(self) -> None:
        (self.repository / ".gitattributes").write_text("")
        result = self.run_guard(self.change("canonical.txt"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("Canonical file changed: canonical.txt.", result.stdout)

    def test_existing_guard_comment_is_updated(self) -> None:
        self.api.comments = [comment(7)]
        result = self.run_guard(self.change("canonical.txt"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(1, len(self.api.mutations))
        method, path, payload = self.api.mutations[0]
        self.assertEqual(("PATCH", "/repos/GoSimulate/example/issues/comments/7"), (method, path))
        self.assertIn("- `canonical.txt`", payload["body"])

    def test_passing_pr_removes_all_guard_comments_but_preserves_other_comments(self) -> None:
        self.api.comments = [
            comment(7), comment(8), comment(9, login="contributor"),
            comment(10, body="An unrelated bot comment"),
        ]
        result = self.run_guard(self.change("ordinary.txt"))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([
            ("DELETE", "/repos/GoSimulate/example/issues/comments/7", None),
            ("DELETE", "/repos/GoSimulate/example/issues/comments/8", None),
        ], self.api.mutations)

    def test_guard_comment_on_a_later_page_is_updated(self) -> None:
        self.api.comments = [comment(6, login="contributor")]
        self.api.later_comments = [comment(7)]
        result = self.run_guard(self.change("canonical.txt"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(1, len(self.api.mutations))
        self.assertEqual(
            ("PATCH", "/repos/GoSimulate/example/issues/comments/7"),
            self.api.mutations[0][:2],
        )

    def test_changed_pr_head_fails_without_changing_comments(self) -> None:
        head = self.change("canonical.txt")
        result = self.run_guard(head, expected_head=self.base)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("The pull request changed while this run started", result.stdout)
        self.assertEqual([], self.api.mutations)

    def test_changes_only_on_the_target_branch_are_not_reported(self) -> None:
        head = self.change("ordinary.txt")
        self.git("switch", "main")
        self.base = self.change("canonical.txt")
        result = self.run_guard(head)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)

    def test_reverted_canonical_change_passes_and_removes_the_warning(self) -> None:
        self.change("canonical.txt")
        (self.repository / "canonical.txt").write_text("original\n")
        head = self.commit("Revert canonical change")
        self.api.comments = [comment(7)]
        result = self.run_guard(head)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([
            ("DELETE", "/repos/GoSimulate/example/issues/comments/7", None),
        ], self.api.mutations)


if __name__ == "__main__":
    unittest.main()
