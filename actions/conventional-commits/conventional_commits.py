# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import re
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


HEADER = re.compile(
    r"(?:feat|fix|perf|refactor|docs|test|build|ci|style|chore|revert)"
    r"(?:\([^\s()][^()\r\n]*\))?!?: \S[^\r\n]*"
)
FORMAT = "Use type(scope): description, with an optional scope and optional ! before the colon."


def valid_message(message: str) -> bool:
    return bool(HEADER.fullmatch(message.split("\n", 1)[0].rstrip("\r")))


def report_error(message: str) -> None:
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::error::{escaped}")


def api_get(url: str) -> object:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def check_pull_request(url: str, expected_head: str) -> int:
    pull_request = api_get(url)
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

    failures = 0
    if not HEADER.fullmatch(title):
        report_error(f"Invalid PR title: {title}. {FORMAT}")
        failures += 1

    checked = 0
    last_sha = ""
    page = 1
    while checked < count:
        commits = api_get(f"{url}/commits?per_page=100&page={page}")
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
                failures += 1
        checked += len(commits)
        page += 1

    if checked != count or last_sha != expected_head:
        raise ValueError("The pull request commit list changed or is incomplete. Rerun the check.")
    print(f"Checked the PR title and {checked} commit(s); found {failures} invalid message(s).")
    return int(failures > 0)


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
