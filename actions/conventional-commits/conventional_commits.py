# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import re
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import Request, urlopen


HEADER = re.compile(
    r"(?:feat|fix|perf|refactor|docs|test|build|ci|style|chore|revert)"
    r"(?:\([^\s()][^()\r\n]*\))?!?: \S[^\r\n]*"
)
FORMAT = "Use type(scope): description, with an optional scope and optional ! before the colon."
MARKER = "<!-- gosim-conventional-commits -->"
MAX_COMMENT_LENGTH = 65_536


def valid_message(message: str) -> bool:
    return bool(HEADER.fullmatch(message.split("\n", 1)[0].rstrip("\r")))


def report_error(message: str) -> None:
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::error::{escaped}")


def api_request(url: str) -> object:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def prepare_comment(problems: list[str]) -> None:
    body = "\n".join([
        MARKER, "### Conventional commit problems", "", *problems, "", FORMAT,
        "Allowed types: feat, fix, perf, refactor, docs, test, build, ci, style, chore, revert.",
        "Correct the PR title or amend the listed commits. This comment is removed when the check passes.",
    ])
    if len(body) > MAX_COMMENT_LENGTH:
        body = "\n".join([
            MARKER, "### Conventional commit problems", "",
            "Conventional commit violations were found in the PR title or commits.",
            "The details exceed the comment length limit. Check the action log for the full list of violations.",
            "This comment is removed when the check passes.",
        ])
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.environ["RUNNER_TEMP"], suffix=".md", delete=False) as report:
        report.write(body)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"operation={'upsert' if problems else 'delete'}\ncontent-path={report.name}\n")


def code(text: str) -> str:
    escaped = escape(text.replace("\r", " ").replace("\n", " "))
    return f"<code>{escaped}</code>"


def check_pull_request(url: str, expected_head: str) -> int:
    pull_request = api_request(url)
    if not isinstance(pull_request, dict):
        raise ValueError("GitHub returned invalid pull request metadata.")
    title = pull_request.get("title")
    head = pull_request.get("head")
    count = pull_request.get("commits")
    if (not isinstance(title, str) or not isinstance(head, dict)
            or not isinstance(count, int) or count < 1):
        raise ValueError("GitHub returned incomplete pull request metadata.")
    if head.get("sha") != expected_head:
        raise ValueError("The pull request head changed. Rerun the check for the latest revision.")

    problems: list[str] = []
    if not HEADER.fullmatch(title):
        report_error(f"Invalid PR title: {title}. {FORMAT}")
        problems.append(f"- PR title: {code(title)}")

    checked = 0
    last_sha = ""
    page = 1
    while checked < count:
        commits = api_request(f"{url}/commits?per_page=100&page={page}")
        if not isinstance(commits, list) or not commits:
            raise ValueError("GitHub did not return all pull request commits.")
        for commit in commits:
            if not isinstance(commit, dict) or not isinstance(commit.get("sha"), str):
                raise ValueError("GitHub returned invalid commit metadata.")
            details = commit.get("commit")
            if not isinstance(details, dict) or not isinstance(details.get("message"), str):
                raise ValueError("GitHub returned an incomplete commit message.")
            last_sha = commit["sha"]
            message = details["message"]
            if not valid_message(message):
                subject = message.split("\n", 1)[0]
                report_error(f"Invalid commit {last_sha}: {subject}. {FORMAT}")
                problems.append(f"- Commit {code(last_sha)}: {code(subject)}")
        checked += len(commits)
        page += 1

    if checked != count or last_sha != expected_head:
        raise ValueError("The pull request commit list changed or is incomplete. Rerun the check.")
    current = api_request(url)
    current_head = current.get("head") if isinstance(current, dict) else None
    if (not isinstance(current, dict) or current.get("title") != title or current.get("commits") != count
            or not isinstance(current_head, dict) or current_head.get("sha") != expected_head):
        raise ValueError("The pull request changed during validation. Rerun the check.")
    prepare_comment(problems)
    print(f"Checked the PR title and {checked} commit(s); found {len(problems)} invalid message(s).")
    return int(bool(problems))


def main() -> int:
    if os.environ.get("GITHUB_EVENT_NAME") not in {"pull_request", "pull_request_target"}:
        raise ValueError("Conventional commits requires a pull request event.")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    url = (f"{os.environ['GITHUB_API_URL'].rstrip('/')}/repos/"
           f"{os.environ['GITHUB_REPOSITORY']}/pulls/{event['number']}")
    return check_pull_request(url, event["pull_request"]["head"]["sha"])


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, OSError, URLError) as error:
        report_error(str(error))
        raise SystemExit(1)
