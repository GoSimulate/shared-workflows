# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def read_keys(value: str) -> list[str]:
    keys = [line.strip() for line in value.splitlines() if line.strip()]
    if any(":" not in key or not all(key.split(":", 1)) or any(character.isspace() for character in key) for key in keys):
        raise ValueError("Configuration keys must include a namespace and contain no whitespace.")
    return keys


def command(arguments: list[str], value: str | None = None) -> str:
    result = subprocess.run(["pulumi", *arguments], input=value, capture_output=True, text=True, check=False)
    if result.returncode:
        # Pulumi diagnostics can include configuration values, including decrypted secrets.
        print("Pulumi configuration command failed.", file=sys.stderr)
        raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
    return result.stdout


def restore(stack: str, required: list[str], optional: list[str]) -> None:
    common = [f"--stack={stack}", "--non-interactive"]
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="pulumi-config-refresh-") as directory:
        config_file = f"--config-file={Path(directory) / 'recorded.yaml'}"
        command(["config", "refresh", config_file, *common, "--force"])
        try:
            recorded = json.loads(command(["config", config_file, *common, "--json", "--show-secrets", "--open=false"]))
        except json.JSONDecodeError:
            raise ValueError("Recorded configuration must be a JSON object.") from None
        if not isinstance(recorded, dict):
            raise ValueError("Recorded configuration must be a JSON object.")
        selected: list[tuple[str, str, bool]] = []
        for key in required + optional:
            if key not in recorded:
                if key in required:
                    raise ValueError("A required configuration key is missing from the recorded deployment.")
                continue
            entry = recorded[key]
            if (not isinstance(entry, dict) or not isinstance(entry.get("value"), str)
                    or not isinstance(entry.get("secret"), bool) or entry.get("objectValue") is not None):
                raise ValueError("Selected configuration must contain scalar string values and secret metadata.")
            selected.append((key, entry["value"], entry["secret"]))
        for key, value, secret in selected:
            command(["config", "set", *common, "--secret" if secret else "--plaintext", "--raw", "--", key], value)


def main() -> int:
    try:
        stack = os.environ.get("PULUMI_CONFIG_REFRESH_STACK", "")
        required = read_keys(os.environ.get("PULUMI_CONFIG_REFRESH_KEYS", ""))
        optional = read_keys(os.environ.get("PULUMI_CONFIG_REFRESH_OPTIONAL_KEYS", ""))
        keys = required + optional
        if not stack.strip() or not keys or len(keys) != len(set(keys)):
            raise ValueError("Supply a stack and at least one configuration key, without duplicate keys.")
        restore(stack, required, optional)
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else "Could not run Pulumi configuration refresh.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
