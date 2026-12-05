import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ACTION = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rollback', ACTION / 'request_rollback.py')
rollback = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = rollback
SPEC.loader.exec_module(rollback)
PREFIX = 'arn:aws:ecs:eu-west-1:123456789012:'
ARN = PREFIX + 'service-deployment/cluster/service/candidate'
BASELINE = PREFIX + 'service-deployment/cluster/service/baseline'


def record(arn: str = ARN, **fields: object) -> dict[str, object]:
    return {'serviceDeploymentArn': arn, 'clusterArn': PREFIX + 'cluster/cluster',
            'serviceArn': PREFIX + 'service/cluster/service', 'status': 'IN_PROGRESS', **fields}


def call(operation: str, response: object, *arguments: str, **fields: object) -> dict[str, object]:
    return {'arguments': ['ecs', operation, *arguments, '--region=eu-west-1', '--output=json', '--no-cli-pager'],
            'response': response, **fields}


def describe(**fields: object) -> dict[str, object]:
    return call('describe-service-deployments', {'serviceDeployments': [record(**fields)]}, '--service-deployment-arns', ARN)


def listing(items: list[dict[str, object]], token: str | None = None, **fields: object) -> dict[str, object]:
    return call('list-service-deployments', {'serviceDeployments': items, **fields},
                '--cluster=cluster', '--service=service', '--no-paginate',
                *([f'--next-token={token}'] if token else []))


def stop(**fields: object) -> dict[str, object]:
    return call('stop-service-deployment', {'serviceDeploymentArn': ARN},
                f'--service-deployment-arn={ARN}', '--stop-type=ROLLBACK', **fields)


