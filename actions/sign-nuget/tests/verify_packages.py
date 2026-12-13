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
import tempfile
import zipfile


def verify_assembly(content: bytes, suffix: str) -> None:
    with tempfile.TemporaryDirectory(prefix="sign-nuget-assembly-") as directory:
        assembly = Path(directory) / f"fixture{suffix}"
        assembly.write_bytes(content)
        environment = dict(os.environ, SIGN_NUGET_TEST_ASSEMBLY=str(assembly))
        result = subprocess.run([
            "pwsh", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference = 'Stop'; "
            "$signature = Get-AuthenticodeSignature -LiteralPath $env:SIGN_NUGET_TEST_ASSEMBLY; "
            "@{ status = $signature.Status.ToString(); "
            "timestamped = ($null -ne $signature.TimeStamperCertificate); "
            "signer = if ($null -ne $signature.SignerCertificate) { "
            "$signature.SignerCertificate.GetNameInfo('SimpleName', $false) } else { $null } "
            "} | ConvertTo-Json -Compress",
        ], env=environment, text=True, capture_output=True, check=True)
        signature = json.loads(result.stdout)
        expected = {"status": "Valid", "timestamped": True, "signer": "GoSim Limited"}
        if signature != expected:
            raise AssertionError(f"Expected a valid timestamped GoSim assembly signature: {signature}")


def main() -> None:
    fixture = Path(os.environ["RUNNER_TEMP"]) / "sign-nuget-fixture"
    before = json.loads((fixture / "before.json").read_text(encoding="utf-8"))
    if len(before["payloads"]) != 3:
        raise AssertionError("Expected three package fixtures, including one without symbols.")

    for path, entries in before["payloads"].items():
        subprocess.run(["dotnet", "nuget", "verify", path, "--all"], check=True)
        with zipfile.ZipFile(path) as archive:
            if set(archive.namelist()) != set(entries) | {".signature.p7s"}:
                raise AssertionError("Signing changed the package entry set beyond adding a signature.")
            signed_extensions: set[str] = set()
            for name, original_hash in entries.items():
                content = archive.read(name)
                current_hash = hashlib.sha256(content).hexdigest()
                suffix = Path(name).suffix.lower()
                if suffix in {".dll", ".exe"}:
                    if current_hash == original_hash:
                        raise AssertionError(f"Signing did not change the unsigned assembly: {name}")
                    verify_assembly(content, suffix)
                    signed_extensions.add(suffix)
                elif current_hash != original_hash:
                    raise AssertionError(f"Signing changed a non-assembly package entry: {name}")
            if signed_extensions != {".dll", ".exe"}:
                raise AssertionError("The package fixture must contain signed DLLs and an executable.")

    if len(before["symbols"]) != 2:
        raise AssertionError("Expected two symbol package fixtures.")
    for path, entries in before["symbols"].items():
        subprocess.run(["dotnet", "nuget", "verify", path, "--all"], check=True)
        with zipfile.ZipFile(path) as archive:
            if set(archive.namelist()) != set(entries) | {".signature.p7s"}:
                raise AssertionError("Signing changed symbol package entries beyond adding a signature.")
            for name, original_hash in entries.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != original_hash:
                    raise AssertionError(f"Signing changed a symbol package payload: {name}")

    tampered = fixture / "tampered.nupkg"
    shutil.copyfile(next(iter(before["payloads"])), tampered)
    with zipfile.ZipFile(tampered, "a") as archive:
        archive.writestr("tampered.txt", "This file was added after signing.")
    verification = subprocess.run(["dotnet", "nuget", "verify", str(tampered), "--all"],
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    print(verification.stdout)
    if verification.returncode == 0 or "NU3008" not in verification.stdout:
        raise AssertionError("Expected tampered-package rejection with NU3008.")
    print("PASS: package, symbol package, DLL, and executable signatures verify, payloads are unchanged, "
          "and tampering is rejected.")


if __name__ == "__main__":
    main()
