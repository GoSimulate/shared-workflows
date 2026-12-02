# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "gitpython==3.2.1",
# ]
# ///

import json
import os
from tempfile import TemporaryFile
from typing import TypedDict, cast
from urllib.request import Request, urlopen

from git import Repo


MARKER = "<!-- gosim-canonical-file-guard -->"
SOURCE = "https://github.com/GoSimulate/github-infra/tree/main/infra/Github.Infrastructure/CanonicalFiles"


class CommentUser(TypedDict):
    login: str


class Comment(TypedDict):
    id: int
    user: CommentUser | None
    body: str | None


def canonical_files(repository: Repo) -> set[str]:
    tracked = repository.git.ls_files("-z")
    with TemporaryFile() as paths:
        paths.write(tracked.encode())
        paths.seek(0)
        attributes = repository.git.check_attr("-z", "--stdin", "gosim-canonical", istream=paths)
    fields = attributes.split("\0")
    return {
        fields[index]
        for index in range(0, len(fields) - 1, 3)
        if fields[index + 2] == "set"
    }


def update_comment(paths: list[str], api: str, repository: str, pr_number: str, token: str) -> None:
    comments_url = f"{api}/repos/{repository}/issues/{pr_number}/comments"

    def api_request(url: str, method: str = "GET", body: str | None = None) -> tuple[object, str | None]:
        payload = json.dumps({"body": body}).encode() if body is not None else None
        request = Request(url, data=payload, method=method, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urlopen(request, timeout=30) as response:
            result = None if response.status == 204 else json.load(response)
            next_url = next((part.split(";", 1)[0].strip(" <>") for part in response.headers.get("Link", "").split(",") if 'rel="next"' in part), None)
        return result, next_url

    guard_comments: list[Comment] = []
    page: str | None = f"{comments_url}?per_page=100"
    while page:
        result, page = api_request(page)
        for comment in cast(list[Comment], result):
            if (comment.get("user") or {}).get("login") == "github-actions[bot]" and MARKER in (comment.get("body") or ""):
                guard_comments.append(comment)

    body = "\n".join([
        MARKER,
        "### Canonical files changed",
        "",
        *(f"- `{path}`" for path in paths),
        "",
        f"These files are managed in [GoSimulate/github-infra]({SOURCE}). Make the corresponding changes there instead.",
    ])
    if not paths:
        for comment in guard_comments:
            api_request(f"{api}/repos/{repository}/issues/comments/{comment['id']}", "DELETE")
    elif guard_comments:
        api_request(f"{api}/repos/{repository}/issues/comments/{guard_comments[0]['id']}", "PATCH", body)
    else:
        api_request(comments_url, "POST", body)


def main() -> int:
    repository = Repo(os.getcwd())
    canonical = canonical_files(repository)
    repository.git.fetch("--no-tags", "origin", f"refs/pull/{os.environ['PR_NUMBER']}/head")
    if repository.commit("FETCH_HEAD").hexsha != os.environ["HEAD_SHA"]:
        print("::error::The pull request changed while this run started. Rerun the guard for the latest revision.")
        return 1

    changed = repository.git.diff(
        "--name-only", "--no-renames", "-z", f"{os.environ['BASE_SHA']}...FETCH_HEAD", "--",
    )
    paths = [path for path in changed.split("\0") if path in canonical]
    for path in paths:
        escaped = path.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error::Canonical file changed: {escaped}. Make the change in https://github.com/GoSimulate/github-infra instead.")

    update_comment(
        paths, os.environ["GITHUB_API_URL"].rstrip("/"), os.environ["GITHUB_REPOSITORY"],
        os.environ["PR_NUMBER"], os.environ["GITHUB_TOKEN"],
    )
    return int(bool(paths))


if __name__ == "__main__":
    raise SystemExit(main())
