# Shared actions

Composite GitHub Actions for GoSimulate CI and CD. Call an action with
`GoSimulate/shared-workflows/actions/<name>@main`.

The calling workflow controls triggers, job permissions, runners, and job
dependencies. NuGet signing requires a Windows runner; the other examples use
Linux runners. Secret scanning requires Docker and runs its scan directly in
Bash. Python actions call `astral-sh/setup-uv` with caching enabled before
running their scripts. Test workflows also enable uv caching. Callers do not
need a separate uv installation step.

## Sign NuGet packages

`actions/sign-nuget` signs `.nupkg` files recursively in the supplied directory
using Azure Artifact Signing. It signs DLLs and other supported files inside
each package before signing the package itself, adds RFC 3161 timestamps, then
runs `dotnet nuget verify --all` on each package. Empty selections, signing
failures, and verification failures fail the action. It changes packages in
place and signs companion `.snupkg` symbol packages without changing their PDBs.

The caller supplies a Windows runner with .NET SDK 10 or later and authenticates
with `azure/login`. The Azure identity needs the **Artifact Signing Certificate
Profile Signer** role on the certificate profile. The action uses Azure CLI
credentials and uses uv/Python to install a pinned version of the .NET Sign CLI
in a temporary directory, sign packages, and verify them. It removes the tool
directory on success or failure.

| Input | Default | Meaning |
| --- | --- | --- |
| `packages-directory` | Required | Directory containing `.nupkg` files, including subdirectories. |
| `endpoint` | Required | Azure Artifact Signing service endpoint. |
| `signing-account-name` | Required | Signing account name. |
| `certificate-profile-name` | Required | Certificate profile name. |

```yaml
permissions:
  contents: read
  id-token: write
jobs:
  sign:
    runs-on: windows-2025
    steps:
      - uses: actions/setup-dotnet@v6.1.0
        with:
          dotnet-version: '10.0.x'
      # Download the packages produced by the build job here.
      - uses: azure/login@v3.1.0
        with:
          client-id: ${{ vars.AZURE_SIGNING_CLIENT_ID }}
          tenant-id: ${{ vars.AZURE_TENANT_ID }}
          subscription-id: ${{ vars.AZURE_SUBSCRIPTION_ID }}
      - uses: GoSimulate/shared-workflows/actions/sign-nuget@main
        with:
          packages-directory: artifacts/packages
          endpoint: https://neu.codesigning.azure.net/
          signing-account-name: gosimulate
          certificate-profile-name: public-trust
```

Publish the resulting files after this action succeeds. NuGet.org certificate
registration is separate from signing; registering a rotating certificate can
require repeated registration for later releases.

The test workflow runs the Azure integration test on `main` pushes and manual
dispatches on `main`. The integration job
uses `AZURE_SIGNING_TEST_CLIENT_ID`, `AZURE_TENANT_ID`, and
`AZURE_SUBSCRIPTION_ID` variables to sign three dummy packages through Azure,
including one without symbols.
It verifies package signatures with `dotnet nuget verify --all`, checks DLL and executable
signatures and timestamps through a small PowerShell call to
`Get-AuthenticodeSignature`, checks that non-DLL
entries are unchanged, verifies signed symbol packages without changing their
PDB payloads, and rejects a tampered copy. The
command variant publishes only to a temporary local feed and checks that a
malformed companion symbol archive makes the shared command fail after the
primary package signs successfully.

## Set up NuGet signing

`actions/sign-nuget-assemblies` accepts the same inputs as `sign-nuget` and
signs only DLLs and executables inside `.nupkg` files. It preserves all other
payloads and leaves companion `.snupkg` files unchanged. Input archives must
not have an existing author signature.

Use this action before publishing to NuGet.org when relying on NuGet.org's
repository signature. It requires the same Windows runner and Azure login,
and does not require registering GoSim's rotating certificate with NuGet.org.
The real Azure integration workflow verifies embedded DLL and executable signatures,
unchanged payloads and symbols, and absence of package author signatures.

`actions/setup-nuget-signing` installs the same signer as `sign-nuget` and
returns a JSON argument list in its `command` output. Pass that output to
PackageCascade's optional `sign-command` input. The action accepts `endpoint`,
`signing-account-name`, and `certificate-profile-name`, and requires a Windows
runner, .NET SDK 10 or later, and an existing `azure/login` session.

