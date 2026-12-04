import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "comment_licence_results.py"
REPO = "GoSimulate/example"
MARKER = "<!-- ort-licence-compliance -->"
SOURCE_REPO = "contributor/example"
SOURCE_BRANCH = "feature/licence"
POST_PATH = f"/repos/{REPO}/issues/12/comments"


class CommentApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), CommentHandler)
        self.head = "head-sha"
        self.first_page: list[dict[str, object]] = []
        self.second_page: list[dict[str, object]] = []
        self.requests: list[tuple[str, str, str | None]] = []
        self.mutations: list[tuple[str, str, str]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class CommentHandler(BaseHTTPRequestHandler):
    server: CommentApi

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.server.requests.append((self.command, self.path, self.headers.get("Authorization")))
        if self.path == f"/repos/{REPO}/pulls/12":
            self.respond({
                "head": {"sha": self.server.head, "repo": {"full_name": SOURCE_REPO}, "ref": SOURCE_BRANCH},
                "base": {"repo": {"full_name": REPO}},
                "merge_commit_sha": "merge-sha",
            })
        elif self.path == f"{POST_PATH}?per_page=100&page=1":
            self.respond(self.server.first_page)
        elif self.path == f"{POST_PATH}?per_page=100&page=2":
            self.respond(self.server.second_page)
        else:
            self.send_error(404)

    def respond(self, body: object) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def mutate(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.mutations.append((self.command, self.path, body["body"]))
        self.respond({"id": 1})

    do_POST = mutate
    do_PATCH = mutate


def comment(identifier: int, login: str = "github-actions[bot]", body: str = MARKER) -> dict[str, object]:
    return {"id": identifier, "user": {"login": login}, "body": body}


def evaluation(*violations: dict[str, str]) -> bytes:
    return json.dumps({"evaluator": {"violations": violations}}).encode()


FINDINGS = evaluation({"pkg": "Example", "message": "Review."})


class LicenceCommentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.event_path = self.root / "event.json"
        self.api = CommentApi()
        self.addCleanup(self.api.server_close)
        thread = threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.api.shutdown)

    def environment(self, event: str, *, succeeded: bool = False) -> dict[str, str]:
        return os.environ | {
            "GH_TOKEN": "local-test-token",
            "GITHUB_API_URL": self.api.url,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_EVENT_PATH": str(self.event_path),
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_RUN_ID": "24",
            "GITHUB_SERVER_URL": "https://github.com",
            "ORT_RESULTS_PATH": str(self.root),
            "ORT_SUCCEEDED": str(succeeded).lower(),
            "GITHUB_TOKEN": "local-test-token",
            "GITHUB_OUTPUT": str(self.root / "check-output"),
            "RUNNER_TEMP": str(self.root),
        }

    def run_local_comment(self, *, succeeded: bool = False) -> subprocess.CompletedProcess[str]:
        self.event_path.write_text(json.dumps({"number": 12, "pull_request": {"head": {"sha": "head-sha"}}}))
        output = self.root / "check-output"
        output.write_text("")
        environment = self.environment("pull_request", succeeded=succeeded)
        result = subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)], env=environment,
            capture_output=True, text=True, timeout=10,
        )
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        if "operation" not in values:
            return result
        comment_result = subprocess.run(
            ["uv", "run", "--script", str(SCRIPT.parents[1] / "bot-comment/bot_comment.py")],
            env=environment | {"BOT_COMMENT_KEY": "ort-licence-compliance",
                               "BOT_COMMENT_OPERATION": values["operation"],
                               "BOT_COMMENT_CONTENT_PATH": values["content-path"],
                               "BOT_COMMENT_CREATE_IF_MISSING": values["create-if-missing"]},
            capture_output=True, text=True, timeout=10,
        )
        return subprocess.CompletedProcess(result.args, result.returncode or comment_result.returncode,
                                           result.stdout + comment_result.stdout, result.stderr + comment_result.stderr)


    def test_local_failure_posts_escaped_findings_and_limits_table_size(self) -> None:
        findings = [{"pkg": "Example", "message": "<issue> | review\r\nlicence"}] * 21
        (self.root / "evaluation-result.json").write_bytes(evaluation(*findings))
        result = self.run_local_comment()
        self.assertEqual(0, result.returncode, result.stderr)
        ((method, path, body),) = self.api.mutations
        self.assertEqual(("POST", POST_PATH), (method, path))
        self.assertTrue(body.startswith(f"{MARKER}\n## Licence compliance failed"))
        self.assertEqual(20, body.count("<code>&lt;issue&gt; &#124; review licence</code>"))
        self.assertIn("<code>Unknown</code>", body)
        self.assertIn("1 more findings are in the workflow result.", body)
        self.assertIn(f"https://github.com/{REPO}/actions/runs/24", body)

    def test_success_updates_the_marked_bot_comment_on_the_next_page(self) -> None:
        self.api.first_page = [comment(i, "contributor") for i in range(100)]
        self.api.second_page = [comment(100, body="Unrelated"), comment(101)]
        result = self.run_local_comment(succeeded=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([(
            "PATCH", f"/repos/{REPO}/issues/comments/101",
            f"{MARKER}\n## Licence compliance passed\n\nORT reported no policy violations.",
        )], self.api.mutations)

    def test_success_without_a_prior_comment_is_silent(self) -> None:
        result = self.run_local_comment(succeeded=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)

    def test_local_failure_without_evaluation_points_to_the_workflow_log(self) -> None:
        result = self.run_local_comment()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("ORT did not produce an evaluation result.", self.api.mutations[0][2])

    def test_stale_local_head_does_not_change_comments(self) -> None:
        self.api.head = "new-head"
        result = self.run_local_comment()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)


    def test_malformed_evaluation_cannot_report_success(self) -> None:
        for succeeded in (False, True):
            for violations in ({}, "invalid", [None], [{"pkg": "Example"}],
                               [{"pkg": "Example", "message": "Review.", "license": 42}]):
                with self.subTest(succeeded=succeeded, violations=violations):
                    self.api.mutations.clear()
                    (self.root / "evaluation-result.json").write_text(
                        json.dumps({"evaluator": {"violations": violations}})
                    )
                    result = self.run_local_comment(succeeded=succeeded)
                    self.assertEqual(0, result.returncode, result.stderr)
                    body = self.api.mutations[0][2]
                    self.assertIn("ORT produced an unreadable evaluation result.", body)
                    self.assertNotIn("Licence compliance passed", body)

    def test_other_events_do_not_use_the_api(self) -> None:
        for event in ("push", "workflow_run"):
            with self.subTest(event=event):
                result = subprocess.run(
                    ["uv", "run", "--script", str(SCRIPT)], env=self.environment(event),
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.requests)


if __name__ == "__main__":
    unittest.main()
