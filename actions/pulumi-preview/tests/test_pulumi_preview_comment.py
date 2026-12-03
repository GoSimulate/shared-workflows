import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "pulumi_preview_comment.py"
REPOSITORY = "GoSimulate/example"
COMMENTS = f"/repos/{REPOSITORY}/issues/1/comments"
MARKER = "<!-- pulumi-preview:prototype -->"
RUN_URL = f"https://github.example/{REPOSITORY}/actions/runs/123"


class CommentApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), CommentHandler)
        self.head = "current"
        self.pages: list[list[dict[str, object]]] = [[], []]
        self.mutations: list[tuple[str, str, str]] = []
        self.mutation_response = 200
        self.error_headers: dict[str, str] = {}
        self.error_message = "Resource not accessible by integration"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class CommentHandler(BaseHTTPRequestHandler):
    server: CommentApi

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == f"/repos/{REPOSITORY}/pulls/1":
            self.respond({"head": {"sha": self.server.head}})
        elif self.path == f"{COMMENTS}?per_page=100":
            self.respond(self.server.pages[0], f'{self.server.url}{COMMENTS}?page=2')
        elif self.path == f"{COMMENTS}?page=2":
            self.respond(self.server.pages[1])
        else:
            self.send_error(404)

    def respond(self, payload: object, next_page: str | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if next_page:
            self.send_header("Link", f'<{next_page}>; rel="next"')
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def mutate(self) -> None:
        payload = {"body": ""} if self.command == "DELETE" else json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.mutation_response == 200:
            self.server.mutations.append((self.command, self.path, payload["body"]))
            if self.command == "DELETE":
                self.send_response(204)
                self.end_headers()
            else:
                self.respond({})
        else:
            self.send_response(self.server.mutation_response)
            self.send_header("Content-Type", "application/json")
            for name, value in self.server.error_headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(json.dumps({"message": self.server.error_message}).encode())

    do_DELETE = mutate

    do_POST = mutate
    do_PATCH = mutate


def comment(identifier: int, login: str = "github-actions[bot]", body: str = MARKER) -> dict[str, object]:
    return {"id": identifier, "user": {"login": login}, "body": body}


class PulumiPreviewCommentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.digest = self.root / "preview.json"
        self.summary = self.root / "summary"
        self.event = self.root / "event.json"
        self.event.write_text(json.dumps({
            "pull_request": {"number": 1, "head": {"sha": "current"}},
        }), encoding="utf-8")
        self.api = CommentApi()
        self.addCleanup(self.api.server_close)
        server = threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.01})
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(self.api.shutdown)

    def report(self, outcome: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)],
            env=os.environ | {
                "GITHUB_API_URL": self.api.url,
                "GITHUB_EVENT_PATH": str(self.event),
                "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_RUN_ID": "123",
                "GITHUB_SERVER_URL": "https://github.example",
                "GITHUB_STEP_SUMMARY": str(self.summary),
                "GITHUB_TOKEN": "local-test-token",
                "PULUMI_PREVIEW_DIGEST_PATH": str(self.digest),
                "PULUMI_PREVIEW_OUTCOME": outcome,
                "PULUMI_PREVIEW_STACK": "prototype",
            },
            capture_output=True, text=True, timeout=10,
        )

    def test_changes_are_grouped_and_values_stay_out_of_summary_and_comment(self) -> None:
        parent = "urn:pulumi:prototype::project::local:app:Component$aws:ecs/service:Service::parent"
        worker = (
            "urn:pulumi:prototype::project::"
            "local:app:Component$aws:ecs/service:Service$aws:ecs/taskDefinition:TaskDefinition::<worker>::blue"
        )
        self.digest.write_text(json.dumps({
            "steps": [
                {"op": "same", "urn": parent},
                {
                    "op": "delete-replaced", "urn": worker, "oldState": {"parent": parent},
                    "replaceReasons": ["containerDefinitions"],
                },
                {
                    "op": "create-replacement", "urn": worker,
                    "newState": {"parent": parent, "inputs": {"value": "fixture-value"}},
                    "detailedDiff": {"containerDefinitions.image": {"kind": "update"}},
                },
                {"op": "create", "urn": "urn:pulumi:prototype::project::aws:s3/bucket:Bucket::new"},
                {"op": "update", "urn": "urn:pulumi:prototype::project::pulumi:pulumi:Stack::prototype"},
            ],
            "diagnostics": [{"severity": "warning", "message": "fixture-warning"}],
        }), encoding="utf-8")

        result = self.report("success")

        self.assertEqual(0, result.returncode, result.stderr)
        body = self.summary.read_text(encoding="utf-8")
        self.assertEqual([("POST", COMMENTS, body)], self.api.mutations)
        self.assertIn(f"{MARKER}\n## Pulumi preview · prototype", body)
        self.assertIn("**2 resources change:** ↻ 1 replace · + 1 create", body)
        self.assertIn("AWS / ECS/SERVICE", body)
        self.assertIn("AWS / S3/BUCKET", body)
        worker_label = "<code>&lt;worker&gt;::blue</code> <small>↻ replace · aws:ecs/taskDefinition:TaskDefinition"
        self.assertLess(body.index("<code>parent</code>"), body.index(worker_label))
        self.assertIn("Changed: <code>containerDefinitions</code>, <code>containerDefinitions.image</code>", body)
        self.assertIn("1 preview warning(s).", body)
        self.assertNotIn("fixture-", body)
        self.assertNotIn("pulumi:pulumi:Stack", body)

    def test_no_changes_update_only_the_matching_bot_comment_on_a_later_page(self) -> None:
        self.digest.write_text(json.dumps({
            "steps": [{"op": "refresh", "urn": "urn:pulumi:prototype::project::aws:sqs/queue:Queue::stable"}],
        }), encoding="utf-8")
        self.api.pages = [
            [comment(6, login="contributor"), comment(7, body="Quoted preview:\n" + MARKER)],
            [comment(8)],
        ]

        result = self.report("success")

        self.assertEqual(0, result.returncode, result.stderr)
        body = self.summary.read_text(encoding="utf-8")
        self.assertEqual([("PATCH", f"/repos/{REPOSITORY}/issues/comments/8", body)], self.api.mutations)
        self.assertIn("No resource changes.", body)
        self.assertNotIn("stable", body)

    def test_large_preview_posts_manual_preview_message(self) -> None:
        self.digest.write_text(json.dumps({
            "steps": [
                {"op": "create", "urn": f"urn:pulumi:prototype::project::aws:s3/bucket:Bucket::{index}-{'é' * 500}"}
                for index in range(100)
            ],
        }), encoding="utf-8")

        result = self.report("success")

        expected = (
            f"{MARKER}\n## Pulumi preview · prototype\n\n"
            "The preview is too long to display here. Run the Pulumi preview manually to view the full result.\n\n"
            f"[Workflow run]({RUN_URL})\n"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([("POST", COMMENTS, expected)], self.api.mutations)
        self.assertEqual(expected, self.summary.read_text(encoding="utf-8"))

    def test_failed_preview_reports_failure_even_if_the_digest_is_partial(self) -> None:
        self.digest.write_text('{"steps":[', encoding="utf-8")

        result = self.report("failure")

        self.assertEqual(0, result.returncode, result.stderr)
        body = self.summary.read_text(encoding="utf-8")
        self.assertEqual([("POST", COMMENTS, body)], self.api.mutations)
        self.assertIn(f"**Preview failed.** [Open the workflow run]({RUN_URL})", body)

    def test_skipped_preview_reports_the_outcome_without_a_digest(self) -> None:
        result = self.report("skipped")

        self.assertEqual(0, result.returncode, result.stderr)
        body = self.summary.read_text(encoding="utf-8")
        self.assertEqual([], self.api.mutations)
        self.assertEqual(
            f"{MARKER}\n## Pulumi preview · prototype\n\n"
            f"Preview skipped. [Open the workflow run]({RUN_URL}).\n",
            body,
        )

    def test_skipped_preview_deletes_only_matching_bot_comment(self) -> None:
        self.api.pages = [
            [comment(1, login="human"), comment(2, body="Quoted:\n" + MARKER)],
            [comment(3, body="<!-- pulumi-preview:other -->"), comment(4)],
        ]
        result = self.report("skipped")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([("DELETE", f"/repos/{REPOSITORY}/issues/comments/4", "")], self.api.mutations)
        self.assertIn("Preview skipped", self.summary.read_text())

    def test_stale_skipped_preview_does_not_delete_comment(self) -> None:
        self.api.head = "new-head"
        self.api.pages = [[comment(1)], []]
        result = self.report("skipped")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)

    def test_unreadable_digest_for_successful_command_reports_failure_and_fails_the_step(self) -> None:
        self.digest.write_text('{"steps":[', encoding="utf-8")

        result = self.report("success")

        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("Could not read the Pulumi preview digest", result.stderr)
        body = self.summary.read_text(encoding="utf-8")
        self.assertEqual([("POST", COMMENTS, body)], self.api.mutations)
        self.assertIn("**Preview failed.**", body)

    def test_malformed_digest_reports_failure_instead_of_clean_preview(self) -> None:
        for value in ({"steps": None}, {"unrelated": True}, {"steps": [{}]},
                      {"steps": [{"op": "create", "urn": "bad"}]}, {"diagnostics": [None]}):
            with self.subTest(value=value):
                self.digest.write_text(json.dumps(value))
                self.summary.unlink(missing_ok=True)
                self.api.mutations.clear()
                result = self.report("success")
                self.assertEqual(1, result.returncode, result.stderr)
                body = self.summary.read_text()
                self.assertIn("**Preview failed.**", body)
                self.assertNotIn("No resource changes.", body)
                self.assertEqual([("POST", COMMENTS, body)], self.api.mutations)

    def test_empty_digest_allows_omitted_optional_fields(self) -> None:
        self.digest.write_text("{}")
        result = self.report("success")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("No resource changes.", self.summary.read_text())

    def test_stale_preview_preserves_only_the_job_summary(self) -> None:
        self.api.head = "changed"

        result = self.report("failure")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)
        self.assertIn("**Preview failed.**", self.summary.read_text(encoding="utf-8"))

    def test_denied_comment_preserves_the_job_summary(self) -> None:
        self.api.mutation_response = 403
        self.api.error_headers = {"X-RateLimit-Remaining": "42"}

        result = self.report("failure")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("GitHub denied permission", result.stderr)
        self.assertEqual([], self.api.mutations)
        self.assertIn("**Preview failed.**", self.summary.read_text(encoding="utf-8"))

    def test_rate_limited_comment_fails_the_step_and_preserves_the_summary(self) -> None:
        self.api.pages = [[comment(1)], []]
        self.api.mutation_response = 403
        for headers, message in (
            ({"X-RateLimit-Remaining": "0"}, "Forbidden"),
            ({"Retry-After": "60"}, "Forbidden"),
            ({"X-RateLimit-Remaining": "42"}, "You have exceeded a secondary rate limit."),
        ):
            with self.subTest(headers=headers, message=message):
                self.api.error_headers = headers
                self.api.error_message = message
                self.summary.unlink(missing_ok=True)

                result = self.report("skipped")

                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn("GitHub rate-limited the preview comment request (HTTP 403).", result.stderr)
                self.assertIn("Preview skipped.", self.summary.read_text(encoding="utf-8"))

    def test_run_outside_a_pull_request_writes_only_the_job_summary(self) -> None:
        self.event.write_text("{}", encoding="utf-8")

        result = self.report("failure")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.api.mutations)
        self.assertIn("**Preview failed.**", self.summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
