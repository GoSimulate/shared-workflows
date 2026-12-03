# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import html
import json
import os
from pathlib import Path
from typing import NotRequired, TypedDict, cast
from urllib.request import Request, urlopen


MARKER = "<!-- ort-licence-compliance -->"
EVALUATION_FILE = "evaluation-result.json"


class PullRequestHead(TypedDict):
    sha: str


class PullRequest(TypedDict):
    head: PullRequestHead


class CommentAuthor(TypedDict):
    login: str


class Comment(TypedDict):
    id: int
    user: CommentAuthor
    body: str


class Violation(TypedDict):
    pkg: str
    message: str
    license: NotRequired[str | None]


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


def main() -> None:
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name != "pull_request":
        return

    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    comment_from_local_results(repo, event["number"], event["pull_request"]["head"]["sha"])


if __name__ == "__main__":
    main()
