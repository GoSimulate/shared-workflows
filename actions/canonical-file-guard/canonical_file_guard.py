# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "gitpython==3.2.1",
# ]
# ///

import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile

from git import Repo


MARKER = "<!-- gosim-canonical-file-guard -->"
SOURCE = "https://github.com/GoSimulate/github-infra/tree/main/infra/Github.Infrastructure/CanonicalFiles"


def canonical_files(repository: Repo) -> set[str]:
    tracked = repository.git.ls_files("-z")
    with TemporaryFile() as paths:
        paths.write(tracked.encode())
        paths.seek(0)
        attributes = repository.git.check_attr("-z", "--stdin", "gosim-canonical", istream=paths)
    fields = attributes.split("\0")
    return {
        fields[index]
        for index in range(0, len(fields) - 1, 3)
        if fields[index + 2] == "set"
    }


def prepare_comment(paths: list[str]) -> None:
    body = "\n".join([
        MARKER, "### Canonical files changed", "",
        *(f"- `{path}`" for path in paths), "",
        f"These files are managed in [GoSimulate/github-infra]({SOURCE}). Make the corresponding changes there instead.",
    ])
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.environ["RUNNER_TEMP"], suffix=".md", delete=False) as report:
        report.write(body)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"operation={'upsert' if paths else 'delete'}\ncontent-path={report.name}\n")


def main() -> int:
    repository = Repo(os.getcwd())
    canonical = canonical_files(repository)
    repository.git.fetch("--no-tags", "origin", f"refs/pull/{os.environ['PR_NUMBER']}/head")
    if repository.commit("FETCH_HEAD").hexsha != os.environ["HEAD_SHA"]:
        print("::error::The pull request changed while this run started. Rerun the guard for the latest revision.")
        return 1

    changed = repository.git.diff(
        "--name-only", "--no-renames", "-z", f"{os.environ['BASE_SHA']}...FETCH_HEAD", "--",
    )
    paths = [path for path in changed.split("\0") if path in canonical]
    for path in paths:
        escaped = path.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error::Canonical file changed: {escaped}. Make the change in https://github.com/GoSimulate/github-infra instead.")

    prepare_comment(paths)
    return int(bool(paths))


if __name__ == "__main__":
    raise SystemExit(main())
