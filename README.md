# ABT (Releasable/Army Basemap Tiles)

ABT turns OpenStreetMap data plus a handful of auxiliary open datasets (Natural Earth, NGA GeoNames, OurAirports, FieldMaps admin boundaries, USGS domestic names, US Dept. of State LSIB, DISDI/MIRTA installations, Overture Maps buildings and land cover) into a bundled Mapbox vector tileset (`.mbtiles`). Optional stages convert that file to a PMTiles archive or an Esri Compact Cache V2 tile bundle, and publish a three-projection build to the S3 release layout.

This monorepo contains two components used together:

- [`abtv2-tools/`](abtv2-tools/) — the Python CLI/orchestration engine (`abt-tools.py`). This is the code that chains external geo tools together.
- [`rbt-schema/`](rbt-schema/) — the schema/config content (imposm mappings, aux-data source configs, SQL transforms, tile export configs) that gets passed to the CLI as `--schema-dir`.

Neither is useful without the other: `abtv2-tools` is a generic pipeline runner, and `rbt-schema` defines the specific dataset it builds. They used to be two separate git repositories and were merged into this single repo with their full commit history preserved — see each subdirectory's own history via `git log -- abtv2-tools/` / `git log -- rbt-schema/`. This repo is where both are developed now; each is published back to its original repository on every merge to `main` (see [Upstream Mirrors](docs/project/mirrors.md)). Release history is in [CHANGELOG.md](CHANGELOG.md); commit and pull-request titles follow [CONTRIBUTING.md](CONTRIBUTING.md).

## Documentation

Full documentation is published at <https://ReleasableBasemapTiles.github.io/abt/>. The source is [`docs/`](docs/index.md) (MkDocs Material); to render it locally, see [Building the docs site](#building-the-docs-site):

- **New here?** Start with the [Pipeline](docs/overview/pipeline.md) overview, then the [Repository Tour](docs/overview/repo-tour.md) and [Architecture](docs/overview/architecture.md); the [Glossary](docs/overview/glossary.md) explains the names (ABT, RBT, carto, bundler, vundler).
- **Setting up a host?** [Prerequisites](docs/install/prerequisites.md), then [Ubuntu Setup](docs/install/ubuntu.md) and [Performance & Sizing](docs/install/performance.md).
- **Running the pipeline?** [Norway walkthrough](docs/walkthroughs/norway.md) (fast, single-country) or [Planet walkthrough](docs/walkthroughs/planet.md) (full-scale), or the all-in-one [`init.sh` orchestrator](docs/walkthroughs/init-sh.md) for production runs. Every command and flag is in the [CLI Reference](docs/reference/cli.md).
- **Working on the schema?** [Schema Reference](docs/schema/index.md) and the generated [Layer Registry](docs/schema/layers.md).
- **Something broken?** [Troubleshooting](docs/reference/troubleshooting.md), and [Working Directory](docs/overview/working-directory.md) for where each command's logs and `summary.json` land.
- **Contributing?** [Contributing](docs/project/contributing.md) and [Testing](docs/project/testing.md).

## Quick start

These steps build a tileset of Norway on a fresh Ubuntu 26.04 host with at least 8 vCPUs and 32 GB of RAM. `setup_ubuntu.sh` installs Postgres and the tools at their newest releases, and it upgrades the host's packages, retunes the kernel and restarts Postgres, so run it only on a host dedicated to this. To install by hand instead, follow [Ubuntu Setup](docs/install/ubuntu.md).

```bash
git clone https://github.com/ReleasableBasemapTiles/abt.git ~/abt
cd ~/abt
./setup_ubuntu.sh
```

Open a new SSH session, which picks up the raised open-file limit and micromamba's shell hook. The script created a database named `rbt` for the planet build. Give the Norway build one of its own, with the four extensions the pipeline needs:

```bash
sudo -u postgres createdb -O rbt rbt_norway
sudo -u postgres psql -d rbt_norway <<'SQL'
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS hstore;
CREATE EXTENSION IF NOT EXISTS dblink;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
```

Activate the Python environment and point the commands at that database. `rbt` is the script's default role and password; use your own `PG_USER` and `PG_PASSWORD` if you set them.

```bash
micromamba activate abtv2
cd ~/abt/abtv2-tools

export PGHOST=127.0.0.1
export PGPORT=5432
export PGUSER=rbt
export PGPASSWORD=rbt
export PGDATABASE=rbt_norway
```

Run the five stages in order. Keep `-k norway` on the first two: without it they download and import the whole planet.

```bash
python abt-tools.py download -w ~/abt/run-norway -s ../rbt-schema -d all -k norway
python abt-tools.py import   -w ~/abt/run-norway -s ../rbt-schema -d all -k norway -c -p env
python abt-tools.py carto    -w ~/abt/run-norway -s ../rbt-schema -p env
python abt-tools.py export   -w ~/abt/run-norway -s ../rbt-schema -p env -z 13
python abt-tools.py bundler  -w ~/abt/run-norway -s ../rbt-schema -p env
```

The tileset is `~/abt/run-norway/bundled/joined.mbtiles`. Each command exits non-zero if any of its tasks failed, and prints the path of the `summary.json` that says which. To see every run's status at once:

```bash
grep -H '"overall_status"' ~/abt/run-norway/logs/*/summary.json
```

The [Norway walkthrough](docs/walkthroughs/norway.md) explains each step and its flags, [Troubleshooting](docs/reference/troubleshooting.md) covers the failures people hit, and the [Planet walkthrough](docs/walkthroughs/planet.md) is the full-scale build.

## Building the docs site

```bash
pip install -r requirements-docs.txt
pip install -r abtv2-tools/requirements-dev.txt   # needed for the generated CLI reference page
mkdocs serve
```

## License and attribution

The code in this repository is a work of the United States Government and is dedicated to the public domain under [CC0 1.0](LICENSE). See [NOTICE](NOTICE) for the MIT-licensed planet-mirror code adapted from openmaptiles-tools. Generated tiles stay under their source-data licenses: see [Data Sources & Licensing](docs/overview/data-sources.md), notably OpenStreetMap, FieldMaps, and Overture Maps buildings under ODbL (share-alike, attribution required).
