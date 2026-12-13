# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from sign_packages import install_sign_tool, signing_command


def sign_package_assemblies(package: Path, command: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix=".sign-assemblies-", dir=package.parent) as directory:
        temporary = Path(directory)
        staged = temporary / package.name
        with zipfile.ZipFile(package) as original:
            if ".signature.p7s" in original.namelist():
                raise ValueError("Assembly signing requires unsigned input packages.")
            with zipfile.ZipFile(staged, "w") as result:
                result.comment = original.comment
                for index, entry in enumerate(original.infolist()):
                    suffix = Path(entry.filename).suffix.lower()
                    if suffix in {".dll", ".exe"}:
                        assembly = temporary / f"{index}{suffix}"
                        with original.open(entry) as source, assembly.open("wb") as target:
                            shutil.copyfileobj(source, target)
                        subprocess.run([*command, str(assembly)], check=True)
                        with assembly.open("rb") as source, result.open(entry, "w") as target:
                            shutil.copyfileobj(source, target)
                    else:
                        with original.open(entry) as source, result.open(entry, "w") as target:
                            shutil.copyfileobj(source, target)
        staged.replace(package)


def main() -> int:
    try:
        if sys.platform != "win32":
            raise ValueError("Assembly signing requires a Windows runner.")
        directory = os.environ["SIGN_NUGET_DIRECTORY"]
        endpoint, account, profile = (os.environ[name] for name in (
            "SIGN_NUGET_ENDPOINT", "SIGN_NUGET_ACCOUNT", "SIGN_NUGET_PROFILE"))
        if any(not value.strip() for value in (directory, endpoint, account, profile)):
            raise ValueError("Supply the packages directory, endpoint, signing account and certificate profile.")
        packages = sorted(Path(directory).rglob("*.nupkg"))
        if not packages:
            raise ValueError("No .nupkg files found to sign.")
        with tempfile.TemporaryDirectory(prefix="sign-nuget-", dir=os.environ.get("RUNNER_TEMP")) as tool_directory:
            command = signing_command(install_sign_tool(Path(tool_directory)), endpoint, account, profile)
            for package in packages:
                sign_package_assemblies(package.resolve(), command)
    except (ValueError, KeyError, OSError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        print(f"Could not sign package assemblies: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
