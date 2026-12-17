# ABT Tools (abtv2-tools)

> **Source of truth:** this directory is developed in [ReleasableBasemapTiles/abt](https://github.com/ReleasableBasemapTiles/abt/tree/main/abtv2-tools) and mirrored to [ReleasableBasemapTiles/abtv2-tools](https://github.com/ReleasableBasemapTiles/abtv2-tools) on every merge to `main`. Open issues and pull requests against abt.

Modular pipeline for building vector tilesets from OpenStreetMap and other open data. Chains together open-source utilities (imposm3, GDAL/`ogr2ogr`, tippecanoe, `tile-join`, the `pmtiles` CLI, and a Rust `vundler`) to produce Mapbox vector tilesets (`.mbtiles`), PMTiles archives and Esri Compact Cache V2 tile bundles, and to publish a three-projection build to an S3 release layout.

Entry point: `python abt-tools.py <command> [options]`

This directory is one half of the monorepo: the generic pipeline runner, paired with the sibling [`rbt-schema/`](https://github.com/ReleasableBasemapTiles/abt/tree/main/rbt-schema) schema/config directory passed in as `--schema-dir`. The workspace [`README.md`](https://github.com/ReleasableBasemapTiles/abt/blob/main/README.md) has a quick start that builds a Norway tileset. The [Norway](https://ReleasableBasemapTiles.github.io/abt/walkthroughs/norway/) and [Planet](https://ReleasableBasemapTiles.github.io/abt/walkthroughs/planet/) walkthroughs explain each step, and [Ubuntu Setup](https://ReleasableBasemapTiles.github.io/abt/install/ubuntu/) covers provisioning a host.

## Documentation

Full documentation for this directory lives under the workspace [`docs/`](https://ReleasableBasemapTiles.github.io/abt/):

- [`abt-tools` CLI Reference](https://ReleasableBasemapTiles.github.io/abt/reference/cli/) — every command, every flag, generated from the CLI's own `--help` text.
- [Pipeline Stages](https://ReleasableBasemapTiles.github.io/abt/pipeline/download/) — one page per stage: [download](https://ReleasableBasemapTiles.github.io/abt/pipeline/download/), [import](https://ReleasableBasemapTiles.github.io/abt/pipeline/import/), [carto](https://ReleasableBasemapTiles.github.io/abt/pipeline/carto/), [export](https://ReleasableBasemapTiles.github.io/abt/pipeline/export/), [bundler](https://ReleasableBasemapTiles.github.io/abt/pipeline/bundler/), [vundler](https://ReleasableBasemapTiles.github.io/abt/pipeline/vundler/), [pmtiles](https://ReleasableBasemapTiles.github.io/abt/pipeline/pmtiles/), [publish](https://ReleasableBasemapTiles.github.io/abt/pipeline/publish/).
- [Performance & Sizing](https://ReleasableBasemapTiles.github.io/abt/install/performance/), [Configuration](https://ReleasableBasemapTiles.github.io/abt/install/configuration/).
- [vundler-rs](https://ReleasableBasemapTiles.github.io/abt/reference/vundler-rs/) — the Rust binary `vundler` shells out to (`vundler-rs/`, below).
- [tilejoin-rs](https://ReleasableBasemapTiles.github.io/abt/reference/tilejoin-rs/) — the Rust binary `bundler --join-tool tilejoin-rs` runs in place of `tile-join` (`tilejoin-rs/`). Experimental.
- [Testing](https://ReleasableBasemapTiles.github.io/abt/project/testing/) — this package's pytest suite and `vundler-rs`'s golden-oracle tests.
- [Troubleshooting](https://ReleasableBasemapTiles.github.io/abt/reference/troubleshooting/).

## Dependencies

Python 3.15, PostgreSQL >=16 / PostGIS >=3.4, GDAL (`ogr2ogr`) >=3.9.2 with PROJ >=9.8, imposm3 >=0.14, tippecanoe >=2.76, `aria2` (`aria2c`, only needed for `download -k planet`). Two stages need a tool of their own: `vundler` runs the `abt-vundler` binary, built from [`vundler-rs/`](vundler-rs/) with a Rust toolchain, and `pmtiles` runs the `pmtiles` CLI ([protomaps/go-pmtiles](https://github.com/protomaps/go-pmtiles)). `bundler` needs a third only under `--join-tool tilejoin-rs`: the `abt-tilejoin` binary, built from [`tilejoin-rs/`](tilejoin-rs/) with the same toolchain. [Prerequisites](https://ReleasableBasemapTiles.github.io/abt/install/prerequisites/) has the full list.

Python packages: [`env.yaml`](env.yaml) (conda/micromamba) is the environment the pipeline runs in, GDAL included. [`requirements-dev.txt`](requirements-dev.txt) (pip) covers the tests and CI, and has no GDAL. For a from-scratch Ubuntu 26.04 host, [`setup_ubuntu.sh`](https://github.com/ReleasableBasemapTiles/abt/blob/main/setup_ubuntu.sh) automates all of this — see [Ubuntu Setup](https://ReleasableBasemapTiles.github.io/abt/install/ubuntu/).

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

See [Testing](https://ReleasableBasemapTiles.github.io/abt/project/testing/) for the full breakdown, including the Rust `vundler-rs/` golden-oracle suite and the `tilejoin-rs/` suite (`cargo test` in each).
