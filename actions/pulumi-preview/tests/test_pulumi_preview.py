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
            "import json, os, signal, sys\n"
            "from pathlib import Path\n"
            "Path('pulumi-invoked').touch()\n"
            "status = int(os.environ['PULUMI_TEST_STATUS'])\n"
            "if status < 0: os.kill(os.getpid(), -status)\n"
            "if status:\n"
            "    sys.stderr.write('::error::stderr modern\\nCLI: ##[warning]stderr legacy')\n"
            "    print(json.dumps({'diagnostics': [{'severity': 'error', "
            "'message': 'Preview problem\\n::warning::digest modern\\nDetail: ##[error]digest legacy'}], "
            "'steps': [{'newState': {'inputs': {'value': 'fixture-value'}}}]}))\n"
            "else:\n"
            "    print('##[warning]success stderr', file=sys.stderr)\n"
            "    print(json.dumps({'arguments': sys.argv[1:], 'directory': os.getcwd()}))\n"
            "raise SystemExit(status)\n",
            encoding="utf-8",
        )
        pulumi.chmod(0o755)

    def run_preview(
        self, status: int = 0, stack: str = "organisation/project/stack",
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)],
            cwd=self.project,
            env=os.environ | {
                "GITHUB_OUTPUT": str(self.root / "outputs"),
                "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}",
                "PULUMI_PREVIEW_REFRESH": "false",
                "PULUMI_PREVIEW_STACK": stack,
                "PULUMI_PREVIEW_SUPPRESS_OUTPUTS": "true",
                "PULUMI_TEST_STATUS": str(status),
                "RUNNER_TEMP": str(self.root),
            },
            capture_output=True, text=True, timeout=10,
        )
    def latest_digest(self) -> Path:
        output = (self.root / "outputs").read_text(encoding="utf-8").splitlines()[-1]
        self.assertTrue(output.startswith("digest-path="), output)
        return Path(output.removeprefix("digest-path="))

    def test_preview_arguments_and_working_directory_are_preserved(self) -> None:
        result = self.run_preview()

        self.assertEqual(0, result.returncode, result.stderr)
        digest = self.latest_digest()
        self.assertEqual(self.root, digest.parent)
        self.assertEqual({
            "arguments": [
                "preview", "--stack=organisation/project/stack", "--refresh=false",
                "--json", "--suppress-outputs=true", "--non-interactive",
            ],
            "directory": str(self.project),
        }, json.loads(digest.read_text(encoding="utf-8")))
        self.assertEqual("", result.stdout)
        self.assertRegex(
            result.stderr,
            r"^::stop-commands::([0-9a-f]{32})\n##\[warning\]success stderr\n\n::\1::\n$",
        )

    def test_blank_stack_fails_before_invoking_pulumi(self) -> None:
        for stack in ("", " \t\n"):
            with self.subTest(stack=stack):
                result = self.run_preview(stack=stack)

                self.assertEqual(1, result.returncode)
                self.assertIn("requires a non-blank stack input", result.stderr)
                self.assertFalse((self.project / "pulumi-invoked").exists())
                self.assertFalse((self.root / "outputs").exists())

    def test_preview_failure_preserves_status_and_logs_diagnostics_as_literal_text(self) -> None:
        result = self.run_preview(status=42)

        self.assertEqual(42, result.returncode)
        stop, *diagnostics, resume = result.stderr.splitlines()
        self.assertRegex(stop, r"^::stop-commands::[0-9a-f]{32}$")
        self.assertEqual(f"::{stop.removeprefix('::stop-commands::')}::", resume)
        self.assertEqual([
            "::error::stderr modern",
            "CLI: ##[warning]stderr legacy",
            "Pulumi: Preview problem",
            "Pulumi: ::warning::digest modern",
            "Pulumi: Detail: ##[error]digest legacy",
        ], [line for line in diagnostics if line])
        self.assertEqual("", result.stdout)
        self.assertIn("fixture-value", self.latest_digest().read_text(encoding="utf-8"))

    def test_signal_termination_returns_conventional_exit_status(self) -> None:
        result = self.run_preview(status=-15)
        self.assertEqual(143, result.returncode, result.stderr)

    def test_previews_get_separate_digest_files(self) -> None:
        self.run_preview()
        first = self.latest_digest()
        self.run_preview()
        second = self.latest_digest()
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
