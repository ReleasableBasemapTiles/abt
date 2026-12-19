# Testing

This page is the reference for how the repository is tested and what CI enforces. Other pages link here instead of repeating it.

The Python `abtv2-tools/tests/` suite and the Rust golden-oracle suite in `vundler-rs/tests/` began with a dedicated code review pass. See [Code Review Findings](code-review-findings.md) for the review that produced them, including several bugs it caught and fixed.

## What CI enforces

Five workflows in `.github/workflows/` run on GitHub Actions. All Python steps use Python 3.15, the version `abtv2-tools/env.yaml` pins.

| Workflow | Runs on | What it does | Fails when |
|---|---|---|---|
| **Lint PR** (`lint-pr.yml`) | Every pull request, each time it is opened, edited or pushed to | Checks the pull request title and every commit against [Conventional Commits](contributing.md) | The title or any commit isn't conventional |
| **Subtree sync** (`subtree-sync.yml`) | Every pull request. Also every push to `main`, nightly, and on demand, when it publishes | On a pull request, reports what merging would publish to each [mirror](mirrors.md). Otherwise publishes `abtv2-tools/` and `rbt-schema/` to their mirrors | A mirror has diverged from abt |
| **Tests** (`tests.yml`) | Every push to `main`. A pull request that touches `abtv2-tools/`, `rbt-schema/`, `tests/`, `init.sh`, `setup_ubuntu.sh`, `.github/scripts/` or the workflow file | Four jobs. **Python tests:** `pytest` in `abtv2-tools/`, then `pytest tests` at the root. **abt-vundler tests:** `cargo test --locked`, `cargo build --locked`, then the golden cross-check `pytest tests/test_golden.py`. **abt-tilejoin tests:** `cargo test --locked`, run in the crate's directory. **Shell scripts:** `shellcheck` on `init.sh`, `setup_ubuntu.sh` and `.github/scripts/subtree-sync.sh`, then `bash init.sh --help` | Any test, build or `shellcheck` finding fails |
| **Docs** (`docs.yml`) | Every push to `main`. A pull request that touches `docs/`, `mkdocs.yml`, `requirements-docs.txt`, `CONTRIBUTING.md`, `.claude/rules/schema.md`, `abtv2-tools/`, the workflow file, or one of `rbt-schema/export/`, `import/aux_data/`, `tile-metadata/` and `carto_sql/` | `mkdocs build --strict`, which also fails on a link to a page or heading that doesn't exist. On a pull request it uploads the site as the `docs-site` artifact and runs `git diff --exit-code -- docs/`. On `main` it publishes the site | The strict build warns, or the build changed a [generated page](#generated-pages) the pull request didn't commit |
| **Changelog** (`changelog.yml`) | Every push to `main`, every `v*` tag, and when a release is published | Regenerates `CHANGELOG.md` with git-cliff and commits it | It isn't a check |

CI does not do these, so they are yours to do before you push:

