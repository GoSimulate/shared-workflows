# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import html
import io
import json
import os
import re
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, NotRequired, TypedDict, cast
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zipfile import ZipFile


MARKER = "<!-- ort-licence-compliance -->"
EVALUATION_FILE = "evaluation-result.json"


class PullRequestHead(TypedDict):
    sha: str


class Repository(TypedDict):
    full_name: str


class PullRequestBase(TypedDict):
    repo: Repository


class PullRequest(TypedDict):
    head: PullRequestHead
    base: PullRequestBase
    merge_commit_sha: str | None


class CommentAuthor(TypedDict):
    login: str


class Comment(TypedDict):
    id: int
    user: CommentAuthor
    body: str


class Artifact(TypedDict):
    id: int
    name: str
    expired: bool


class ArtifactList(TypedDict):
    artifacts: list[Artifact]


class PullRequestNumber(TypedDict):
    number: int


class WorkflowRun(TypedDict):
    event: str
    conclusion: str
    id: int
    head_sha: str
    pull_requests: NotRequired[list[PullRequestNumber]]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, request: Request, fp: IO[bytes], code: int, message: str,
        headers: HTTPMessage, new_url: str,
    ) -> None:
        return None


def api(path: str, method: str = "GET", body: dict[str, str] | None = None) -> object:
    data = json.dumps(body).encode() if body is not None else None
    request = Request(
        os.environ["GITHUB_API_URL"] + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request) as response:
        return json.load(response)


def result_files(repo: str, run_id: int) -> dict[str, bytes]:
    response = cast(ArtifactList, api(f"/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"))
    matches = [
        item for item in response["artifacts"]
        if item["name"] == os.environ["ORT_ARTIFACT_NAME"] and not item["expired"]
    ]
    if not matches:
        raise ValueError("ORT run has no results artifact")

    path = f"/repos/{repo}/actions/artifacts/{matches[0]['id']}/zip"
    request = Request(
        os.environ["GITHUB_API_URL"] + path,
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"},
    )
    try:
        with build_opener(NoRedirect()).open(request):
            raise ValueError("GitHub did not redirect to the artifact archive")
    except HTTPError as error:
        if error.code != 302:
            raise
        location = error.headers["Location"]
        error.close()
    if urlparse(location).scheme != "https":
        raise ValueError("Artifact archive did not use HTTPS")

    with urlopen(location) as response:
        payload = response.read(20_000_001)
    if len(payload) > 20_000_000:
        raise ValueError("ORT result artifact is unexpectedly large")
    with ZipFile(io.BytesIO(payload)) as archive:
        return {
            name: archive.read(name)
            for name in ("pr-number", EVALUATION_FILE)
            if name in archive.namelist() and archive.getinfo(name).file_size <= 10_000_000
        }


def cell(value: object) -> str:
    content = html.escape(str(value).replace("|", "\\|").replace("\n", " ")[:300])
    return f"<code>{content}</code>"


def failure_body(evaluation: bytes | None, run_url: str) -> str:
    lines = [MARKER, "## Licence compliance failed", ""]
    if evaluation is not None:
        try:
            violations = json.loads(evaluation)["evaluator"]["violations"]
        except (ValueError, KeyError, TypeError):
            violations = None
        if violations is None:
            lines.append("ORT produced an unreadable evaluation result. Check the workflow log.")
        elif violations:
            lines.extend(["| Package | Licence | Finding |", "| --- | --- | --- |"])
            for violation in violations[:20]:
                lines.append(
                    f"| {cell(violation['pkg'])} | {cell(violation.get('license') or 'Unknown')} "
                    f"| {cell(violation['message'])} |"
                )
            if len(violations) > 20:
                lines.append(f"\n{len(violations) - 20} more findings are in the workflow result.")
        else:
            lines.append("ORT failed without a policy violation. Check the workflow log.")
    else:
        lines.append("ORT did not produce an evaluation result. Check the workflow log.")
    lines.extend(["", f"[View the ORT run]({run_url})"])
    return "\n".join(lines)


def existing_comment(repo: str, number: int) -> Comment | None:
    page = 1
    while True:
        comments = cast(
            list[Comment],
            api(f"/repos/{repo}/issues/{number}/comments?per_page=100&page={page}"),
        )
        for comment in comments:
            if comment["user"]["login"] == "github-actions[bot]" and MARKER in comment["body"]:
                return comment
        if len(comments) < 100:
            return None
        page += 1


def update_comment(
    repo: str, number: int, succeeded: bool, evaluation: bytes | None, run_id: str | int,
) -> None:
    existing = existing_comment(repo, number)
    if not succeeded:
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{run_id}"
        body = failure_body(evaluation, run_url)
    elif existing:
        body = f"{MARKER}\n## Licence compliance passed\n\nThe current ORT run passed."
    else:
        return

    if existing:
        api(f"/repos/{repo}/issues/comments/{existing['id']}", "PATCH", {"body": body})
    else:
        api(f"/repos/{repo}/issues/{number}/comments", "POST", {"body": body})


def comment_from_local_results(repo: str, number: int, head_sha: str) -> None:
    pr = cast(PullRequest, api(f"/repos/{repo}/pulls/{number}"))
    if pr["head"]["sha"] != head_sha:
        return

    succeeded = os.environ["ORT_SUCCEEDED"] == "true"
    results_path = os.environ["ORT_RESULTS_PATH"]
    evaluation = None
    if not succeeded and results_path:
        evaluation_file = Path(results_path) / EVALUATION_FILE
        if evaluation_file.exists():
            evaluation = evaluation_file.read_bytes()
    update_comment(repo, number, succeeded, evaluation, os.environ["GITHUB_RUN_ID"])


def comment_from_workflow_run(repo: str, run: WorkflowRun) -> None:
    if run["event"] != "pull_request" or run["conclusion"] not in {"success", "failure"}:
        return

    files = result_files(repo, run["id"])
    raw_number = files["pr-number"].decode().strip()
    if not re.fullmatch(r"[1-9][0-9]*", raw_number):
        raise ValueError("Invalid pull request number in ORT artifact")

    number = int(raw_number)
    associated_prs = run.get("pull_requests", [])
    if associated_prs and number not in {item["number"] for item in associated_prs}:
        raise ValueError("ORT artifact names a different pull request from the workflow run")
    pr = cast(PullRequest, api(f"/repos/{repo}/pulls/{number}"))
    if pr["base"]["repo"]["full_name"] != repo or run["head_sha"] not in {
        pr["head"]["sha"],
        pr["merge_commit_sha"],
    }:
        raise ValueError("ORT run does not match the pull request's current head")

    update_comment(repo, number, run["conclusion"] == "success", files.get(EVALUATION_FILE), run["id"])


def main() -> None:
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name not in {"pull_request", "workflow_run"}:
        return

    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    if event_name == "pull_request":
        comment_from_local_results(repo, event["number"], event["pull_request"]["head"]["sha"])
    else:
        comment_from_workflow_run(repo, event["workflow_run"])


if __name__ == "__main__":
    main()
