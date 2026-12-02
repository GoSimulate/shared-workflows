import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "pulumi_preview.py"


class PulumiPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "Pulumi project"
        self.project.mkdir()
        pulumi = self.root / "pulumi"
        pulumi.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "status = int(os.environ['PULUMI_TEST_STATUS'])\n"
            "if status:\n"
            "    print(json.dumps({'diagnostics': [{'severity': 'error', "
            "'message': 'Preview problem\\n::warning::Text from the program'}], "
            "'steps': [{'newState': {'inputs': {'value': 'fixture-value'}}}]}))\n"
            "else:\n"
            "    print(json.dumps({'arguments': sys.argv[1:], 'directory': os.getcwd()}))\n"
            "raise SystemExit(status)\n",
            encoding="utf-8",
        )
        pulumi.chmod(0o755)

    def run_preview(self, status: int = 0) -> tuple[subprocess.CompletedProcess[str], Path]:
        outputs = self.root / "outputs"
        result = subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)],
            cwd=self.project,
            env=os.environ | {
                "GITHUB_OUTPUT": str(outputs),
                "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}",
                "PULUMI_PREVIEW_REFRESH": "false",
                "PULUMI_PREVIEW_STACK": "organisation/project/stack",
                "PULUMI_PREVIEW_SUPPRESS_OUTPUTS": "true",
                "PULUMI_TEST_STATUS": str(status),
                "RUNNER_TEMP": str(self.root),
            },
            capture_output=True, text=True, timeout=10,
        )
        output = outputs.read_text(encoding="utf-8").splitlines()[-1]
        self.assertTrue(output.startswith("digest-path="), output)
        return result, Path(output.removeprefix("digest-path="))

    def test_preview_arguments_and_working_directory_are_preserved(self) -> None:
        result, digest = self.run_preview()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.root, digest.parent)
        self.assertEqual({
            "arguments": [
                "preview", "--stack=organisation/project/stack", "--refresh=false",
                "--json", "--suppress-outputs=true", "--non-interactive",
            ],
            "directory": str(self.project),
        }, json.loads(digest.read_text(encoding="utf-8")))
        self.assertEqual("", result.stdout)

    def test_preview_failure_keeps_the_exit_status_and_logs_errors(self) -> None:
        result, digest = self.run_preview(status=42)

        self.assertEqual(42, result.returncode)
        self.assertEqual("Pulumi: Preview problem\nPulumi: ::warning::Text from the program\n", result.stderr)
        self.assertEqual("", result.stdout)
        self.assertIn("fixture-value", digest.read_text(encoding="utf-8"))

    def test_previews_get_separate_digest_files(self) -> None:
        _, first = self.run_preview()
        _, second = self.run_preview()
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
