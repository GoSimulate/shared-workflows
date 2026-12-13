import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import verify_packages


class VerifyDllTests(unittest.TestCase):
    def test_checks_extracted_dll_with_windows_authenticode(self) -> None:
        signature = {"status": "Valid", "timestamped": True, "signer": "GoSim Limited"}
        extracted: list[bytes] = []

        def inspect(command: list[str], *, env: dict[str, str], text: bool,
                    capture_output: bool, check: bool) -> subprocess.CompletedProcess[str]:
            self.assertEqual(["pwsh", "-NoProfile", "-NonInteractive", "-Command"], command[:4])
            self.assertIn("Get-AuthenticodeSignature -LiteralPath $env:SIGN_NUGET_TEST_DLL", command[4])
            self.assertTrue(check)
            extracted.append(Path(env["SIGN_NUGET_TEST_DLL"]).read_bytes())
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(signature))

        with patch.object(verify_packages.subprocess, "run", side_effect=inspect):
            verify_packages.verify_dll(b"DLL fixture")
        self.assertEqual([b"DLL fixture"], extracted)

    def test_rejects_invalid_untimestamped_or_other_publishers_signatures(self) -> None:
        signatures = [
            {"status": "NotSigned", "timestamped": False, "signer": None},
            {"status": "NotTrusted", "timestamped": True, "signer": "GoSim Limited"},
            {"status": "Valid", "timestamped": False, "signer": "GoSim Limited"},
            {"status": "Valid", "timestamped": True, "signer": "Other Publisher"},
        ]
        for signature in signatures:
            result = subprocess.CompletedProcess([], 0, stdout=json.dumps(signature))
            with self.subTest(signature=signature), patch.object(verify_packages.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(AssertionError, "valid timestamped GoSim DLL"):
                    verify_packages.verify_dll(b"DLL fixture")


if __name__ == "__main__":
    unittest.main()