The command signs embedded files before the package and timestamps signatures.
Both signing actions also sign and verify each package's companion `.snupkg`.
PackageCascade verifies every signed package before publishing. The installed
tool stays in the runner's temporary directory for the rest of the job.

```yaml
- uses: GoSimulate/shared-workflows/actions/setup-nuget-signing@main
  id: signer
  with:
    endpoint: https://neu.codesigning.azure.net/
    signing-account-name: gosimulate
    certificate-profile-name: public-trust
- uses: GoSimulate/PackageCascade/.github/actions/publish@main
  with:
    result-path: ${{ steps.apply.outputs.result-path }}
    sign-command: ${{ steps.signer.outputs.command }}
    feeds: |
      - source: https://nuget.pkg.github.com/${{ github.repository_owner }}/index.json
        api-key: ${{ github.token }}
```

## Bot comment

`actions/bot-comment` maintains a keyed PR comment using `github.token`. It reads
the PR number from the current event and requires `pull-requests: write`.
The action does not require a checkout.

| Input | Default | Meaning |
| --- | --- | --- |
| `key` | Required | Stable key stored as `<!-- KEY -->` on the comment's first line. |
| `operation` | Required | `upsert` creates or updates the comment. `delete` removes matching comments and succeeds when none exist. |
| `content` | Empty | Comment text for `upsert`. Supply this or `content-path`. |
| `content-path` | Empty | UTF-8 file containing the comment text for `upsert`. |
| `create-if-missing` | `'true'` | Set `'false'` to update an existing comment without creating one. |

Only comments authored by `github-actions[bot]` with the matching first-line
marker are changed. Upsert retains one matching comment and removes duplicates.
If the content already starts with the marker, the action preserves it without
adding another marker.

```yaml
permissions:
  pull-requests: write
steps:
  - uses: GoSimulate/shared-workflows/actions/bot-comment@main
    with:
      key: package-check
      operation: upsert
      content-path: artifacts/package-report.md
```

Use the same key with `operation: delete` to remove the comment. Content is not
required for deletion. Use distinct keys for reports that must coexist, such as
`pulumi-preview:production` and `pulumi-preview:development`.

The caller controls report formatting, stale-head checks, failure reporting,
and recovery behaviour. GitHub API errors fail the action. The `error-status`
output contains the HTTP status for a failed request, and `rate-limited` reports
`'true'` for a rate-limit response. Callers that tolerate permission failures
can use those outputs with `continue-on-error`. The `comment-id` output identifies
the retained comment after a successful upsert.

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

## Conventional commits

`actions/conventional-commits` validates the PR title and every incoming commit
subject. Types must be lowercase: `feat`, `fix`, `perf`, `refactor`, `docs`,
`test`, `build`, `ci`, `style`, `chore`, or `revert`. Scopes are optional,
including ticket IDs such as `fix(GOS-199): correct the calculation`.
Breaking changes can use `!`, as in `feat(core)!: replace the interface`.
Commit bodies and `BREAKING CHANGE:` footers are allowed.

Validation failure fails the action and creates a PR comment listing the
invalid title and each invalid commit's SHA and subject. Further failures
update the same comment. A clean result deletes it. If the complete comment
exceeds 65,536 characters, the comment directs readers to the action log,
which retains all violations.

The action needs `pull-requests: write` permission. It reads PR metadata through
the GitHub API and does not check out or execute PR code. API errors, incomplete
commit lists, and changed PR metadata fail the action. It has no inputs or outputs.

