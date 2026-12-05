import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ACTION = Path(__file__).resolve().parents[1]
TASK = "arn:aws:ecs:eu-west-1:123456789012:task-definition/app:7"
IMAGE = "123456789012.dkr.ecr.eu-west-1.amazonaws.com/app@sha256:" + "a" * 64
SERVICE = {
    "serviceArn": "arn:aws:ecs:eu-west-1:123456789012:service/cluster/service",
    "serviceName": "service",
    "clusterArn": "arn:aws:ecs:eu-west-1:123456789012:cluster/cluster",
    "taskDefinition": TASK,
}
DEFINITION = {"taskDefinitionArn": TASK, "containerDefinitions": [{"name": "app", "image": IMAGE}]}


class ReadServiceImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        stub = self.root / "aws"
        stub.write_bytes((ACTION / "tests/aws_fixture.py").read_bytes())
        stub.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                        ECS_IMAGE_FIXTURES=str(self.root), GITHUB_OUTPUT=str(self.root / "output"),
                        ECS_IMAGE_CLUSTER="cluster", ECS_IMAGE_SERVICE="service",
                        ECS_IMAGE_CONTAINER="app", ECS_IMAGE_AWS_REGION="eu-west-1")

    def run_action(self, service: object = None, definition: object = None) -> subprocess.CompletedProcess[str]:
        (self.root / "describe-services.json").write_text(json.dumps(
            {"services": [SERVICE], "failures": []} if service is None else service))
        (self.root / "describe-task-definition.json").write_text(json.dumps(
            {"taskDefinition": DEFINITION} if definition is None else definition))
        return subprocess.run([os.sys.executable, str(ACTION / "read_service_image.py")],
                              env=self.env, capture_output=True, text=True)

    def assert_failed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "output").exists())

    def test_reads_exact_task_and_container_with_all_outputs(self) -> None:
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(f"task-definition={TASK}\nimage={IMAGE}\ndigest=sha256:{'a'*64}\n",
                         (self.root / "output").read_text())
        calls = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        self.assertIn("--task-definition=" + TASK, calls[1])
        self.assertTrue(all("--region=eu-west-1" in call for call in calls))

    def test_accepts_cluster_and_service_arns(self) -> None:
        self.env.update(ECS_IMAGE_CLUSTER=SERVICE["clusterArn"], ECS_IMAGE_SERVICE=SERVICE["serviceArn"])
        self.assertEqual(0, self.run_action().returncode)

    def test_selects_named_container(self) -> None:
        definition = copy.deepcopy(DEFINITION)
        definition["containerDefinitions"].insert(0, {"name": "sidecar", "image": "repo:tag"})
        self.assertEqual(0, self.run_action(definition={"taskDefinition": definition}).returncode)

    def test_rejects_missing_multiple_failed_or_wrong_service(self) -> None:
        for response in ({"services": []}, {"services": [SERVICE, SERVICE]},
                         {"services": [SERVICE], "failures": [{"reason": "MISSING"}]},
                         {"services": [dict(SERVICE, serviceName="other", serviceArn="other")]},
                         {"services": [dict(SERVICE, clusterArn="other")]}, []):
            with self.subTest(response=response):
                self.assert_failed(self.run_action(service=response))

    def test_rejects_invalid_task_reference(self) -> None:
        for task in ("None", "", TASK.replace("eu-west-1", "us-east-1"), TASK + "\ninjected=value"):
            with self.subTest(task=task):
                self.assert_failed(self.run_action(service={"services": [dict(SERVICE, taskDefinition=task)]}))

    def test_rejects_wrong_or_missing_task_definition(self) -> None:
        for definition in ({}, {"taskDefinition": dict(DEFINITION, taskDefinitionArn=TASK + "1")}, []):
            with self.subTest(definition=definition):
                self.assert_failed(self.run_action(definition=definition))

    def test_rejects_missing_or_duplicate_container(self) -> None:
        for containers in ([], [DEFINITION["containerDefinitions"][0]] * 2, None):
            with self.subTest(containers=containers):
                self.assert_failed(self.run_action(definition={
                    "taskDefinition": dict(DEFINITION, containerDefinitions=containers)}))

    def test_rejects_mutable_malformed_or_unsafe_images(self) -> None:
        for image in ("repo:latest", "", None, "repo@sha256:abc", IMAGE + "\ninjected=value"):
            with self.subTest(image=image):
                self.assert_failed(self.run_action(definition={"taskDefinition": dict(
                    DEFINITION, containerDefinitions=[{"name": "app", "image": image}])}))

    def test_aws_failures_leave_no_outputs(self) -> None:
        for operation in ("describe-services", "describe-task-definition"):
            with self.subTest(operation=operation):
                self.env["ECS_IMAGE_FAIL"] = operation
                self.assert_failed(self.run_action())

    def test_missing_inputs_leave_no_outputs(self) -> None:
        for key in ("ECS_IMAGE_CLUSTER", "ECS_IMAGE_SERVICE", "ECS_IMAGE_CONTAINER", "ECS_IMAGE_AWS_REGION"):
            with self.subTest(key=key):
                original = self.env[key]
                self.env[key] = ""
                self.assert_failed(self.run_action())
                self.env[key] = original

    def test_option_like_cluster_is_passed_as_data(self) -> None:
        self.env["ECS_IMAGE_CLUSTER"] = "--debug"
        self.assertEqual(0, self.run_action(service={"services": [
            dict(SERVICE, clusterArn=SERVICE["clusterArn"].replace("/cluster", "/--debug"))]}).returncode)


if __name__ == "__main__":
    unittest.main()
