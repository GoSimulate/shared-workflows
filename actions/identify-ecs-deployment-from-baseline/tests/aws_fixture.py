#!/usr/bin/env python3
"""Local AWS CLI substitute for the composite action smoke test."""

import json
import sys


PREFIX = "arn:aws:ecs:eu-west-1:123456789012:"
arguments = sys.argv[1:]
assert arguments[0] == "ecs", arguments
assert "--region=eu-west-1" in arguments, arguments
assert "--output=json" in arguments, arguments
assert "--no-cli-pager" in arguments, arguments
operation = arguments[1]
if operation == "list-service-deployments":
    assert "--cluster=smoke-cluster" in arguments, arguments
    assert "--no-paginate" in arguments, arguments
    if "--service=unchanged-service" in arguments:
        print(json.dumps({"serviceDeployments": []}))
    else:
        assert "--service=smoke-service" in arguments, arguments
        print(json.dumps({"serviceDeployments": [
            {"serviceDeploymentArn": PREFIX + "service-deployment/cluster/service/" + name,
             "targetServiceRevisionArn": PREFIX + "service-revision/cluster/service/2"}
            for name in ("baseline", "other", "candidate")
        ]}))
elif operation == "describe-service-revisions":
    revision = PREFIX + "service-revision/cluster/service/2"
    assert arguments[2:4] == ["--service-revision-arns", revision], arguments
    print(json.dumps({"serviceRevisions": [{
        "serviceRevisionArn": revision, "taskDefinition": PREFIX + "task-definition/app:2",
    }]}))
else:
    raise AssertionError(arguments)
