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


NAME = r"[A-Za-z0-9_-]+"
PREFIX = r"arn:[a-z0-9-]+:ecs:[a-z0-9-]+:[0-9]{12}:"
DEPLOYMENT = re.compile(PREFIX + rf"service-deployment/{NAME}/{NAME}/{NAME}")
NO_OPERATION = {
    "SUCCESSFUL", "STOPPED", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED",
    "ROLLBACK_REQUESTED", "ROLLBACK_IN_PROGRESS",
}
ACTIVE = {"PENDING", "IN_PROGRESS", "STOP_REQUESTED", "STOP_IN_PROGRESS"}


@dataclass(frozen=True)
class Inputs:
    deployment: str
    cluster: str
    service: str
    region: str
    baseline: frozenset[str]
    timeout: int

    @classmethod
    def from_environment(cls) -> "Inputs":
        def value(name: str, default: str = "") -> str:
            return os.environ.get(f"ECS_ROLLBACK_{name}", default)

        cluster, service, region = value("CLUSTER"), value("SERVICE"), value("AWS_REGION")
        deployment = value("DEPLOYMENT_ARN")
        baseline = frozenset(line.strip() for line in value("BASELINE_DEPLOYMENT_ARNS").splitlines() if line.strip())
        timeout = value("DISCOVERY_TIMEOUT_SECONDS", "180")
        if not re.fullmatch(NAME + "|" + PREFIX + rf"cluster/{NAME}", cluster):
            raise ValueError("Supply an ECS cluster name or ARN.")
        if not re.fullmatch(NAME + "|" + PREFIX + rf"service/(?:{NAME}/)?{NAME}", service):
            raise ValueError("Supply an ECS service name or ARN.")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+-[0-9]+", region):
            raise ValueError("Supply an AWS region.")
        if not re.fullmatch(r"[1-9][0-9]*", timeout):
            raise ValueError("discovery-timeout-seconds must be a positive integer.")
        inputs = cls(deployment, cluster, service, region, baseline, int(timeout))
        for arn in baseline | ({deployment} if deployment else set()):
            validate_target(arn, inputs)
        return inputs


def validate_target(arn: str, inputs: Inputs) -> tuple[str, str, str]:
    if not DEPLOYMENT.fullmatch(arn):
        raise ValueError("Supply full ECS service deployment ARNs.")
    prefix = arn.rsplit(":", 1)[0] + ":"
    _, cluster, service, _ = arn.split("/")
    if (arn.split(":")[3] != inputs.region
            or cluster != inputs.cluster.split("/")[-1]
            or service != inputs.service.split("/")[-1]):
        raise ValueError("Deployment ARN does not match the requested region, cluster, and service.")
    if inputs.cluster.startswith("arn:") and inputs.cluster != prefix + "cluster/" + cluster:
        raise ValueError("Deployment ARN does not match the cluster ARN.")
    if inputs.service.startswith("arn:") and inputs.service not in {
        prefix + "service/" + cluster + "/" + service, prefix + "service/" + service,
    }:
        raise ValueError("Deployment ARN does not match the service ARN.")
    return prefix, cluster, service


def aws(arguments: list[str], inputs: Inputs) -> dict[str, object]:
    result = subprocess.run(
        ["aws", "ecs", *arguments, f"--region={inputs.region}", "--output=json", "--no-cli-pager"],
        stdout=subprocess.PIPE, text=True, check=True,
    )
    response = json.loads(result.stdout)
    if not isinstance(response, dict):
        raise ValueError("ECS returned a response that is not a JSON object.")
    failures = response.get("failures", [])
    if not isinstance(failures, list) or failures:
        raise ValueError("ECS returned failures.")
    return response


def records(response: dict[str, object], key: str) -> list[dict[str, object]]:
    items = response.get(key)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"ECS returned invalid {key}.")
    return items


def text_field(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError(f"ECS returned an invalid {key}.")
    return value


def validate_record(record: dict[str, object], inputs: Inputs) -> str:
    arn = text_field(record, "serviceDeploymentArn")
    prefix, cluster, service = validate_target(arn, inputs)
    if (record.get("clusterArn") != prefix + "cluster/" + cluster
            or record.get("serviceArn") not in {
                prefix + "service/" + cluster + "/" + service, prefix + "service/" + service,
            }):
        raise ValueError("ECS returned a deployment for a different cluster or service.")
    return arn


def discover(inputs: Inputs) -> str:
    deadline = time.monotonic() + inputs.timeout
    while True:
        targets: set[str] = set()
        token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            arguments = ["list-service-deployments", f"--cluster={inputs.cluster}",
                         f"--service={inputs.service}", "--no-paginate"]
            if token is not None:
                arguments.append(f"--next-token={token}")
            response = aws(arguments, inputs)
            for record in records(response, "serviceDeployments"):
                arn = validate_record(record, inputs)
                if arn not in inputs.baseline:
                    targets.add(arn)
            token = response.get("nextToken")
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen_tokens:
                raise ValueError("ECS returned an invalid or repeated pagination token.")
            seen_tokens.add(token)
        if len(targets) > 1:
            raise ValueError("Multiple new deployments appeared; manual recovery is required.")
        if targets:
            return next(iter(targets))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        time.sleep(min(5, remaining))


def request_rollback(arn: str, inputs: Inputs) -> None:
    response = aws(["describe-service-deployments", "--service-deployment-arns", arn], inputs)
    deployments = records(response, "serviceDeployments")
    if len(deployments) != 1 or validate_record(deployments[0], inputs) != arn:
        raise ValueError("ECS did not return exactly the requested deployment.")
    deployment = deployments[0]
    status = text_field(deployment, "status")
    if status in NO_OPERATION:
        print(f"No rollback request needed for deployment status {status}.")
        return
    if status not in ACTIVE:
        raise ValueError(f"ECS returned an unknown deployment status: {status}.")
    hooks = records({"hooks": deployment.get("lifecycleHookDetails", [])}, "hooks")
    hook_ids = []
    for hook in hooks:
        target, hook_status = text_field(hook, "targetType"), text_field(hook, "status")
        if target == "PAUSE" and hook_status == "AWAITING_ACTION":
            hook_ids.append(text_field(hook, "hookId"))
    if len(hook_ids) != len(set(hook_ids)):
        raise ValueError("ECS returned duplicate pause hook IDs.")
    operations = [
        ["continue-service-deployment", f"--service-deployment-arn={arn}", f"--hook-id={hook}", "--action=ROLLBACK"]
        for hook in hook_ids
    ] or [["stop-service-deployment", f"--service-deployment-arn={arn}", "--stop-type=ROLLBACK"]]
    for operation in operations:
        if aws(operation, inputs).get("serviceDeploymentArn") != arn:
            raise ValueError("ECS did not confirm the requested deployment ARN.")


def main() -> int:
    try:
        inputs = Inputs.from_environment()
        arn = inputs.deployment or discover(inputs)
        # Retain the resolved target even if the rollback mutation fails.
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"deployment-arn={arn}\n")
        if arn:
            request_rollback(arn, inputs)
        else:
            print("No new ECS deployment to roll back.")
    except subprocess.CalledProcessError as error:
        print("ECS rollback request failed.", file=sys.stderr)
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
