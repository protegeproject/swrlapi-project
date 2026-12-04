# SWRL Project releases

**Overview:** This guide explains how to release the SWRL Project for Protégé 5
or Protégé 6. Each release targets one of these versions of Protégé, with the
corresponding component code and OWL API version. A release brings together the
parent build settings, SWRL API,
Drools engine, Protégé plugin, and standalone application under one version.
Each of these components lives in a separate GitHub repository; `swrlapi-project`
coordinates their release. You select the Git commit to release from each
repository—usually the latest commit on the branch for your Protégé target.
A GitHub Actions workflow then builds those commits and handles testing,
signing, and publication to Maven Central and GitHub.

You record these selected commits in a **release manifest**: a small JSON file
that also identifies the release version and Protégé target. The workflow builds
the recorded commits, even if new commits are subsequently added to the branches.
After reviewing and committing the manifest, you create and push a Git release
tag to start the workflow. The steps below walk through this process.

To prepare a release, you need Git, Python 3, the GitHub CLI (`gh`), and a local
checkout of `swrlapi-project`, the umbrella repository that coordinates the
component builds and releases. Run the commands below inside that checkout.
The workflow downloads and builds the other repositories for you.

## Choose the target

First, choose which version of Protégé the release will support and a release
version from the corresponding line below. When generating a manifest from
GitHub, the command uses the listed branch in each component and test repository
unless you select a different commit.

| Target | Release versions | Default component branches | OWL API |
| --- | --- | --- | --- |
| `protege-5` | 2.x, for example `2.1.5` | `development` | 4.5.29 |
| `protege-6` | 3.x, for example `3.0.0` | `protege-6` | 5.5.1 |

Releases for Protégé 5 use 2.x version numbers, and releases for Protégé 6 use
3.x. This keeps the two builds distinct in Maven Central, where they are published
under the same component names. The workflow checks that the component code and
plugin match the Protégé target recorded in the manifest before publishing.

## Create a release

The examples below prepare **3.0.0 for Protégé 6**. Use your chosen version
throughout the commands, filenames, and tags. For Protégé 5, use a 2.x version
and `--target protege-5`.

Before creating the manifest, make sure the changes for this release **have been
committed and pushed to GitHub**, whichever option you use below.

### 1. Generate the manifest

There are **two ways to generate the manifest**. You can ask the command to look
up the component commits directly on GitHub, or have it record the commits
currently checked out in your local copies of the repositories. The GitHub
method is convenient when you only have `swrlapi-project` checked out and want
the latest commits from the component repositories' branches for your target.
Those branches may advance if someone pushes changes before you generate the
manifest, so you should review the commits it records. Once the manifest is
saved, later pushes do not change the commits selected for the release.
The local method lets you target **specific commits** by checking out the commit
you want in each component repository before generating the manifest. It is
useful when you want to release an exact combination of component versions,
such as the commits you have built and tested together on your machine.

| Method | Which commits are recorded? | Which repositories need local checkouts? |
| --- | --- | --- |
| **1. From GitHub** | The latest commit on each repository's branch for your target, or a specific commit you select with `--ref`. | Only `swrlapi-project`. |
| **2. From local checkouts** | The commit currently checked out in each component and test repository, or a different local revision you select with `--ref`. | `swrlapi-project` and all component and test repositories required by your target. |

Use **GitHub** when you want to select revisions already available there without
checking out the components yourself. Use **local checkouts** when you have
already checked out particular revisions—for example, to build and test them
locally—and want the release to use those same commits.

Both methods create the same kind of manifest, recording exact commit SHAs.
The release workflow later downloads those commits from GitHub.

**For both methods, including local checkouts, all changes you want to release
must have been committed and pushed to GitHub before you generate the manifest.**

#### Option 1: Generate the manifest from GitHub

The command looks up each repository's branch for your target and records its
latest commit. For Protégé 6, that branch is `protege-6`. Run this from your
`swrlapi-project` checkout:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6
```

For Protégé 5, generate a manifest using its release version and target instead:

```text
python3 release/automation.py manifest 2.1.5 --target protege-5
```

If you want to release a particular revision of a component, use
`--ref REPOSITORY=REF`. For example, this selects commit `6d3f99c` for `swrlapi`
and uses the target's default branch for the other repositories:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6 --ref swrlapi=6d3f99c
```

You can repeat `--ref` for other repositories and use a commit SHA, tag, or branch
as the reference. The command resolves each reference to an exact commit before
saving the manifest. Choose revisions containing code that supports your target.

#### Option 2: Generate the manifest from local checkouts

