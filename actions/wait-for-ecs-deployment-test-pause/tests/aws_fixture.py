#!/usr/bin/env python3
"""Local AWS CLI substitute for the composite action smoke test."""

import json
import os
import sys


DEPLOYMENT = "arn:aws:ecs:eu-west-1:123456789012:service-deployment/smoke-cluster/smoke-service/candidate"
assert os.environ["ECS_PAUSE_TIMEOUT_SECONDS"] == "1"
assert sys.argv[1:] == [
    "ecs", "describe-service-deployments", "--service-deployment-arns", DEPLOYMENT,
    "--region=eu-west-1", "--output=json", "--no-cli-pager",
], sys.argv[1:]
print(json.dumps({"serviceDeployments": [{
    "serviceDeploymentArn": DEPLOYMENT,
    "status": "IN_PROGRESS",
    "lifecycleStage": "POST_TEST_TRAFFIC_SHIFT",
    "lifecycleHookDetails": [
        {"hookId": "lambda-hook", "targetType": "AWS_LAMBDA", "status": "AWAITING_ACTION"},
        {"hookId": "smoke-hook", "targetType": "PAUSE", "status": "AWAITING_ACTION"},
    ],
}], "failures": []}))
