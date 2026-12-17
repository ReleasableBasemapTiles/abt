# Repository Tour

A directory-by-directory map of the monorepo. For the conceptual relationship between the two halves, see [Architecture](architecture.md).

## Root of the repo

| Path | What it is |
|---|---|
| `README.md` | The front page: what ABT is, a map of these docs, a quick start that builds a Norway tileset on a host set up by `setup_ubuntu.sh`, and how to build this site. The worked examples are the [Norway](../walkthroughs/norway.md) and [Planet](../walkthroughs/planet.md) walkthroughs. |
| `init.sh` | The production orchestrator that drives the whole pipeline (plus Overture buildings and multi-projection builds) end to end. See [init.sh Orchestrator](../walkthroughs/init-sh.md). |
| `setup_ubuntu.sh` | An idempotent Ubuntu 26.04 bootstrap script, in numbered stages (1: OS check, 1a: Postgres sizing check, 1b: ABT root dir, 1c: storage tuning for an md RAID0 array, 2: base apt packages, 2b: kernel/ulimit tuning, 2c: tool I/O settings, 3: PostgreSQL + PostGIS from PGDG via `initdb`/a custom systemd unit, 4 & 5: role/database/extensions/tuning and huge pages, 6: imposm from source, 7: SQLite and tippecanoe from source, 7b: AWS CLI v2, 7c: duckdb CLI, 7d: pmtiles CLI, 8: clone the monorepo, 9: Rust toolchain + `abt-vundler`, 10: micromamba + `env.yaml` Python env, 11: verification). A stage skips work whose result is already installed at the newest release, so a re-run is an upgrade; it also restarts Postgres. See [Ubuntu Setup](../install/ubuntu.md). |
| `tests/` | The tests that belong to neither mirrored directory: the cross-component checks that need both `abtv2-tools/` and `rbt-schema/` (such as every export layer having a `carto_sql` view), and the tests that run `init.sh`, functions lifted out of `setup_ubuntu.sh`, and the Overture `tile.sh` against stub tools. See [Testing](../project/testing.md). |
| `.cursor/plans/` | Internal planning docs — not part of the public site. |

Two separate git repos, one history. `abtv2-tools` and `rbt-schema` used to be independent git repositories and were merged into this single repo with commit history preserved — `git log -- abtv2-tools/` and `git log -- rbt-schema/` both still work. Both are git subtrees, and this repo is now where they're developed: every merge to `main` publishes each directory back to its original repository ([abtv2-tools](https://github.com/ReleasableBasemapTiles/abtv2-tools), [rbt-schema](https://github.com/ReleasableBasemapTiles/rbt-schema)). See [Upstream Mirrors](../project/mirrors.md).

## `abtv2-tools/` — the pipeline engine

| Path | What it is |
|---|---|
| `abt-tools.py` | CLI entrypoint: a Typer app (`app = typer.Typer(add_completion=False)`) with a root `@app.callback()` that raises the process's open-file limit, then mounts one sub-app per subcommand. |
| `abt/` | The Python package — see the breakdown below. |
| `tests/` | The pytest suite, with files mirroring the package roughly 1:1. |
| `vundler-rs/` | The Rust crate behind the `abt-vundler` binary that the `vundler` stage runs (`Cargo.toml` and `src/{main,bundle,db}.rs`). It replaced the Python converter, and has its own `tests/` (Rust integration tests in `cli.rs` plus Python golden-oracle tests) and a `bench/` directory of timing and output-comparison scripts. See [vundler-rs](../reference/vundler-rs.md). |
| `env.yaml` | micromamba/conda environment spec: Python 3.15, `gdal`, `numpy`, `pyproj`, `proj>=9.8`, `psycopg2`, `boto3`, `pydantic`, `requests`, `click`, `typer`, `rich`, `pyyaml`, `tqdm`, `libgdal-arrow-parquet`, `libgdal`, `aria2`, `beautifulsoup4`, `pytest`. |
| `requirements-dev.txt` | A pip fallback for tests/CI when a conda env isn't available, kept in sync with `env.yaml`'s non-GDAL dependencies. See [Testing](../project/testing.md). |
| `pyproject.toml` | Pytest-only configuration (`pythonpath=["."]`, `testpaths=["tests"]`) — there's no build metadata here; the package isn't pip-installable today. |

### `abtv2-tools/abt/` package layout

| Subpackage/module | Contents |
|---|---|
| `cli_funcs/` | One module per Typer subcommand: `download.py`, `import_to_pg.py`, `run_carto.py`, `export_tiles.py`, `bundler.py`, `vundler.py`, `pmtiles.py`, `publish.py`, `import_aux_single.py`, plus shared `cli_helpers.py`. |
| `download/` | `downloader.py`, `planet_mirrors.py` (multi-mirror planet PBF download), `aux_cache.py` (the S3 copy of the aux downloads that `--aux-cache` names), `boto_configuration.py`. |
| `export/` | `exporter.py`, `bundler.py`, `bundler_model.py`, `tile_layer_model.py`, `mbtiles_metadata.py`. |
| `importer/` | `importer.py`. |
| `utils/` | Logging, Postgres config, rlimit handling, subprocess helpers, the run reporter that writes `summary.json`, shared error messages, field/zip utilities. |
| Top-level modules | `schema.py` (validates `--schema-dir` layout), `osm_data_model.py`, `aux_data_model.py`, `carto_processing_model.py`, `parallel.py`, `vundler.py`/`vundler_model.py`, `pmtiles.py`, `publish.py`. |

## `rbt-schema/` — the schema/config content

| Path | What it is |
|---|---|
| `import/osm/` | imposm3 mapping YAML fragments, one per OSM-derived table. See [OSM Mappings](../schema/osm-mappings.md). |
| `import/aux_data/` | One JSON config per non-OSM source. [Data Sources](data-sources.md) lists them. |
| `carto_sql/` | The numbered SQL scripts (including the sequential-suffix `099_update_geometry.sql`), plus one disabled via the `.skip` convention (`031_building.sql.skip`), `execution_plan.yml` (concurrency grouping), and a `static_data/` sub-folder — unrelated to the top-level `static_data/` below — holding manually-run seed SQL. [Carto SQL](../schema/carto-sql.md) lists the scripts in the order they run. |
| `export/` | One JSON config per tile layer, one disabled via `.skip` (`building_polygon.json.skip`, since that layer comes from the Overture pipeline instead). [Layer Registry](../schema/layers.md) lists them. |
| `static_data/` | Raw data files checked directly into git (e.g. `ne_physical_centerlines.fgb.zip`), referenced by `import/aux_data/*.json` via `local_path`. |
| `tile-metadata/metadata.py` | The `metadata` dict written into the final bundled mbtiles. |
| `scripts/overture/` | The standalone (no Postgres) Overture Maps scripts, with their own README. `fetch.sh`, `shard.sh`, `tile.sh`, `lock.sh`, `tag_crs.py` and `check_proj_agreement.py` build the buildings tiles; `land_cover_extract.sh` builds the land-cover file that `import` loads as the `overture_land_cover` aux source. See [Overture Buildings](../pipeline/overture.md). |

See the [Schema Reference](../schema/index.md) section for the full file-format documentation of each of these directories.

## Where to go next

- [Architecture](architecture.md) — how these two halves compose at runtime.
- [Pipeline](pipeline.md) — the stage-by-stage data flow.
- [Ubuntu Setup](../install/ubuntu.md) — provisioning a host to run this from scratch.
- [Testing](../project/testing.md) — how `abtv2-tools/tests/` and `vundler-rs/tests/`/`bench/` fit together.
