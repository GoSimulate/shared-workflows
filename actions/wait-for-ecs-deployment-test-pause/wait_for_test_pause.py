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


DEPLOYMENT_ARN = re.compile(
    r"arn:[a-z0-9-]+:ecs:[a-z0-9-]+:[0-9]{12}:"
    r"service-deployment/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+"
)
TERMINAL_STATUSES = {"SUCCESSFUL", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"}
PENDING_STATUSES = {"PENDING", "STOP_REQUESTED", "IN_PROGRESS", "ROLLBACK_REQUESTED", "ROLLBACK_IN_PROGRESS"}


@dataclass(frozen=True)
class Inputs:
    deployment: str
    region: str
    timeout: int

    @classmethod
    def from_environment(cls) -> "Inputs":
        deployment = os.environ.get("ECS_PAUSE_DEPLOYMENT_ARN", "")
        region = os.environ.get("ECS_PAUSE_AWS_REGION", "")
        timeout = os.environ.get("ECS_PAUSE_TIMEOUT_SECONDS", "1200")
        if not DEPLOYMENT_ARN.fullmatch(deployment):
            raise ValueError("Supply a full ECS service deployment ARN.")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+-[0-9]+", region):
            raise ValueError("Supply an AWS region.")
        if not re.fullmatch(r"[1-9][0-9]*", timeout):
            raise ValueError("timeout-seconds must be a positive integer.")
        return cls(deployment, region, int(timeout))


def describe(inputs: Inputs) -> dict[str, object]:
    result = subprocess.run(
        ["aws", "ecs", "describe-service-deployments", "--service-deployment-arns", inputs.deployment,
         f"--region={inputs.region}", "--output=json", "--no-cli-pager"],
        stdout=subprocess.PIPE, text=True, check=True,
    )
    response = json.loads(result.stdout)
    if not isinstance(response, dict):
        raise ValueError("ECS returned a response that is not a JSON object.")
    failures = response.get("failures", [])
    if not isinstance(failures, list) or failures:
        raise ValueError("ECS failed to describe the requested deployment.")
    deployments = response.get("serviceDeployments")
    if (not isinstance(deployments, list) or len(deployments) != 1
            or not isinstance(deployments[0], dict)
            or deployments[0].get("serviceDeploymentArn") != inputs.deployment):
        raise ValueError("ECS did not return exactly the requested service deployment.")
    return deployments[0]


def text_field(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError(f"ECS returned an invalid {key}.")
    return value


def pause_hook(deployment: dict[str, object]) -> str | None:
    status = text_field(deployment, "status")
    if status in TERMINAL_STATUSES:
        raise ValueError(f"Deployment ended before the test pause: {status}.")
    if status not in PENDING_STATUSES:
        raise ValueError(f"ECS returned an unknown deployment status: {status}.")
    stage = deployment.get("lifecycleStage")
    if "lifecycleStage" in deployment:
        text_field(deployment, "lifecycleStage")
    hooks = deployment.get("lifecycleHookDetails", [])
    if not isinstance(hooks, list) or not all(isinstance(hook, dict) for hook in hooks):
        raise ValueError("ECS returned invalid lifecycleHookDetails.")
    matches = []
    for hook in hooks:
        target = text_field(hook, "targetType")
        hook_status = text_field(hook, "status")
        if target == "PAUSE" and hook_status == "AWAITING_ACTION":
            matches.append(hook)
    if stage != "POST_TEST_TRAFFIC_SHIFT":
        return None
    if len(matches) > 1:
        raise ValueError("Multiple pause hooks await action after the test traffic shift.")
    return text_field(matches[0], "hookId") if matches else None


def wait_for_pause(inputs: Inputs) -> str:
    deadline = time.monotonic() + inputs.timeout
    while time.monotonic() < deadline:
        hook = pause_hook(describe(inputs))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if hook is not None:
            return hook
        time.sleep(min(10, remaining))
    raise ValueError("Timed out waiting for the ECS deployment test pause.")


def main() -> int:
    try:
        hook = wait_for_pause(Inputs.from_environment())
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"hook-id={hook}\n")
    except subprocess.CalledProcessError as error:
        print("ECS deployment lookup failed.", file=sys.stderr)
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
