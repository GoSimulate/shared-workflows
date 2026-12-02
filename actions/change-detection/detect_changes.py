# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "gitpython==3.2.1",
#     "pyyaml==6.0.4",
# ]
# ///

import json
import os
from pathlib import Path
from tempfile import TemporaryFile
from typing import TypedDict, cast

from git import Repo
import yaml


class CommitRef(TypedDict):
    sha: str


class PullRequest(TypedDict):
    base: CommitRef
    head: CommitRef


class PullRequestEvent(TypedDict):
    pull_request: PullRequest


class PushEvent(TypedDict):
    before: str
    after: str


def read_groups(value: str) -> dict[str, list[str]]:
    groups = yaml.safe_load(value)
    if not isinstance(groups, dict) or not groups:
        raise ValueError("groups must be a non-empty mapping of names to Git pathspec lists")
    for name, patterns in groups.items():
        if not isinstance(name, str):
            raise ValueError("group names must be strings")
        if not isinstance(patterns, list) or not patterns or not all(isinstance(pattern, str) and pattern for pattern in patterns):
            raise ValueError(f"group {name!r} must contain a non-empty list of Git pathspecs")
    return groups


def comparison(repository: Repo, event_name: str, event: object) -> str:
    if event_name == "pull_request":
        pr = cast(PullRequestEvent, event)["pull_request"]
        return f"{pr['base']['sha']}...{pr['head']['sha']}"
    if event_name == "push":
        push = cast(PushEvent, event)
        before, after = push["before"], push["after"]
        if set(before) == {"0"} or set(after) == {"0"}:
            with TemporaryFile() as empty:
                empty_tree = repository.git.mktree(istream=empty)
            before = empty_tree if set(before) == {"0"} else before
            after = empty_tree if set(after) == {"0"} else after
        return f"{before}..{after}"
    raise ValueError(f"Unsupported event: {event_name}")


def main() -> int:
    groups = read_groups(os.environ["CHANGE_GROUPS"])
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name == "workflow_dispatch":
        changes = dict.fromkeys(groups, True)
    else:
        repository = Repo(os.getcwd())
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        revision = comparison(repository, event_name, event)
        changes = {
            name: bool(repository.git.diff("--name-only", "--no-renames", "-z", revision, "--", *patterns))
            for name, patterns in groups.items()
        }
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"changes={json.dumps(changes, separators=(',', ':'))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
