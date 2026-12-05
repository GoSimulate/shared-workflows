import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ACTION = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wait_for_test_pause", ACTION / "wait_for_test_pause.py")
assert SPEC is not None and SPEC.loader is not None
waiter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = waiter
SPEC.loader.exec_module(waiter)

DEPLOYMENT = "arn:aws:ecs:eu-west-1:123456789012:service-deployment/cluster/service/candidate"


def environment() -> dict[str, str]:
    return {
        "ECS_PAUSE_DEPLOYMENT_ARN": DEPLOYMENT,
        "ECS_PAUSE_AWS_REGION": "eu-west-1",
        "ECS_PAUSE_TIMEOUT_SECONDS": "25",
    }


def hook(hook_id: object = "test-hook", target: object = "PAUSE", status: object = "AWAITING_ACTION") -> dict[str, object]:
    return {"hookId": hook_id, "targetType": target, "status": status}


def deployment(**fields: object) -> dict[str, object]:
    return {
        "serviceDeploymentArn": DEPLOYMENT,
        "status": "IN_PROGRESS",
        "lifecycleStage": "POST_TEST_TRAFFIC_SHIFT",
        "lifecycleHookDetails": [hook()],
        **fields,
    }


def response(**fields: object) -> dict[str, object]:
    return {"serviceDeployments": [deployment(**fields)], "failures": []}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class AwsStub:
    def __init__(self, responses: list[object]) -> None:
        self.responses = iter(responses)
        self.calls: list[list[str]] = []

    def run(self, arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(arguments)
        assert arguments == [
            "aws", "ecs", "describe-service-deployments", "--service-deployment-arns", DEPLOYMENT,
            "--region=eu-west-1", "--output=json", "--no-cli-pager",
        ], arguments
        assert kwargs == {"stdout": subprocess.PIPE, "text": True, "check": True}, kwargs
        value = next(self.responses)
        if isinstance(value, BaseException):
            raise value
        raw = value if isinstance(value, str) else json.dumps(value)
        return subprocess.CompletedProcess(arguments, 0, stdout=raw)


class WaitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.enterContext(patch.dict(os.environ, environment(), clear=True))
        self.enterContext(patch.object(waiter.time, "monotonic", self.clock.monotonic))
        self.enterContext(patch.object(waiter.time, "sleep", self.clock.sleep))
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(temporary) / "output"
        self.output.touch()
        os.environ["GITHUB_OUTPUT"] = str(self.output)

    def use_aws(self, responses: list[object]) -> AwsStub:
        stub = AwsStub(responses)
        self.enterContext(patch.object(waiter.subprocess, "run", stub.run))
        return stub

    def run_wait(self) -> str:
        return waiter.wait_for_pause(waiter.Inputs.from_environment())

    def test_delayed_pause_selects_exact_hook_and_writes_public_output(self) -> None:
        stub = self.use_aws([
            response(status="PENDING", lifecycleStage="SCALE_UP", lifecycleHookDetails=[]),
            response(lifecycleHookDetails=[hook(status="IN_PROGRESS")]),
            response(lifecycleHookDetails=[
                hook("lambda", target="AWS_LAMBDA"), hook("old", status="SUCCEEDED"), hook("chosen"),
            ]),
        ])
        self.assertEqual(waiter.main(), 0)
        self.assertEqual(self.output.read_text(), "hook-id=chosen\n")
        self.assertEqual(self.clock.sleeps, [10, 10])
        self.assertEqual(len(stub.calls), 3)

    def test_duplicate_matching_hooks_fail_even_with_same_id(self) -> None:
        for hooks in ([hook(), hook("other")], [hook(), hook()]):
            with self.subTest(hooks=hooks):
                self.use_aws([response(lifecycleHookDetails=hooks)])
                with self.assertRaisesRegex(ValueError, "Multiple pause hooks"):
                    self.run_wait()

    def test_terminal_status_wins_over_apparent_pause(self) -> None:
        for status in ("SUCCESSFUL", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"):
            with self.subTest(status=status):
                self.use_aws([response(status=status)])
                with self.assertRaisesRegex(ValueError, status):
                    self.run_wait()

    def test_wrong_stage_does_not_succeed(self) -> None:
        for stage in ("PRE_SCALE_UP", "TEST_TRAFFIC_SHIFT", "PRODUCTION_TRAFFIC_SHIFT", "BAKE_TIME"):
            with self.subTest(stage=stage):
                self.clock.now = 0
                self.use_aws([response(lifecycleStage=stage)] * 3)
                with self.assertRaisesRegex(ValueError, "Timed out"):
                    self.run_wait()

    def test_timeout_limits_final_sleep_and_stops_polling(self) -> None:
        stub = self.use_aws([response(lifecycleHookDetails=[])] * 3)
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_wait()
        self.assertEqual(self.clock.sleeps, [10, 10, 5])
        self.assertEqual(len(stub.calls), 3)

    def test_response_arriving_after_deadline_does_not_succeed(self) -> None:
        stub = AwsStub([response()])

        def slow_run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            self.clock.now = 26
            return stub.run(arguments, **kwargs)

        self.enterContext(patch.object(waiter.subprocess, "run", slow_run))
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_wait()

    def test_optional_stage_and_hooks_can_be_absent_while_pending(self) -> None:
        pending = {"serviceDeploymentArn": DEPLOYMENT, "status": "PENDING"}
        self.use_aws([{"serviceDeployments": [pending]}, response()])
        self.assertEqual(self.run_wait(), "test-hook")
        self.assertEqual(self.clock.sleeps, [10])

    def test_empty_malformed_failed_and_different_deployment_responses_fail(self) -> None:
        invalid: list[object] = [
            "", "not json", "null", "[]", {}, {"serviceDeployments": []},
            {"serviceDeployments": None}, {"serviceDeployments": [None]},
            {"serviceDeployments": [deployment(), deployment()]},
            response(serviceDeploymentArn=DEPLOYMENT + "-other"),
            {**response(), "failures": [{"arn": DEPLOYMENT, "reason": "MISSING"}]},
            {**response(), "failures": None},
            response(status=None), response(status=""), response(status=[]), response(status="UNKNOWN"),
            response(lifecycleStage=[]), response(lifecycleStage=None),
            response(lifecycleHookDetails=None), response(lifecycleHookDetails={}),
            response(lifecycleHookDetails=[None]), response(lifecycleHookDetails=[{}]),
            response(lifecycleHookDetails=[hook(target=None)]),
            response(lifecycleHookDetails=[hook(target="AWS_LAMBDA", status=None)]),
            response(lifecycleHookDetails=[hook(status=None)]),
            response(lifecycleHookDetails=[hook(hook_id=None)]),
            response(lifecycleHookDetails=[hook(hook_id="")]),
            response(lifecycleHookDetails=[hook(hook_id="hook\nother=bad")]),
        ]
        for value in invalid:
            with self.subTest(response=value):
                self.use_aws([value])
                self.assertEqual(waiter.main(), 1)
                self.assertEqual(self.output.read_text(), "")

    def test_input_validation_before_aws(self) -> None:
        stub = self.use_aws([])
        for key, values in {
            "ECS_PAUSE_DEPLOYMENT_ARN": ["", "--option", "arn:aws:ecs:eu-west-1:123456789012:service/cluster/service"],
            "ECS_PAUSE_AWS_REGION": ["", "--region", "eu-west-1\n"],
            "ECS_PAUSE_TIMEOUT_SECONDS": ["", "0", "-1", "1.5", "1\n", " 2"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                    self.assertEqual(waiter.main(), 1)
                    self.assertEqual(self.output.read_text(), "")
        self.assertEqual(stub.calls, [])

    def test_default_timeout_is_twenty_minutes(self) -> None:
        del os.environ["ECS_PAUSE_TIMEOUT_SECONDS"]
        self.assertEqual(waiter.Inputs.from_environment().timeout, 1200)

    def test_aws_errors_preserve_exit_status_and_write_no_output(self) -> None:
        for status, expected in ((42, 42), (-15, 143), (-2, 130)):
            with self.subTest(status=status):
                self.use_aws([subprocess.CalledProcessError(status, "aws")])
                self.assertEqual(waiter.main(), expected)
                self.assertEqual(self.output.read_text(), "")

    def test_missing_aws_fails_without_output(self) -> None:
        self.use_aws([FileNotFoundError("aws")])
        self.assertEqual(waiter.main(), 1)
        self.assertEqual(self.output.read_text(), "")

    def test_cancellation_does_not_poll_again_or_write_output(self) -> None:
        stub = self.use_aws([KeyboardInterrupt()])
        self.assertEqual(waiter.main(), 130)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(self.output.read_text(), "")

    def test_cancellation_during_sleep_writes_no_output(self) -> None:
        stub = self.use_aws([response(lifecycleHookDetails=[])])
        self.enterContext(patch.object(waiter.time, "sleep", side_effect=KeyboardInterrupt))
        self.assertEqual(waiter.main(), 130)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(self.output.read_text(), "")

    def test_success_appends_without_overwriting_other_outputs(self) -> None:
        self.output.write_text("existing=value\n")
        self.use_aws([response()])
        self.assertEqual(waiter.main(), 0)
        self.assertEqual(self.output.read_text(), "existing=value\nhook-id=test-hook\n")


if __name__ == "__main__":
    unittest.main()