```yaml
on:
  pull_request_target:
    types: [opened, reopened, synchronize, edited]
permissions:
  pull-requests: write
concurrency:
  group: conventional-commits-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  conventional-commits:
    runs-on: ubuntu-latest
    steps:
      - uses: GoSimulate/shared-workflows/actions/conventional-commits@main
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

`actions/licence-compliance` runs ORT analysis, evaluates the caller's licence
policy, writes a job summary, and updates the PR comment. Analysis or evaluation
failure still fails the action after it reports the result.
It requires a checked-out repository and Docker on a Linux runner.

| Input | Default | Meaning |
| --- | --- | --- |
| `ort-image` | Pinned ORT 92.0.0 image in [action.yml](actions/licence-compliance/action.yml) | Docker image used for analysis and evaluation. |
| `rules-file` | `.ort/evaluator.rules.kts` | Policy file relative to the checkout. |
| `package-curations-file` | Empty | Optional curations file relative to the checkout. Pass it explicitly when used. |

The `results-path` output identifies the results directory. It is set before
analysis, so callers can retain partial results after a failure. The directory
includes the licence check's `outcome` file with `success` or `failure`. Analysis
receives `NuGetPackageSourceCredentials_gosimulate` from the environment when
private NuGet packages require it.

Grant the job `pull-requests: write`. On same-repository PRs, failures create a
comment and recovery updates that comment. An initial success stays silent.
Superseded PR heads, fork PRs, and Dependabot PRs do not update comments.
Other events still run the licence check without commenting.

```yaml
permissions:
  contents: read
  pull-requests: write
steps:
  - uses: actions/checkout@v7.0.1
    with:
      persist-credentials: false
  - uses: GoSimulate/shared-workflows/actions/licence-compliance@main
    with:
      package-curations-file: .ort/package-curations.yml
```

## Pulumi preview

`actions/pulumi-preview` previews a prepared Pulumi stack, writes a job summary,
and updates the PR preview comment. The caller installs Pulumi, authenticates
to the backend and cloud providers, and prepares stack configuration.

| Input | Default | Meaning |
| --- | --- | --- |
| `stack` | Required | Non-blank stack name. |
| `working-directory` | `.` | Directory containing the Pulumi project. |
| `refresh` | `'true'` | Refresh resource state before previewing. |
| `suppress-outputs` | `'true'` | Suppress the display of stack outputs. |
| `skip` | `'false'` | Skip preview and delete its previous PR comment. |

Grant the job `pull-requests: write`. Use concurrency keyed by PR and stack,
with `cancel-in-progress: true`, to cancel superseded previews.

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

The action reports failed previews and remains failed. Cancelled runs do not
publish reports. To remove an earlier comment when a path gate excludes the
preview, invoke the action with `skip: 'true'` rather than skipping the action.
This deletes the matching bot comment and writes a skipped job summary.

The `summary-path` output identifies the generated job summary file.
The `digest-path` output identifies captured Pulumi stdout for each preview.
Failed previews can leave it empty; skipped previews do not produce a digest.
Error diagnostics are printed without printing the full state digest.

Reports group changed resources in an expandable tree and show property names
without values. Oversized reports ask the user to run preview manually.
Outside PR events, only the job summary is written. If the PR head has changed
or GitHub denies comment permission, the summary remains available. Rate-limit
errors fail the action after writing the summary. Comments use `github.token`,
independently of provider credentials passed to the preview step.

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

`stack-outputs` contains the stack outputs as JSON after a successful update or when preview finds no changes. Pulumi's normal secret redaction remains enabled. Read individual values with `fromJSON`:

```yaml
- name: Use the deployed endpoint
  env:
    ENDPOINT: ${{ fromJSON(steps.apply.outputs.stack-outputs).endpoint }}
  run: curl --fail "$ENDPOINT/health"
```

Stack-output retrieval or malformed JSON fails the action. `stack-outputs` is not published after a failed refresh, preview, update, or output query. The `applied` output still records whether the update itself completed successfully.

Refresh or preview failure prevents apply. Malformed preview JSON also fails the action. This action does not save or enforce an update plan; apply evaluates the program again. Target selection limits refresh only, not preview or apply.

## Pulumi configuration refresh

`actions/pulumi-config-refresh` restores selected scalar string configuration from the latest recorded stack deployment. It preserves other values in the checkout, including configuration changes proposed by a PR. It does not refresh resource state or deploy resources.

```yaml
- uses: GoSimulate/shared-workflows/actions/pulumi-config-refresh@main
  with:
    stack: production
    working-directory: infra
    keys: |
      compute:orchestratorImageDigest
    optional-keys: |
      compute:workerImageDigest
