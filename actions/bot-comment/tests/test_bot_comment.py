import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


SCRIPT = Path(__file__).resolve().parents[1] / "bot_comment.py"
MARKER = "<!-- test-comment -->"


class CommentApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), CommentHandler)
        self.comments: list[dict[str, object]] = []
        self.requests: list[tuple[str, str, object]] = []
        self.failure_status = 0
        self.failure_method = ""
        self.failure_headers: dict[str, str] = {}
        self.failure_body = "Request denied"
        self.invalid_listing = False


class CommentHandler(BaseHTTPRequestHandler):
    server: CommentApi

    def log_message(self, format: str, *args: object) -> None:
        pass

    def handle_request(self) -> None:
        size = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(size)) if size else None
        self.server.requests.append((self.command, self.path, payload))
        if self.headers.get("Authorization") != "Bearer fixture-token":
            self.send_response(401)
            self.end_headers()
            return
        if self.server.failure_status and self.server.failure_method in {"", self.command}:
            self.send_response(self.server.failure_status)
            for key, value in self.server.failure_headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(self.server.failure_body.encode())
            return

        parsed = urlparse(self.path)
        if self.command == "GET":
            page = int(parse_qs(parsed.query).get("page", ["1"])[0])
            result: object = self.server.comments[(page - 1) * 100:page * 100]
            if self.server.invalid_listing:
                result = {"message": "Not a comment list"}
        elif self.command == "POST":
            result = make_comment(321, payload["body"])
            self.server.comments.append(result)
        else:
            identifier = int(parsed.path.rsplit("/", 1)[1])
            if self.command == "DELETE":
                self.server.comments = [comment for comment in self.server.comments if comment["id"] != identifier]
                self.send_response(204)
                self.end_headers()
                return
            result = next(comment for comment in self.server.comments if comment["id"] == identifier)
            result["body"] = payload["body"]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

    do_GET = handle_request
    do_POST = handle_request
    do_PATCH = handle_request
    do_DELETE = handle_request


def make_comment(identifier: int, body: str = MARKER, author: str = "github-actions[bot]") -> dict[str, object]:
    return {"id": identifier, "body": body, "user": {"login": author}}


class BotCommentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.event_path = self.root / "event.json"
        self.event_path.write_text(json.dumps({"number": 7, "pull_request": {"number": 7}}))
        self.outputs = self.root / "outputs"
        self.api = CommentApi()
        self.addCleanup(self.api.server_close)
        self.thread = threading.Thread(target=self.api.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.api.shutdown)
        self.environment = os.environ | {
            "GITHUB_TOKEN": "fixture-token",
            "GITHUB_API_URL": f"http://127.0.0.1:{self.api.server_port}",
            "GITHUB_REPOSITORY": "example/repository",
            "GITHUB_EVENT_PATH": str(self.event_path),
            "GITHUB_OUTPUT": str(self.outputs),
            "BOT_COMMENT_KEY": "test-comment",
            "BOT_COMMENT_OPERATION": "upsert",
            "BOT_COMMENT_CONTENT": "A useful report.",
            "BOT_COMMENT_CONTENT_PATH": "",
            "BOT_COMMENT_CREATE_IF_MISSING": "true",
        }

    def run_action(self, **environment: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT)], env=self.environment | environment,
            capture_output=True, text=True, timeout=10,
        )

    def read_outputs(self) -> dict[str, str]:
        return dict(line.split("=", 1) for line in self.outputs.read_text().splitlines())

    def test_creates_updates_and_deletes_one_comment(self) -> None:
        created = self.run_action()
        self.assertEqual(0, created.returncode, created.stderr)
        self.assertEqual("321", self.read_outputs()["comment-id"])
        updated = self.run_action(BOT_COMMENT_CONTENT="Updated report.")
        self.assertEqual(0, updated.returncode, updated.stderr)
        self.assertEqual([make_comment(321, f"{MARKER}\nUpdated report.")], self.api.comments)
        deleted = self.run_action(BOT_COMMENT_OPERATION="delete", BOT_COMMENT_CONTENT="")
        self.assertEqual(0, deleted.returncode, deleted.stderr)
        self.assertEqual([], self.api.comments)
        self.assertEqual(["POST", "PATCH", "DELETE"], [method for method, _, _ in self.api.requests if method != "GET"])

    def test_delete_absent_comment_succeeds_without_mutating(self) -> None:
        result = self.run_action(BOT_COMMENT_OPERATION="delete", BOT_COMMENT_CONTENT="")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["GET"], [method for method, _, _ in self.api.requests])

    def test_double_hyphen_key_preserves_existing_marker(self) -> None:
        marker = "<!-- pulumi-preview:preview--feature -->"
        self.api.comments = [make_comment(12, marker + "\nPrevious report")]
        updated = self.run_action(BOT_COMMENT_KEY="pulumi-preview:preview--feature")
        self.assertEqual(0, updated.returncode, updated.stderr)
        self.assertEqual([make_comment(12, marker + "\nA useful report.")], self.api.comments)
        deleted = self.run_action(BOT_COMMENT_KEY="pulumi-preview:preview--feature", BOT_COMMENT_OPERATION="delete")
        self.assertEqual(0, deleted.returncode, deleted.stderr)
        self.assertEqual([], self.api.comments)

    def test_crlf_content_is_updated_and_deleted_without_duplicates(self) -> None:
        content = f"{MARKER}\r\nOriginal report.\r\n"
        created = self.run_action(BOT_COMMENT_CONTENT=content)
        self.assertEqual(0, created.returncode, created.stderr)
        updated = self.run_action(BOT_COMMENT_CONTENT=f"{MARKER}\r\nUpdated report.\r\n")
        self.assertEqual(0, updated.returncode, updated.stderr)
        self.assertEqual([make_comment(321, f"{MARKER}\r\nUpdated report.\r\n")], self.api.comments)
        deleted = self.run_action(BOT_COMMENT_OPERATION="delete")
        self.assertEqual(0, deleted.returncode, deleted.stderr)
        self.assertEqual([], self.api.comments)
        self.assertEqual(["POST", "PATCH", "DELETE"], [method for method, _, _ in self.api.requests if method != "GET"])

    def test_finds_comment_on_later_page_and_removes_duplicates(self) -> None:
        self.api.comments = [make_comment(identifier, "Unrelated") for identifier in range(100)]
        self.api.comments.extend([make_comment(101), make_comment(102)])
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stderr)
        mutations = [(method, path) for method, path, _ in self.api.requests if method != "GET"]
        self.assertEqual([
            ("PATCH", "/repos/example/repository/issues/comments/101"),
            ("DELETE", "/repos/example/repository/issues/comments/102"),
        ], mutations)
        self.assertEqual("101", self.read_outputs()["comment-id"])

    def test_delete_removes_all_matching_comments(self) -> None:
        self.api.comments = [make_comment(10), make_comment(11)]
        result = self.run_action(BOT_COMMENT_OPERATION="delete")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.comments)

    def test_ignores_other_authors_keys_and_embedded_markers(self) -> None:
        original = [
            make_comment(1, author="a-user"),
            make_comment(2, "<!-- other-comment -->"),
            make_comment(3, f"Quoted marker: {MARKER}"),
            {"id": 4, "body": None, "user": None},
        ]
        self.api.comments = original.copy()
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(original + [make_comment(321, f"{MARKER}\nA useful report.")], self.api.comments)

    def test_reads_unicode_content_file_without_duplicating_existing_marker(self) -> None:
        content = f"{MARKER}\nA preview · smoke\n\n| Property |\n| name |\n"
        report = self.root / "report with spaces.md"
        report.write_text(content, encoding="utf-8")
        result = self.run_action(BOT_COMMENT_CONTENT="", BOT_COMMENT_CONTENT_PATH=str(report))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([make_comment(321, content)], self.api.comments)

    def test_update_only_keeps_initial_success_silent(self) -> None:
        result = self.run_action(BOT_COMMENT_CREATE_IF_MISSING="false")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.comments)
        self.assertEqual("", self.read_outputs()["comment-id"])

    def test_update_only_reports_recovery_in_existing_comment(self) -> None:
        self.api.comments = [make_comment(12, f"{MARKER}\nFailed")]
        result = self.run_action(BOT_COMMENT_CREATE_IF_MISSING="false", BOT_COMMENT_CONTENT="Passed")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([make_comment(12, f"{MARKER}\nPassed")], self.api.comments)

    def test_invalid_inputs_fail_before_any_request(self) -> None:
        for environment in [
            {"BOT_COMMENT_KEY": ""},
            {"BOT_COMMENT_KEY": "key\nother"},
            {"BOT_COMMENT_KEY": "key -->"},
            {"BOT_COMMENT_OPERATION": "create"},
            {"BOT_COMMENT_CONTENT": ""},
            {"BOT_COMMENT_CONTENT": " \n "},
            {"BOT_COMMENT_CONTENT_PATH": "report.md"},
            {"BOT_COMMENT_CREATE_IF_MISSING": "sometimes"},
        ]:
            with self.subTest(environment=environment):
                result = self.run_action(**environment)
                self.assertNotEqual(0, result.returncode)
        self.assertEqual([], self.api.requests)

    def test_non_pull_request_event_fails_before_any_request(self) -> None:
        self.event_path.write_text(json.dumps({"ref": "main"}))
        result = self.run_action()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("pull request event", result.stderr)
        self.assertEqual([], self.api.requests)

    def test_invalid_listing_fails_without_mutating(self) -> None:
        self.api.invalid_listing = True
        result = self.run_action()
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(["GET"], [method for method, _, _ in self.api.requests])

    def test_failed_mutation_fails_and_retains_existing_comment(self) -> None:
        self.api.comments = [make_comment(12, f"{MARKER}\nOriginal report")]
        self.api.failure_status = 503
        self.api.failure_method = "PATCH"
        result = self.run_action()
        self.assertEqual(1, result.returncode)
        self.assertEqual([make_comment(12, f"{MARKER}\nOriginal report")], self.api.comments)
        self.assertEqual("503", self.read_outputs()["error-status"])

    def test_missing_content_file_fails_before_any_request(self) -> None:
        result = self.run_action(BOT_COMMENT_CONTENT="", BOT_COMMENT_CONTENT_PATH=str(self.root / "missing.md"))
        self.assertEqual(1, result.returncode)
        self.assertEqual([], self.api.requests)

    def test_permission_denial_and_rate_limits_remain_failures_with_outputs(self) -> None:
        cases = [
            (403, {}, "Request denied", "false"),
            (403, {"X-RateLimit-Remaining": "0"}, "Denied", "true"),
            (403, {"Retry-After": "60"}, "Denied", "true"),
            (403, {}, "Secondary rate limit", "true"),
            (429, {}, "Too many requests", "true"),
            (500, {}, "Server error", "false"),
        ]
        for status, headers, body, rate_limited in cases:
            with self.subTest(status=status, headers=headers, body=body):
                self.api.failure_status = status
                self.api.failure_headers = headers
                self.api.failure_body = body
                result = self.run_action()
                self.assertEqual(1, result.returncode)
                self.assertEqual({
                    "comment-id": "", "error-status": str(status), "rate-limited": rate_limited,
                }, self.read_outputs())


if __name__ == "__main__":
    unittest.main()
