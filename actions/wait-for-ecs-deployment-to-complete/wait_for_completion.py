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


TERMINAL_STATUSES = frozenset({"SUCCESSFUL", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"})
PENDING_STATUSES = frozenset({"PENDING", "IN_PROGRESS", "STOP_REQUESTED", "ROLLBACK_REQUESTED", "ROLLBACK_IN_PROGRESS"})
DEPLOYMENT_ARN = re.compile(
    r"arn:[a-z0-9-]+:ecs:[a-z0-9-]+:[0-9]{12}:service-deployment/"
    r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+"
)


@dataclass(frozen=True)
class Inputs:
    deployment: str
    region: str
    timeout: int
    successful_statuses: frozenset[str]

    @classmethod
    def from_environment(cls) -> "Inputs":
        deployment = os.environ.get("ECS_COMPLETION_DEPLOYMENT_ARN", "")
        region = os.environ.get("ECS_COMPLETION_AWS_REGION", "")
        timeout = os.environ.get("ECS_COMPLETION_TIMEOUT_SECONDS", "1800")
        statuses = [line.strip() for line in os.environ.get(
            "ECS_COMPLETION_SUCCESSFUL_STATUSES", "SUCCESSFUL"
        ).splitlines() if line.strip()]
        if not DEPLOYMENT_ARN.fullmatch(deployment):
            raise ValueError("Supply a full ECS service deployment ARN.")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+-[0-9]+", region):
            raise ValueError("Supply an AWS region.")
        if not re.fullmatch(r"[1-9][0-9]*", timeout):
            raise ValueError("timeout-seconds must be a positive integer.")
        accepted = frozenset(statuses)
        if not accepted or len(accepted) != len(statuses) or not accepted <= TERMINAL_STATUSES:
            raise ValueError("successful-statuses must contain unique terminal statuses, one per line.")
        return cls(deployment, region, int(timeout), accepted)


def deployment_status(inputs: Inputs, remaining: float) -> str:
    result = subprocess.run(
        ["aws", "ecs", "describe-service-deployments", "--service-deployment-arns", inputs.deployment,
         f"--region={inputs.region}", "--output=json", "--no-cli-pager"],
        stdout=subprocess.PIPE, text=True, check=True, timeout=remaining,
    )
    response = json.loads(result.stdout)
    if not isinstance(response, dict):
        raise ValueError("ECS returned a response that is not a JSON object.")
    failures = response.get("failures", [])
    if not isinstance(failures, list) or failures:
        raise ValueError("ECS failed to describe the requested service deployment.")
    deployments = response.get("serviceDeployments")
    if not isinstance(deployments, list) or len(deployments) != 1 or not isinstance(deployments[0], dict):
        raise ValueError("ECS did not return exactly one service deployment.")
    deployment = deployments[0]
    if deployment.get("serviceDeploymentArn") != inputs.deployment:
        raise ValueError("ECS did not return the requested service deployment ARN.")
    status = deployment.get("status")
    if not isinstance(status, str) or status not in TERMINAL_STATUSES | PENDING_STATUSES:
        raise ValueError("ECS returned an invalid deployment status.")
    return status


def wait_for_completion(inputs: Inputs) -> str:
    deadline = time.monotonic() + inputs.timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for the ECS deployment to complete.")
        status = deployment_status(inputs, remaining)
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for the ECS deployment to complete.")
        if status in TERMINAL_STATUSES:
            return status
        time.sleep(min(10, max(0, deadline - time.monotonic())))


def main() -> int:
    try:
        inputs = Inputs.from_environment()
        outcome = wait_for_completion(inputs)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"outcome={outcome}\n")
        print(f"Deployment finished: {outcome}")
        return 0 if outcome in inputs.successful_statuses else 1
    except subprocess.CalledProcessError as error:
        print("ECS deployment lookup failed.", file=sys.stderr)
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except subprocess.TimeoutExpired:
        print("Timed out waiting for the ECS deployment to complete.", file=sys.stderr)
        return 1
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
