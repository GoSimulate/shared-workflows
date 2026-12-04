# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.4"]
# ///

import os
import subprocess
import sys

import yaml


class ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
        mapping: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ValueError("Configuration mappings must have unique string keys.")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def read_config(value: str) -> list[tuple[str, str, bool]]:
    try:
        config = yaml.load(value, Loader=ConfigLoader)
    except yaml.YAMLError:
        raise ValueError("Configuration must be a YAML mapping.") from None
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a YAML mapping.")
    entries: list[tuple[str, str, bool]] = []
    for key, entry in config.items():
        if ":" not in key or not all(key.split(":", 1)) or any(character.isspace() for character in key):
            raise ValueError("Configuration keys must include a namespace and contain no whitespace.")
        secret = False
        if isinstance(entry, dict):
            if set(entry) != {"value", "secret"} or not isinstance(entry["secret"], bool):
                raise ValueError("Configuration objects must contain a string value and a boolean secret flag.")
            secret, entry = entry["secret"], entry["value"]
        if not isinstance(entry, str):
            raise ValueError("Configuration values must be strings. Quote numeric and boolean values.")
        entries.append((key, entry, secret))
    return entries


def command(arguments: list[str], value: str | None = None) -> None:
    result = subprocess.run(["pulumi", *arguments], input=value, capture_output=True, text=True, check=False)
    if result.returncode:
        # Provider diagnostics can contain configuration values and workflow commands.
        print("Pulumi reconciliation command failed.", file=sys.stderr)
        raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)


def main() -> int:
    try:
        stack = os.environ.get("PULUMI_RECONCILE_STACK", "")
        mode = os.environ.get("PULUMI_RECONCILE_REFRESH_MODE", "stack")
        targets = [line.strip() for line in os.environ.get("PULUMI_RECONCILE_TARGETS", "").splitlines() if line.strip()]
        entries = read_config(os.environ.get("PULUMI_RECONCILE_CONFIG", "{}"))
        if not stack.strip() or mode not in {"stack", "targetted"}:
            raise ValueError("Supply a stack and refreshMode stack or targetted.")
        if (mode == "targetted") != bool(targets) or any(not target.startswith("urn:pulumi:") for target in targets):
            raise ValueError("Supply resource URN targets only for targetted refresh, with at least one target.")
        common = [f"--stack={stack}", "--non-interactive"]
        for key, value, secret in entries:
            command(["config", "set", *common, "--secret" if secret else "--plaintext", "--raw", "--", key], value)
        command(["refresh", "--yes", *common, *[f"--target={target}" for target in targets]])
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else "Could not run Pulumi reconciliation.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
