# Shared actions

Composite GitHub Actions for GoSimulate CI and CD. Call an action with
`GoSimulate/shared-workflows/actions/<name>@main`.

The calling workflow controls triggers, job permissions, runners, and job
dependencies. The examples below use Linux runners. Secret scanning requires
Docker. Python actions call the shared `ensure-uv` action before running their
scripts. Callers do not need a separate uv installation step.

## Canonical file guard

`actions/canonical-file-guard` rejects pull request changes to files marked
`gosim-canonical` in the base checkout's Git attributes. It creates or updates a
PR comment listing those files, and removes the comment when they are restored.
Canonical file changes belong in `GoSimulate/github-infra`.

The action checks out the repository itself. Run it on `pull_request_target`
so it reads the base repository's attributes and can comment on the PR. It has
no inputs or outputs.

```yaml
on: pull_request_target
permissions:
  contents: read
  pull-requests: write
jobs:
  canonical-files:
    runs-on: ubuntu-latest
    steps:
      - uses: GoSimulate/shared-workflows/actions/canonical-file-guard@main
```

## Secret scan

`actions/secret-scan` checks out the repository with full history and scans it
with Gitleaks in Docker. Findings are redacted, and a scan failure fails the
action. It has no inputs or outputs.

Job permissions and steps:

```yaml
permissions:
  contents: read
steps:
  - uses: GoSimulate/shared-workflows/actions/secret-scan@main
```

## Change detection

`actions/change-detection` checks out the repository and detects changes in
named groups of Git paths. Pull requests compare the merge base with the PR
head. Pushes compare the before and after commits. Manual runs select every
group. Other event types fail.

The action uses the workflow token to fetch any missing comparison commit.
The job needs `contents: read` permission. If the repository cannot provide a
commit, the action fails and reports its SHA.

| Input | Required | Meaning |
| --- | --- | --- |
| `groups` | Yes | YAML mapping of unique group names to non-empty lists of Git pathspecs. |

The `changes` output is a JSON object such as
`{"application":true,"infrastructure":false}`. Patterns use Git pathspec
semantics, including exclusions such as `:(exclude)src/generated/**`.

This example exposes the result to later jobs:

```yaml
on: [pull_request, push, workflow_dispatch]
permissions:
  contents: read
jobs:
  select:
    runs-on: ubuntu-latest
    outputs:
      changes: ${{ steps.changes.outputs.changes }}
    steps:
      - uses: GoSimulate/shared-workflows/actions/change-detection@main
        id: changes
        with:
          groups: |
            application:
              - src/**
              - global.json
            infrastructure:
              - infra/**
  application:
    needs: select
    if: fromJSON(needs.select.outputs.changes).application
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7.0.1
      - run: echo 'Application changes selected'
```

## Ensure uv

`actions/ensure-uv` checks whether `uv` is on `PATH`. If it is absent, the
action installs it with `astral-sh/setup-uv`. An existing installation is left
unchanged, including its version. It has no inputs or outputs and does not
require a repository checkout.

```yaml
steps:
  - uses: GoSimulate/shared-workflows/actions/ensure-uv@main
  - run: uv --version
```
