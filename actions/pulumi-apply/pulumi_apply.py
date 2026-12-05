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


def output(name: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"{name}={value}\n")


def has_changes(digest: object) -> bool:
    if not isinstance(digest, dict) or not isinstance(digest.get("steps"), list):
        raise ValueError("Preview digest must contain a steps list.")
    operations = []
    for step in digest["steps"]:
        if not isinstance(step, dict) or not isinstance(step.get("op"), str) or not step["op"]:
            raise ValueError("Every preview step must contain an operation.")
        operations.append(step["op"])
    return any(operation not in {"same", "read", "refresh"} for operation in operations)


def run(stack: str, mode: str, targets: list[str]) -> int:
    common = [f"--stack={stack}", "--non-interactive"]
    output("applied", "false")
    if mode != "none":
        subprocess.run([
            "pulumi", "refresh", "--yes", *common,
            *[f"--target={target}" for target in targets],
        ], check=True)
    with NamedTemporaryFile(
        dir=os.environ["RUNNER_TEMP"], prefix="pulumi-apply-", suffix=".json", delete=False,
    ) as stream:
        digest_path = Path(stream.name)
        output("digest-path", str(digest_path))
        result = subprocess.run([
            "pulumi", "preview", *common, "--refresh=false", "--json", "--suppress-outputs",
        ], stdout=stream, check=False)
    if result.returncode:
        # Preserve diagnostics without printing the full digest or resource inputs.
        try:
            digest = json.loads(digest_path.read_text(encoding="utf-8"))
            if isinstance(digest, dict) and isinstance(digest.get("diagnostics"), list):
                for diagnostic in digest["diagnostics"]:
                    if isinstance(diagnostic, dict) and isinstance(diagnostic.get("message"), str):
                        print(diagnostic["message"], file=sys.stderr)
        except (ValueError, OSError):
            pass
        return result.returncode
    changes = has_changes(json.loads(digest_path.read_text(encoding="utf-8")))
    output("changes", str(changes).lower())
    if changes:
        subprocess.run([
            "pulumi", "up", *common, "--yes", "--skip-preview", "--refresh=false", "--suppress-outputs",
        ], check=True)
        output("applied", "true")
    else:
        print("No resource changes; skipping apply.")
    result = subprocess.run([
        "pulumi", "stack", "output", *common, "--json",
    ], stdout=subprocess.PIPE, text=True, check=True)
    stack_outputs = json.loads(result.stdout)
    if not isinstance(stack_outputs, dict):
        raise ValueError("Stack outputs must be a JSON object.")
    output("stack-outputs", json.dumps(stack_outputs, separators=(",", ":")))
    return 0


def main() -> int:
    stack = os.environ.get("PULUMI_APPLY_STACK", "")
    mode = os.environ.get("PULUMI_APPLY_REFRESH_MODE", "none")
    targets = [line.strip() for line in os.environ.get("PULUMI_APPLY_TARGETS", "").splitlines() if line.strip()]
    if not stack.strip() or mode not in {"none", "stack", "targetted"}:
        print("Supply a non-blank stack and refreshMode none, stack, or targetted.", file=sys.stderr)
        return 1
    if (mode == "targetted") != bool(targets):
        print("Supply targets only when refreshMode is targetted, with at least one resource URN.", file=sys.stderr)
        return 1
    if any(not target.startswith("urn:pulumi:") for target in targets):
        print("Each target must be a Pulumi resource URN.", file=sys.stderr)
        return 1
    # Provider diagnostics can contain GitHub workflow commands.
    token = uuid4().hex
    print(f"::stop-commands::{token}", flush=True)
    try:
        try:
            status = run(stack, mode, targets)
        except subprocess.CalledProcessError as error:
            status = error.returncode
        except (ValueError, OSError) as error:
            print(str(error), file=sys.stderr)
            status = 1
    finally:
        print(f"\n::{token}::", flush=True)
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    raise SystemExit(main())
