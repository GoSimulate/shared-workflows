# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def output(name: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"{name}={value}\n")


def api(url: str, method: str = "GET", body: str | None = None) -> object:
    payload = json.dumps({"body": body}).encode("utf-8") if body is not None else None
    request = Request(url, data=payload, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=30) as response:
        return None if response.status == 204 else json.load(response)


def comment_body(marker: str) -> str:
    content = os.environ.get("BOT_COMMENT_CONTENT", "")
    path = os.environ.get("BOT_COMMENT_CONTENT_PATH", "")
    if content and path:
        raise ValueError("Supply content or content-path, not both.")
    if path:
        content = Path(path).read_text(encoding="utf-8")
    if not content.strip():
        raise ValueError("Upsert requires non-empty content or content-path.")
    if content.splitlines()[0] == marker:
        return content
    return f"{marker}\n{content}"


def matching_comments(url: str, marker: str) -> list[int]:
    identifiers: list[int] = []
    page = 1
    while True:
        comments = api(f"{url}?per_page=100&page={page}")
        if not isinstance(comments, list):
            raise ValueError("GitHub returned invalid issue comments.")
        for comment in comments:
            if not isinstance(comment, dict):
                raise ValueError("GitHub returned invalid comment metadata.")
            author = comment.get("user")
            body = comment.get("body")
            if (isinstance(author, dict) and author.get("login") == "github-actions[bot]"
                    and isinstance(body, str) and body.split("\n", 1)[0].rstrip("\r") == marker):
                identifier = comment.get("id")
                if not isinstance(identifier, int) or isinstance(identifier, bool):
                    raise ValueError("GitHub returned an invalid comment ID.")
                identifiers.append(identifier)
        if len(comments) < 100:
            return identifiers
        page += 1


def main() -> int:
    output("comment-id", "")
    output("error-status", "")
    output("rate-limited", "false")
    key = os.environ.get("BOT_COMMENT_KEY", "")
    if not key.strip() or any(character in key for character in "\r\n<>"):
        raise ValueError("Supply a non-blank, single-line key without HTML comment delimiters.")
    operation = os.environ.get("BOT_COMMENT_OPERATION", "")
    if operation not in {"upsert", "delete"}:
        raise ValueError("Operation must be upsert or delete.")
    create_if_missing = os.environ.get("BOT_COMMENT_CREATE_IF_MISSING", "true")
    if create_if_missing not in {"true", "false"}:
        raise ValueError("create-if-missing must be true or false.")
    marker = f"<!-- {key} -->"
    body = comment_body(marker) if operation == "upsert" else None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    pull_request = event.get("pull_request")
    if not isinstance(pull_request, dict):
        raise ValueError("Bot comment requires a pull request event.")
    number = event.get("number", pull_request.get("number"))
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ValueError("The event must contain a valid pull request number.")
    repository_url = f"{os.environ['GITHUB_API_URL'].rstrip('/')}/repos/{os.environ['GITHUB_REPOSITORY']}"
    comments_url = f"{repository_url}/issues/{number}/comments"
    identifiers = matching_comments(comments_url, marker)
    if operation == "upsert":
        if not identifiers and create_if_missing == "false":
            return 0
        if identifiers:
            identifier = identifiers.pop(0)
            api(f"{repository_url}/issues/comments/{identifier}", "PATCH", body)
        else:
            result = api(comments_url, "POST", body)
            if (not isinstance(result, dict) or not isinstance(result.get("id"), int)
                    or isinstance(result["id"], bool)):
                raise ValueError("GitHub did not return the created comment ID.")
            identifier = result["id"]
        output("comment-id", str(identifier))
    for identifier in identifiers:
        api(f"{repository_url}/issues/comments/{identifier}", "DELETE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except HTTPError as error:
        with error:
            rate_limited = error.code == 429 or (error.code == 403 and (
                error.headers.get("X-RateLimit-Remaining") == "0"
                or "Retry-After" in error.headers
                or b"rate limit" in error.read().lower()
            ))
        output("error-status", str(error.code))
        output("rate-limited", str(rate_limited).lower())
        print(f"GitHub comment request failed (HTTP {error.code}).", file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, KeyError, URLError) as error:
        print(f"Bot comment failed: {error}", file=sys.stderr)
        raise SystemExit(1)
