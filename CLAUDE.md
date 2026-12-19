# CLAUDE.md

Rules and commands for coding agents in this repo. The background isn't loaded with this file.
[CONTEXT.md](CONTEXT.md) explains the vocabulary, how the pieces fit together, and why they're
built this way; [Background: `CONTEXT.md`](#background-contextmd) says which section to read for
which task. The human docs are in `docs/`, published at
<https://ReleasableBasemapTiles.github.io/abt/>.

## What this is

ABT builds the RBT (Releasable Basemap Tiles) vector tileset from OpenStreetMap and a set of
auxiliary open datasets. The pipeline is a fixed sequence of CLI stages, `download` → `import` →
`carto` → `export` → `bundler`. Each reads `-s/--schema-dir` and writes under
`-w/--working-dir`. Three more stages read the bundle: `vundler` (Esri Compact Cache V2),
`pmtiles` (a PMTiles archive), and `publish` (the S3 release layout).

- `abtv2-tools/` is the engine: `abt-tools.py` (a Typer CLI), the `abt/` package, `tests/`, and
  two Rust crates. `vundler-rs/` is `abt-vundler`, which the `vundler` stage runs.
  `tilejoin-rs/` is `abt-tilejoin`, which `bundler --join-tool tilejoin-rs` runs in place of
  `tile-join`; it is experimental and off by default.
- `rbt-schema/` is the content passed as `--schema-dir`: imposm mappings, aux-data configs, the
  `carto_sql/` transforms and their `execution_plan.yml`, per-layer tile configs, and bundle
  metadata. Its only code is the standalone `scripts/overture/`.
- `tests/` at the root holds the checks that need both `abtv2-tools/` and `rbt-schema/`, and the
  tests that run `init.sh`, functions lifted out of `setup_ubuntu.sh`, and the Overture scripts
  against stub tools. It sits outside both mirrors.
- `docs/` is the MkDocs site. The scripts in `docs/_hooks/` regenerate several pages from code and
  schema at build time.
- `init.sh` is the production orchestrator and `setup_ubuntu.sh` is the host bootstrap. See
  [Don't run casually](#dont-run-casually).

## Background: `CONTEXT.md`

<!-- Maintainers: keep CONTEXT.md a link, never an `@CONTEXT.md` import. An import loads the
     whole file into every session; a link costs nothing until a section is read. -->

`CONTEXT.md` is about 600 lines, so don't read it whole for one task. Before you change code,
read the sections this table names for the task. `grep -n '^##' CONTEXT.md` gives their line
numbers. Skip it for a change this file covers by itself, such as a commit message or a typo.

| Before you… | Read in `CONTEXT.md` |
|---|---|
| start a task and don't know which files it touches | [Where to start](CONTEXT.md#where-to-start) |
| use a term you can't define, such as BTIS, aux cache, data version, or workspace | [Glossary](CONTEXT.md#glossary) |
| change an output file, a default projection, or anything about licences | [What the project produces](CONTEXT.md#what-the-project-produces) |
| change what a stage reads, writes, or skips on a rerun | [The pipeline](CONTEXT.md#the-pipeline) and [Working directory layout](CONTEXT.md#working-directory-layout) |
| add a module to `abt/`, or move work between modules | [How `abtv2-tools` is put together](CONTEXT.md#how-abtv2-tools-is-put-together) |
| change worker counts, threading, or how `carto` runs its groups | [Concurrency](CONTEXT.md#concurrency) |
| change what a failed task does to its stage, or debug a failed run | [Failure semantics](CONTEXT.md#failure-semantics) |
| change how anything connects to Postgres, or its roles, schemas, or extensions | [PostgreSQL](CONTEXT.md#postgresql) |
| change anything under `rbt-schema/` | [The schema content model](CONTEXT.md#the-schema-content-model) |
| touch a projection other than EPSG:3857, or the bundle's metadata | [Projections and the override trick](CONTEXT.md#projections-and-the-override-trick) |
| change `init.sh` | [`init.sh`, the production orchestrator](CONTEXT.md#initsh-the-production-orchestrator) |
| change `rbt-schema/scripts/overture/` | [Overture buildings](CONTEXT.md#overture-buildings) |
| change a Rust crate | [vundler-rs](CONTEXT.md#vundler-rs) or [tilejoin-rs](CONTEXT.md#tilejoin-rs) |
| change `setup_ubuntu.sh`, or size a host | [Hosts and sizing](CONTEXT.md#hosts-and-sizing) |
| rework an area that has a design plan, or touch the mirrors, releases, or changelog | [Repository history and process](CONTEXT.md#repository-history-and-process) |
| fix something that looks like an overlooked bug | [Known issues and open decisions](CONTEXT.md#known-issues-and-open-decisions) |

Keep the two files apart, and current:

- **One home for each fact.** A rule, a command, or a warning goes in this file or in a
  [rule file](#rules-for-one-area-clauderules). What something is, how it works, and why it's
  built that way go in `CONTEXT.md`. Link, don't repeat.
- **Correct both in the PR that changes the code.** When your change makes a statement in either
  file wrong, fix it there, and set the "last updated" date at the top of `CONTEXT.md`. Move its
  "reviewed in full" date only after you've checked the whole file against the code.
- **A new `CONTEXT.md` section needs a row in the table above,** or nothing sends a reader to it.

## Rules for one area: `.claude/rules/`

Four areas have a rule file of their own. Claude Code loads each one when you read or edit a file
it covers, so it isn't in context before that. Read the file yourself when you plan work in its
area before opening a file there, or when your tool doesn't load `.claude/rules/`.

| Rule file | Rules for | Loads with |
|---|---|---|
| [schema.md](.claude/rules/schema.md) | Keeping the files in `rbt-schema/` consistent with each other, and the offline schema check | `rbt-schema/`, `docs/_hooks/gen_db_schema.py` |
| [python.md](.claude/rules/python.md) | The shape of a stage, shared flags, run records, comments, and tests | `abtv2-tools/abt/`, `abt-tools.py`, both `tests/` directories |
| [rust.md](.claude/rules/rust.md) | The frozen oracle, building `abt-tilejoin`, the benchmark results, and adding a crate | Both crates, and any `abtv2-tools/*/Cargo.toml` |
| [docs.md](.claude/rules/docs.md) | Generated pages, the build environment, links, nav, and redirects | `docs/`, `mkdocs.yml`, `requirements-docs.txt`, `CONTRIBUTING.md`, and the code and schema that generated pages are built from |

A rule that holds everywhere stays in this file. A rule for one area goes in that area's file.
When you change a file's `paths`, or add a rule file, update this table.

## Commands

The target is Python 3.15, which `abtv2-tools/env.yaml` pins and CI runs. CI tests only 3.15,
and `tests/test_setup_versions.py` fails when the workflows and `env.yaml` name different
versions. None of these commands need Postgres, GDAL, tippecanoe, or network access.

```bash
# Python unit tests, from abtv2-tools/. The package isn't installed: pyproject.toml's
# pythonpath=["."] is what makes `abt` importable, so run pytest from this directory.
cd abtv2-tools
pip install -r requirements-dev.txt     # or: conda env create -f env.yaml && conda activate abtv2
pytest                                  # a few seconds; two tests skip without duckdb (with its
                                        # spatial extension) and ogr2ogr on PATH
pytest tests/test_carto_processing_model.py -k plan

# Cross-component checks (layer names, shard counts, the carto plan, imposm tags) and the
# init.sh, setup_ubuntu.sh and Overture script tests, from the root
pytest tests                            # about half a minute; same requirements-dev.txt

# Shell checks, as CI runs them, from the repo root
shellcheck init.sh setup_ubuntu.sh .github/scripts/subtree-sync.sh
bash init.sh --help                     # safe: prints usage and exits before doing anything

# Rust, from the repo root
cargo test --manifest-path abtv2-tools/vundler-rs/Cargo.toml  # also builds target/debug/abt-vundler
pytest abtv2-tools/vundler-rs/tests/test_golden.py            # Rust vs frozen Python oracle; skips if unbuilt
(cd abtv2-tools/tilejoin-rs && cargo test)                    # from inside the crate, never --manifest-path

# Docs, as CI builds them, from the repo root. The build regenerates committed pages, and CI
# fails a PR if that leaves a diff under docs/.
pip install -r requirements-docs.txt -r abtv2-tools/requirements-dev.txt
mkdocs build --strict
git diff --exit-code -- docs/

# What this branch would publish to each mirror (needs a full, non-shallow clone)
bash .github/scripts/subtree-sync.sh check abtv2-tools origin/main
bash .github/scripts/subtree-sync.sh check rbt-schema origin/main

git config core.hooksPath .githooks     # optional: reject non-conventional commit subjects locally
```

## CI: what it checks and what it doesn't

`docs/project/testing.md` lists each workflow's triggers and steps. What you need to know before
you push:

- **Lint PR** checks that the PR title and every commit are Conventional Commits.
- **Subtree sync** reports what merging would publish to each mirror, and fails if a mirror has
  diverged from abt.
- **Tests** runs the suites under [Commands](#commands) on Python 3.15: both `pytest` suites,
  `cargo test --locked` for each crate, the golden tests, `shellcheck`, and `bash init.sh --help`.
  On a PR it runs only when the PR touches `abtv2-tools/`, `rbt-schema/`, `tests/`, either
  script, or `.github/scripts/`.
- **Docs** runs `mkdocs build --strict`. On a PR it then fails if the build changed anything
  under `docs/`: a generated page whose source the PR edited without committing the regenerated
  page (see `.claude/rules/docs.md`). It runs on a PR that touches the docs, `abtv2-tools/`, or
  a schema directory that a generated page reads.
- **A PR that edits only `.claude/rules/schema.md` still runs Docs.**
  `docs/schema/adding-a-layer.md` includes its offline schema check by snippet, as
  `docs/project/contributing.md` includes the commit rules from `CONTRIBUTING.md`. The build
  fails if a snippet's markers are gone.
- **Nothing lints Python or runs clippy or rustfmt,** and `shellcheck` skips
  `rbt-schema/scripts/overture/`. Run the suites above before you push.

## Commits and PRs

**Finish every task that changes files by committing, pushing, and opening a PR.** Do it without
being asked, and don't end a task with the work uncommitted, unless the user says to hold off for
that task. A task that changes no file needs none of this.

1. Run the suites under [Commands](#commands) that cover what you changed.
2. On `main`, create a branch first, named `type/short-description` (`docs/agent-rules`). Never
   commit to `main` or push to it.
3. Stage the files the task changed by path, not with `git add -A`, and commit them under the
   rules below.
4. Push the branch: `git push -u origin <branch>`.
5. Open the PR against `main` with `gh pr create`. A branch that already has a PR needs only the
   push; don't open a second.

If a check fails and you can't fix it, still open the PR, as a draft, and say what fails in its
test plan. If a commit or push itself fails, report that: never bypass a hook or commit signing
(`--no-verify`, `--no-gpg-sign`). Leave merging to a person.

- Use Conventional Commits: `type(scope): description`. The types are `feat fix docs style
  refactor perf test build ci chore revert`. Scope is optional; examples are `init`, `overture`,
  `schema`, `bundler`, `vundler`, `publish`, `sync`, `docs`, and `ci`. Mark a breaking change with `feat!:`
  or a `BREAKING CHANGE:` footer.
- commitlint (`config-conventional`) also rejects:
  - a capitalized subject (`fix: Correct …`)
  - a subject that ends with a period
  - a header over 100 characters
  - any body or footer line over 100 characters
- **Every commit subject on your branch becomes a changelog line.** PRs are merged with a merge
  commit and never squashed (`CONTRIBUTING.md` has the rule). git-cliff skips the merge commit
  and lists each branch commit instead. Write each subject as a user-facing entry,
  and don't leave fixup commits on the branch.
- Fill in the PR template's `## Summary` and `## Test plan` sections.
- Don't edit `CHANGELOG.md`. The Changelog workflow regenerates it from the commits on `main`.

## Mirrors: `abtv2-tools/` and `rbt-schema/`

Both directories are git subtrees. Every merge to `main` publishes each one, with its history, to
`ReleasableBasemapTiles/abtv2-tools` and `ReleasableBasemapTiles/rbt-schema`. Inside them:

- **Don't rename, move, or delete either directory.** Publishing stops, and someone has to
  re-bootstrap the mirror by hand.
- Markdown links must not climb out of the directory with `../`, because those links 404 in the
  mirror. Link to `https://github.com/ReleasableBasemapTiles/abt/blob/main/...` or
  `https://ReleasableBasemapTiles.github.io/abt/...` instead.
- Each directory's `LICENSE` must stay a byte-identical copy of the root `LICENSE`. Each `NOTICE`
  carries the part of the root `NOTICE` that applies to that directory.
- Everything committed in these directories is published along with its history. Don't add large
  files, credentials, or editor or agent scratch files. That's why this file and `.claude/rules/`
  live at the root.
- Don't push to the mirror repos or open PRs against them. A PR that brings mirror history in
  (`git subtree pull`, `git merge -s ours`) must be merged with a merge commit, not squashed. See
  `docs/project/mirrors.md`.

## Known issues

- **Some known issues are unfixed on purpose.** They're waiting on a decision, and
  `docs/project/known-issues.md` lists them under "Don't fix in passing": R5 and R7–R10 (R1–R3
  stand by design), L6 and L13, P30 and P32, and the SQL that changes tile output. Check that
  list before you fix a bug you came across, and raise a listed one instead of fixing it.
- **Keep `docs/project/known-issues.md` current.** When a change closes an item listed there,
  update its row in the same PR. The `code-review-*.md` pages are records: leave their findings
  as written, and add at most a dated *Since:* note.

## Don't run casually

- **`init.sh`** is the production run. It always builds the planet and runs for hours. Its data
  goes under `/rbt` unless `ABT_WORKSPACE_DIR` or another variable that `bash init.sh --help`
  lists says otherwise, and `--help` is the only safe way to run it. It writes to S3 only with
  `--publish`. Without it the last step is a read-only dry run of `publish`, and `--no-upload`
  skips that too. Every run first downloads the contours from the S3 folder in `ABT_CONTOURS_S3`,
  unless `--contours <dir>` names local ones. That variable has no default on purpose: the
  bucket is private and this repo is public, so never commit the bucket's name, in code, tests,
  docs, or a commit message.
- **`publish --execute`** replaces the release in `latest/` of the destination bucket, which by
  default is the one every consumer reads. Without `--execute` the command only reads the bucket.
  Never pass `--execute` to try a change: the tests use an in-memory S3 client
  (`abtv2-tools/tests/publish_fakes.py`), and a real trial needs `--destination` pointed at a
  scratch prefix.
- **`download --update-aux-cache`** uploads the aux downloads to `--aux-cache`, which `init.sh`
  points at `aux-cache/` in that same bucket and passes only under `--publish`. Without the flag
  `download` only reads the cache, and only when a source is down. Never pass it to try a change:
  the tests use the same in-memory client, and a real trial needs `--aux-cache` pointed at a
  scratch prefix. Nothing deletes from the cache.
- **`setup_ubuntu.sh`** rewrites sysctl and ulimit settings, installs a systemd unit, and can run
  `initdb` on a cluster. By default every run re-tunes and restarts Postgres, with
  `wal_level=minimal` and `synchronous_commit=off`, which rule out replication and archiving
  (`PG_BULK_LOAD=false` opts out). Every run also:
  - **deletes a Postgres cluster it finds outside `ABT_WORKSPACE_DIR`,** database included, and
    starts an empty one in `$ABT_WORKSPACE_DIR/pgdata/<major>`. That covers the cluster its
    `postgresql-rbt` unit runs, unless `PG_DATA_DIR` names it on that run, and Ubuntu's packaged
    `<major>/main` cluster. Neither needs `FORCE_REINIT_POSTGRES`.
  - runs `apt-get upgrade` and moves each tool to its newest release (`UPGRADE_TOOLS=false` opts
    out), and adds the PGDG apt repository
  - reserves huge pages (`vm.nr_hugepages`) for `shared_buffers` of 32 GB or more
  - writes a udev rule, and on an md RAID0 workspace changes the array's queue settings and the
    ext4 superblock's stride and stripe width with `tune2fs` (`STORAGE_TUNE=false` opts out)

  It's only for bootstrapping a dedicated host. Its pure functions are tested by lifting them
  out with `sed` (`tests/setup_functions.py`): keep each one free of side effects, and don't
  put a line that is only `}` inside one before its end.
- **`download` or `import` without `-k <geofabrik-key>`** fetches the whole planet, because `-k`
  defaults to `planet` (a PBF of more than 80 GB). To test end to end, use a small extract; see
  `docs/walkthroughs/norway.md`. `import` won't overwrite a populated `osm` schema without `-f`.
