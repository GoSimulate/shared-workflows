# Shared actions

Composite GitHub Actions for GoSimulate CI and CD. Call an action with
`GoSimulate/shared-workflows/actions/<name>@main`.

The calling workflow controls triggers, job permissions, runners, and job
dependencies. The examples below use Linux runners. Secret scanning requires
Docker. Python actions call `astral-sh/setup-uv` before running their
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

`actions/change-detection` detects changes in named groups of Git paths in
the caller's checkout. Check out the repository with `fetch-depth: 0` before
calling the action so Git can find the PR merge base. Pull requests compare the merge base with the PR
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
      - uses: actions/checkout@v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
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

## Licence compliance

`actions/licence-compliance` runs ORT analysis and evaluates the caller's licence
policy. It writes a job summary and fails when analysis or evaluation fails.
It requires a checked-out repository and Docker on a Linux runner.

| Input | Default | Meaning |
| --- | --- | --- |
| `ort-image` | Pinned ORT 92.0.0 image in [action.yml](actions/licence-compliance/action.yml) | Docker image used for analysis and evaluation. |
| `rules-file` | `.ort/evaluator.rules.kts` | Policy file relative to the checkout. |
| `package-curations-file` | Empty | Optional curations file relative to the checkout. Pass it explicitly when used. |
| `pr-number` | Empty | Optional PR number written to the results for a separate comment workflow. |

The `results-path` output identifies the results directory. It is set before
analysis, so callers can upload partial results after a failure. The directory
includes the licence check's `outcome` file with `success` or `failure`. Analysis
receives `NuGetPackageSourceCredentials_gosimulate` from the environment when
private NuGet packages require it.

Job permissions and steps:

```yaml
permissions:
  contents: read
steps:
  - uses: actions/checkout@v7.0.1
    with:
      persist-credentials: false
  - uses: GoSimulate/shared-workflows/actions/licence-compliance@main
    id: licence
    with:
      package-curations-file: .ort/package-curations.yml
      pr-number: ${{ github.event.pull_request.number }}
  - uses: actions/upload-artifact@v7.0.2
    if: ${{ !cancelled() && steps.licence.outputs.results-path != '' }}
    with:
      name: ort-licence-results
      path: |
        ${{ steps.licence.outputs.results-path }}/pr-number
        ${{ steps.licence.outputs.results-path }}/outcome
        ${{ steps.licence.outputs.results-path }}/evaluation-result.json
```

The comment artifact excludes the full analysis report to keep downloads small.
The caller can retain `analyzer-result.json` in a separate artifact.

## Licence compliance comment

`actions/licence-compliance-comment` posts licence failures on a PR and updates
the existing bot comment when a later run passes. A passing run without an
existing comment stays silent. The action has no outputs and requires
`pull-requests: write`.

| Input | Default | Meaning |
| --- | --- | --- |
| `succeeded` | `'false'` | Whether the licence step passed. Used on `pull_request`. |
| `results-path` | Empty | Local ORT results directory. Used on `pull_request`. |
| `artifact-name` | `ort-licence-results` | Results artifact to download. Used on `workflow_run`. |

For a same-job comment, add `pull-requests: write` to the job above and append
this step. The condition allows failure reporting while excluding PRs whose
tokens cannot write comments:

```yaml
- uses: GoSimulate/shared-workflows/actions/licence-compliance-comment@main
  if: >-
    ${{ !cancelled() &&
        (steps.licence.outcome == 'success' || steps.licence.outcome == 'failure') &&
        github.event_name == 'pull_request' &&
        github.event.pull_request.head.repo.full_name == github.repository &&
        github.event.pull_request.user.login != 'dependabot[bot]' }}
  with:
    succeeded: ${{ steps.licence.outcome == 'success' }}
    results-path: ${{ steps.licence.outputs.results-path }}
```

For fork PRs, the analysis workflow can upload the results as shown above and a
separate `workflow_run` workflow can publish the comment. Set `workflows` to
the analysis workflow's name:

```yaml
name: Licence compliance PR comment
on:
  workflow_run:
    workflows: [Licence compliance]
    types: [completed]
permissions:
  actions: read
  pull-requests: write
jobs:
  comment:
    if: >-
      ${{ github.event.workflow_run.event == 'pull_request' &&
          (github.event.workflow_run.conclusion == 'success' ||
           github.event.workflow_run.conclusion == 'failure') }}
    runs-on: ubuntu-latest
    steps:
      - uses: GoSimulate/shared-workflows/actions/licence-compliance-comment@main
```

The comment action reads the licence check outcome from the artifact. The
artifact must name the PR associated with the run, and the run's commit must
match the PR's current head or merge commit. If GitHub provides no PR
association, the action checks that the run's source repository and branch
match a single open PR with the artifact's PR number. The action reads the
results without checking out or executing the PR's code.

## Pulumi preview

`actions/pulumi-preview` previews a prepared Pulumi stack and captures its JSON
digest. The caller installs Pulumi, authenticates to the backend and cloud
providers, and prepares any stack configuration before calling it.

