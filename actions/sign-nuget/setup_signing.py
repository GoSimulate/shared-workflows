# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from sign_packages import install_sign_tool


def main() -> int:
    directory: Path | None = None
    try:
        if sys.platform != "win32":
            raise ValueError("NuGet signing requires a Windows runner.")
        endpoint, account, profile = (os.environ[name] for name in (
            "SIGN_NUGET_ENDPOINT", "SIGN_NUGET_ACCOUNT", "SIGN_NUGET_PROFILE"))
        if any(not value.strip() for value in (endpoint, account, profile)):
            raise ValueError("Supply the signing endpoint, account and certificate profile.")
        directory = Path(tempfile.mkdtemp(prefix="nuget-signer-", dir=os.environ["RUNNER_TEMP"]))
        tool = install_sign_tool(directory)
        command = [sys.executable, str(Path(__file__).with_name("sign_package.py")),
                   str(tool), endpoint, account, profile]
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"command={json.dumps(command)}\n")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        if directory is not None:
            shutil.rmtree(directory)
        print(f"Could not prepare NuGet signing: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
