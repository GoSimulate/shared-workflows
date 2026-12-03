# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""Post a compact, expandable Pulumi preview tree to the current pull request."""

import html
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen


UNCHANGED = {"same", "read", "refresh"}
REPLACEMENT = {"replace", "create-replacement", "delete-replaced", "read-replacement"}
ORDER = {"replace": 0, "delete": 1, "update": 2, "create": 3}
SYMBOL = {"replace": "↻", "delete": "−", "update": "~", "create": "+"}
MAX_COMMENT_BYTES = 65_536


Outcome = Literal["success", "failure", "skipped"]


class ResourceState(TypedDict, total=False):
    parent: str


class Step(TypedDict):
    urn: str
    op: str
    oldState: NotRequired[ResourceState | None]
    newState: NotRequired[ResourceState | None]
    diffReasons: NotRequired[list[str] | None]
    replaceReasons: NotRequired[list[str] | None]
    detailedDiff: NotRequired[dict[str, object] | None]


class Diagnostic(TypedDict):
    severity: str


class Digest(TypedDict, total=False):
    steps: list[Step]
    diagnostics: list[Diagnostic]


class PullRequestHead(TypedDict):
    sha: str


class PullRequest(TypedDict):
    number: int
    head: PullRequestHead


class CommentAuthor(TypedDict):
    login: str


class Comment(TypedDict):
    id: int
    user: CommentAuthor | None
    body: str | None


@dataclass
class Resource:
    urn: str
    parent: str = ""
    operations: set[str] = field(default_factory=set)
    properties: set[str] = field(default_factory=set)

    @property
    def name(self) -> str:
        return self.urn.split("::", 3)[3]

    @property
    def type(self) -> str:
        return self.urn.split("::", 3)[2].rsplit("$", 1)[-1]

    @property
    def change(self) -> str:
        if self.operations & REPLACEMENT:
            return "replace"
        for operation in ("delete", "update", "create"):
            if operation in self.operations:
                return operation
        return sorted(self.operations)[0] if self.operations else ""


def safe(value: str) -> str:
    return html.escape(value.replace("\r", " ").replace("\n", " "), quote=True)


def validate_urn(value: object) -> None:
    if not isinstance(value, str) or not value.startswith("urn:pulumi:"):
        raise ValueError("expected a Pulumi resource URN")
    parts = value.split("::", 3)
    if len(parts) != 4 or len(parts[2].rsplit("$", 1)[-1].split(":", 2)) != 3:
        raise ValueError("resource URN must contain a qualified type and name")


def validate_digest(value: object) -> Digest:
    if not isinstance(value, dict) or (value and not value.keys() & {
        "steps", "diagnostics", "config", "duration", "changeSummary", "maybeCorrupt",
    }):
        raise ValueError("expected a Pulumi preview digest")
    steps = value.get("steps", [])
    diagnostics = value.get("diagnostics", [])
    if not isinstance(steps, list) or not isinstance(diagnostics, list):
        raise ValueError("steps and diagnostics must be arrays")
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("op"), str):
            raise ValueError("each step must have an operation")
        urn = step.get("urn")
        validate_urn(urn)
        for key in ("oldState", "newState"):
            state = step.get(key)
            if state is not None and (not isinstance(state, dict) or
                                      not isinstance(state.get("parent", ""), str)):
                raise ValueError("resource states must contain a string parent")
            if state and state.get("parent"):
                validate_urn(state["parent"])
        for key in ("diffReasons", "replaceReasons"):
            reasons = step.get(key)
            if reasons is not None and (not isinstance(reasons, list) or
                                        not all(isinstance(item, str) for item in reasons)):
                raise ValueError("property reasons must be arrays of strings")
        if step.get("detailedDiff") is not None and not isinstance(step["detailedDiff"], dict):
            raise ValueError("detailedDiff must be an object")
    if not all(isinstance(item, dict) and isinstance(item.get("severity", ""), str)
               for item in diagnostics):
        raise ValueError("diagnostics must be objects with string severities")
    return cast(Digest, value)


