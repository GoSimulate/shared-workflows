import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "publish_image.py"
DIGEST = "sha256:" + "a" * 64


class PublishImageTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "output"
        self.summary = self.root / "summary"
        self.calls = self.root / "calls"
        docker = self.root / "docker"
        docker.write_text(f"#!{sys.executable}\n" + '''
import json
import os
import sys
from pathlib import Path

with Path(os.environ["TEST_CALLS"]).open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == os.environ.get("TEST_FAILURE"):
    print("Docker fixture failed", file=sys.stderr)
    raise SystemExit(17)
if sys.argv[1] == "tag" and (docker := os.environ.get("TEST_REAL_DOCKER")):
    os.execv(docker, [docker, *sys.argv[1:]])
if sys.argv[1] == "tag":
    Path(os.environ["TEST_REFERENCES"]).write_text(json.dumps({"source": sys.argv[-2], "tagged": sys.argv[-1]}))
if sys.argv[1] == "push":
    references = Path(os.environ["TEST_REFERENCES"])
    references.write_text(json.dumps(json.loads(references.read_text()) | {"pushed": sys.argv[-1]}))
    print("The push refers to repository [fixture]")
    print("commit123: digest: " + os.environ["TEST_DIGEST"] + " size: 528")
''')
        docker.chmod(0o755)

    def publish(
        self, failure: str = "", digest: str = DIGEST, **environment: str,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)],
            env=os.environ | {
                "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}",
                "ECR_SOURCE_IMAGE": "tested-worker:local",
                "ECR_REGISTRY": "123456789012.dkr.ecr.eu-west-1.amazonaws.com",
                "ECR_REPOSITORY": "workers/simulation",
                "ECR_TAG": "commit123",
                "GITHUB_OUTPUT": str(self.output),
                "GITHUB_STEP_SUMMARY": str(self.summary),
                "TEST_CALLS": str(self.calls),
                "TEST_REFERENCES": str(self.root / "references"),
                "TEST_FAILURE": failure,
                "TEST_DIGEST": digest,
                **environment,
            }, capture_output=True, text=True, timeout=10,
        )

    def test_success_publishes_the_supplied_image_and_outputs_the_pushed_digest(self) -> None:
        result = self.publish()

        repository = "123456789012.dkr.ecr.eu-west-1.amazonaws.com/workers/simulation"
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({
            "source": "tested-worker:local",
            "tagged": f"{repository}:commit123",
            "pushed": f"{repository}:commit123",
        }, json.loads((self.root / "references").read_text()))
        self.assertEqual(f"digest={DIGEST}\nimage={repository}@{DIGEST}\n", self.output.read_text())
        self.assertIn(f"{repository}@{DIGEST}", self.summary.read_text())

    def test_tag_failure_does_not_attempt_a_push_or_set_outputs(self) -> None:
        result = self.publish(failure="tag")

        self.assertEqual(17, result.returncode)
        self.assertEqual(["tag"], [json.loads(line)[0] for line in self.calls.read_text().splitlines()])
        self.assertFalse(self.output.exists())
        self.assertFalse(self.summary.exists())

    def test_option_like_source_does_not_push_existing_destination(self) -> None:
        docker = shutil.which("docker")
        if docker is None:
            self.fail("Docker is required to create the stale destination image.")
        registry = "localhost:5000"
        repository = "ecr-publish-fixture"
        tag = self.root.name
        destination = f"{registry}/{repository}:{tag}"
        build = subprocess.run(
            [docker, "build", "--tag", destination, "-"],
            input="FROM scratch\nLABEL fixture=ecr-publish\n",
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(0, build.returncode, build.stderr)
        self.addCleanup(
            subprocess.run, [docker, "image", "rm", destination],
            check=True, capture_output=True, timeout=10,
        )

        result = self.publish(
            ECR_SOURCE_IMAGE="--help",
            ECR_REGISTRY=registry,
            ECR_REPOSITORY=repository,
            ECR_TAG=tag,
            TEST_REAL_DOCKER=docker,
        )

        self.assertEqual(["tag"], [json.loads(line)[0] for line in self.calls.read_text().splitlines()])
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.summary.exists())

    def test_push_failure_does_not_set_outputs(self) -> None:
        result = self.publish(failure="push")

        self.assertEqual(17, result.returncode)
        self.assertIn("Docker fixture failed", result.stderr)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.summary.exists())

    def test_missing_or_invalid_digest_fails_without_outputs(self) -> None:
        for digest in ("", "None", "sha256:abc", DIGEST + "\nimage=unexpected"):
            with self.subTest(digest=digest):
                result = self.publish(digest=digest)

                self.assertEqual(1, result.returncode)
                self.assertIn("Docker did not return a valid image digest", result.stderr)
                self.assertFalse(self.output.exists())
                self.assertFalse(self.summary.exists())


if __name__ == "__main__":
    unittest.main()
