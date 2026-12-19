# ABT (Releasable Basemap Tiles)

ABT turns OpenStreetMap data plus a handful of authoritative auxiliary open datasets — Natural Earth, NGA GeoNames, OurAirports, FieldMaps administrative boundaries, USGS domestic names, US Dept. of State LSIB, DISDI/MIRTA installations, and Overture Maps building footprints — into a bundled Mapbox vector tileset (`.mbtiles`). From that bundle it can also make a single-file PMTiles archive and an Esri Compact Cache V2 tile bundle, and publish a three-projection build to S3 as a versioned release. A single Python CLI, `abt-tools.py`, drives every stage.

[Start with the Norway walkthrough](walkthroughs/norway.md){ .md-button .md-button--primary }
[Read the architecture](overview/architecture.md){ .md-button }

## Choose your path

<div class="grid cards" markdown>

- **New engineer**

    ---

    Get oriented in the repository, then see how the two halves of the monorepo fit together.

    [Repository Tour](overview/repo-tour.md) · [Architecture](overview/architecture.md) · [Glossary](overview/glossary.md)

- **Operator**

    ---

    Provision a fresh Ubuntu host, then run a small extract, a planet build one stage at a time, or the production build.

    [Install](install/index.md) · [Norway Walkthrough](walkthroughs/norway.md) · [Planet Walkthrough](walkthroughs/planet.md) · [`init.sh` Orchestrator](walkthroughs/init-sh.md) · [Operate](operate/index.md)

- **Data engineer**

    ---

    The schemas behind the tiles, the layer registry, and where every dataset comes from.

    [Schema Reference](schema/index.md) · [Adding a Layer](schema/adding-a-layer.md) · [Layer Registry](schema/layers.md) · [Data Sources & Licensing](overview/data-sources.md)

- **Contributor**

    ---

    Conventional Commits, the tests, and what CI enforces.

    [Contributing](project/contributing.md) · [Testing](project/testing.md) · [`abt-tools` CLI Reference](reference/cli.md)

- **Something broke?**

    ---

    Start from the run's `summary.json`, then look the error up by stage.

    [Troubleshooting](operate/troubleshooting.md) · [Where the logs are](operate/working-directory.md#logs) · [What a rerun skips](operate/working-directory.md#what-reruns-skip) · [Known Issues](project/known-issues.md)

</div>

## Highlights

- **Two-repo monorepo** — [`abtv2-tools/`](overview/repo-tour.md) is a generic pipeline runner (download → import → carto → export → bundler, then the optional vundler, pmtiles and publish); [`rbt-schema/`](schema/index.md) is the schema/config content — imposm mappings, SQL transforms, and per-layer tile definitions — passed to it as `--schema-dir`. Neither is useful alone.
- **Concurrent `carto`** — independent `carto_sql/*.sql` scripts run against Postgres at once, grouped by [`execution_plan.yml`](schema/carto-sql.md), with concurrency auto-scaled to the host's CPU count.
- **Multi-projection tiling** — [`init.sh`](walkthroughs/init-sh.md) runs `export`/`bundler` for several EPSG codes (3857, 3395, 4087 by default) in parallel, folds externally-produced contours into every bundle, and can fold in [Overture Maps buildings](pipeline/overture.md).
- **PMTiles and a versioned release** — [`pmtiles`](pipeline/pmtiles.md) converts a bundle to a single-file PMTiles archive, and [`publish`](pipeline/publish.md) puts a three-projection build into an S3 layout of `latest/` and `releases/<data version>/` with a manifest. It's a dry run until you pass `--execute`.
- **Esri bundle output** — [`vundler`](pipeline/vundler.md) converts the joined `.mbtiles` into an Esri Compact Cache V2 tile bundle via a Rust binary, [`abt-vundler`](reference/vundler-rs.md), ported from the original pure-Python implementation for better parallelism.
- **One file per tile layer** — every layer's zoom range, attributes, and tippecanoe/ogr2ogr options live in one `rbt-schema/export/*.json` file each; inspect them all on the generated [Layer Registry](schema/layers.md).

## Requirements at a glance

The pipeline shells out to PostgreSQL/PostGIS, GDAL/OGR, imposm3, tippecanoe, (for planet-scale downloads) aria2, and (for the optional Esri Compact Cache conversion) `abt-vundler`, a Rust binary built from this repo. See [Prerequisites](install/prerequisites.md) for the versions, network access and credentials a build needs, [Ubuntu Setup](install/ubuntu.md) for a from-scratch install (manual or via [`setup_ubuntu.sh`](install/ubuntu.md#automated-setup-setup_ubuntush)), and [Performance & Sizing](operate/performance.md) for hardware guidance from a single-country extract up to a full-planet build.

## License and attribution

The code in this repository is a work of the United States Government and is dedicated to the public domain under [CC0 1.0](https://github.com/ReleasableBasemapTiles/abt/blob/main/LICENSE). See [NOTICE](https://github.com/ReleasableBasemapTiles/abt/blob/main/NOTICE) for the MIT-licensed planet-mirror code adapted from openmaptiles-tools. Generated tiles stay under their source-data licenses: see [Data Sources & Licensing](overview/data-sources.md), notably OpenStreetMap, FieldMaps, and Overture Maps buildings under ODbL (share-alike, attribution required).
