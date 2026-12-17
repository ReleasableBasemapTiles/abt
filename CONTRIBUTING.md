# Contributing

This repository keeps [CHANGELOG.md](CHANGELOG.md) in [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) form. [git-cliff](https://git-cliff.org/) regenerates that file on every push to `main`, on every `v*` tag and when a release is published, from **Conventional Commits**.

<!-- The docs site includes the sections between these two markers in
     docs/project/contributing.md, so they exist in one place. Keep links
     inside them absolute: a relative link would break on the site. -->
<!-- --8<-- [start:commit-rules] -->
## Commit and pull request titles

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):

```text
type(scope): short description
```

`type` is one of `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`. `scope` is optional (`init`, `overture`, `schema`, `bundler`, `vundler`, `docs`, `ci`, …).

Examples:

```text
feat(init): add --from export flag for existing mbtiles
fix(overture): raise open-file limit before invoking tippecanoe
docs: add MkDocs documentation site
chore(ci): add git-cliff changelog workflow
```

Breaking changes use a `!` after the type/scope (`feat!: ...`) or a `BREAKING CHANGE:` footer. Those show up in the changelog as **breaking**.

CI rejects pull requests whose title or commits do not match this format (`Lint PR`). Merge commits and `chore(changelog):` commits are ignored.

## Merge with a merge commit

Merge pull requests with **Create a merge commit**; don't squash. Every commit on the branch becomes a changelog line, so each needs a conventional, user-facing subject, and the branch must hold no fixup commits. git-cliff skips the `Merge pull request` line itself and lists the branch's commits.

A squash would fold the branch into one changelog line under the PR title. A pull request that brings commits in from a mirror must not be rebased either: a rebase drops the mirror's commits just as a squash does.

## Changelog updates

Do not edit `CHANGELOG.md` by hand for ordinary work. After merge (or after you push a `v*` tag or publish a release), the Changelog workflow rewrites the file and commits `chore(changelog): update CHANGELOG.md [skip ci]`.

GitHub Releases are still created by hand (`gh release create`). Repo tags like `v2.0.0` become changelog versions. Publishing the release is what reliably starts the workflow for it: the tip of `main` is usually the bot's own `[skip ci]` commit, and GitHub starts no run for a tag pushed onto one.

## Local commit-msg hook (optional)

To reject non-conventional commits before they reach GitHub:

```bash
git config core.hooksPath .githooks
```

That only affects this clone. It does not change your global Git config.
<!-- --8<-- [end:commit-rules] -->

## Standalone mirrors

`abtv2-tools/` and `rbt-schema/` are published to [ReleasableBasemapTiles/abtv2-tools](https://github.com/ReleasableBasemapTiles/abtv2-tools) and [ReleasableBasemapTiles/rbt-schema](https://github.com/ReleasableBasemapTiles/rbt-schema) on every merge to `main`. Make changes here: don't push to those repositories or open pull requests against them. The **Subtree sync** check on each pull request shows what merging would publish.

A pull request that brings commits in from a mirror (`git subtree pull`, or `git merge -s ours`) must be merged with **Create a merge commit**. Squashing or rebasing drops the mirror's commits and stops the sync. See [docs/project/mirrors.md](docs/project/mirrors.md).

## Tests and docs

See [docs/project/contributing.md](docs/project/contributing.md) for how to run the `abtv2-tools` and `vundler-rs` test suites, and [docs/project/testing.md](docs/project/testing.md) for what they cover and what CI enforces.
