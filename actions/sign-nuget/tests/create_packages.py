# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile


def main() -> None:
    fixture = Path(os.environ["RUNNER_TEMP"]) / "sign-nuget-fixture"
    project = fixture / "project"
    subprocess.run([
        "dotnet", "new", "classlib", "--name", "SigningFixture", "--framework", "net10.0",
        "--output", str(project), "--no-restore",
    ], check=True)
    for version in ("1.0.0", "1.0.1", "1.0.2"):
        subprocess.run([
            "dotnet", "pack", str(project / "SigningFixture.csproj"), "-c", "Release",
            "-o", str(fixture / "packages" / f"version {version}"), f"-p:Version={version}",
            *(["--include-symbols", "-p:SymbolPackageFormat=snupkg"] if version != "1.0.2" else []),
        ], check=True)

    payloads: dict[str, dict[str, str]] = {}
    for package in sorted((fixture / "packages").rglob("*.nupkg")):
        verification = subprocess.run(["dotnet", "nuget", "verify", str(package), "--all"],
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        if verification.returncode == 0 or "NU3004" not in verification.stdout:
            raise AssertionError(f"Expected unsigned-package rejection with NU3004: {verification.stdout}")
        with zipfile.ZipFile(package) as archive:
            payloads[str(package)] = {
                name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()
            }
    symbols: dict[str, dict[str, str]] = {}
    for package in (fixture / "packages").rglob("*.snupkg"):
        with zipfile.ZipFile(package) as archive:
            symbols[str(package)] = {
                name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()
            }
    symbol_hashes = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in symbols}
    (fixture / "before.json").write_text(
        json.dumps({"payloads": payloads, "symbols": symbols, "symbol_hashes": symbol_hashes}), encoding="utf-8")
    shutil.copyfile(next(iter(payloads)), fixture / "unsigned.nupkg")
    (fixture / "result.json").write_text(json.dumps({"PackagePaths": list(payloads)}), encoding="utf-8")
    (fixture.parent / "sign-nuget-local-feed").mkdir()


if __name__ == "__main__":
    main()
