# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def describe(operation: str, region: str, *arguments: str) -> dict[str, object]:
    result = subprocess.run(
        ["aws", "ecs", operation, f"--region={region}", *arguments, "--output=json", "--no-cli-pager"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise ValueError(f"ECS {operation} failed.")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("ECS returned an invalid response.")
    return value


def read_image(cluster: str, service: str, container: str, region: str) -> tuple[str, str, str]:
    if any(not value.strip() or any(character.isspace() for character in value)
           for value in (cluster, service, container, region)):
        raise ValueError("Supply a cluster, service, container and AWS region without whitespace.")
    response = describe("describe-services", region, f"--cluster={cluster}", f"--services={service}")
    services = response.get("services")
    if response.get("failures") or not isinstance(services, list) or len(services) != 1:
        raise ValueError("ECS did not return exactly one service without failures.")
    selected = services[0]
    if not isinstance(selected, dict):
        raise ValueError("ECS returned an invalid service.")
    if selected.get("serviceArn") != service and selected.get("serviceName") != service:
        raise ValueError("ECS returned a different service.")
    cluster_arn = selected.get("clusterArn")
    if not isinstance(cluster_arn, str) or cluster not in (cluster_arn, cluster_arn.rsplit("/", 1)[-1]):
        raise ValueError("ECS returned a service in a different cluster.")
    task = selected.get("taskDefinition")
    if not isinstance(task, str) or not re.fullmatch(
        rf"arn:[a-z0-9-]+:ecs:{re.escape(region)}:[0-9]{{12}}:task-definition/[A-Za-z0-9_-]+:[0-9]+", task
    ):
        raise ValueError("The service does not reference a valid task definition ARN in the requested region.")
    response = describe("describe-task-definition", region, f"--task-definition={task}")
    definition = response.get("taskDefinition")
    if not isinstance(definition, dict) or definition.get("taskDefinitionArn") != task:
        raise ValueError("ECS returned a different or invalid task definition.")
    containers = definition.get("containerDefinitions")
    if not isinstance(containers, list):
        raise ValueError("ECS returned invalid container definitions.")
    matches = [entry for entry in containers if isinstance(entry, dict) and entry.get("name") == container]
    if len(matches) != 1:
        raise ValueError("The task definition must contain exactly one matching container.")
    image = matches[0].get("image")
    if not isinstance(image, str) or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("The container image must include an immutable SHA-256 digest.")
    return task, image, image.rsplit("@", 1)[1]


def main() -> int:
    try:
        task, image, digest = read_image(
            os.environ.get("ECS_IMAGE_CLUSTER", ""), os.environ.get("ECS_IMAGE_SERVICE", ""),
            os.environ.get("ECS_IMAGE_CONTAINER", ""), os.environ.get("ECS_IMAGE_AWS_REGION", ""),
        )
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            output.write(f"task-definition={task}\nimage={image}\ndigest={digest}\n")
    except (ValueError, OSError, KeyError):
        # Do not echo provider responses or untrusted image references as workflow commands.
        print("Could not read an immutable image from the requested ECS service.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
