import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sign_packages


class SignPackagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.first = self.root / "first.NUPKG"
        self.second = self.root / "nested directory" / "second.nupkg"
        self.second.parent.mkdir()
        self.first.write_text("fixture")
        self.second.write_text("fixture")
        (self.root / "first.snupkg").write_text("symbols")
        (self.root / "ignored.zip").write_text("archive")

    def test_signs_and_verifies_every_package_with_timestamps_and_recursive_signing(self) -> None:
        with patch.object(sign_packages.subprocess, "run") as run:
            sign_packages.sign_packages(self.root, "https://signing.example.invalid/", "account", "profile")
        commands = [call.args[0] for call in run.call_args_list]
        signing = [command for command in commands if command[1:3] == ["code", "artifact-signing"]]
        expected = [str(self.first.resolve()), str(self.second.resolve())]
        self.assertEqual(expected, [command[-1] for command in signing])
        self.assertEqual(
            [["dotnet", "nuget", "verify", package, "--all"] for package in expected],
            [command for command in commands if command[1:3] == ["nuget", "verify"]],
        )
        self.assertTrue(all(call.kwargs["check"] for call in run.call_args_list))
        options = [
            "code", "artifact-signing", "--artifact-signing-endpoint", "https://signing.example.invalid/",
            "--artifact-signing-account", "account", "--artifact-signing-certificate-profile", "profile",
            "--azure-credential-type", "azure-cli", "--recurse-containers", "true",
            "--file-digest", "SHA256", "--timestamp-url", "http://timestamp.acs.microsoft.com",
            "--timestamp-digest", "SHA256",
        ]
        self.assertTrue(all(command[1:-1] == options for command in signing))
        self.assertFalse(Path(signing[0][0]).parent.exists())

    def test_tool_installation_failure_stops_signing_and_cleans_up(self) -> None:
        with patch.object(sign_packages.subprocess, "run",
                          side_effect=subprocess.CalledProcessError(1, "dotnet")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                sign_packages.sign_packages(self.root, "https://signing.example.invalid/", "account", "profile")
        self.assertEqual(1, run.call_count)
        command = run.call_args.args[0]
        self.assertFalse(Path(command[command.index("--tool-path") + 1]).exists())

    def test_signing_failure_stops_before_verification_or_further_signing(self) -> None:
        with patch.object(sign_packages.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0), subprocess.CalledProcessError(1, "sign"),
        ]) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                sign_packages.sign_packages(self.root, "https://signing.example.invalid/", "account", "profile")
        self.assertEqual(2, run.call_count)
        self.assertFalse(Path(run.call_args.args[0][0]).parent.exists())

    def test_verification_failure_stops_further_signing(self) -> None:
        with patch.object(sign_packages.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 0),
            subprocess.CalledProcessError(1, "dotnet"),
        ]) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                sign_packages.sign_packages(self.root, "https://signing.example.invalid/", "account", "profile")
        self.assertEqual(3, run.call_count)
        command = run.call_args_list[0].args[0]
        self.assertFalse(Path(command[command.index("--tool-path") + 1]).exists())

    def test_empty_selection_fails_without_installing_tools(self) -> None:
        self.first.unlink()
        self.second.unlink()
        with patch.object(sign_packages.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "No .nupkg files"):
                sign_packages.sign_packages(self.root, "https://signing.example.invalid/", "account", "profile")
        run.assert_not_called()

    def test_invalid_directory_or_configuration_fails_without_installing_tools(self) -> None:
        cases = [(self.first, "endpoint", "account", "profile"),
                 (self.root / "missing", "endpoint", "account", "profile"),
                 (self.root, " ", "account", "profile"),
                 (self.root, "endpoint", " ", "profile"),
                 (self.root, "endpoint", "account", " ")]
        for arguments in cases:
            with self.subTest(arguments=arguments), patch.object(sign_packages.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    sign_packages.sign_packages(*arguments)
                run.assert_not_called()

    def test_cli_reports_a_failure_when_signing_fails(self) -> None:
        environment = {"SIGN_NUGET_DIRECTORY": str(self.root), "SIGN_NUGET_ENDPOINT": "endpoint",
                       "SIGN_NUGET_ACCOUNT": "account", "SIGN_NUGET_PROFILE": "profile"}
        with patch.dict(os.environ, environment), patch.object(sign_packages.sys, "platform", "win32"), \
                patch.object(sign_packages, "sign_packages", side_effect=subprocess.CalledProcessError(1, "sign")):
            self.assertEqual(1, sign_packages.main())


if __name__ == "__main__":
    unittest.main()