- Lint or format Python, or run `clippy` or `rustfmt`. The repository has no linter or formatter config.
- Run `shellcheck` on `rbt-schema/scripts/overture/`.
- Touch a live Postgres, the network or S3, or run any pipeline stage. A schema or SQL change is only proven by a real build of a small extract: see the [Norway walkthrough](../walkthroughs/norway.md) and [Adding a Layer](../schema/adding-a-layer.md#verify).

## Running the suites locally

None of the suites needs Postgres, GDAL, tippecanoe or network access, so they run on macOS or any Linux, with no need for the [Ubuntu setup](../install/ubuntu.md) the pipeline itself needs. Use Python 3.15, the version CI and `env.yaml` use. From the repository root:

```bash
python3.15 -m venv .venv
source .venv/bin/activate
pip install -r abtv2-tools/requirements-dev.txt
(cd abtv2-tools && pytest)
pytest tests
```

`abtv2-tools/requirements-dev.txt` lists pytest and the third-party packages that `abt/` imports. It is the pip alternative to the conda `env.yaml`, which also carries GDAL, and is kept in step with it by hand (see [Configuration](../install/configuration.md)). The `abt` package isn't installed: `pythonpath = ["."]` in `abtv2-tools/pyproject.toml` makes it importable, which is why `pytest` runs from inside `abtv2-tools/`.

Two tests in `test_overture_check_proj_agreement.py` skip themselves when their tool isn't on `PATH`: one needs `duckdb` with its spatial extension, the other `ogr2ogr`.

For the Rust suite, install Rust with [rustup](https://rustup.rs), then, with the same environment active:

```bash
cd abtv2-tools/vundler-rs
cargo test
cargo build
python -m pytest tests/test_golden.py
```

`abt-tilejoin` has a suite of its own. Run it from inside the crate's directory, where cargo reads the `.cargo/config.toml` that sets SQLite's build flags:

```bash
cd abtv2-tools/tilejoin-rs
cargo test
```

The shell checks need `shellcheck` (`brew install shellcheck` on macOS, `sudo apt install shellcheck` on Ubuntu):

```bash
shellcheck init.sh setup_ubuntu.sh .github/scripts/subtree-sync.sh
bash init.sh --help
```

### Generated pages

To build these docs as well, `pip install -r requirements-docs.txt` into the same environment and run `mkdocs serve`, or `mkdocs build --strict` as the Docs workflow does.

The build rewrites committed pages from code and schema:

| Generated page (under `docs/`) | Source |
|---|---|
| `reference/cli.md` | CLI help text in `abt/cli_funcs/*.py` and `abt/utils/fields.py` |
| `schema/layers.md` | `rbt-schema/export/*.json` |
| `overview/data-sources.md` | `rbt-schema/import/aux_data/*.json` and `tile-metadata/metadata.py` |
| `schema/database.md` | the header comments in `rbt-schema/carto_sql/*.sql` |
| the execution graph in `schema/carto-sql.md` | `rbt-schema/carto_sql/execution_plan.yml` |

On a pull request the Docs workflow fails if the build changed any of them: the pull request edited a source without committing the page it generates. To fix it, run `mkdocs build --strict` and commit what changes under `docs/`. Three things keep a local build identical to CI's:

- **Build with Python 3.15.** Python 3.12 and older ignore the `PYTHON_CPU_COUNT` the CLI reference is rendered with, so its worker defaults would follow your machine's core count.
- **Install from `requirements-docs.txt`.** It pins the Typer and rich versions that render `reference/cli.md`, because a release of either can word an option differently: Typer 0.29 showed a repeatable path as `<list[Path]>` where 0.27 showed `<path>`. The pins apply to the docs build only; `abtv2-tools/requirements-dev.txt` and `env.yaml` still accept any Typer from 0.12.
- **To move to a newer Typer or rich,** change the pin and commit the regenerated page in the same pull request.

The strict build also checks a script URL on `unpkg.com` for the mermaid plugin, so it needs network access.

## `abtv2-tools/tests/`

Each file is named after the module it tests: `abt/export/exporter.py` has `test_export_exporter.py`, and `abt/cli_funcs/download.py` has `test_cli_funcs_download.py`. `ls abtv2-tools/tests` is the list.

| Files | Module under test |
|---|---|
| `test_cli_funcs_*.py`, `test_cli_entry_point.py` | The commands in `abt/cli_funcs/`, and the `abt-tools.py` entry point |
| `test_download_*.py` | `abt/download/`: the downloader, the planet mirrors and the aux cache |
| `test_importer_importer.py`, `test_aux_data_model.py`, `test_osm_data_model.py` | `abt/importer/` and the aux and OSM models |
| `test_carto_processing_model.py` | The execution plan, the script groups and their settings |
| `test_export_*.py` | `abt/export/`: the exporter, the tile layer model, the bundler and the MBTiles metadata |
| `test_vundler_convert.py`, `test_pmtiles_convert.py`, `test_publish.py` | `abt/vundler.py`, `abt/pmtiles.py` and `abt/publish.py` |
| `test_schema.py`, `test_parallel.py`, `test_utils_*.py` | `abt/schema.py`, `abt/parallel.py` and `abt/utils/` |
| `test_overture_check_proj_agreement.py` | `rbt-schema/scripts/overture/check_proj_agreement.py`, outside the package. In the standalone `abtv2-tools` mirror, which has no `rbt-schema/`, it skips itself |

`publish_fakes.py`, beside them, is the in-memory S3 client and the build fixtures that the publish and aux-cache tests share: `publish` and the aux cache are tested against it and never against a bucket.

!!! note "Scope of DB-, network-, and S3-touching code"
    Code paths that touch Postgres, the network, or S3 (`PGConfig`'s connection methods, live Geofabrik-index HTTP calls, S3 calls, real downloads) are exercised only up to their pure/mockable boundary. There is no live Postgres, network, or S3 access in this suite.

## `tests/` (repository root)

The tests that belong to neither [mirrored](mirrors.md) directory. Run them from the repository root, with the same `requirements-dev.txt`:

```bash
pytest tests
```

**Schema checks.** Two files check `abtv2-tools/` and `rbt-schema/` against each other:

- `test_imposm_tags.py`, with `imposm_tag_filter.py`, its model of imposm's read-time tag filter: every OSM tag key that `carto_sql` reads, and every mapping filter key, survives imposm's read, so none is silently NULL.
- `test_schema_guards.py`: every export `layer_id` names an `export.*` relation that `carto_sql` creates; no script that reads `abt.dissolve_shards` shards by a literal count; `execution_plan.yml` covers every `carto_sql` script, with weights only for scripts it lists; group scripts create only the schemas and extensions the plan creates up front; a script reads a table or function only if the prefix or an earlier script of its own group creates it; each `-- Sources:` header lists exactly the `osm.*` and `aux_data.*` tables its script reads; and the SQL functions called once per row stay in a form PostgreSQL can inline.

**Script tests.** The rest run one of the repository's shell scripts, or a function lifted out of one, in a temporary directory with stand-ins on `PATH` for the tools it calls, so none needs Postgres, tippecanoe or AWS:

- `test_init_*.py` run the real `init.sh` through `init_harness.py`, which replaces `python abt-tools.py` with a stand-in that records each stage it is asked to run. They cover the one-run-per-directory lock, the order and arguments of the `pmtiles` and `publish` steps and what `--publish` changes, when a run may read or write the aux cache, the tool I/O settings every stage is started with, which projections a `--overture` rerun tiles, which join tool `--join-tool` gives the bundlers, and the contours: that every run downloads them before its first stage and gives each bundler its projection's file, what stops a run that can't, and what `--contours` changes. The harness sets `ABT_CONTOURS_S3` and puts a stand-in `aws` on `PATH`, so no test reaches S3.
- `test_overture_tile_staging.py` runs `rbt-schema/scripts/overture/tile.sh` with a stand-in `tippecanoe`: a tiling run that fails leaves no `building_polygon_<srs>.mbtiles` for a rerun to skip on, and doesn't disturb one already in place.
- `test_overture_fetch_sync.py` runs `rbt-schema/scripts/overture/fetch.sh` with stand-ins for `aws` and `shard.sh`: the download makes as many requests at once as there are workers, the operator's own AWS config isn't written to, and a profile named in `AWS_PROFILE` doesn't reach the unsigned download. The last is checked for `land_cover_extract.sh` too.
- `test_setup_*.py` lift functions out of `setup_ubuntu.sh` and never run the script; most share `setup_functions.py` for the lifting. They cover the Postgres role SQL, the run log's permissions, the Postgres and kernel sizing, the storage tuning, the tool I/O settings file, how the script picks versions, and the hash that decides when `abt-tilejoin` is rebuilt. `test_setup_versions.py` also fails when a `setup-python` step in the Tests or Docs workflow names another Python version than `env.yaml`, or none.
- `test_ci_cargo_cache.py` reads the Tests workflow: every crate under `abtv2-tools/` must have a job that tests it, with a cargo cache keyed on the compiler version that no other job shares.

`flock` ships with Linux and not macOS, so on a host without it the `init.sh`, `tile.sh` and `fetch.sh` tests put a stand-in on `PATH`; CI runs them against the real one.

## `abtv2-tools/vundler-rs/tests/`

See [vundler-rs](../reference/vundler-rs.md#testing-and-verification) for full detail. Two halves:

- `cli.rs` — Rust integration tests against the compiled binary, run with `cargo test`.
- `test_golden.py` + `fixtures.py` + `reference/vundler_reference.py` — Python golden-oracle tests comparing the compiled Rust binary against a frozen pre-port Python reference.

## `abtv2-tools/tilejoin-rs/tests/`

See [tilejoin-rs](../reference/tilejoin-rs.md#testing-and-verification) for full detail.

- `cli.rs` — Rust integration tests against the compiled binary: `join` on small hand-built inputs, read back tile by tile, and `compare`. Run with `cargo test` from the crate's directory.
- The unit tests at the end of `src/main.rs` cover the protobuf framing and the messages `join` stops with.

Nothing compares `abt-tilejoin`'s output with `tile-join`'s in CI. `abtv2-tools/tilejoin-rs/bench/` does that by hand: it is a measurement harness, and its [README](https://github.com/ReleasableBasemapTiles/abt/blob/main/abtv2-tools/tilejoin-rs/bench/README.md) has the commands.

## `abtv2-tools/vundler-rs/bench/`

A separate benchmark and semantic-diff harness, not a correctness test suite. It was written to compare the Rust port with the pre-port Python; now that `abt/vundler.py` calls the binary, its `run_python.py` times the same binary through the Python wrapper. Its [README](https://github.com/ReleasableBasemapTiles/abt/blob/main/abtv2-tools/vundler-rs/bench/README.md) lists the tools it contains and how to run them.

## See also

- [Contributing](contributing.md) — commit rules and how changes are merged.
- [Adding a Layer](../schema/adding-a-layer.md) — the schema checks in the order to run them.
- [Code Review Findings](code-review-findings.md) — the review pass that produced this harness.
