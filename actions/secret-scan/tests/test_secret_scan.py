# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "secret_scan.py"


class SecretScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repository = Path(self.temporary.name) / "repository with spaces"
        self.repository.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Secret scan tests")
        self.git("config", "user.email", "scan@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", *arguments], cwd=self.repository, check=True,
            capture_output=True, text=True,
        )

    def commit(self, message: str) -> None:
        self.git("add", "--all")
        self.git("commit", "-m", message)

    def commit_secret(self) -> str:
        # Construct a synthetic token so the test source itself contains no token.
        secret = "ghp_" + hashlib.sha256(b"synthetic test token").hexdigest()[:36]
        (self.repository / "credentials.txt").write_text(f"token={secret}\n")
        self.commit("Add synthetic credential")
        return secret

    def run_scan(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "--script", str(SCRIPT)], cwd=self.repository,
            capture_output=True, text=True, timeout=60,
        )

    def test_clean_git_history_passes(self) -> None:
        (self.repository / "ordinary.txt").write_text("No credentials here.\n")
        self.commit("Add ordinary file")
        result = self.run_scan()
        self.assertEqual(0, result.returncode, result.stderr)

    def test_committed_secret_fails_without_exposing_its_value(self) -> None:
        secret = self.commit_secret()
        result = self.run_scan()
        output = result.stdout + result.stderr
        self.assertEqual(1, result.returncode, output)
        self.assertIn("leaks found: 1", output)
        self.assertNotIn(secret, output)

    def test_secret_deleted_from_latest_commit_still_fails(self) -> None:
        secret = self.commit_secret()
        (self.repository / "credentials.txt").unlink()
        self.commit("Remove synthetic credential")
        result = self.run_scan()
        output = result.stdout + result.stderr
        self.assertEqual(1, result.returncode, output)
        self.assertIn("leaks found: 1", output)
        self.assertNotIn(secret, output)


if __name__ == "__main__":
    unittest.main()
