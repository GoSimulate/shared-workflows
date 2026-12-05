#!/usr/bin/env python3
"""Local AWS CLI substitute for the composite action smoke test."""

import json
import sys


arguments = sys.argv[1:]
assert arguments[:3] == ["ecs", "describe-service-deployments", "--service-deployment-arns"], arguments
assert arguments[4:] == ["--region=eu-west-1", "--output=json", "--no-cli-pager"], arguments
arn = arguments[3]
status = arn.rsplit("/", 1)[1]
assert status in {"SUCCESSFUL", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"}, status
print(json.dumps({"serviceDeployments": [{"serviceDeploymentArn": arn, "status": status}]}))
