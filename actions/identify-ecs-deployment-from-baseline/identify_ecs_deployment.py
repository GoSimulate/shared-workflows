# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


ARN_PREFIX = r"arn:[a-z0-9-]+:ecs:[a-z0-9-]+:[0-9]{12}:"
RESOURCE_NAME = r"[A-Za-z0-9_-]+"
TASK_ARN = re.compile(ARN_PREFIX + r"task-definition/[A-Za-z0-9_-]+:[1-9][0-9]*")
DEPLOYMENT_ARN = re.compile(ARN_PREFIX + rf"service-deployment/{RESOURCE_NAME}/{RESOURCE_NAME}/{RESOURCE_NAME}")
REVISION_ARN = re.compile(ARN_PREFIX + rf"service-revision/{RESOURCE_NAME}/{RESOURCE_NAME}/{RESOURCE_NAME}")


@dataclass(frozen=True)
class Inputs:
    cluster: str
    service: str
    region: str
    task: str
    baseline_deployments: frozenset[str]
    baseline_task: str
    timeout: int

    @classmethod
    def from_environment(cls) -> "Inputs":
        cluster = os.environ.get("ECS_IDENTIFY_CLUSTER", "")
        service = os.environ.get("ECS_IDENTIFY_SERVICE", "")
        region = os.environ.get("ECS_IDENTIFY_AWS_REGION", "")
        task = os.environ.get("ECS_IDENTIFY_TASK_DEFINITION", "")
        baseline_task = os.environ.get("ECS_IDENTIFY_BASELINE_TASK_DEFINITION", "")
        baseline = frozenset(line.strip() for line in os.environ.get(
            "ECS_IDENTIFY_BASELINE_DEPLOYMENT_ARNS", ""
        ).splitlines() if line.strip())
        timeout = os.environ.get("ECS_IDENTIFY_TIMEOUT_SECONDS", "180")
        if not re.fullmatch(RESOURCE_NAME + "|" + ARN_PREFIX + rf"cluster/{RESOURCE_NAME}", cluster):
            raise ValueError("Supply an ECS cluster name or ARN.")
        if not re.fullmatch(RESOURCE_NAME + "|" + ARN_PREFIX + rf"service/(?:{RESOURCE_NAME}/)?{RESOURCE_NAME}", service):
            raise ValueError("Supply an ECS service name or ARN.")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+-[0-9]+", region):
            raise ValueError("Supply an AWS region.")
        if not TASK_ARN.fullmatch(task) or not TASK_ARN.fullmatch(baseline_task):
            raise ValueError("Supply full candidate and baseline task definition ARNs.")
        if any(not DEPLOYMENT_ARN.fullmatch(arn) for arn in baseline):
            raise ValueError("Baseline deployment ARNs must be a newline-separated list of service deployment ARNs.")
        if not re.fullmatch(r"[1-9][0-9]*", timeout):
            raise ValueError("timeout-seconds must be a positive integer.")
        return cls(cluster, service, region, task, baseline, baseline_task, int(timeout))


def aws(arguments: list[str], region: str) -> dict[str, object]:
    result = subprocess.run(
        ["aws", "ecs", *arguments, f"--region={region}", "--output=json", "--no-cli-pager"],
        stdout=subprocess.PIPE, text=True, check=True,
    )
    response = json.loads(result.stdout)
    if not isinstance(response, dict):
        raise ValueError("ECS returned a response that is not a JSON object.")
    return response


def records(response: dict[str, object], key: str) -> list[dict[str, object]]:
    items = response.get(key)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"ECS returned invalid {key} data.")
    return items


def arn_field(record: dict[str, object], key: str, pattern: re.Pattern[str]) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"ECS returned an invalid {key}.")
    return value


def new_deployments(inputs: Inputs) -> dict[str, str]:
    deployments: dict[str, str] = {}
    token: str | None = None
    seen_tokens: set[str] = set()
    while True:
        arguments = [
            "list-service-deployments", f"--cluster={inputs.cluster}",
            f"--service={inputs.service}", "--no-paginate",
        ]
        if token is not None:
            arguments.append(f"--next-token={token}")
        response = aws(arguments, inputs.region)
        for deployment in records(response, "serviceDeployments"):
            arn = arn_field(deployment, "serviceDeploymentArn", DEPLOYMENT_ARN)
            if arn in inputs.baseline_deployments:
                continue
            revision = arn_field(deployment, "targetServiceRevisionArn", REVISION_ARN)
            if arn in deployments and deployments[arn] != revision:
                raise ValueError("ECS returned conflicting revisions for a service deployment.")
            deployments[arn] = revision
        next_token = response.get("nextToken")
        if next_token is None:
            return deployments
        if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
            raise ValueError("ECS returned an invalid or repeated pagination token.")
        seen_tokens.add(next_token)
        token = next_token


def revision_task(revision: str, region: str) -> str:
    response = aws(["describe-service-revisions", "--service-revision-arns", revision], region)
    failures = response.get("failures", [])
    if not isinstance(failures, list) or failures:
        raise ValueError("ECS failed to describe the target service revision.")
    revisions = records(response, "serviceRevisions")
    if len(revisions) != 1 or arn_field(revisions[0], "serviceRevisionArn", REVISION_ARN) != revision:
        raise ValueError("ECS did not return the requested service revision.")
    return arn_field(revisions[0], "taskDefinition", TASK_ARN)


def identify(inputs: Inputs) -> str:
    deadline = time.monotonic() + inputs.timeout
    while True:
        deployments = new_deployments(inputs)
        matches = [arn for arn, revision in deployments.items() if revision_task(revision, inputs.region) == inputs.task]
        if len(matches) > 1:
            raise ValueError("Multiple deployments match the requested task definition.")
        if matches:
            return matches[0]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if inputs.task == inputs.baseline_task and not deployments:
                return ""
            raise ValueError("Timed out without a matching deployment. The task definition changed or new deployments were found.")
        time.sleep(min(5, remaining))


def main() -> int:
    try:
        deployment = identify(Inputs.from_environment())
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"deployment-arn={deployment}\nactive={str(bool(deployment)).lower()}\n")
    except subprocess.CalledProcessError as error:
        print("ECS deployment lookup failed.", file=sys.stderr)
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
