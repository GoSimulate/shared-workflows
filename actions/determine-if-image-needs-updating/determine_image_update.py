# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from pathlib import Path
import re
import subprocess
import sys


COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def git(arguments: list[str], comparison: bool = False) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["git", *arguments], capture_output=True, text=True, check=False)
    if result.returncode not in ({0, 1} if comparison else {0}):
        print("Git image-source comparison failed.", file=sys.stderr)
        raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
    return result


def describe_image(repository: str, region: str, image_id: str, optional: bool = False) -> tuple[str, list[str]] | None:
    result = subprocess.run([
        "aws", "ecr", "describe-images", f"--repository-name={repository}",
        "--image-ids", image_id, f"--region={region}", "--output=json", "--no-cli-pager",
    ], capture_output=True, text=True, check=False)
    if result.returncode:
        if optional and re.search(r"\(ImageNotFoundException\)", result.stderr):
            return None
        print("ECR image lookup failed.", file=sys.stderr)
        raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ValueError("ECR image lookup returned invalid JSON.") from None
    details = response.get("imageDetails") if isinstance(response, dict) else None
    if not isinstance(details, list) or len(details) != 1 or not isinstance(details[0], dict):
        raise ValueError("ECR image lookup must return exactly one image.")
    image = details[0]
    digest, tags = image.get("imageDigest"), image.get("imageTags", [])
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("ECR image lookup returned an invalid digest.")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise ValueError("ECR image lookup returned invalid image tags.")
    if image_id.startswith("imageDigest=") and digest != image_id.removeprefix("imageDigest="):
        raise ValueError("ECR returned a different digest from the deployed image.")
    if image_id.startswith("imageTag=") and image_id.removeprefix("imageTag=") not in tags:
        raise ValueError("ECR returned an image without the requested commit tag.")
    return digest, tags


def determine(repository: str, region: str, deployed: str, commit: str, paths: list[str]) -> str:
    git(["rev-parse", "--verify", f"{commit}^{{commit}}"])
    if git(["rev-parse", "--is-shallow-repository"]).stdout.strip() != "false":
        raise ValueError("Image comparison requires a checkout with full Git history.")
    reusable = False
    if deployed:
        image = describe_image(repository, region, f"imageDigest={deployed}")
        assert image is not None
        for tag in sorted(set(tag for tag in image[1] if COMMIT.fullmatch(tag))):
            git(["rev-parse", "--verify", f"{tag}^{{commit}}"])
            if git(["merge-base", "--is-ancestor", tag, commit], comparison=True).returncode == 0:
                if git(["diff", "--quiet", "--no-ext-diff", tag, commit, "--", *paths], comparison=True).returncode == 0:
                    reusable = True
            elif git(["merge-base", "--is-ancestor", commit, tag], comparison=True).returncode == 0:
                raise ValueError("Checkout is older than the deployed image.")
        if reusable:
            return deployed
    candidate = describe_image(repository, region, f"imageTag={commit}", optional=True)
    return candidate[0] if candidate else ""


def main() -> int:
    try:
        repository = os.environ.get("IMAGE_UPDATE_REPOSITORY", "")
        region = os.environ.get("IMAGE_UPDATE_AWS_REGION", "")
        deployed = os.environ.get("IMAGE_UPDATE_DEPLOYED_DIGEST", "")
        commit = os.environ.get("IMAGE_UPDATE_COMMIT", "")
        paths = [line.strip() for line in os.environ.get("IMAGE_UPDATE_SOURCE_PATHS", "").splitlines() if line.strip()]
        if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*", repository) or not re.fullmatch(r"[a-z0-9-]+", region):
            raise ValueError("Supply an ECR repository name and AWS region.")
        if not COMMIT.fullmatch(commit) or (deployed and not DIGEST.fullmatch(deployed)) or not paths:
            raise ValueError("Supply a full commit SHA, source pathspecs and an optional sha256 deployed digest.")
        digest = determine(repository, region, deployed, commit, paths)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"digest={digest}\nbuild-required={str(not digest).lower()}\n")
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else "Could not determine whether the image needs updating.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
