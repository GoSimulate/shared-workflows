# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile


def boolean_input(name: str) -> str:
    value = os.environ[name]
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value


def log_errors(path: Path) -> None:
    try:
        digest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return
    if not isinstance(digest, dict) or not isinstance(digest.get("diagnostics"), list):
        return
    for diagnostic in digest["diagnostics"]:
        if not isinstance(diagnostic, dict):
            continue
        message = diagnostic.get("message")
        if diagnostic.get("severity") in {"error", "info#err"} and isinstance(message, str):
            for line in message.splitlines():
                # A prefix prevents diagnostic text from becoming a workflow command.
                print(f"Pulumi: {line}", file=sys.stderr)


def main() -> int:
    stack = os.environ["PULUMI_PREVIEW_STACK"]
    refresh = boolean_input("PULUMI_PREVIEW_REFRESH")
    suppress_outputs = boolean_input("PULUMI_PREVIEW_SUPPRESS_OUTPUTS")
    with NamedTemporaryFile(
        dir=os.environ["RUNNER_TEMP"], prefix="pulumi-preview-", suffix=".json", delete=False,
    ) as digest:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
            outputs.write(f"digest-path={digest.name}\n")
        result = subprocess.run([
            "pulumi", "preview", f"--stack={stack}", f"--refresh={refresh}",
            "--json", f"--suppress-outputs={suppress_outputs}", "--non-interactive",
        ], stdout=digest, check=False)

    if result.returncode:
        log_errors(Path(digest.name))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
