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
SPEC = importlib.util.spec_from_file_location("identify_ecs_deployment", ACTION / "identify_ecs_deployment.py")
assert SPEC is not None and SPEC.loader is not None
identify = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = identify
SPEC.loader.exec_module(identify)

PREFIX = "arn:aws:ecs:eu-west-1:123456789012:"
TASK = PREFIX + "task-definition/app:2"
OLD_TASK = PREFIX + "task-definition/app:1"
BASELINE = PREFIX + "service-deployment/cluster/service/baseline"
CANDIDATE = PREFIX + "service-deployment/cluster/service/candidate"
OTHER = PREFIX + "service-deployment/cluster/service/other"
REVISION = PREFIX + "service-revision/cluster/service/2"
OTHER_REVISION = PREFIX + "service-revision/cluster/service/3"


def deployment(arn=CANDIDATE, revision=REVISION):
    return {"serviceDeploymentArn": arn, "targetServiceRevisionArn": revision}


def revision(task=TASK, arn=REVISION):
    return {"serviceRevisions": [{"serviceRevisionArn": arn, "taskDefinition": task}]}


def environment():
    return {
        "ECS_IDENTIFY_CLUSTER": "cluster",
        "ECS_IDENTIFY_SERVICE": "service",
        "ECS_IDENTIFY_AWS_REGION": "eu-west-1",
        "ECS_IDENTIFY_TASK_DEFINITION": TASK,
        "ECS_IDENTIFY_BASELINE_DEPLOYMENT_ARNS": BASELINE,
        "ECS_IDENTIFY_BASELINE_TASK_DEFINITION": OLD_TASK,
        "ECS_IDENTIFY_TIMEOUT_SECONDS": "10",
    }


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class AwsStub:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def run(self, arguments, **kwargs):
        self.calls.append(arguments)
        assert arguments[:1] == ["aws"]
        assert arguments[1] == "ecs"
        assert "--region=eu-west-1" in arguments
        assert "--output=json" in arguments
        assert kwargs == {"stdout": subprocess.PIPE, "text": True, "check": True}
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        raw = response if isinstance(response, str) else json.dumps(response)
        return subprocess.CompletedProcess(arguments, 0, stdout=raw)


class IdentificationTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.dict(os.environ, environment(), clear=True))
        self.enterContext(patch.object(identify.time, "monotonic", self.clock.monotonic))
        self.enterContext(patch.object(identify.time, "sleep", self.clock.sleep))

    def use_aws(self, responses):
        stub = AwsStub(responses)
        self.enterContext(patch.object(identify.subprocess, "run", stub.run))
        return stub

    def run_identify(self):
        return identify.identify(identify.Inputs.from_environment())

    def test_matches_expected_task_and_excludes_baseline(self):
        stub = self.use_aws([
            {"serviceDeployments": [deployment(BASELINE), deployment(OTHER, OTHER_REVISION), deployment()]},
            revision(OLD_TASK, OTHER_REVISION), revision(),
        ])
        self.assertEqual(self.run_identify(), CANDIDATE)
        self.assertEqual(len(stub.calls), 3)
        self.assertEqual(self.clock.sleeps, [])

    def test_polls_until_deployment_appears(self):
        self.use_aws([{"serviceDeployments": []}, {"serviceDeployments": [deployment()]}, revision()])
        self.assertEqual(self.run_identify(), CANDIDATE)
        self.assertEqual(self.clock.sleeps, [5])

    def test_duplicate_matching_deployments_fail(self):
        self.use_aws([
            {"serviceDeployments": [deployment(), deployment(OTHER, OTHER_REVISION)]},
            revision(), revision(TASK, OTHER_REVISION),
        ])
        with self.assertRaisesRegex(ValueError, "Multiple deployments"):
            self.run_identify()

    def test_paginates_before_deciding_and_excludes_baseline_on_later_page(self):
        stub = self.use_aws([
            {"serviceDeployments": [deployment()], "nextToken": "opaque token = value"},
            {"serviceDeployments": [deployment(BASELINE)], "nextToken": None}, revision(),
        ])
        self.assertEqual(self.run_identify(), CANDIDATE)
        self.assertIn("--no-paginate", stub.calls[0])
        self.assertIn("--next-token=opaque token = value", stub.calls[1])

    def test_matching_deployments_on_separate_pages_are_ambiguous(self):
        self.use_aws([
            {"serviceDeployments": [deployment()], "nextToken": "next"},
            {"serviceDeployments": [deployment(OTHER, OTHER_REVISION)]},
            revision(), revision(TASK, OTHER_REVISION),
        ])
        with self.assertRaisesRegex(ValueError, "Multiple deployments"):
            self.run_identify()

    def test_duplicate_rows_across_pages_count_once(self):
        self.use_aws([
            {"serviceDeployments": [deployment()], "nextToken": "next"},
            {"serviceDeployments": [deployment()]}, revision(),
        ])
        self.assertEqual(self.run_identify(), CANDIDATE)

    def test_conflicting_duplicate_rows_fail(self):
        self.use_aws([{"serviceDeployments": [deployment(), deployment(CANDIDATE, OTHER_REVISION)]}])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.run_identify()

    def test_unchanged_task_with_no_new_deployments_returns_empty_at_timeout(self):
        os.environ["ECS_IDENTIFY_BASELINE_TASK_DEFINITION"] = TASK
        self.use_aws([{"serviceDeployments": [deployment(BASELINE)]}] * 3)
        self.assertEqual(self.run_identify(), "")
        self.assertEqual(self.clock.sleeps, [5, 5])

    def test_changed_task_without_deployment_fails_at_timeout(self):
        self.use_aws([{"serviceDeployments": []}] * 3)
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_identify()

    def test_unchanged_task_with_unrelated_new_deployment_fails_at_timeout(self):
        os.environ["ECS_IDENTIFY_BASELINE_TASK_DEFINITION"] = TASK
        self.use_aws([{"serviceDeployments": [deployment()]}, revision(OLD_TASK)] * 3)
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_identify()

    def test_latest_poll_controls_no_deployment_result(self):
        os.environ["ECS_IDENTIFY_BASELINE_TASK_DEFINITION"] = TASK
        self.use_aws([
            {"serviceDeployments": [deployment()]}, revision(OLD_TASK),
            {"serviceDeployments": []}, {"serviceDeployments": []},
        ])
        self.assertEqual(self.run_identify(), "")

    def test_short_timeout_does_not_sleep_for_five_seconds(self):
        os.environ["ECS_IDENTIFY_TIMEOUT_SECONDS"] = "1"
        os.environ["ECS_IDENTIFY_BASELINE_TASK_DEFINITION"] = TASK
        self.use_aws([{"serviceDeployments": []}] * 2)
        self.assertEqual(self.run_identify(), "")
        self.assertEqual(self.clock.sleeps, [1])

    def test_aws_errors_from_listing_and_describing_propagate(self):
        for responses in ([subprocess.CalledProcessError(254, "aws")], [
            {"serviceDeployments": [deployment()]}, subprocess.CalledProcessError(253, "aws"),
        ]):
            with self.subTest(responses=responses):
                self.use_aws(responses)
                with self.assertRaises(subprocess.CalledProcessError):
                    self.run_identify()

    def test_keyboard_interrupt_propagates(self):
        self.use_aws([KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            self.run_identify()

    def test_malformed_list_responses_fail(self):
        for response in [
            "not JSON", [], {}, {"serviceDeployments": None}, {"serviceDeployments": [None]},
            {"serviceDeployments": [{}]}, {"serviceDeployments": [{"serviceDeploymentArn": "bad"}]},
            {"serviceDeployments": [{"serviceDeploymentArn": CANDIDATE}]},
            {"serviceDeployments": [deployment(revision="bad")]},
            {"serviceDeployments": [], "nextToken": 1}, {"serviceDeployments": [], "nextToken": ""},
        ]:
            with self.subTest(response=response):
                self.use_aws([response])
                with self.assertRaises(ValueError):
                    self.run_identify()

    def test_repeated_pagination_token_fails(self):
        self.use_aws([{"serviceDeployments": [], "nextToken": "same"}] * 2)
        with self.assertRaisesRegex(ValueError, "pagination"):
            self.run_identify()

    def test_malformed_revision_data_and_api_failures_fail(self):
        for response in [
            {}, {"serviceRevisions": []}, {"serviceRevisions": [None]},
            {"serviceRevisions": [{}]}, {"serviceRevisions": revision()["serviceRevisions"] * 2},
            revision(arn=OTHER_REVISION), revision(task="bad"),
            {**revision(), "failures": [{"reason": "MISSING"}]}, {**revision(), "failures": {}},
        ]:
            with self.subTest(response=response):
                self.use_aws([{"serviceDeployments": [deployment()]}, response])
                with self.assertRaises(ValueError):
                    self.run_identify()

    def test_inputs_reject_malformed_values(self):
        for name, value in [
            ("CLUSTER", ""), ("SERVICE", ""), ("SERVICE", "a\nb"),
            ("AWS_REGION", ""), ("AWS_REGION", "--endpoint-url=http://localhost"),
            ("TASK_DEFINITION", "app:2"), ("TASK_DEFINITION", TASK + "\nactive=false"),
            ("BASELINE_TASK_DEFINITION", ""), ("BASELINE_DEPLOYMENT_ARNS", '["' + BASELINE + '"]'),
            ("BASELINE_DEPLOYMENT_ARNS", BASELINE + "\nbad"),
            ("TIMEOUT_SECONDS", "0"), ("TIMEOUT_SECONDS", "-1"), ("TIMEOUT_SECONDS", "1.5"),
            ("TIMEOUT_SECONDS", "nan"), ("TIMEOUT_SECONDS", ""),
        ]:
            with self.subTest(name=name, value=value), patch.dict(os.environ, {"ECS_IDENTIFY_" + name: value}):
                with self.assertRaises(ValueError):
                    identify.Inputs.from_environment()

    def test_option_like_cluster_is_passed_as_data(self):
        os.environ["ECS_IDENTIFY_CLUSTER"] = "--debug"
        stub = self.use_aws([{"serviceDeployments": [deployment()]}, revision()])
        self.assertEqual(self.run_identify(), CANDIDATE)
        self.assertIn("--cluster=--debug", stub.calls[0])
        self.assertNotIn("--debug", stub.calls[0])

    def test_defaults_empty_baseline_and_arn_inputs(self):
        del os.environ["ECS_IDENTIFY_TIMEOUT_SECONDS"]
        os.environ["ECS_IDENTIFY_BASELINE_DEPLOYMENT_ARNS"] = " \n"
        os.environ["ECS_IDENTIFY_CLUSTER"] = PREFIX + "cluster/cluster"
        os.environ["ECS_IDENTIFY_SERVICE"] = PREFIX + "service/cluster/service"
        inputs = identify.Inputs.from_environment()
        self.assertEqual((inputs.timeout, inputs.baseline_deployments), (180, frozenset()))

    def test_newline_baseline_is_read_without_caller_files(self):
        os.environ["ECS_IDENTIFY_BASELINE_DEPLOYMENT_ARNS"] = f"\n {BASELINE}\n{OTHER}\n{BASELINE}\n"
        self.assertEqual(identify.Inputs.from_environment().baseline_deployments, frozenset([BASELINE, OTHER]))

    def test_main_preserves_aws_exit_code_and_writes_no_outputs_on_failure(self):
        self.use_aws([subprocess.CalledProcessError(254, "aws")])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs"
            os.environ["GITHUB_OUTPUT"] = str(output)
            self.assertEqual(identify.main(), 254)
            self.assertFalse(output.exists())

    def test_main_writes_inactive_outputs(self):
        os.environ["ECS_IDENTIFY_BASELINE_TASK_DEFINITION"] = TASK
        self.use_aws([{"serviceDeployments": []}] * 3)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs"
            os.environ["GITHUB_OUTPUT"] = str(output)
            self.assertEqual(identify.main(), 0)
            self.assertEqual(output.read_text(), "deployment-arn=\nactive=false\n")

    def test_script_with_executable_aws_fixture_writes_active_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "aws"
            binary.write_text((ACTION / "tests" / "aws_fixture.py").read_text())
            binary.chmod(0o755)
            output = Path(directory) / "outputs"
            env = {**os.environ, **environment(), "PATH": directory + os.pathsep + os.defpath,
                   "GITHUB_OUTPUT": str(output), "ECS_IDENTIFY_CLUSTER": "smoke-cluster",
                   "ECS_IDENTIFY_SERVICE": "smoke-service", "ECS_IDENTIFY_TASK_DEFINITION": TASK,
                   "ECS_IDENTIFY_BASELINE_DEPLOYMENT_ARNS": BASELINE + "\n" + OTHER}
            result = subprocess.run([sys.executable, str(ACTION / "identify_ecs_deployment.py")],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.read_text(), f"deployment-arn={CANDIDATE}\nactive=true\n")


if __name__ == "__main__":
    unittest.main()
