# Release workflow operations

The `Coordinated release` workflow (`release.yml`) starts when a coordinator tag
such as `swrlapi-3.0.0` is pushed to `swrlapi-project`. It prepares and tests the
release, then publishes automatically when preparation succeeds.

## Current validation status

Both targets pass full builds and signed-bundle verification. Protégé 6 also
passes the packaged and graphical checks. The Protégé 5 GUI check currently
blocks publication because an edited query’s result tab keeps its previous
answer. The check remains enabled pending a backport decision; see the
[validation record](../ops/runbook.md#dual-target-release-validation-2026-12-01).

## Select and record the sources

Choose `protege-5` (2.x releases, `development` sources) or `protege-6`
(3.x releases, `protege-6` sources). Push the release changes to those repositories.
From your `swrlapi-project` checkout, generate the source manifest directly from
GitHub; no sibling checkouts are required.

The command uses the GitHub CLI (`gh`); sign in with `gh auth login` if needed,
then run:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6
```

Review `release/manifests/3.0.0.json` and commit it in `swrlapi-project` together
with any release-workflow changes. It records full commit SHAs for all five
release repositories and the target’s auxiliary example/integration-test repositories.
Protégé 5 additionally includes `swrlapi-builtin-library-example`.
The coordinator's own revision is identified by its tag. The command uses the
`protege-6` branches by default; `--branch NAME` selects a different branch across
all repositories for that target. Only the recorded commit SHAs are used for the build,
so later branch changes do not alter the release. The helper refuses to
replace an existing manifest with different inputs without an explicit review.

Use repeatable `--ref REPOSITORY=REF` options to select individual commits,
tags, or branches while leaving the other repositories on the default branch:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6 --ref swrlapi=6d3f99c --ref swrltab-plugin=2857998
```

GitHub resolves each reference to a full commit SHA before the manifest is saved.
Selected commits must be available in their corresponding GitHub repositories.

## Local checkouts

To record the currently checked-out commit in each local component and test
repository, use `--local-workspace` with their shared parent directory:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6 --local-workspace ..
```

All repositories required by the target must be present and have clean working trees. Detached
checkouts are supported. You can also use `--ref REPOSITORY=REF` to select a local
commit, tag, or branch in individual repositories. The command verifies each
selected commit against its GitHub repository before saving the manifest, so
you must push those commits first. `--branch` selects GitHub branches and cannot
be combined with `--local-workspace`.

## Tag the release

Create the coordinator tag on the reviewed manifest commit:

```text
git tag -a swrlapi-3.0.0 -m 'SWRL Project 3.0.0'
git push origin swrlapi-3.0.0
```

The tag means release this version from the exact recorded revisions. Preparation
fetches those SHAs, not current branch heads. A missing or invalid manifest,
unavailable commit, or mismatch between tag and version stops the release.

## Automated preparation and publication

The first job aligns the five release versions, renders the selected target’s update
metadata and release readme, and creates local release commits. It runs the full module build
against the matching unmodified host: Protégé 5.6.9 or 6.0.0-alpha-1.
The Protégé 5 build includes the additional built-in library example module.
The Protégé 6 build also enables strict nullness/static analysis, checks the
nullness checker’s positive and negative controls, and exercises contributed
built-ins and tab lifecycle handling. The legacy sources do not have those new
profiles or extension facilities; both targets must pass real SWRL and SQWRL
checks in the packaged plugin and graphical interface. Release-tool tests run
in the separate `Release automation tests` workflow. It builds and verifies a
signed Central bundle without uploading, then runs the packaged-plugin and
graphical checks under Xvfb on the exact plugin JAR in that bundle. The GUI test
uses an isolated copy of the matching host and replaces its bundled SWRLTab.
The candidate records the tested JAR’s hash; sealing and publication reject a
missing result, a different target, or different plugin bytes. Its `swrlapi-release-candidate` artifact
contains the exact signed bundle, public signing key, Git bundles for the five
release commits, and a manifest of source revisions and SHA-256 checksums.
Protégé 5 retains its executable `-jar-with-dependencies.jar`; Protégé 6 uses
`-application.zip`. Both formats require signatures and all four checksums.
Preparation makes no remote Git, GitHub release, or Central changes.

The dependent publication job runs only after successful preparation in a tag
run. It checks workflow provenance, successful preparation, candidate identity,
checksums, signatures, and the five-artifact scope. It creates matching immutable
`release-VERSION` tags in the component repositories, uploads the exact bundle
for Central validation, and publishes it after validation succeeds. Once all
five published POMs are available and match the candidate, it publishes the
plugin JAR and standalone application as GitHub releases. It never rebuilds
the candidate or replaces an existing tag or release asset.

Release commits are published by tag; `master`, `development`, and `protege-6`
are left unchanged. The other target’s feed is preserved. The [workstation branch promotion commands](workstation.md) describe the older policy and must not also be run as
part of this tagged compatibility release. Advance development versions
separately when ready. After publication, update the selected target’s distribution and
register the verified feed from
`https://raw.githubusercontent.com/protegeproject/swrltab-plugin/release-VERSION/update-info/TARGET/update.properties`, replacing `TARGET` with `protege-5` or `protege-6`.

## Verify without publishing

The same workflow can be launched manually on `protege-6` or `development`, with a version whose
manifest is committed. A manual run uses a disposable signing key in the
`swrlapi-verification` environment and performs all preparation, test, signing,
and bundle-verification steps. It has no publishing credentials and skips the
publication job. Its candidate is explicitly marked non-publishable; the
publication helper rejects it even if someone later tries the recovery workflow.
No remote component tags, GitHub releases, or Central deployments are created.

## Repository setup

Keep the workflow and helpers on the coordinator commit that will be tagged.
Install the workflow metadata on the default branch too so GitHub exposes the
manual verification and recovery controls; this does not require promoting the
compatibility component sources to `master`.

| Environment | Allowed refs | Secrets |
| --- | --- | --- |
| `swrlapi-verification` | `protege-6` and `development` branches | None |
| `swrlapi-signing` | `swrlapi-*` tags | `GPG_PRIVATE_KEY`, `GPG_PASSPHRASE` |
| `swrlapi-publishing` | `swrlapi-*` tags and `protege-6` and `development` branches for recovery | `MAVEN_CENTRAL_SWRL_TOKEN_USERNAME`, `MAVEN_CENTRAL_SWRL_TOKEN_PASSWORD`, `PROTEGEPROJECT_BOT_APP_PRIVATE_KEY` |

Use the organization secrets `MAVEN_CENTRAL_SWRL_TOKEN_USERNAME` and
`MAVEN_CENTRAL_SWRL_TOKEN_PASSWORD`, with access enabled for `swrlapi-project`.
These must hold Maven Central Portal token credentials authorized to publish
under **`edu.stanford.swrl`**. Credentials used for other Protégé plugins may
cover a different namespace. The Maven server ID remains `central`.

Use the existing release signing key and a Central Portal token authorized for
`edu.stanford.swrl`. For GitHub publication, the workflow uses the existing
organization bot App ID in `vars.PROTEGEPROJECT_BOT_APP_ID` and private key in
`secrets.PROTEGEPROJECT_BOT_APP_PRIVATE_KEY`. The App must be installed on
`swrlapi-project`, `swrlapi-parent`, `swrlapi`, `swrlapi-drools-engine`,
`swrltab-plugin`, and `swrltab`.

The shared token action requests a short-lived token restricted to those six
repositories with **Contents: write** and **Actions: read**. It is revoked when
the job finishes. Publication and recovery create their own fresh token; no
separate personal access token or `SWRLAPI_RELEASE_TOKEN` secret is needed.
The ordinary `GITHUB_TOKEN` remains read-only and cannot publish across the
sibling repositories.

After a protected `protege-6` push, the release-tool workflow checks the scoped
bot's repository and coordinator-workflow access, plus the availability of the
shared signing and Central credentials. This check reads metadata only; it does
not push refs, create releases, sign artifacts or contact Central. It does not
run on pull requests, and it does not print credential values. A successful
check confirms access and configuration, not a completed publication.
Environment review rules still apply if configured by the repository's release
policy; no extra review step is imposed by the workflow itself.

Candidate artifacts and validation evidence are retained for 30 days. The
workflows never upload private signing keys, tokens, Maven settings, or GnuPG
homes. `Release automation tests` checks the helpers and workflow syntax on
relevant pull requests and pushes.

## Resume an interrupted publication

If preparation failed before creating a candidate, fix the cause and rerun the
failed jobs on the same immutable coordinator tag. Once preparation succeeded,
rerun only the failed publication job so it reuses the existing candidate.
Alternatively, manually run **Resume coordinated publication** on `protege-6` or `development`
with the release version and original coordinator tag run ID. Recovery requires
successful preparation, even when publication made the overall run fail.

A draft plugin release stores candidate identity, upload intent, and the Central
deployment receipt. A saved receipt lets retries finish that deployment without
re-uploading. If the upload response was lost before its ID could be saved, the
workflow stops instead of uploading again. Find the deployment in Central and
supply its ID in the recovery workflow's optional `deployment_id` input. Its
name must match the version and full candidate bundle hash before recovery can
continue. Do not remove the upload-intent asset merely to bypass this guard.

There is no cross-repository Git transaction: failure can leave some tags or
draft releases in place. Resume the same candidate; never move those tags to
different source commits or rebuild that version. Conflicting tags/assets or
Central validation failures need investigation. The publication log prints the
validation errors, and the receipt artifact retains them in
`central-validation.json`. Recovery reads the saved deployment rather than
uploading the bundle again. Publication receipts are also
retained as workflow artifacts for 90 days. If candidate artifacts expire,
preserve the original bundle and source bundles for recovery.
