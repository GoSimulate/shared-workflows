# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import os
import re
import subprocess
import sys
from pathlib import Path


def main() -> int:
    source = os.environ["ECR_SOURCE_IMAGE"]
    repository = f"{os.environ['ECR_REGISTRY']}/{os.environ['ECR_REPOSITORY']}"
    tagged_image = f"{repository}:{os.environ['ECR_TAG']}"
    tagged = subprocess.run(["docker", "tag", "--", source, tagged_image], check=False)
    if tagged.returncode:
        return tagged.returncode
    pushed = subprocess.run(
        ["docker", "push", tagged_image], stdout=subprocess.PIPE, text=True, check=False,
    )
    print(pushed.stdout, end="")
    if pushed.returncode:
        return pushed.returncode
    match = re.search(
        rf"^{re.escape(os.environ['ECR_TAG'])}: digest: (sha256:[0-9a-f]{{64}}) size: [0-9]+$",
        pushed.stdout, re.MULTILINE,
    )
    if match is None:
        print("Docker did not return a valid image digest.", file=sys.stderr)
        return 1

    digest = match.group(1)
    image = f"{repository}@{digest}"
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
        outputs.write(f"digest={digest}\nimage={image}\n")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(f"Published `{tagged_image}` as `{image}`.\n")
    print(f"Published {image}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