```

| Input | Default | Description |
| --- | --- | --- |
| `stack` | Required | Pulumi stack name. |
| `working-directory` | `.` | Directory containing the Pulumi project. |
| `keys` | Empty | Newline-separated required configuration keys. Missing keys fail before any local values change. |
| `optional-keys` | Empty | Newline-separated keys to restore when recorded. Missing keys leave checkout values unchanged. |

Supply at least one key across the two lists. Keys must include their namespaces and must be unique. Structured configuration values are rejected. Secret values retain their secret metadata, and multiline values retain trailing newlines. Recorded values are read into a temporary configuration file that is removed after the action. Values are passed to Pulumi through stdin and are not printed in action logs.

The caller installs Pulumi, supplies backend access and any decryption credentials, and sets `RUNNER_TEMP`. Recorded configuration describes the latest Pulumi operation, so the deployment workflow must reconcile configuration after an external rollback.

## Pulumi reconciliation

`actions/pulumi-reconcile` sets supplied configuration values, then refreshes resource state so Pulumi records those values in the backend. It does not run preview or update. The caller decides when reconciliation is appropriate and supplies the values to restore.

```yaml
- uses: GoSimulate/shared-workflows/actions/pulumi-reconcile@main
  with:
    stack: production
    working-directory: infra
    config: |
      compute:orchestratorImageDigest: ${{ steps.production.outputs.digest }}
    refreshMode: targetted
    targets: |
      urn:pulumi:production::project::aws:ecs/service:Service::service
```

| Input | Default | Description |
| --- | --- | --- |
| `stack` | Required | Pulumi stack name. |
| `working-directory` | `.` | Directory containing the Pulumi project. |
| `config` | `{}` | YAML mapping of namespaced keys to string values or objects containing `value` and `secret`. |
| `refreshMode` | `stack` | `stack` refreshes the whole stack; `targetted` refreshes only `targets`. |
| `targets` | Empty | Newline-separated resource URNs. Required for `targetted`; rejected for `stack`. |

Quote numeric and boolean values. A string value is stored as plaintext. To encrypt a value, supply an object:

```yaml
    config: |
      project:token:
        value: ${{ toJSON(secrets.SERVICE_TOKEN) }}
        secret: true
```

The action validates all inputs before invoking Pulumi. Configuration failures prevent refresh; refresh failures fail the action. Configuration changes are not transactional: a later failure can leave earlier local configuration changes in place. Pulumi diagnostics are suppressed because they can contain configuration values. A failed refresh can record operation history or partial state and can require recovery.

The caller provides the Pulumi CLI, language tooling, backend and provider credentials, and deployment concurrency. Target selection limits resource refresh only; all supplied configuration values are recorded.

## Determine if an image needs updating

`actions/determine-if-image-needs-updating` decides whether to reuse an ECR image or build one for the checkout. It compares the image's tracked source inputs with the deployed image's source commit.

### Why deployment needs this comparison

The latest push does not necessarily describe the changes since the last successful deployment:

1. Production runs the image built from commit **A**.
2. Commit **B** changes application code, but its deployment fails. Production still runs A.
3. Commit **C** changes only infrastructure. C's checkout includes B's code.

Comparing B with C finds no application changes. If the workflow then reuses production's image, it deploys infrastructure changes while leaving B's application changes out. This action compares A with C, detects B's changes, and requests a build. The checkout contains the code; the decision to build an image is what matters.

Ordinary change detection still decides whether a workflow job runs. This action decides whether that job needs a new image, relative to what is deployed. It also avoids rebuilding the application for infrastructure-only changes when the deployed image already contains the required source.

### Image decisions

The action checks all full commit-SHA tags attached to the deployed image. If the checkout is an ancestor of a newer deployed commit, the action fails before considering a rerun image. Otherwise, it reuses the deployed digest when an ancestor source commit has no changes in the supplied pathspecs.

If the deployed image cannot be reused, the action looks for an image tagged with the exact checkout commit. This allows a rerun to reuse an image published before an earlier deployment failed. If that image does not exist, the action returns an empty digest and `build-required=true`.

Without a deployed digest, the action checks the exact commit tag or requests a first build. A deployed image with no commit tags, or only tags from unrelated Git history, cannot prove the source is unchanged. The action then checks the exact commit tag or requests a build. A missing Git commit, shallow checkout, malformed ECR response, or AWS error fails the action. Only ECR's `ImageNotFoundException` for the exact commit lookup means no candidate exists. A missing supplied deployed image is an error.

### Usage

The caller provides the AWS CLI, authenticated ECR read access, and a checkout with full history. Images must be tagged with the full Git commit SHA used to build them. The caller also provides an accurate deployed digest, including after a rollback. The action does not discover the deployed image, build or publish images, or deploy resources.

```yaml
- uses: actions/checkout@v7.0.1
  with:
    fetch-depth: 0
    persist-credentials: false
