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
SPEC = importlib.util.spec_from_file_location("wait_for_completion", ACTION / "wait_for_completion.py")
assert SPEC is not None and SPEC.loader is not None
waiter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = waiter
SPEC.loader.exec_module(waiter)
ARN = "arn:aws:ecs:eu-west-1:123456789012:service-deployment/cluster/service/candidate"


def response(status="SUCCESSFUL", arn=ARN):
    return {"serviceDeployments": [{"serviceDeploymentArn": arn, "status": status}]}


def environment():
    return {
        "ECS_COMPLETION_DEPLOYMENT_ARN": ARN,
        "ECS_COMPLETION_AWS_REGION": "eu-west-1",
        "ECS_COMPLETION_TIMEOUT_SECONDS": "21",
    }


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class AwsStub:
    def __init__(self, responses, clock, elapsed=0):
        self.responses = iter(responses)
        self.clock = clock
        self.elapsed = elapsed
        self.calls = []
        self.timeouts = []

    def run(self, arguments, *, stdout, text, check, timeout):
        assert arguments == [
            "aws", "ecs", "describe-service-deployments", "--service-deployment-arns", ARN,
            "--region=eu-west-1", "--output=json", "--no-cli-pager",
        ], arguments
        assert stdout == subprocess.PIPE and text and check
        assert 0 < timeout <= 21
        self.calls.append(arguments)
        self.timeouts.append(timeout)
        self.clock.now += self.elapsed
        value = next(self.responses)
        if isinstance(value, BaseException):
            raise value
        raw = value if isinstance(value, str) else json.dumps(value)
        return subprocess.CompletedProcess(arguments, 0, stdout=raw)


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.dict(os.environ, environment(), clear=True))
        self.enterContext(patch.object(waiter.time, "monotonic", self.clock.monotonic))
        self.enterContext(patch.object(waiter.time, "sleep", self.clock.sleep))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(directory) / "outputs"
        os.environ["GITHUB_OUTPUT"] = str(self.output)

    def use_aws(self, responses, elapsed=0):
        stub = AwsStub(responses, self.clock, elapsed)
        self.enterContext(patch.object(waiter.subprocess, "run", stub.run))
        return stub

    def test_delayed_terminal_status_polls_exact_deployment(self):
        stub = self.use_aws([response("PENDING"), response("IN_PROGRESS"), response()])
        self.assertEqual(waiter.main(), 0)
        self.assertEqual(self.output.read_text(), "outcome=SUCCESSFUL\n")
        self.assertEqual(self.clock.sleeps, [10, 10])
        self.assertEqual(stub.timeouts, [21, 11, 1])

    def test_each_terminal_status_is_written_before_default_success_or_failure(self):
        for status in sorted(waiter.TERMINAL_STATUSES):
            with self.subTest(status=status):
                self.output.unlink(missing_ok=True)
                self.use_aws([response(status)])
                self.assertEqual(waiter.main(), 0 if status == "SUCCESSFUL" else 1)
                self.assertEqual(self.output.read_text(), f"outcome={status}\n")
        self.assertEqual(self.clock.sleeps, [])

    def test_rollback_accepts_both_successful_states_and_rejects_failed_states(self):
        os.environ["ECS_COMPLETION_SUCCESSFUL_STATUSES"] = "SUCCESSFUL\nROLLBACK_SUCCESSFUL"
        for status in sorted(waiter.TERMINAL_STATUSES):
            with self.subTest(status=status):
                self.output.unlink(missing_ok=True)
                self.use_aws([response(status)])
                self.assertEqual(waiter.main(), 0 if status in {"SUCCESSFUL", "ROLLBACK_SUCCESSFUL"} else 1)
                self.assertEqual(self.output.read_text(), f"outcome={status}\n")

    def test_any_terminal_status_can_be_explicitly_accepted(self):
        for status in sorted(waiter.TERMINAL_STATUSES):
            with self.subTest(status=status):
                os.environ["ECS_COMPLETION_SUCCESSFUL_STATUSES"] = status
                self.use_aws([response(status)])
                self.assertEqual(waiter.main(), 0)

    def test_all_nonterminal_statuses_keep_waiting(self):
        os.environ["ECS_COMPLETION_TIMEOUT_SECONDS"] = "1"
        for status in sorted(waiter.PENDING_STATUSES):
            with self.subTest(status=status):
                self.use_aws([response(status)])
                self.assertEqual(waiter.main(), 1)
                self.assertFalse(self.output.exists())
        self.assertEqual(self.clock.sleeps, [1] * len(waiter.PENDING_STATUSES))

    def test_timeout_bounds_sleep_and_does_not_start_another_call_at_deadline(self):
        stub = self.use_aws([response("IN_PROGRESS")] * 3)
        self.assertEqual(waiter.main(), 1)
        self.assertEqual(self.clock.sleeps, [10, 10, 1])
        self.assertEqual(stub.timeouts, [21, 11, 1])
        self.assertFalse(self.output.exists())

    def test_slow_aws_call_reduces_remaining_sleep_and_next_call_timeout(self):
        stub = self.use_aws([response("IN_PROGRESS"), response()], elapsed=2)
        self.assertEqual(waiter.main(), 0)
        self.assertEqual(self.clock.sleeps, [10])
        self.assertEqual(stub.timeouts, [21, 9])

    def test_terminal_response_after_deadline_is_not_reported_as_success(self):
        self.use_aws([response()], elapsed=21)
        self.assertEqual(waiter.main(), 1)
        self.assertFalse(self.output.exists())

    def test_aws_timeout_writes_no_terminal_outcome(self):
        self.use_aws([subprocess.TimeoutExpired("aws", 21)])
        self.assertEqual(waiter.main(), 1)
        self.assertFalse(self.output.exists())

    def test_aws_error_and_signal_exit_codes_propagate_without_outcome(self):
        for code in (253, 254, -15, -2):
            with self.subTest(code=code):
                self.use_aws([subprocess.CalledProcessError(code, "aws")])
                self.assertEqual(waiter.main(), code if code > 0 else 128 - code)
                self.assertFalse(self.output.exists())

    def test_keyboard_interrupt_propagates_without_outcome(self):
        self.use_aws([KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            waiter.main()
        self.assertFalse(self.output.exists())

    def test_missing_aws_executable_fails_without_outcome(self):
        self.use_aws([FileNotFoundError("aws")])
        self.assertEqual(waiter.main(), 1)
        self.assertFalse(self.output.exists())

    def test_invalid_responses_fail_without_outcome(self):
        for value in [
            "not JSON", [], None, {}, {"serviceDeployments": None},
            {"serviceDeployments": []}, {"serviceDeployments": [None]},
            {"serviceDeployments": [{}]}, {"serviceDeployments": response()["serviceDeployments"] * 2},
            response(arn=ARN + "other"), response(status=None), response(status=[]),
            response(status="UNKNOWN"), response(status="SUCCESSFUL\noutcome=STOPPED"),
            {**response(), "failures": [{"arn": ARN, "reason": "MISSING"}]},
            {**response(), "failures": None}, {**response(), "failures": {}},
        ]:
            with self.subTest(response=value):
                self.use_aws([value])
                self.assertEqual(waiter.main(), 1)
                self.assertFalse(self.output.exists())

    def test_input_validation_fails_before_aws_and_writes_no_outcome(self):
        for name, value in [
            ("DEPLOYMENT_ARN", ""), ("DEPLOYMENT_ARN", " \n"),
            ("DEPLOYMENT_ARN", "--debug"), ("DEPLOYMENT_ARN", ARN + "\noutcome=SUCCESSFUL"),
            ("DEPLOYMENT_ARN", "$(touch /tmp/injected)"),
            ("AWS_REGION", ""), ("AWS_REGION", "--endpoint-url=http://localhost"),
            ("TIMEOUT_SECONDS", "0"), ("TIMEOUT_SECONDS", "-1"), ("TIMEOUT_SECONDS", "1.5"),
            ("TIMEOUT_SECONDS", "nan"), ("TIMEOUT_SECONDS", ""),
            ("SUCCESSFUL_STATUSES", ""), ("SUCCESSFUL_STATUSES", " \n"),
            ("SUCCESSFUL_STATUSES", "SUCCESSFUL\nSUCCESSFUL"),
            ("SUCCESSFUL_STATUSES", "SUCCESSFUL\n SUCCESSFUL "),
            ("SUCCESSFUL_STATUSES", "IN_PROGRESS"), ("SUCCESSFUL_STATUSES", "UNKNOWN"),
            ("SUCCESSFUL_STATUSES", "SUCCESSFUL,ROLLBACK_SUCCESSFUL"),
            ("SUCCESSFUL_STATUSES", '["SUCCESSFUL"]'),
        ]:
            with self.subTest(name=name, value=value), patch.dict(os.environ, {"ECS_COMPLETION_" + name: value}):
                self.use_aws([])
                self.assertEqual(waiter.main(), 1)
                self.assertFalse(self.output.exists())

    def test_defaults_and_newline_accepted_statuses(self):
        del os.environ["ECS_COMPLETION_TIMEOUT_SECONDS"]
        inputs = waiter.Inputs.from_environment()
        self.assertEqual((inputs.timeout, inputs.successful_statuses), (1800, frozenset({"SUCCESSFUL"})))
        os.environ["ECS_COMPLETION_SUCCESSFUL_STATUSES"] = "\n SUCCESSFUL\n\nROLLBACK_SUCCESSFUL \n"
        self.assertEqual(waiter.Inputs.from_environment().successful_statuses,
                         frozenset({"SUCCESSFUL", "ROLLBACK_SUCCESSFUL"}))

    def test_real_script_with_executable_stub_preserves_rejected_terminal_output(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "aws"
            binary.write_text((ACTION / "tests" / "aws_fixture.py").read_text())
            binary.chmod(0o755)
            for status in ("SUCCESSFUL", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"):
                with self.subTest(status=status):
                    output = Path(directory) / status
                    env = {**os.environ, **environment(), "PATH": directory + os.pathsep + os.defpath,
                           "GITHUB_OUTPUT": str(output),
                           "ECS_COMPLETION_DEPLOYMENT_ARN": ARN.rsplit("/", 1)[0] + "/" + status}
                    result = subprocess.run([sys.executable, str(ACTION / "wait_for_completion.py")],
                                            env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0 if status == "SUCCESSFUL" else 1, result.stderr)
                    self.assertEqual(output.read_text(), f"outcome={status}\n")


if __name__ == "__main__":
    unittest.main()
