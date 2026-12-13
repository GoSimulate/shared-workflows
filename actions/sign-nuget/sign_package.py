import argparse
from pathlib import Path
import subprocess
import sys

from sign_packages import sign_package, signing_command


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign a NuGet package and its companion symbol archive.")
    parser.add_argument("tool", type=Path)
    parser.add_argument("endpoint")
    parser.add_argument("account")
    parser.add_argument("profile")
    parser.add_argument("package", type=Path)
    arguments = parser.parse_args()
    try:
        sign_package(signing_command(arguments.tool, arguments.endpoint, arguments.account, arguments.profile),
                     arguments.package)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Could not sign and verify NuGet package: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