- uses: GoSimulate/shared-workflows/actions/determine-if-image-needs-updating@main
  id: image
  with:
    repository: application
    deployed-digest: ${{ steps.production.outputs.digest }}
    aws-region: eu-west-1
    source-paths: |
      Dockerfile
      src/Application/
      src/Contracts/
      :(glob)src/Directory.Build.*
      global.json
      NuGet.Config
      .dockerignore
- name: Build image
  if: steps.image.outputs.build-required == 'true'
  run: docker build --tag application:${{ github.sha }} .
```

| Input | Default | Description |
| --- | --- | --- |
| `repository` | Required | ECR repository name in the authenticated account. |
| `deployed-digest` | Empty | Deployed `sha256:` digest. Empty before the first deployment. |
| `source-paths` | Required | Newline-separated Git pathspecs for all tracked image build inputs. |
| `commit` | `${{ github.sha }}` | Full Git commit SHA to deploy. |
| `working-directory` | `.` | Checkout directory with full Git history. |
| `aws-region` | Required | AWS region containing the ECR repository. |

`digest` contains the reusable immutable digest, or is empty when `build-required` is `true`. `build-required` is always the string `true` or `false` on success. Failed actions do not report a build decision.

Include the Dockerfile, shared projects, build configuration, dependency manifests, and other tracked inputs in `source-paths`. Reuse assumes that the supplied paths cover the build inputs and that a commit tag identifies the image's source correctly. This comparison cannot detect changes in external inputs such as a mutable base-image tag. Preserve deployment concurrency in the caller so another deployment cannot change the baseline while the decision is being used.

## Identify an ECS deployment from a baseline

Identifies the specific ECS service deployment created for an expected task definition after an update. The returned ARN lets validation, promotion, and rollback target that rollout.

The action polls `list-service-deployments`, excludes the deployment ARNs captured before the update, and describes each new deployment's target service revision. Exactly one deployment with the expected task definition returns its ARN and `active=true`. Multiple matches fail.

At timeout, the action returns an empty ARN and `active=false` only when the expected and baseline task definitions are equal and the latest poll found no new deployments. A changed task definition or an unrelated new deployment makes timeout fail. AWS errors and malformed responses fail immediately. `active` reports whether a deployment was identified, not its ECS status or readiness.

Inputs are explicit values. The action does not read or update caller deployment-state files.

| Input | Required | Default | Meaning |
| --- | --- | --- | --- |
| `cluster` | Yes | | ECS cluster name or ARN. |
| `service` | Yes | | ECS service name or ARN. |
| `aws-region` | Yes | | AWS region containing the service. |
| `task-definition` | Yes | | Full expected task definition ARN. |
| `baseline-deployment-arns` | No | Empty | Newline-separated service deployment ARNs captured before the update. |
| `baseline-task-definition` | Yes | | Full task definition ARN used before the update. |
| `timeout-seconds` | No | `180` | Positive integer polling timeout in seconds. AWS calls can extend the elapsed time. |

| Output | Meaning |
| --- | --- |
| `deployment-arn` | Matching service deployment ARN, or empty when no deployment was created. |
| `active` | String `true` when a deployment was identified, otherwise `false`. |

Requires AWS CLI credentials with `ecs:ListServiceDeployments` and `ecs:DescribeServiceRevisions` access. This action only reads ECS state.

```yaml
- uses: GoSimulate/shared-workflows/actions/identify-ecs-deployment-from-baseline@main
  id: candidate
  with:
    cluster: application
    service: application
    aws-region: eu-west-1
    task-definition: ${{ steps.infrastructure.outputs.task-definition }}
    baseline-deployment-arns: ${{ steps.baseline.outputs.deployment-arns }}
    baseline-task-definition: ${{ steps.baseline.outputs.task-definition }}
