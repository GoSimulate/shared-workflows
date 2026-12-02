# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import os
from pathlib import Path
import subprocess


def main() -> int:
    return subprocess.run([
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
        "--volume", f"{Path.cwd()}:/repo:ro", "--workdir", "/repo",
        "ghcr.io/gitleaks/gitleaks:v8.30.1", "git", "--redact", ".",
    ]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