def resources_from_digest(digest: Digest) -> tuple[dict[str, Resource], set[str]]:
    resources: dict[str, Resource] = {}
    changed: set[str] = set()
    for step in digest.get("steps", []):
        urn = step["urn"]
        resource = resources.setdefault(urn, Resource(urn))
        state: ResourceState = step.get("newState") or step.get("oldState") or {}
        resource.parent = state.get("parent") or resource.parent
        operation = step["op"]
        if operation not in UNCHANGED and resource.type != "pulumi:pulumi:Stack":
            changed.add(urn)
            resource.operations.add(operation)
            resource.properties.update(step.get("diffReasons") or [])
            resource.properties.update(step.get("replaceReasons") or [])
            resource.properties.update((step.get("detailedDiff") or {}).keys())

    visible = set(changed)
    for urn in changed:
        parent = resources[urn].parent
        while parent and parent not in visible:
            visible.add(parent)
            parent = resources.setdefault(parent, Resource(parent)).parent
    return resources, visible


def group_for(resource: Resource) -> tuple[str, str]:
    provider, service, _ = resource.type.split(":", 2)
    return "AWS" if provider.startswith("aws") else provider.title(), service.upper()


def render_tree(
    resources: dict[str, Resource], visible: set[str], changed: set[str], stack: str,
) -> list[str]:
    children: dict[str, list[str]] = defaultdict(list)
    roots: dict[tuple[str, str], list[str]] = defaultdict(list)
    for urn in visible:
        resource = resources[urn]
        if resource.type == "pulumi:pulumi:Stack":
            continue
        if resource.parent in visible and resources[resource.parent].type != "pulumi:pulumi:Stack":
            children[resource.parent].append(urn)
        else:
            roots[group_for(resource)].append(urn)

    def count(urn: str) -> int:
        return int(urn in changed) + sum(count(child) for child in children[urn])

    def sort_key(urn: str) -> tuple[int, int, str, str]:
        resource = resources[urn]
        return (0 if children[urn] else 1, ORDER.get(resource.change, 4), resource.name, urn)

    def render_resource(urn: str) -> list[str]:
        resource = resources[urn]
        change = resource.change
        prefix = f"{SYMBOL.get(change, '•')} {safe(change)} · " if change else ""
        label = f"<code>{safe(resource.name)}</code> <small>{prefix}{safe(resource.type)}</small>"
        properties = sorted(resource.properties)
        if properties:
            listed = ", ".join(f"<code>{safe(path)}</code>" for path in properties[:8])
            if len(properties) > 8:
                listed += f", and {len(properties) - 8} more"
            label += f"<br><small>Changed: {listed}</small>"
        if not children[urn]:
            return [f"<p>{label}</p>"]
        total = count(urn)
        lines = [
            f"<details open><summary>{label} · {total} change{'s' if total != 1 else ''}</summary>",
            "<blockquote>",
        ]
        for child in sorted(children[urn], key=sort_key):
            lines.extend(render_resource(child))
        lines.extend(["</blockquote>", "</details>"])
        return lines

    lines = [
        f"<details open><summary><strong>{safe(stack)}</strong> · {len(changed)} changes</summary>",
        "<blockquote>",
    ]
    for group in sorted(roots):
        provider, service = group
        members = sorted(roots[group], key=sort_key)
        group_count = sum(count(urn) for urn in members)
        group_label = f"{safe(provider)} / {safe(service)}"
        lines.extend([
            f"<details open><summary><strong>{group_label}</strong> · "
            f"{group_count} change{'s' if group_count != 1 else ''}</summary>",
            "<blockquote>",
        ])
        for urn in members:
            lines.extend(render_resource(urn))
        lines.extend(["</blockquote>", "</details>"])
    lines.extend(["</blockquote>", "</details>"])
    return lines


