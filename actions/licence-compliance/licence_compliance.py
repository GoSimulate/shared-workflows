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


def docker_command(project: Path, results: Path, *, analyse: bool) -> list[str]:
    project_mount = f"type=bind,source={project},target=/project"
    environment = ["--env", "NuGetPackageSourceCredentials_gosimulate"] if analyse else []
    return [
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
        *environment,
        "--mount", project_mount if analyse else f"{project_mount},readonly",
        "--mount", f"type=bind,source={results},target=/results",
        "--mount", f"type=bind,source={results.parent / 'home'},target=/home/ort",
        os.environ["ORT_IMAGE"], "--warn",
    ]


def cell(value: str) -> str:
    return html.escape(" ".join(value.splitlines())).replace("|", "&#124;")


def write_summary(results: Path, evaluation_status: int) -> None:
    analysis = json.loads((results / "analyzer-result.json").read_text())
    evaluation = results / "evaluation-result.json"
    packages = analysis["analyzer"]["result"]["packages"]
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        summary.write(f"## ORT licence review\n\n{len(packages)} packages analysed.\n\n")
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


def publish_results(working: Path, published: Path) -> None:
    for name in ("analyzer-result.json", "evaluation-result.json"):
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

    analysis = subprocess.run([
        *docker_command(project, results, analyse=True),
        "analyze", "-i", "/project", "-o", "/results", "-f", "JSON",
    ])
    if analysis.returncode:
        publish_results(results, published)
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            summary.write("## ORT licence review\n\nORT analysis failed. Check the job log.\n")
        return analysis.returncode

    curations = os.environ["ORT_PACKAGE_CURATIONS_FILE"]
    evaluation = subprocess.run([
        *docker_command(project, results, analyse=False),
        "evaluate", "-i", "/results/analyzer-result.json", "-o", "/results", "-f", "JSON",
        *(["--package-curations-file", f"/project/{curations}"] if curations else []),
        "--rules-file", f"/project/{os.environ['ORT_RULES_FILE']}",
    ])
    publish_results(results, published)
    write_summary(published, evaluation.returncode)
    return evaluation.returncode or (0 if (published / "evaluation-result.json").is_file() else 1)


if __name__ == "__main__":
    raise SystemExit(main())
