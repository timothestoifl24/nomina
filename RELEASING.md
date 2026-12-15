# Releasing nomina

Maintainers only. A release is one tag push; the
[release workflow](.github/workflows/release.yml) does the rest. This page
covers what to do before and after that push.

Versions follow [semantic versioning](https://semver.org/spec/v2.0.0.html)
(`vMAJOR.MINOR.PATCH`, optionally with a prerelease suffix such as
`v1.1.0-rc1`). Branches are described in [CONTRIBUTING.md](CONTRIBUTING.md):
work lands on `develop`, and `main` only ever receives releases.

## Regular release

1. **Prepare on `develop`.** Branch `docs/release-X.Y.Z` from `develop` and, in
   [CHANGELOG.md](CHANGELOG.md), rename `## [Unreleased]` to
   `## [X.Y.Z] — YYYY-MM-DD` and add a fresh empty `## [Unreleased]` above it.
   Write the hand-written summary: it leads the GitHub release. If the release
   needs upgrade steps, update `docs/upgrading.md` too. Open a pull request
   into `develop` and merge it.
2. **Open a pull request from `develop` into `main`.** CI rejects any other
   source branch. Wait for the three gate jobs (Unit tests, Shell scripts,
   End-to-end) to pass, then merge. Use a merge commit, not a squash, so
   `develop` and `main` stay related.
3. **Tag the merge commit on `main`.**

   ```bash
   git checkout main && git pull
   git tag -a vX.Y.Z -m 'vX.Y.Z'
   git push origin vX.Y.Z
   ```

4. **Watch the workflow** (Actions → Release). Then check the
   [release page](https://github.com/timothestoifl24/nomina/releases) and that
   the image tags exist on Docker Hub. A final release also appears under the
   repository's **Deployments** as `production`; every push to `develop` updates
   `development` (the `nomina:develop` image), and every pull request image
   (`develop-pr-N`) updates `beta`. Prereleases update none of them.
5. **Sync back.** Merge `main` into `develop` if the two have diverged, so the
   release commit is an ancestor of `develop`.

## What the workflow does

1. **Verify the tag.** It must be `vMAJOR.MINOR.PATCH[-suffix]`, point at a
   commit that is an ancestor of `main`, and that commit's CI gate jobs must
   have finished and not failed. A missing CHANGELOG section only warns; the
   release then carries just the generated notes.
2. **Publish images** for `linux/amd64` and `linux/arm64` to
   `timothestoifl24/nomina` as `X.Y.Z`, `X.Y` and `X`. `latest` moves only for
   non-prerelease tags.
3. **Update the Docker Hub description** from `README.md` (skipped for
   prereleases).
4. **Create the GitHub release.** The CHANGELOG section leads, followed by
   every merged pull request since the previous tag, sorted by label using
   [.github/release.yml](.github/release.yml). Tags containing `-` are marked
   as prereleases.

An unlabelled pull request lands under "Other changes"; label it before
tagging if it belongs elsewhere (`skip-changelog` hides it).

## Prereleases

Tag `vX.Y.Z-rc1` from `main` the same way. It publishes only the exact version
tag: no `latest`, no `X.Y` or `X`, and no Docker Hub description change.

## Hotfixes

1. Branch `hotfix/…` from `main`, fix, and open a pull request into `main`
   (the only other branch allowed to target it besides `develop`).
2. Add a CHANGELOG section for the patch version in the same pull request.
3. After merging, tag `main` as above, incrementing the patch number (for
   example, `v1.0.0` → `v1.0.1`).
4. Merge `main` back into `develop` so the fix is not lost.

## Re-running or repairing a release

- **Workflow failed before publishing** (for example CI was still running):
  once the cause is fixed, run the Release workflow manually
  (Actions → Release → Run workflow) and enter the existing tag.
- **Notes need editing:** edit the GitHub release directly, and separately fix
  the `CHANGELOG.md` section on `develop`. Re-running the workflow reads the
  tagged commit's changelog and overwrites any edits made to the release notes.
- **Wrong tag pushed:** tags are treated as immutable and published images
  cannot be recalled. Don't move a tag. Fix forward with the next patch
  version, and delete the bad GitHub release if it is misleading.
