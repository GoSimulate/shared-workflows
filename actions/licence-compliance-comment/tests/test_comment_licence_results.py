import io
import json
import os
import runpy
import subprocess
import tempfile
import threading
import unittest
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from zipfile import ZipFile


SCRIPT = Path(__file__).resolve().parents[1] / "comment_licence_results.py"
REPO = "GoSimulate/example"
MARKER = "<!-- ort-licence-compliance -->"
ARTIFACT_URL = "https://artifacts.example.invalid/result.zip"
ARTIFACT_NAME = "ort licence & results"
SOURCE_REPO = "contributor/example"
SOURCE_BRANCH = "feature/licence"
POST_PATH = f"/repos/{REPO}/issues/12/comments"


class CommentApi(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), CommentHandler)
        self.head = "head-sha"
        self.open_prs = [12]
        self.first_page: list[dict[str, object]] = []
        self.second_page: list[dict[str, object]] = []
        self.requests: list[tuple[str, str, str | None]] = []
        self.mutations: list[tuple[str, str, str]] = []
        self.artifact_url = ARTIFACT_URL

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
        elif self.path == f"/repos/{REPO}/pulls?state=open&head=contributor%3Afeature%2Flicence&per_page=2":
            self.respond([{"number": number} for number in self.server.open_prs])
        elif self.path == f"/repos/{REPO}/actions/runs/99/artifacts?name=ort+licence+%26+results":
            self.respond({"artifacts": [
                {"id": 4, "name": ARTIFACT_NAME, "expired": True},
                {"id": 5, "name": ARTIFACT_NAME, "expired": False},
            ]})
        elif self.path == f"/repos/{REPO}/actions/artifacts/5/zip":
            self.send_response(302)
            self.send_header("Location", self.server.artifact_url)
            self.end_headers()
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
        self.respond({})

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
            "ORT_ARTIFACT_NAME": ARTIFACT_NAME,
            "ORT_RESULTS_PATH": str(self.root),
            "ORT_SUCCEEDED": str(succeeded).lower(),
        }

    def run_local_comment(self, *, succeeded: bool = False) -> subprocess.CompletedProcess[str]:
        self.event_path.write_text(json.dumps({"number": 12, "pull_request": {"head": {"sha": "head-sha"}}}))
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)],
            env=self.environment("pull_request", succeeded=succeeded),
            capture_output=True, text=True, timeout=10,
        )

    def run_workflow_comment(
        self, *, number: int = 12, head: str = "merge-sha", conclusion: str = "failure",
        associated_prs: tuple[int, ...] = (12,), source_repo: str | None = SOURCE_REPO,
        source_branch: str | None = SOURCE_BRANCH, outcome: str | None = "failure",
        result: bytes | None = FINDINGS,
    ) -> list[str]:
        self.event_path.write_text(json.dumps({"workflow_run": {
            "event": "pull_request", "conclusion": conclusion, "id": 99,
            "head_sha": head, "pull_requests": [{"number": item} for item in associated_prs],
            "head_repository": {"full_name": source_repo} if source_repo else None,
            "head_branch": source_branch,
        }}))
        archive_bytes = io.BytesIO()
        with ZipFile(archive_bytes, "w") as archive:
            archive.writestr("pr-number", f"{number}\n")
            if outcome is not None:
                archive.writestr("outcome", f"{outcome}\n")
            if result is not None:
                archive.writestr("evaluation-result.json", result)
        downloads: list[str] = []

        def open_url(request: Request | str) -> HTTPResponse | io.BytesIO:
            if isinstance(request, str) and request == ARTIFACT_URL:
                downloads.append(request)
                return io.BytesIO(archive_bytes.getvalue())
            if isinstance(request, Request) and request.full_url.startswith(self.api.url + "/"):
                return urlopen(request)
            raise AssertionError("Unexpected request outside the local API")

        with (
            patch.dict(os.environ, self.environment("workflow_run")),
            patch("urllib.request.urlopen", open_url),
        ):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        return downloads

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

    def test_workflow_run_downloads_artifact_without_token_and_posts_failure(self) -> None:
        self.assertEqual([ARTIFACT_URL], self.run_workflow_comment(conclusion="success"))
        self.assertIn(
            ("GET", f"/repos/{REPO}/actions/artifacts/5/zip", "Bearer local-test-token"),
            self.api.requests,
        )
        ((method, path, body),) = self.api.mutations
        self.assertEqual(("POST", POST_PATH), (method, path))
        self.assertIn("<code>Review.</code>", body)
        self.assertIn(f"https://github.com/{REPO}/actions/runs/99", body)

    def test_passing_licence_check_stays_silent_when_another_job_failed(self) -> None:
        self.assertEqual([ARTIFACT_URL], self.run_workflow_comment(outcome="success", result=evaluation()))
        self.assertEqual([], self.api.mutations)

    def test_passing_check_updates_existing_comment_with_verified_fork_source(self) -> None:
        self.api.first_page = [comment(101)]
        self.assertEqual(
            [ARTIFACT_URL],
            self.run_workflow_comment(
                head="head-sha", associated_prs=(), outcome="success", result=evaluation(),
            ),
        )
        self.assertEqual([(
            "PATCH", f"/repos/{REPO}/issues/comments/101",
            f"{MARKER}\n## Licence compliance passed\n\nORT reported no policy violations.",
        )], self.api.mutations)

    def test_malformed_evaluation_entries_report_unreadable_results_for_either_outcome(self) -> None:
        for outcome in ("failure", "success"):
            for violations in ({}, "invalid", [None], [{"pkg": "Example"}],
                               [{"pkg": "Example", "message": "Review.", "license": 42}]):
                with self.subTest(outcome=outcome, violations=violations):
                    self.api.mutations.clear()
                    self.run_workflow_comment(
                        outcome=outcome, result=json.dumps({"evaluator": {"violations": violations}}).encode(),
                    )
                    ((_, _, body),) = self.api.mutations
                    self.assertIn("ORT produced an unreadable evaluation result. Check the workflow log.", body)
                    self.assertNotIn("Licence compliance passed", body)

    def test_missing_or_invalid_outcome_cannot_claim_pass_from_the_workflow_conclusion(self) -> None:
        for outcome in (None, "unknown"):
            with self.subTest(outcome=outcome):
                self.api.mutations.clear()
                self.run_workflow_comment(conclusion="success", outcome=outcome, result=evaluation())
                ((_, _, body),) = self.api.mutations
                self.assertIn("Licence compliance result unavailable", body)

    def test_success_claim_without_an_evaluation_points_to_the_workflow_log(self) -> None:
        self.run_workflow_comment(outcome="success", result=None)
        ((_, _, body),) = self.api.mutations
        self.assertIn("ORT results are incomplete or unreadable. Check the workflow log.", body)
        self.assertNotIn("Licence compliance passed", body)

    def test_cancelled_workflow_run_does_not_fetch_results(self) -> None:
        self.assertEqual([], self.run_workflow_comment(conclusion="cancelled"))
        self.assertEqual([], self.api.requests)
        self.assertEqual([], self.api.mutations)

    def test_workflow_run_rejects_artifact_naming_a_different_pull_request(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match a single pull request"):
            self.run_workflow_comment(number=34)
        self.assertEqual([], self.api.mutations)

    def test_workflow_run_rejects_multiple_associated_pull_requests(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match a single pull request"):
            self.run_workflow_comment(associated_prs=(12, 34))
        self.assertEqual([], self.api.mutations)

    def test_matching_sha_does_not_establish_the_source_repository_and_branch(self) -> None:
        sources = ((None, SOURCE_BRANCH), ("someone-else/example", SOURCE_BRANCH),
                   (SOURCE_REPO, None), (SOURCE_REPO, "unrelated"))
        for source_repo, source_branch in sources:
            with self.subTest(source_repo=source_repo, source_branch=source_branch):
                with self.assertRaisesRegex(ValueError, "source does not match"):
                    self.run_workflow_comment(
                        head="head-sha", associated_prs=(), source_repo=source_repo, source_branch=source_branch,
                    )
        self.assertEqual([], self.api.mutations)

    def test_workflow_run_rejects_ambiguous_source_branch(self) -> None:
        self.api.open_prs = [12, 34]
        with self.assertRaisesRegex(ValueError, "cannot be matched to a single open pull request"):
            self.run_workflow_comment(head="head-sha", associated_prs=())
        self.assertEqual([], self.api.mutations)

    def test_workflow_run_rejects_outdated_head(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match the pull request's current head"):
            self.run_workflow_comment(head="old-sha")
        self.assertEqual([], self.api.mutations)

    def test_workflow_run_rejects_http_artifact_redirect(self) -> None:
        self.api.artifact_url = f"{self.api.url}/untrusted-archive"
        with self.assertRaisesRegex(ValueError, "did not use HTTPS"):
            self.run_workflow_comment()
        self.assertEqual([], self.api.mutations)
        self.assertFalse(any(path == "/untrusted-archive" for _, path, _ in self.api.requests))


if __name__ == "__main__":
    unittest.main()