def render_comment(stack: str, outcome: Outcome, digest: Digest | None, run_url: str) -> str:
    lines = [f"<!-- pulumi-preview:{safe(stack)} -->", f"## Pulumi preview · {safe(stack)}", ""]
    if outcome == "skipped":
        lines.append(f"Preview skipped. [Open the workflow run]({run_url}).")
    elif digest is None:
        lines.append(f"**Preview failed.** [Open the workflow run]({run_url}) for the error.")
    else:
        resources, visible = resources_from_digest(digest)
        changed = {urn for urn in visible if resources[urn].operations}
        counts = defaultdict(int)
        for urn in changed:
            counts[resources[urn].change] += 1
        if changed:
            summary = " · ".join(
                f"{SYMBOL.get(op, '•')} {counts[op]} {safe(op)}"
                for op in sorted(counts, key=lambda value: (ORDER.get(value, 4), value))
            )
            lines.extend([f"**{len(changed)} resources change:** {summary}", ""])
            lines.extend(render_tree(resources, visible, changed, stack))
        else:
            lines.append("No resource changes.")
        warning_count = sum(item.get("severity") == "warning" for item in digest.get("diagnostics", []))
        if warning_count:
            lines.extend(["", f"{warning_count} preview warning(s)."])
        lines.extend(["", f"[Workflow run]({run_url}) · Property values are omitted from this comment."])
    body = "\n".join(lines) + "\n"
    if len(body.encode("utf-8")) > MAX_COMMENT_BYTES:
        return "\n".join([
            *lines[:3],
            "The preview is too long to display here. Run the Pulumi preview manually to view the full result.",
            "", f"[Workflow run]({run_url})", "",
        ])
    return body


def api_request(
    url: str, token: str, method: str = "GET", body: str | None = None,
) -> tuple[object, str | None]:
    payload = json.dumps({"body": body}).encode() if body is not None else None
    request = Request(url, data=payload, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=30) as response:
        content = None if response.status == 204 else json.load(response)
        next_url = next((
            part.split(";", 1)[0].strip(" <>")
            for part in response.headers.get("Link", "").split(",")
            if 'rel="next"' in part
        ), None)
    return content, next_url


def publish_comment(
    body: str, pull_request: PullRequest, repository_url: str, token: str, *, remove: bool = False,
) -> None:
    pr_number = pull_request["number"]
    current, _ = api_request(f"{repository_url}/pulls/{pr_number}", token)
    if cast(PullRequest, current)["head"]["sha"] != pull_request["head"]["sha"]:
        print("The pull request head changed. The job summary has this run's preview.")
        return

    marker = body.splitlines()[0]
    url = f"{repository_url}/issues/{pr_number}/comments"
    page: str | None = f"{url}?per_page=100"
    while page:
        comments, page = api_request(page, token)
        for comment in cast(list[Comment], comments):
            user = comment["user"]
            if user and user["login"] == "github-actions[bot]" and (comment["body"] or "").split("\n", 1)[0] == marker:
                api_request(
                    f"{repository_url}/issues/comments/{comment['id']}", token,
                    "DELETE" if remove else "PATCH", None if remove else body,
                )
                return
    if not remove:
        api_request(url, token, "POST", body)


def main() -> int:
    repository = os.environ["GITHUB_REPOSITORY"]
    run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    stack = os.environ["PULUMI_PREVIEW_STACK"]
    outcome = os.environ["PULUMI_PREVIEW_OUTCOME"]
    digest = None
    exit_code = 0
    if outcome == "success":
        try:
            path = Path(os.environ["PULUMI_PREVIEW_DIGEST_PATH"])
            result = json.loads(path.read_text(encoding="utf-8"))
            digest = validate_digest(result)
        except (OSError, ValueError) as error:
            print(f"Could not read the Pulumi preview digest: {error}", file=sys.stderr)
            exit_code = 1
    elif outcome not in {"failure", "skipped"}:
        raise ValueError("Preview outcome must be success, failure, or skipped")

    body = render_comment(stack, cast(Outcome, outcome), digest, run_url)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(body)
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    if "pull_request" not in event:
        return exit_code

    repository_url = f"{os.environ['GITHUB_API_URL'].rstrip('/')}/repos/{repository}"
    try:
        publish_comment(
            body, event["pull_request"], repository_url, os.environ["GITHUB_TOKEN"],
            remove=outcome == "skipped",
        )
    except HTTPError as error:
        if error.code != 403:
            raise
        with error:
            rate_limited = (
                error.headers.get("X-RateLimit-Remaining") == "0"
                or "Retry-After" in error.headers
                or b"rate limit" in error.read().lower()
            )
        if rate_limited:
            print("GitHub rate-limited the preview comment request (HTTP 403).", file=sys.stderr)
            return 1
        print("GitHub denied permission to publish the preview comment; the job summary has the result.", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
