# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

from verify_packages import verify_assembly


def main() -> None:
    fixture = Path(os.environ["RUNNER_TEMP"]) / "sign-nuget-fixture"
    before = json.loads((fixture / "before.json").read_text())
    for path, entries in before["payloads"].items():
        verification = subprocess.run(["dotnet", "nuget", "verify", path, "--all"],
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        if verification.returncode == 0 or "NU3004" not in verification.stdout:
            raise AssertionError(f"Expected an archive without an author signature: {verification.stdout}")
        with zipfile.ZipFile(path) as archive:
            if set(archive.namelist()) != set(entries):
                raise AssertionError("Assembly signing changed the package entry set.")
            signed_extensions: set[str] = set()
            for name, original_hash in entries.items():
                content = archive.read(name)
                current_hash = hashlib.sha256(content).hexdigest()
                suffix = Path(name).suffix.lower()
                if suffix in {".dll", ".exe"}:
                    if current_hash == original_hash:
                        raise AssertionError(f"The unsigned assembly was not changed: {name}")
                    verify_assembly(content, suffix)
                    signed_extensions.add(suffix)
                elif current_hash != original_hash:
                    raise AssertionError(f"Assembly signing changed a non-assembly payload: {name}")
            if signed_extensions != {".dll", ".exe"}:
                raise AssertionError("The fixture must contain signed DLLs and an executable.")
    for path, original_hash in before["symbol_hashes"].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != original_hash:
            raise AssertionError(f"Assembly signing changed the symbol archive: {path}")
    print("PASS: timestamped GoSim DLL and executable signatures verify, archives have no author signatures, "
          "and other payloads and symbol archives are unchanged.")


if __name__ == "__main__":
    main()
