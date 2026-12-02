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
from uuid import uuid4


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
                print(f"Pulumi: {line}", file=sys.stderr)


def main() -> int:
    stack = os.environ.get("PULUMI_PREVIEW_STACK", "")
    if not stack.strip():
        print("The Pulumi preview requires a non-blank stack input.", file=sys.stderr)
        return 1
    refresh = boolean_input("PULUMI_PREVIEW_REFRESH")
    suppress_outputs = boolean_input("PULUMI_PREVIEW_SUPPRESS_OUTPUTS")
    with NamedTemporaryFile(
        dir=os.environ["RUNNER_TEMP"], prefix="pulumi-preview-", suffix=".json", delete=False,
    ) as digest:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
            outputs.write(f"digest-path={digest.name}\n")
        # Pulumi's stderr and digest diagnostics can both contain workflow commands.
        token = uuid4().hex
        print(f"::stop-commands::{token}", file=sys.stderr, flush=True)
        try:
            result = subprocess.run([
                "pulumi", "preview", f"--stack={stack}", f"--refresh={refresh}",
                "--json", f"--suppress-outputs={suppress_outputs}", "--non-interactive",
            ], stdout=digest, check=False)
            if result.returncode:
                print(file=sys.stderr)
                log_errors(Path(digest.name))
        finally:
            # Pulumi may leave its last stderr line unterminated.
            print(f"\n::{token}::", file=sys.stderr, flush=True)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