The command reads the commit currently checked out in each component and test
repository on your machine. Each checkout must have no uncommitted changes,
**and the selected commits must already be on GitHub**. Arrange the checkouts
alongside `swrlapi-project` in a shared folder:

```text
swrlapi-workspace/
  swrlapi-project/                 # Umbrella build and release scripts
  swrlapi-parent/                  # Shared build settings
  swrlapi/                         # Rule and query API
  swrlapi-drools-engine/           # Rule execution engine
  swrltab-plugin/                  # Protégé plugin
  swrltab/                         # Standalone application
  swrlapi-example/                 # Example code used during validation
  swrlapi-integration-tests/       # Integration tests
  swrlapi-builtin-library-example/ # Also required for Protégé 5
```

The `--local-workspace` option identifies that shared folder. From inside
`swrlapi-project`, use `..` to select its parent folder:

```text
python3 release/automation.py manifest 3.0.0 --target protege-6 --local-workspace ..
```

Replace `..` with another path if your checkouts are elsewhere. The command
checks that each selected commit is available on GitHub before saving the
manifest. To select a different local commit, tag, or branch for a repository,
add `--ref REPOSITORY=REF` as in the GitHub example above.

### 2. Review and commit the manifest

The command saves the manifest in `release/manifests/`, with your chosen version
as the filename. For the Protégé 6 example, this is `release/manifests/3.0.0.json`.
Review the target and recorded commits to check that they identify the code you
intend to release, then commit the manifest in `swrlapi-project`:

```text
git add release/manifests/3.0.0.json
git commit -m 'Prepare SWRL Project 3.0.0 release manifest'
```

### 3. Tag the release and push to GitHub

The tag name includes the release version. For example, the tag `swrlapi-3.0.0`
tells the workflow to build the commits listed in `release/manifests/3.0.0.json`.

When you are ready to publish, you should run the following commands from
`swrlapi-project`, immediately after committing the manifest in the previous
step. They create a tag on that commit and push it to GitHub to start the release:

```text
git tag -a swrlapi-3.0.0 -m 'SWRL Project 3.0.0'
git push origin swrlapi-3.0.0
```

Pushing the tag starts the workflow automatically. Follow **Coordinated release**
in the `swrlapi-project` repository's **Actions** tab. It builds, tests, and signs
the selected code, then publishes only if validation succeeds.

As part of publication, the workflow creates `release-3.0.0` tags in the five
component repositories. These identify the prepared release commits; the
repositories' branches are left unchanged. The plugin release includes update
information for the selected Protégé target and preserves the other target's
update information.

### 4. Update the Protégé distribution and plugin registry

When the release workflow finishes successfully, the new plugin is available
from Maven Central and its GitHub release. You should then make two further
updates so that Protégé users can receive it:

**Include the plugin in future Protégé downloads.** The Protégé distribution
build specifies which version of each plugin to bundle with the application.
You should update the SWRLTab version in that build to the version you have just
released. The next distribution you build will then include the new plugin.

**Make the release available through Protégé's plugin updates.** Protégé uses a
plugin registry to find available plugins and updates. The SWRLTab entry should
point to the new release's `update.properties` file, which gives Protégé the
plugin version and download URL. You should update that entry so users can
discover and download the new release through Protégé.

Both updates should be made for the Protégé version targeted by this release:
Protégé 5 or Protégé 6. The release workflow publishes the plugin but leaves
these distribution and registry changes for you to make afterward. The
[workflow details](workflow.md#automated-preparation-and-publication) show the
URL of the released `update.properties` file to use in the registry.

## Setup and troubleshooting

- If the manifest command needs you to sign in to GitHub, run `gh auth login`.
- For a repository's first automated release, follow the
  [GitHub environment and credential setup](workflow.md#repository-setup).
- To check a release without publishing it, commit its manifest, then manually
  run **Coordinated release** on `protege-6` or `development` from the **Actions**
  tab. Enter the version recorded in the manifest. This run uses a temporary
  signing key and does not publish the release.
- If publication is interrupted, follow the
  [recovery instructions](workflow.md#resume-an-interrupted-publication).
- See [workflow details](workflow.md) for how the automation works, or the
  [workstation procedure](workstation.md) for the older manual process.

**Note on the target conventions:** The default branches follow the existing
repository layout: `development` contains the Protégé 5 / OWL API 4 code, and
`protege-6` contains the Protégé 6 / OWL API 5 port. The release workflow uses
separate 2.x and 3.x version lines for these targets. Martin has confirmed this
approach.
