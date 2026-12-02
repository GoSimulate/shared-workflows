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
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zipfile import ZipFile


MARKER = "<!-- ort-licence-compliance -->"
EVALUATION_FILE = "evaluation-result.json"
OUTCOME_FILE = "outcome"


class Repository(TypedDict):
    full_name: str


class PullRequestHead(TypedDict):
    sha: str
    ref: str
    repo: Repository | None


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
    head_branch: NotRequired[str | None]
    head_repository: NotRequired[Repository | None]
    pull_requests: NotRequired[list[PullRequestNumber]]


class Violation(TypedDict):
    pkg: str
    message: str
    license: NotRequired[str | None]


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
    name = os.environ["ORT_ARTIFACT_NAME"]
    query = urlencode({"name": name})
    response = cast(ArtifactList, api(f"/repos/{repo}/actions/runs/{run_id}/artifacts?{query}"))
    matches = [
        item for item in response["artifacts"]
        if item["name"] == name and not item["expired"]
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
            for name in ("pr-number", OUTCOME_FILE, EVALUATION_FILE)
            if name in archive.namelist() and archive.getinfo(name).file_size <= 10_000_000
        }


def cell(value: str) -> str:
    content = html.escape(" ".join(value.splitlines())[:300]).replace("|", "&#124;")
    return f"<code>{content}</code>"


def read_violations(evaluation: bytes) -> list[Violation]:
    violations = json.loads(evaluation)["evaluator"]["violations"]
    if not isinstance(violations, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("pkg"), str)
        or not isinstance(item.get("message"), str)
        or (item.get("license") is not None and not isinstance(item["license"], str))
        for item in violations
    ):
        raise ValueError("Invalid ORT evaluator violations")
    return cast(list[Violation], violations)


def finding_lines(violations: list[Violation]) -> list[str]:
    lines = ["| Package | Licence | Finding |", "| --- | --- | --- |"]
    for violation in violations[:20]:
        lines.append(
            f"| {cell(violation['pkg'])} | {cell(violation.get('license') or 'Unknown')} "
            f"| {cell(violation['message'])} |"
        )
    if len(violations) > 20:
        lines.append(f"\n{len(violations) - 20} more findings are in the workflow result.")
    return lines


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
    repo: str, number: int, succeeded: bool | None, evaluation: bytes | None, run_id: str | int,
) -> None:
    problem = None
    violations = []
    if evaluation is not None:
        try:
            violations = read_violations(evaluation)
        except (ValueError, KeyError, TypeError, RecursionError):
            problem = "ORT produced an unreadable evaluation result. Check the workflow log."
            if succeeded:
                succeeded = None

    existing = existing_comment(repo, number)
    if succeeded and not existing:
        return

    status = {True: "passed", False: "failed", None: "result unavailable"}[succeeded]
    lines = [MARKER, f"## Licence compliance {status}", ""]
    if problem:
        lines.append(problem)
    elif succeeded is None:
        lines.append("ORT results are incomplete or unreadable. Check the workflow log.")
    elif violations:
        lines.extend(finding_lines(violations))
    elif succeeded:
        lines.append("ORT reported no policy violations.")
    elif evaluation is None:
        lines.append("ORT did not produce an evaluation result. Check the workflow log.")
    else:
        lines.append("ORT failed without a policy violation. Check the workflow log.")

    if succeeded is not True or violations:
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{run_id}"
        lines.extend(["", f"[View the ORT run]({run_url})"])
    body = "\n".join(lines)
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
    if results_path:
        evaluation_file = Path(results_path) / EVALUATION_FILE
        if evaluation_file.exists():
            evaluation = evaluation_file.read_bytes()
    update_comment(repo, number, succeeded, evaluation, os.environ["GITHUB_RUN_ID"])


def verify_pull_request_source(repo: str, number: int, pr: PullRequest, run: WorkflowRun) -> None:
    source = run.get("head_repository")
    branch = run.get("head_branch")
    pr_source = pr["head"].get("repo")
    if (
        not source or not branch or not pr_source or branch != pr["head"].get("ref")
        or source["full_name"].casefold() != pr_source["full_name"].casefold()
    ):
        raise ValueError("ORT run source does not match the pull request's repository and branch")

    owner = source["full_name"].split("/", 1)[0]
    query = urlencode({"state": "open", "head": f"{owner}:{branch}", "per_page": 2})
    matches = cast(list[PullRequestNumber], api(f"/repos/{repo}/pulls?{query}"))
    if [item["number"] for item in matches] != [number]:
        raise ValueError("ORT run cannot be matched to a single open pull request")


def comment_from_workflow_run(repo: str, run: WorkflowRun) -> None:
    if run["event"] != "pull_request" or run["conclusion"] not in {"success", "failure"}:
        return

    files = result_files(repo, run["id"])
    raw_number = files["pr-number"].decode().strip()
    if not re.fullmatch(r"[1-9][0-9]*", raw_number):
        raise ValueError("Invalid pull request number in ORT artifact")

    number = int(raw_number)
    associated_prs = {item["number"] for item in run.get("pull_requests", [])}
    if associated_prs and associated_prs != {number}:
        raise ValueError("ORT artifact does not match a single pull request associated with the workflow run")
    pr = cast(PullRequest, api(f"/repos/{repo}/pulls/{number}"))
    if pr["base"]["repo"]["full_name"] != repo or run["head_sha"] not in {
        pr["head"]["sha"],
        pr["merge_commit_sha"],
    }:
        raise ValueError("ORT run does not match the pull request's current head")
    if not associated_prs:
        verify_pull_request_source(repo, number, pr, run)

    outcome = files.get(OUTCOME_FILE, b"").strip()
    evaluation = files.get(EVALUATION_FILE)
    succeeded = {b"success": True, b"failure": False}.get(outcome)
    if succeeded and evaluation is None:
        succeeded = None
    update_comment(repo, number, succeeded, evaluation, run["id"])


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