```

## Wait for an ECS deployment test pause

Waits for a specific ECS service deployment to pause after shifting test traffic, before the caller validates the green revision and promotes it.

The action polls `describe-service-deployments` for the supplied ARN every ten seconds. It returns `hook-id` only at `POST_TEST_TRAFFIC_SHIFT` with exactly one `PAUSE` hook whose status is `AWAITING_ACTION`.

| Input | Required | Default | Meaning |
| --- | --- | --- | --- |
| `deployment-arn` | Yes | | Full ECS service deployment ARN to wait for. |
| `aws-region` | Yes | | AWS region containing the deployment. |
| `timeout-seconds` | No | `1200` | Positive integer polling timeout in seconds. AWS calls can extend elapsed time, but a response after the deadline cannot succeed. |

| Output | Meaning |
| --- | --- |
| `hook-id` | ID of the single pause hook awaiting action after the test traffic shift. |

The action fails if the deployment reaches `SUCCESSFUL`, `ROLLBACK_SUCCESSFUL`, `ROLLBACK_FAILED`, or `STOPPED` before the pause. Timeout, multiple matching hooks, AWS errors, malformed responses, and responses that do not contain exactly the requested deployment also fail. Failures do not write a hook ID.

The caller provides the AWS CLI and credentials with `ecs:DescribeServiceDeployments` access. The action only reads ECS state. It does not read caller state files, validate the application, or continue the deployment. Keep the active-candidate condition and subsequent validation and promotion in the caller.

```yaml
- uses: GoSimulate/shared-workflows/actions/wait-for-ecs-deployment-test-pause@main
  id: green
  if: steps.candidate.outputs.active == 'true'
  timeout-minutes: 22
  with:
    deployment-arn: ${{ steps.candidate.outputs.deployment-arn }}
    aws-region: eu-west-1
# Validate the green revision before using steps.green.outputs.hook-id to promote it.
```

The tests use a stub AWS CLI and a controlled clock. The hosted smoke invokes the composite action and checks its inputs and public output. These checks do not prove live ECS behaviour or IAM permissions.

## Apply FluentMigrator migrations

Builds a FluentMigrator project and applies its migrations to PostgreSQL with RDS IAM authentication through an SSM relay. This keeps migration preparation, temporary database access, cleanup, and role restoration in one action. The action has no outputs.

The caller supplies a checkout, a .NET SDK with MSBuild property-query support, AWS CLI, NuGet credentials, and a local tool manifest containing `dotnet-fm`. It requires an Ubuntu x64 runner with passwordless `sudo`, `curl`, and outbound HTTPS access. The action installs the Session Manager plugin if it is absent. Give the job `id-token: write` and configure OIDC trust for both supplied roles.

| Input | Contract |
| --- | --- |
| `project` | Migration `.csproj`, or a directory containing exactly one `.csproj`. The action restores the local tool manifest from the caller's working directory, builds this project, and queries MSBuild `TargetPath` for the assembly. |
| `aws-region` | Region for the relay and RDS database. |
| `allowed-account-ids` | Comma-separated account IDs permitted for both roles. |
| `migration-role-arn` | OIDC role with SSM start and terminate session permissions for the relay and document, and `rds-db:connect` for the database user. Assumed for 1,800 seconds. |
| `restore-role-arn` | OIDC role restored with `always()` after preparation or migration failure, including a failed migration role assumption. Assumed for 3,600 seconds. |
| `relay-instance-id` | SSM managed EC2 instance with access to the database. |
| `tunnel-document` | Custom SSM document that fixes the remote database host and port and accepts a `localPortNumber` parameter. The remote destination must match `database-host` and `database-port`. |
| `database-host` | RDS hostname used to sign the IAM token and verify the TLS certificate. |
| `database-port` | Remote port used to sign the token. Default `5432`. |
| `database-name` | Database to migrate. |
| `database-user` | PostgreSQL user enabled for IAM authentication, with migration permissions. |
| `configuration` | .NET build configuration. Default `Release`. |
| `processor` | Default and only supported value `PostgreSQL`. |

The migration phase has a five-minute execution limit. The action chooses a free local port and waits for both a session ID and a listening tunnel. A uniquely marked hosts entry maps the original database hostname to the local tunnel. The connection uses `VerifyFull` and the downloaded AWS RDS CA bundle. Connection values are quoted, the IAM token and connection string are masked, and external tool output is suppressed to prevent FluentMigrator from printing credentials. Errors identify the failing executable and exit code.

Normal completion, failures, and SIGINT or SIGTERM trigger session termination, process cleanup, hosts entry removal, and temporary file removal. Role restoration runs as a separate `always()` step and clears existing credentials before assuming the supplied restore role. Forced runner termination or SIGKILL cannot guarantee cleanup or role restoration. Use an isolated runner because the hosts change is machine-wide. This action supports PostgreSQL RDS IAM over a custom SSM tunnel only.

```yaml
permissions:
  contents: read
  id-token: write

