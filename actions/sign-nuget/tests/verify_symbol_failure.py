# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from pathlib import Path
import shutil
import subprocess


def main() -> None:
    fixture = Path(os.environ["RUNNER_TEMP"]) / "sign-nuget-fixture"
    package = fixture / "failure.nupkg"
    shutil.copyfile(fixture / "unsigned.nupkg", package)
    package.with_suffix(".snupkg").write_bytes(b"Invalid symbol package archive")
    command = json.loads(os.environ["SIGN_NUGET_TEST_COMMAND"])
    result = subprocess.run([*command, str(package)], check=False)
    if result.returncode == 0:
        raise AssertionError("The signing command accepted a malformed companion symbol package.")
    subprocess.run(["dotnet", "nuget", "verify", str(package), "--all"], check=True)
    print("PASS: primary package signing succeeded and malformed companion symbols made the command fail.")


if __name__ == "__main__":
    main()
