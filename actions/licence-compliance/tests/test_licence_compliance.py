import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "licence_compliance.py"


class LicenceComplianceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for directory in ("checkout", "project", "results", "home", "bin"):
            (self.root / directory).mkdir()
        (self.root / "checkout" / "source.txt").write_text("project source")
        docker = self.root / "bin" / "docker"
        docker.write_text(textwrap.dedent("""\
            #!/usr/bin/env python3
            import json
            import os
            import sys
            from pathlib import Path

            results = Path(os.environ["ORT_RESULTS_PATH"]).parent / "ort-results"
            args = sys.argv[1:]
            with (results.parent / "docker.jsonl").open("a") as log:
                log.write(json.dumps(args) + "\\n")
            assert (results.parent / "project" / "source.txt").read_text() == "project source"
            if "analyze" in args:
                if os.environ["ANALYSIS_STATUS"] != "0":
                    sys.exit(int(os.environ["ANALYSIS_STATUS"]))
                data = {"analyzer": {"result": {"packages": [{}]}}}
                (results / "analyzer-result.json").write_text(json.dumps(data))
            elif "/scan_package_licences.py" in args:
                if os.environ["SCAN_STATUS"] != "0":
                    sys.exit(int(os.environ["SCAN_STATUS"]))
                data = {"scanner": {"scan_results": [{
                    "provenance": {"source_artifact": {"url": "http://127.0.0.1:1/0.zip"}},
                    "summary": {"licenses": [{"license": "Apache-2.0"}]},
                }], "provenances": [{
                    "id": "NuGet::Example:1.0.0",
                    "package_provenance": {"source_artifact": {"url": "http://127.0.0.1:1/0.zip"}},
                }]}}
                (results.parent / "scan-results" / "scan-result.json").write_text(json.dumps(data))
            else:
                (results / "unexpected.txt").write_text("do not publish")
                (results / "outcome").symlink_to(results.parent / "sentinel")
                (results / "pr-number").write_text("999")
                if os.environ.get("DIRECTORY_REPORT") == "true":
                    (results / "evaluation-result.json").mkdir()
                    sys.exit(int(os.environ["EVALUATION_STATUS"]))
                if os.environ.get("SYMLINK_REPORT") == "true":
                    (results / "evaluation-result.json").symlink_to(results.parent / "sentinel")
                    sys.exit(0)
                if os.environ["EVALUATOR_VIOLATIONS"]:
                    data = {"evaluator": {"violations": json.loads(os.environ["EVALUATOR_VIOLATIONS"])}}
                    (results / "evaluation-result.json").write_text(json.dumps(data))
                sys.exit(int(os.environ["EVALUATION_STATUS"]))
            """))
        docker.chmod(0o755)

    def run_compliance(
        self, *, analysis_status: int = 0, evaluation_status: int = 0,
        violations: list[dict[str, str]] | None = None, curations: str = "",
        symlink_report: bool = False, directory_report: bool = False, scan: bool = False, scan_status: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ | {
            "ANALYSIS_STATUS": str(analysis_status),
            "SCAN_STATUS": str(scan_status),
            "SYMLINK_REPORT": str(symlink_report).lower(),
            "DIRECTORY_REPORT": str(directory_report).lower(),
            "EVALUATION_STATUS": str(evaluation_status),
            "EVALUATOR_VIOLATIONS": "" if violations is None else json.dumps(violations),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
            "GITHUB_WORKSPACE": str(self.root / "checkout"),
            "ORT_IMAGE": "ort:test",
            "ORT_PACKAGE_CURATIONS_FILE": curations,
            "ORT_RESULTS_PATH": str(self.root / "results"),
            "ORT_RULES_FILE": ".ort/fixture.rules.kts",
            "ORT_SCAN_PACKAGE_LICENCES": str(scan).lower(),
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        }
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)], env=environment,
            capture_output=True, text=True, timeout=10,
        )

    def docker_commands(self) -> list[list[str]]:
        return [
            json.loads(line)
            for line in (self.root / "docker.jsonl").read_text().splitlines()
        ]

    def summary(self) -> str:
        return (self.root / "summary.md").read_text()

    def test_success_writes_results_and_summary_without_optional_curations(self) -> None:
        result = self.run_compliance(violations=[])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            "## ORT licence review\n\n1 packages analysed.\n\n"
            "ORT reported no policy violations.\n",
            self.summary(),
        )
        analyse, evaluate = self.docker_commands()
        self.assertIn("type=bind,source=" + str(self.root / "project") + ",target=/project", analyse)
        self.assertIn("NuGetPackageSourceCredentials_gosimulate", analyse)
        self.assertIn("type=bind,source=" + str(self.root / "project") + ",target=/project,readonly", evaluate)
        self.assertNotIn("NuGetPackageSourceCredentials_gosimulate", evaluate)
        self.assertNotIn("--package-curations-file", evaluate)
        self.assertTrue((self.root / "results" / "evaluation-result.json").is_file())

    def test_scans_using_restored_packages_and_evaluates_the_findings(self) -> None:
        result = self.run_compliance(violations=[], scan=True)
        self.assertEqual(0, result.returncode, result.stderr)

        analyse, scan, evaluate = self.docker_commands()
        cache_mount = f"type=bind,source={self.root / 'nuget-http-cache'},target=/nuget-http-cache"
        self.assertIn(cache_mount, analyse)
        self.assertIn("NUGET_HTTP_CACHE_PATH=/nuget-http-cache", analyse)
        self.assertIn(f"{cache_mount},readonly", scan)
        self.assertEqual("none", scan[scan.index("--network") + 1])
        self.assertIn(f"type=bind,source={self.root / 'scan-home'},target=/home/ort", scan)
        self.assertNotIn("NuGetPackageSourceCredentials_gosimulate", scan)
        self.assertIn("/scan-results/scan-result.json", evaluate)
        self.assertIn("| NuGet::Example:1.0.0 | Apache-2.0 |", self.summary())
        self.assertTrue((self.root / "results" / "scan-result.json").is_file())

    def test_scan_failure_skips_evaluation_and_keeps_the_original_analysis(self) -> None:
        result = self.run_compliance(scan=True, scan_status=7)
        self.assertEqual(7, result.returncode, result.stderr)
        self.assertEqual(2, len(self.docker_commands()))
        self.assertIn("NuGet licence scan failed.", self.summary())
        self.assertTrue((self.root / "results" / "analyzer-result.json").is_file())

    def test_policy_failure_keeps_results_and_writes_the_finding(self) -> None:
        result = self.run_compliance(
            evaluation_status=2,
            violations=[{
                "pkg": "NuGet::Example:1.0.0",
                "license": "MIT | Apache-2.0",
                "message": "Review <this>\r\nlicence.",
            }],
            curations=".ort/custom-curations.yml",
        )
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn(
            "| NuGet::Example:1.0.0 | MIT &#124; Apache-2.0 | Review &lt;this&gt; licence. |",
            self.summary(),
        )
        _, evaluate = self.docker_commands()
        self.assertEqual(
            [
                "--package-curations-file", "/project/.ort/custom-curations.yml",
                "--rules-file", "/project/.ort/fixture.rules.kts",
            ],
            evaluate[-4:],
        )

    def test_evaluator_success_without_report_fails(self) -> None:
        result = self.run_compliance(evaluation_status=0)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("ORT did not produce an evaluation result.", self.summary())

    def test_symlinked_report_is_not_read_or_published(self) -> None:
        sentinel = self.root / "sentinel"
        sentinel.write_text('{"evaluator":{"violations":[]}}')
        result = self.run_compliance(symlink_report=True)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "results" / "evaluation-result.json").exists())
        self.assertIn("ORT did not produce an evaluation result.", self.summary())
        self.assertEqual('{"evaluator":{"violations":[]}}', sentinel.read_text())

    def test_directory_report_preserves_evaluator_failure_and_summary(self) -> None:
        result = self.run_compliance(evaluation_status=9, directory_report=True)
        self.assertEqual(9, result.returncode, result.stderr)
        self.assertFalse((self.root / "results" / "evaluation-result.json").exists())
        self.assertIn("ORT did not produce an evaluation result.", self.summary())

    def test_only_regular_reports_are_published(self) -> None:
        sentinel = self.root / "sentinel"
        sentinel.write_text("unchanged")
        result = self.run_compliance(violations=[])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({"analyzer-result.json", "evaluation-result.json"},
                         {item.name for item in (self.root / "results").iterdir()})
        self.assertEqual("unchanged", sentinel.read_text())

    def test_evaluator_failure_without_a_result_keeps_its_exit_code(self) -> None:
        result = self.run_compliance(evaluation_status=9)
        self.assertEqual(9, result.returncode, result.stderr)
        self.assertIn("ORT did not produce an evaluation result.", self.summary())

    def test_evaluator_failure_with_no_findings_points_to_the_job_log(self) -> None:
        result = self.run_compliance(evaluation_status=9, violations=[])
        self.assertEqual(9, result.returncode, result.stderr)
        self.assertIn("ORT evaluation failed without a policy violation. Check the job log.", self.summary())

    def test_analysis_failure_skips_evaluation_and_writes_failure_summary(self) -> None:
        result = self.run_compliance(analysis_status=8)
        self.assertEqual(8, result.returncode, result.stderr)
        (analyse,) = self.docker_commands()
        self.assertIn("analyze", analyse)
        self.assertIn("ORT analysis failed. Check the job log.", self.summary())


if __name__ == "__main__":
    unittest.main()