steps:
  # Check out the caller, install its .NET SDK and AWS CLI, and authenticate NuGet first.
  - uses: GoSimulate/shared-workflows/actions/apply-fluent-migrations@main
    with:
      project: src/Database.Migrations
      aws-region: eu-west-1
      allowed-account-ids: '123456789012'
      migration-role-arn: ${{ vars.MIGRATION_ROLE_ARN }}
      restore-role-arn: ${{ vars.DEPLOY_ROLE_ARN }}
      relay-instance-id: ${{ vars.DATABASE_RELAY_INSTANCE_ID }}
      tunnel-document: ${{ vars.DATABASE_TUNNEL_DOCUMENT }}
      database-host: ${{ vars.DATABASE_HOST }}
      database-name: jobs
      database-user: jobs_migrator
```

The tests use stub executables and a controlled local socket. The composite smoke replaces only the external credential action and checks input forwarding, role restoration, failure handling, and cleanup. These tests do not prove OIDC trust, AWS IAM permissions, SSM forwarding, certificate validation against a live database, or migration execution.

## Wait for an ECS deployment to complete

Waits for one ECS service deployment to reach `SUCCESSFUL`, `ROLLBACK_SUCCESSFUL`, `ROLLBACK_FAILED`, or `STOPPED`. Requires Python through `uv`, the AWS CLI, and credentials with `ecs:DescribeServiceDeployments` access.

| Input | Default | Meaning |
| --- | --- | --- |
| `deployment-arn` | Required | Full service deployment ARN. An empty ARN is invalid. |
| `aws-region` | Required | AWS region passed explicitly to every AWS CLI call. |
| `timeout-seconds` | `1800` | Positive integer deadline in seconds, including AWS CLI calls. |
| `successful-statuses` | `SUCCESSFUL` | Non-empty newline-separated list of unique accepted terminal statuses. |

`outcome` contains the observed terminal status. A terminal status outside `successful-statuses` fails the action after writing `outcome`. A caller that needs this output after failure can use `continue-on-error: true` and inspect both `steps.<id>.outcome` and `steps.<id>.outputs.outcome`.

Timeouts, AWS errors, malformed responses, and a response for a different deployment fail without a terminal outcome. The action only describes the supplied deployment. The caller handles conditions for no active deployment or no rollback ARN.

Promotion accepts `SUCCESSFUL` by default:

```yaml
- name: Wait for promotion and bake to complete
  id: promotion
  if: ${{ success() && steps.candidate.outputs.active == 'true' && steps.e2e.outcome == 'success' }}
  uses: GoSimulate/shared-workflows/actions/wait-for-ecs-deployment-to-complete@main
  with:
    deployment-arn: ${{ steps.candidate.outputs.deployment-arn }}
    aws-region: eu-west-1
```

Rollback can accept both successful terminal statuses:

```yaml
- name: Wait for rollback to complete
  id: recovery
  if: ${{ always() && steps.rollback.outcome == 'success' && steps.rollback.outputs.deployment-arn != '' }}
  uses: GoSimulate/shared-workflows/actions/wait-for-ecs-deployment-to-complete@main
  with:
    deployment-arn: ${{ steps.rollback.outputs.deployment-arn }}
    aws-region: eu-west-1
    successful-statuses: |
      SUCCESSFUL
      ROLLBACK_SUCCESSFUL
