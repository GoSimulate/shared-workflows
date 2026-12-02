# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "gitpython==3.2.1",
#     "pyyaml==6.0.4",
# ]
# ///

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryFile
from typing import TypedDict, cast

from git import GitCommandError, Repo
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


class GroupLoader(yaml.SafeLoader):
    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        # Explicit keys can override YAML merge defaults.
        names: set[str] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag not in {
                "tag:yaml.org,2002:str", "tag:yaml.org,2002:value",
            }:
                continue
            if key.value in names:
                raise ValueError(f"Duplicate group name {key.value!r}")
            names.add(key.value)
        super().flatten_mapping(node)


def read_groups(value: str) -> dict[str, list[str]]:
    groups = yaml.load(value, Loader=GroupLoader)
    if not isinstance(groups, dict) or not groups:
        raise ValueError("groups must be a non-empty mapping of names to Git pathspec lists")
    for name, patterns in groups.items():
        if not isinstance(name, str):
            raise ValueError("group names must be strings")
        if not isinstance(patterns, list) or not patterns or not all(isinstance(pattern, str) and pattern for pattern in patterns):
            raise ValueError(f"group {name!r} must contain a non-empty list of Git pathspecs")
    return groups


def ensure_commit(repository: Repo, sha: str, token: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise ValueError(f"Invalid comparison commit SHA {sha!r}")
    try:
        repository.git.rev_parse("--verify", "--quiet", f"{sha}^{{commit}}")
        return
    except GitCommandError:
        pass

    # Fetch the SHA directly because a force push can remove it from every branch.
    command = ["git"]
    environment = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GIT_TRACE_REDACT": "1"}
    remote = "origin"
    if token:
        server = os.environ["GITHUB_SERVER_URL"].rstrip("/")
        remote = f"{server}/{os.environ['GITHUB_REPOSITORY']}"
        credentials = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        environment["CHANGE_DETECTION_AUTH_HEADER"] = f"AUTHORIZATION: basic {credentials}"
        command.append(f"--config-env=http.{remote}.extraheader=CHANGE_DETECTION_AUTH_HEADER")

    result = subprocess.run(
        [*command, "fetch", "--no-tags", "--no-write-fetch-head", remote, sha],
        cwd=repository.working_dir, env=environment, capture_output=True,
    )
    if result.returncode != 0:
        raise ValueError(f"Could not fetch comparison commit {sha} from the repository")


def comparison(repository: Repo, event_name: str, event: object, token: str) -> str:
    if event_name == "pull_request":
        pr = cast(PullRequestEvent, event)["pull_request"]
        base, head = pr["base"]["sha"], pr["head"]["sha"]
        ensure_commit(repository, base, token)
        ensure_commit(repository, head, token)
        return f"{base}...{head}"
    if event_name == "push":
        push = cast(PushEvent, event)
        before, after = push["before"], push["after"]
        missing_before, missing_after = set(before) == {"0"}, set(after) == {"0"}
        if not missing_before:
            ensure_commit(repository, before, token)
        if not missing_after:
            ensure_commit(repository, after, token)
        if missing_before or missing_after:
            with TemporaryFile() as empty:
                empty_tree = repository.git.mktree(istream=empty)
            before = empty_tree if missing_before else before
            after = empty_tree if missing_after else after
        return f"{before}..{after}"
    raise ValueError(f"Unsupported event: {event_name}")


def main() -> int:
    token = os.environ.pop("CHANGE_DETECTION_TOKEN", "")
    groups = read_groups(os.environ["CHANGE_GROUPS"])
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name == "workflow_dispatch":
        changes = dict.fromkeys(groups, True)
    else:
        repository = Repo(os.getcwd())
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        revision = comparison(repository, event_name, event, token)
        changes = {
            name: bool(repository.git.diff("--name-only", "--no-renames", "-z", revision, "--", *patterns))
            for name, patterns in groups.items()
        }
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"changes={json.dumps(changes, separators=(',', ':'))}\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, yaml.YAMLError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
