# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import html
import json
import os
import subprocess
import shutil
import stat
from pathlib import Path
from typing import TextIO


def docker_mounts(project: Path, results: Path, *, writable_project: bool) -> list[str]:
    project_mount = f"type=bind,source={project},target=/project"
    return [
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
        "--mount", project_mount if writable_project else f"{project_mount},readonly",
        "--mount", f"type=bind,source={results},target=/results",
        "--mount", f"type=bind,source={results.parent / 'home'},target=/home/ort",
    ]


def scan_package_licences(project: Path, results: Path, output: Path, cache_mount: str) -> int:
    script = Path(__file__).with_name("scan_package_licences.py")
    home = output.parent / "scan-home"
    home.mkdir()
    result = subprocess.run([
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
        "--network", "none", "--mount", f"{cache_mount},readonly",
        "--mount", f"type=bind,source={project},target=/project,readonly",
        "--mount", f"type=bind,source={results},target=/analysis,readonly",
        "--mount", f"type=bind,source={output},target=/results",
        "--mount", f"type=bind,source={home},target=/home/ort",
        "--env", "ORT_GOSIM_LICENCE_DEFINITION_SHA256",
        "--mount", f"type=bind,source={script},target=/scan_package_licences.py,readonly",
        "--entrypoint", "python3", os.environ["ORT_IMAGE"], "/scan_package_licences.py",
    ])
    return result.returncode


def cell(value: str) -> str:
    return html.escape(" ".join(value.splitlines())).replace("|", "&#124;")


def write_scan_findings(summary: TextIO, results: Path) -> None:
    scan_result = results / "scan-result.json"
    if not scan_result.is_file():
        return
    scan = json.loads(scan_result.read_text())["scanner"]
    findings = {
        result["provenance"]["source_artifact"]["url"]:
            sorted({finding["license"] for finding in result["summary"].get("licenses", [])})
        for result in scan["scan_results"]
    }
    summary.write("| Package | Detected licence |\n| --- | --- |\n")
    for provenance in scan["provenances"]:
        url = provenance["package_provenance"]["source_artifact"]["url"]
        licences = ", ".join(findings.get(url, [])) or "Unrecognised"
        summary.write(f"| {cell(provenance['id'])} | {cell(licences)} |\n")
    summary.write("\n")


def write_summary(results: Path, evaluation_status: int) -> None:
    analysis = json.loads((results / "analyzer-result.json").read_text())
    evaluation = results / "evaluation-result.json"
    packages = analysis["analyzer"]["result"]["packages"]
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        summary.write(f"## ORT licence review\n\n{len(packages)} packages analysed.\n\n")
        write_scan_findings(summary, results)
        if not evaluation.exists():
            summary.write("ORT did not produce an evaluation result. Check the job log.\n")
            return

        violations = json.loads(evaluation.read_text())["evaluator"]["violations"]
        if not violations:
            if evaluation_status:
                summary.write("ORT evaluation failed without a policy violation. Check the job log.\n")
            else:
                summary.write("ORT reported no policy violations.\n")
            return

        summary.write("| Package | Licence | Finding |\n| --- | --- | --- |\n")
        for violation in violations:
            package = violation["pkg"]
            licence = violation.get("license") or "Unknown"
            message = violation["message"]
            summary.write(f"| {cell(package)} | {cell(licence)} | {cell(message)} |\n")


def publish_results(working: Path, published: Path, *names: str) -> None:
    for name in names:
        try:
            descriptor = os.open(working / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            continue
        with os.fdopen(descriptor, "rb") as source:
            with (published / name).open("xb") as target:
                shutil.copyfileobj(source, target)


def main() -> int:
    published = Path(os.environ["ORT_RESULTS_PATH"])
    results = published.parent / "ort-results"
    results.mkdir()
    project = published.parent / "project"
    subprocess.run(["cp", "-a", f"{os.environ['GITHUB_WORKSPACE']}/.", str(project)], check=True)

    scan_enabled = os.environ.get("ORT_SCAN_PACKAGE_LICENCES") == "true"
    cache = results.parent / "nuget-http-cache"
    cache_mount = f"type=bind,source={cache},target=/nuget-http-cache"
    if scan_enabled:
        cache.mkdir()

    analysis = subprocess.run([
        *docker_mounts(project, results, writable_project=True),
        "--env", "NuGetPackageSourceCredentials_gosimulate",
        *(["--mount", cache_mount, "--env", "NUGET_HTTP_CACHE_PATH=/nuget-http-cache"] if scan_enabled else []),
        os.environ["ORT_IMAGE"], "--warn",
        "analyze", "-i", "/project", "-o", "/results", "-f", "JSON",
    ])
    if analysis.returncode:
        publish_results(results, published, "analyzer-result.json")
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            summary.write("## ORT licence review\n\nORT analysis failed. Check the job log.\n")
        return analysis.returncode

    scan_mount: list[str] = []
    ort_input = "/results/analyzer-result.json"
    if scan_enabled:
        scan_output = results.parent / "scan-results"
        scan_output.mkdir()
        status = scan_package_licences(project, results, scan_output, cache_mount)
        if status:
            publish_results(results, published, "analyzer-result.json")
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
                summary.write("## ORT licence review\n\nNuGet licence scan failed. Check the job log.\n")
            return status

        if (scan_output / "scan-result.json").is_file():
            publish_results(scan_output, published, "scan-result.json")
            scan_mount = ["--mount", f"type=bind,source={scan_output},target=/scan-results,readonly"]
            ort_input = "/scan-results/scan-result.json"

    curations = os.environ["ORT_PACKAGE_CURATIONS_FILE"]
    evaluation = subprocess.run([
        *docker_mounts(project, results, writable_project=False),
        *scan_mount, os.environ["ORT_IMAGE"], "--warn",
        "evaluate", "-i", ort_input, "-o", "/results", "-f", "JSON",
        *(["--package-curations-file", f"/project/{curations}"] if curations else []),
        "--rules-file", f"/project/{os.environ['ORT_RULES_FILE']}",
    ])
    publish_results(results, published, "analyzer-result.json", "evaluation-result.json")
    write_summary(published, evaluation.returncode)
    return evaluation.returncode or (0 if (published / "evaluation-result.json").is_file() else 1)


if __name__ == "__main__":
    raise SystemExit(main())