class RollbackTests(unittest.TestCase):
    def run_action(self, calls: list[dict[str, object]], known: bool = True,
                   environment: dict[str, str] | None = None, expected: int = 0) -> str:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stub = root / 'aws'
            stub.write_bytes((ACTION / 'tests/aws_fixture.py').read_bytes())
            stub.chmod(0o755)
            state, output = root / 'state.json', root / 'output'
            state.write_text(json.dumps(calls))
            env = {'PATH': str(root) + os.pathsep + os.environ['PATH'],
                   'AWS_STUB_STATE': str(state), 'AWS_STUB_LOG': str(root / 'log'),
                   'GITHUB_OUTPUT': str(output), 'ECS_ROLLBACK_DEPLOYMENT_ARN': ARN if known else '',
                   'ECS_ROLLBACK_CLUSTER': 'cluster', 'ECS_ROLLBACK_SERVICE': 'service',
                   'ECS_ROLLBACK_AWS_REGION': 'eu-west-1', 'ECS_ROLLBACK_DISCOVERY_TIMEOUT_SECONDS': '10',
                   'ECS_ROLLBACK_BASELINE_DEPLOYMENT_ARNS': BASELINE, **(environment or {})}
            now = [0.0]
            def sleep(seconds: float) -> None:
                now[0] += seconds
            with patch.dict(os.environ, env, clear=True), patch.object(rollback.time, 'monotonic', lambda: now[0]), patch.object(rollback.time, 'sleep', sleep):
                self.assertEqual(rollback.main(), expected)
            self.assertEqual(json.loads(state.read_text()), [])
            return output.read_text() if output.exists() else ''

    def test_known_target_stop(self):
        self.assertEqual(self.run_action([describe(), stop()]), f'deployment-arn={ARN}\n')

    def test_discovery_delay_and_pagination(self):
        calls = [listing([record(BASELINE)]), listing([record(BASELINE)], nextToken='page'),
                 listing([record()], token='page'), describe(), stop()]
        self.assertEqual(self.run_action(calls, known=False), f'deployment-arn={ARN}\n')

    def test_no_new_deployment(self):
        self.assertEqual(self.run_action([listing([])] * 3, known=False), 'deployment-arn=\n')

    def test_multiple_targets_across_pages_fail(self):
        calls = [listing([record()], nextToken='page'), listing([record(ARN + '2')], token='page')]
        self.assertEqual(self.run_action(calls, known=False, expected=1), '')

    def test_pause_hooks_request_rollback(self):
        hooks = [{'targetType': 'PAUSE', 'status': 'AWAITING_ACTION', 'hookId': hook} for hook in ['first', 'second']]
        hooks.append({'targetType': 'AWS_LAMBDA', 'status': 'SUCCEEDED'})
        calls = [describe(lifecycleHookDetails=hooks)] + [
            call('continue-service-deployment', {'serviceDeploymentArn': ARN},
                 f'--service-deployment-arn={ARN}', f'--hook-id={hook}', '--action=ROLLBACK')
            for hook in ['first', 'second']]
        self.run_action(calls)

    def test_non_awaiting_hook_uses_stop(self):
        self.run_action([describe(lifecycleHookDetails=[{'targetType': 'PAUSE', 'status': 'SUCCEEDED'}]), stop()])

    def test_settled_and_rolling_back_are_no_operations(self):
        for status in rollback.NO_OPERATION:
            with self.subTest(status=status):
                self.run_action([describe(status=status)])

    def test_wrong_deployment_or_service_fails(self):
        for fields in [{'serviceDeploymentArn': ARN + '2'}, {'serviceArn': PREFIX + 'service/cluster/wrong'},
                       {'clusterArn': PREFIX + 'cluster/wrong'}]:
            with self.subTest(fields=fields):
                self.run_action([describe(**fields)], expected=1)

    def test_wrong_discovery_target_fails_before_output(self):
        self.assertEqual(self.run_action([listing([record(ARN.replace('/service/', '/wrong/'))])], known=False, expected=1), '')

    def test_malformed_responses_fail(self):
        for response in [[], {}, {'serviceDeployments': None}, {'failures': [{}], 'serviceDeployments': [record()]},
                         {'serviceDeployments': [record(status='UNKNOWN')]},
                         {'serviceDeployments': [record(lifecycleHookDetails=[{}])]}]:
            with self.subTest(response=response):
                self.run_action([call('describe-service-deployments', response, '--service-deployment-arns', ARN)], expected=1)

    def test_invalid_json_fails(self):
        self.run_action([call('describe-service-deployments', {}, '--service-deployment-arns', ARN, raw='invalid')], expected=1)

    def test_discovery_errors_propagate(self):
        self.assertEqual(self.run_action([call('list-service-deployments', {}, '--cluster=cluster', '--service=service', '--no-paginate', exit=23)], known=False, expected=23), '')

    def test_invalid_and_repeated_pagination_fail(self):
        for token in ['', 1]:
            with self.subTest(token=token):
                self.run_action([listing([], nextToken=token)], known=False, expected=1)
        self.run_action([listing([], nextToken='page'), listing([], token='page', nextToken='page')], known=False, expected=1)

    def test_mutation_failure_retains_output(self):
        self.assertEqual(self.run_action([describe(), stop(exit=42)], expected=42), f'deployment-arn={ARN}\n')

    def test_wrong_mutation_response_fails(self):
        mutation = stop()
        mutation['response'] = {'serviceDeploymentArn': BASELINE}
        self.run_action([describe(), mutation], expected=1)

    def test_invalid_inputs_do_not_call_aws(self):
        for environment in [{'ECS_ROLLBACK_CLUSTER': '--bad'}, {'ECS_ROLLBACK_SERVICE': ''},
                            {'ECS_ROLLBACK_AWS_REGION': 'invalid'}, {'ECS_ROLLBACK_DISCOVERY_TIMEOUT_SECONDS': '0'},
                            {'ECS_ROLLBACK_DEPLOYMENT_ARN': ARN.replace('eu-west-1', 'us-east-1')},
                            {'ECS_ROLLBACK_BASELINE_DEPLOYMENT_ARNS': 'not-an-arn'},
                            {'ECS_ROLLBACK_SERVICE': PREFIX.replace('123456789012', '999999999999') + 'service/cluster/service'}]:
            with self.subTest(environment=environment):
                self.assertEqual(self.run_action([], environment=environment, expected=1), '')


if __name__ == '__main__':
    unittest.main()