| Input | Default | Meaning |
| --- | --- | --- |
| `stack` | Required | Non-blank stack name. |
| `working-directory` | `.` | Directory containing the Pulumi project. |
| `refresh` | `'true'` | Refresh resource state before previewing. |
| `suppress-outputs` | `'true'` | Suppress the display of stack outputs. |

The `digest-path` output identifies a separate file capturing Pulumi stdout for
each invocation. Successful previews produce JSON; failed previews may leave
the file empty.
The action validates the stack name before creating the file. It sets the output
before invoking Pulumi and preserves both the output and Pulumi's exit status
on failure. The action prints error diagnostics without printing the full
state digest.

These steps follow the caller's checkout, SDK setup, and authentication steps:

```yaml
- uses: pulumi/actions@v7.0.0
  with:
    pulumi-version: '3.273.0'
- uses: GoSimulate/shared-workflows/actions/pulumi-preview@main
  id: preview
  with:
    stack: production
    working-directory: infra
```

## Pulumi preview comment

`actions/pulumi-preview-comment` writes a job summary and updates the PR's
preview comment. It groups changed resources in an expandable tree, shows
changed property names, and omits property values. It has no outputs.
If the report is too long, it asks the user to run the preview manually.

| Input | Default | Meaning |
| --- | --- | --- |
| `stack` | Required | Stack name used in the heading and comment marker. |
| `outcome` | Required | `success`, `failure`, or `skipped`. |
| `digest-path` | Empty | Preview JSON file. Required for `success`. |

Use a GitHub Actions concurrency group keyed by PR and stack. Set
`cancel-in-progress: true` to cancel superseded runs before they update the
comment.

Grant the job `pull-requests: write`, then append this step to the preview:

```yaml
- uses: GoSimulate/shared-workflows/actions/pulumi-preview-comment@main
  if: ${{ !cancelled() }}
  with:
    stack: production
    outcome: ${{ steps.preview.outcome }}
    digest-path: ${{ steps.preview.outputs.digest-path }}
```

Failure and skipped reports do not require a digest. Outside a PR event, the
action writes only the job summary. If the PR head has changed or GitHub denies
comment permission, the summary remains available. If GitHub rate-limits the
request, the step fails and the summary remains available. Comments use
`github.token`, independently of credentials passed to the preview step.

## ECR publish

`actions/ecr-publish` logs in to private ECR, tags a local Docker image, and
pushes it. The caller builds and tests the image first. The ECR repository
must already exist in the authenticated AWS account.

| Input | Default | Meaning |
| --- | --- | --- |
| `image` | Required | Local Docker image to publish. |
| `repository` | Required | ECR repository name, without the registry hostname. |
| `tag` | `${{ github.sha }}` | Tag for the published image. |
| `aws-region` | Required | AWS region containing the repository. |
| `role-to-assume` | Empty | OIDC role to assume. Empty uses existing AWS credentials. |

The `digest` output is the digest reported by Docker's successful push. The
`image` output is the immutable `registry/repository@sha256:...` reference.
The action also writes the published reference to the job summary.

```yaml
- uses: GoSimulate/shared-workflows/actions/ecr-publish@main
  id: publish
  with:
    image: worker:tested
    repository: motor-worker
    aws-region: eu-west-1
    role-to-assume: arn:aws:iam::123456789012:role/publish-worker
```

When `role-to-assume` is supplied, the caller grants the job `id-token: write`.
When it is empty, the action skips credential configuration. In both cases,
the credentials need permission to log in to ECR and push to the repository.
The runner needs Docker and Bash.

## Pulumi apply

`actions/pulumi-apply` optionally refreshes a prepared stack, previews it, and applies only when the preview contains resource changes. Preview and apply suppress stack outputs. Apply skips its duplicate preview. Both commands disable implicit refresh.

The caller provides checkout, the Pulumi CLI, language tooling, backend access, and provider credentials. Deployment concurrency, approvals, and recovery remain in the calling workflow.

```yaml
- uses: GoSimulate/shared-workflows/actions/pulumi-apply@main
  id: apply
  with:
    stack: production
    working-directory: infra
    refreshMode: stack
```

| Input | Default | Description |
| --- | --- | --- |
| `stack` | Required | Pulumi stack name. |
| `working-directory` | `.` | Directory containing the Pulumi project. |
| `refreshMode` | `none` | `none` skips refresh; `stack` refreshes the whole stack; `targetted` refreshes only `targets`. |
| `targets` | Empty | Newline-separated resource URNs. Required for `targetted`; rejected for other modes. |

For targeted refresh, pass each URN on its own line:

```yaml
    refreshMode: targetted
    targets: |
      urn:pulumi:production::project::aws:ecs/service:Service::service
      urn:pulumi:production::project::aws:appautoscaling/target:Target::capacity
```

The `changes` output records whether preview found changes. The `applied` output is `true` only after a successful update, and `false` when the update is skipped or fails. `digest-path` points to captured preview stdout, which can be empty on failure and can contain resource inputs. Treat it as deployment data rather than publishing it indiscriminately.

Refresh or preview failure prevents apply. Malformed preview JSON also fails the action. This action does not save or enforce an update plan; apply evaluates the program again. Target selection limits refresh only, not preview or apply.