```

## Request an ECS deployment rollback

Resolves an ECS service deployment and requests rollback. It returns after AWS accepts the request. The separate `wait-for-ecs-deployment-to-complete` action checks the final deployment outcome.

| Input | Required | Default | Contract |
| --- | --- | --- | --- |
| `deployment-arn` | No | Empty | Full known candidate service deployment ARN. Skips discovery when supplied. |
| `cluster` | Yes | | ECS cluster name or ARN. |
| `service` | Yes | | ECS service name or ARN. |
| `aws-region` | Yes | | AWS region containing the service. |
| `baseline-deployment-arns` | No | Empty | Newline-separated service deployment ARNs captured before the update. Empty means that every listed deployment is a candidate. |
| `discovery-timeout-seconds` | No | `180` | Positive integer seconds to poll when `deployment-arn` is empty. |

The `deployment-arn` output contains the resolved target, or an empty string when discovery times out without a new deployment. Discovery reads every page and excludes the baseline. Exactly one new deployment is accepted. Multiple new deployments fail immediately. AWS errors and malformed responses fail the action rather than reporting that no deployment exists. Input ARNs and returned deployments must match the requested region, cluster, and service.

The action writes the resolved ARN before requesting rollback, so a failed mutation retains the identified target. `SUCCESSFUL`, `STOPPED`, `ROLLBACK_SUCCESSFUL`, `ROLLBACK_FAILED`, `ROLLBACK_REQUESTED`, and `ROLLBACK_IN_PROGRESS` return that ARN without a mutation. In particular, the action does not roll back an already successful rollout. Otherwise, it requests `ROLLBACK` for each pause hook awaiting action, or uses `stop-service-deployment --stop-type ROLLBACK` when no such hook exists. A successful step proves that the request was accepted or no request was needed. It does not prove that rollback succeeded.

The caller supplies AWS credentials and an AWS CLI version that supports service deployments and pause hooks. Required permissions are `ecs:DescribeServiceDeployments`, `ecs:ContinueServiceDeployment`, and `ecs:StopServiceDeployment`, plus `ecs:ListServiceDeployments` for discovery. The action uses cached `uv` and standard-library Python.

```yaml
- name: Request deployment rollback
  id: rollback
  uses: GoSimulate/shared-workflows/actions/request-ecs-deployment-rollback@main
  with:
    deployment-arn: ${{ steps.candidate.outputs.deployment-arn }}
    cluster: ${{ env.STACK }}
    service: ${{ env.STACK }}
    aws-region: ${{ env.AWS_REGION }}
    baseline-deployment-arns: ${{ steps.baseline.outputs.deployment-arns }}
    discovery-timeout-seconds: '180'

- name: Wait for the deployment to settle
  if: ${{ always() && steps.rollback.outcome == 'success' && steps.rollback.outputs.deployment-arn != '' }}
  uses: GoSimulate/shared-workflows/actions/wait-for-ecs-deployment-to-complete@main
  with:
    deployment-arn: ${{ steps.rollback.outputs.deployment-arn }}
    aws-region: ${{ env.AWS_REGION }}
    successful-statuses: |
      SUCCESSFUL
      ROLLBACK_SUCCESSFUL
```

## Read an ECS service image

Use `actions/read-ecs-service-image` to read a named container's image from the task definition currently referenced by an ECS service. It returns `task-definition`, `image` and `digest`. It requires existing AWS credentials with `ecs:DescribeServices` and `ecs:DescribeTaskDefinition` permissions.

This action reads the service reference. It does not wait for deployment completion or establish which revision receives production traffic during a deployment. Call it after deployment or recovery has settled when recording the resulting image configuration.

Unlike `pulumi-config-refresh`, which restores configuration recorded in Pulumi, this action reads ECS directly. Pass its digest to `pulumi-reconcile` to save the service's image into configuration and refresh resource state. Missing services or containers, failed AWS calls and images without an immutable SHA-256 digest fail without emitting outputs.

```yaml
- name: Read deployed image
  id: deployed-image
  uses: GoSimulate/shared-workflows/actions/read-ecs-service-image@main
  with:
    cluster: my-cluster
    service: my-service
    container: orchestrator
    aws-region: eu-west-1

- name: Reconcile image configuration and resource state
  uses: GoSimulate/shared-workflows/actions/pulumi-reconcile@main
  with:
    stack: my-stack
    working-directory: infra
    config: |
      compute:orchestratorImageDigest: ${{ steps.deployed-image.outputs.digest }}
```

Run the local tests with `uv run --no-project python -m unittest discover -s actions/read-ecs-service-image/tests -v`. The test workflow also invokes the composite action with a stub AWS CLI and checks all three public outputs.
