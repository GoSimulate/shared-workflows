# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import os
from pathlib import Path
import subprocess
import sys
import tempfile

SIGN_VERSION = "0.9.1-beta.26608.1"


def sign_package(command: list[str], package: Path) -> None:
    archives = [package]
    symbols = package.with_suffix(".snupkg")
    if package.suffix.lower() == ".nupkg" and symbols.is_file():
        archives.append(symbols)
    for archive in archives:
        subprocess.run([*command, str(archive)], check=True)
        subprocess.run(["dotnet", "nuget", "verify", str(archive), "--all"], check=True)


def install_sign_tool(directory: Path) -> Path:
    subprocess.run([
        "dotnet", "tool", "install", "sign", "--version", SIGN_VERSION,
        "--tool-path", str(directory), "--allow-roll-forward",
    ], check=True)
    return directory / "sign.exe"


def signing_command(tool: Path, endpoint: str, account: str, profile: str) -> list[str]:
    return [
        str(tool), "code", "artifact-signing",
        "--artifact-signing-endpoint", endpoint,
        "--artifact-signing-account", account,
        "--artifact-signing-certificate-profile", profile,
        "--azure-credential-type", "azure-cli",
        "--recurse-containers", "true",
        "--file-digest", "SHA256",
        "--timestamp-url", "http://timestamp.acs.microsoft.com",
        "--timestamp-digest", "SHA256",
    ]


def sign_packages(directory: Path, endpoint: str, account: str, profile: str) -> None:
    if any(not value.strip() for value in (str(directory), endpoint, account, profile)):
        raise ValueError("Supply the packages directory, endpoint, signing account and certificate profile.")
    if not directory.is_dir():
        raise ValueError("packages-directory must be a directory.")
    packages = sorted(path.resolve() for path in directory.rglob("*")
                      if path.is_file() and path.suffix.lower() == ".nupkg")
    if not packages:
        raise ValueError("No .nupkg files found to sign.")

    with tempfile.TemporaryDirectory(prefix="sign-nuget-", dir=os.environ.get("RUNNER_TEMP")) as tool_directory:
        tool = install_sign_tool(Path(tool_directory))
        command = signing_command(tool, endpoint, account, profile)
        for package in packages:
            sign_package(command, package)


def main() -> int:
    try:
        if sys.platform != "win32":
            raise ValueError("NuGet signing requires a Windows runner.")
        directory = os.environ["SIGN_NUGET_DIRECTORY"]
        if not directory.strip():
            raise ValueError("packages-directory must not be empty.")
        sign_packages(Path(directory), os.environ["SIGN_NUGET_ENDPOINT"],
                      os.environ["SIGN_NUGET_ACCOUNT"], os.environ["SIGN_NUGET_PROFILE"])
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"Could not sign and verify NuGet packages: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
