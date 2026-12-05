import json
import os
from pathlib import Path

from test_request_rollback import ARN, BASELINE, call, describe, listing, record, stop


root = Path(os.environ['RUNNER_TEMP']) / 'ecs-rollback-smoke'
root.mkdir(exist_ok=True)
stub = root / 'aws'
stub.write_bytes(Path(__file__).with_name('aws_fixture.py').read_bytes())
stub.chmod(0o755)
state = root / 'state.json'
hook = {'targetType': 'PAUSE', 'status': 'AWAITING_ACTION', 'hookId': 'smoke-hook'}
state.write_text(json.dumps([
    describe(), stop(), listing([record(BASELINE)], nextToken='page'),
    listing([record()], token='page'), describe(lifecycleHookDetails=[hook]),
    call('continue-service-deployment', {'serviceDeploymentArn': ARN},
         f'--service-deployment-arn={ARN}', '--hook-id=smoke-hook', '--action=ROLLBACK'),
]))
with Path(os.environ['GITHUB_PATH']).open('a') as path:
    path.write(str(root) + '\n')
with Path(os.environ['GITHUB_ENV']).open('a') as environment:
    environment.write(f'AWS_STUB_STATE={state}\nAWS_STUB_LOG={root / "calls.jsonl"}\n')
