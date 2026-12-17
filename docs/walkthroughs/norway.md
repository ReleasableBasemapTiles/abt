# Norway Walkthrough (Small Extract)

For fast iteration on schema/SQL changes — without planet-scale time or disk cost — the same pipeline can build a single Geofabrik extract instead. This walks through Norway (Geofabrik key `norway`, PBF currently ~1.4 GB); swap in any other Geofabrik key for a different extract (see [Geofabrik keys](../reference/troubleshooting.md#geofabrik-keys) in Troubleshooting).

!!! note "Prerequisites"
    This walkthrough assumes the 8 vCPU / 32 GB tier from [Performance & Sizing](../install/performance.md), on a host set up either by [`setup_ubuntu.sh`](../install/ubuntu.md#automated-setup-setup_ubuntush) or by hand with [Ubuntu Setup](../install/ubuntu.md). Both leave a superuser role named `rbt` (password `rbt`), which is all the first step below needs.

For the full-scale version of this same sequence, see the [Planet walkthrough](planet.md). For the production, multi-projection, S3-uploading path that wraps all of these stages into one script, see [init.sh Orchestrator](init-sh.md).

## Create the database

The walkthrough builds into a database of its own, `rbt_norway`, so it can coexist with a planet build in `rbt` on the same host. Create it with the four extensions the pipeline needs ([Configuration](../install/configuration.md#required-postgres-extensions) says what each is for):

```bash
--8<-- "docs/_snippets/create-norway-db.sh"
```

Skip this if `rbt_norway` already exists. To build into another database, such as the `rbt` one both setups create, set `PGDATABASE` to it below instead; it needs the same four extensions.

## Configure the database connection

Activate the Python environment and `cd` into the checkout's `abtv2-tools/`. The paths on this page assume the repo is cloned to `~/abt`, with each run's working directory inside the clone.

=== "After `setup_ubuntu.sh`"

    ```bash
    micromamba activate abtv2
    cd ~/abt/abtv2-tools
    ```

    Use the `abtv2-tools/` of the checkout you ran the script from: `/rbt/abtv2-tools` if you cloned to `/rbt`.

=== "After the manual setup"

    ```bash
    conda activate abtv2
    cd ~/abt/abtv2-tools
    ```

Then export the connection. `rbt` is the default role and password on both paths; use your own if you set `PG_USER` or `PG_PASSWORD`.

```bash
--8<-- "docs/_snippets/pg-env.sh"
export PGDATABASE=rbt_norway
```

With these exported, every command below can use `-p env` for `--pg-config`. If a command can't connect, see [Connecting to Postgres](../reference/troubleshooting.md#connecting-to-postgres).

## How to tell a step worked

Every command below ends by printing `Run summary: <path>`, the [`summary.json`](../overview/working-directory.md#summaryjson) for that run, and exits 0 when every task in it succeeded. When a task failed, the command also prints a line such as `Tile export finished with status PARTIAL_FAILURE. See summary for details.` and exits 1. Stop there: the summary names the failed task and its log, and [Troubleshooting](../reference/troubleshooting.md) has a section for each stage. `vundler` is the exception: it writes no summary, and ends with `--- Vundler complete ---`.

## Download

```bash
python abt-tools.py download \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -d all \
  -k norway \
  -n 4
```

!!! warning "Don't omit `-k`"
    `-k norway` selects Norway from Geofabrik's live index instead of the default `planet` — do not omit `-k`, or this becomes a full-planet download.

- `-d all` downloads the Norway PBF and every auxiliary dataset.
- Output: `~/abt/run-norway/osm/pbf/norway-latest.osm.pbf` and `~/abt/run-norway/aux_downloads/`. Safe to re-run if interrupted.
- `-n 4` matches this tier's (8 vCPU) auto-computed default; scales up on its own on bigger hosts.

It worked if the command exits 0 and `ls ~/abt/run-norway/osm/pbf/` shows `norway-latest.osm.pbf`.

## Import

```bash
python abt-tools.py import \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -d all \
  -n 4 \
  -p env \
  -k norway \
  -c
```

- `-c`/`--clip-aux` clips the globally-scoped aux datasets (Natural Earth, coastlines, etc.) to Norway's bounding box before loading — this is what keeps a "small area" build fast; ignored if `-k` is `planet` or omitted.
- OSM via `imposm import` into the `osm` schema; aux via `ogr2ogr` in parallel into the `aux_data` schema (dropped/recreated first).
- Re-running after OSM already loaded aborts unless `-f`/`--force`.

It worked if the output has `--- OSM import complete ---` and the command exits 0.

## Carto (SQL transform)

```bash
python abt-tools.py carto \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -p env
```

Runs every script in `rbt-schema/carto_sql/` and builds one `export.*` materialized view per layer. On an 8 vCPU host `--carto-concurrency` computes to 1, so the scripts run one at a time in filename order. See [Carto](../pipeline/carto.md#phases) for what a larger host does instead, and [Performance & Sizing](../install/performance.md#why-carto-is-expensive-even-for-a-small-extract) for why this step is slow even for a small extract.

It worked if the output has `--- SQL processing complete ---`. The ten slowest scripts are listed just above the `Run summary` line.

## Export to tiles

```bash
python abt-tools.py export \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -n 4 \
  -p env \
  -z 13
```

Writes `flatgeobuf/<layer_id>.fgb` and then `mbtiles/<layer_id>.mbtiles` for each layer. A rerun skips the files that are already there, so to rebuild a layer after changing its SQL or config, [delete its files first](../pipeline/export.md#rebuilding-a-single-layer).

It worked if the command exits 0. One case of exit 1 is harmless on a small extract: a layer with no features inside the extract fails its `tippecanoe` step (`Did not read any valid geometries`), and the run ends with `PARTIAL_FAILURE`. The summary says which layers failed and why, and `bundler` leaves a missing layer out with a `NOTE: skipping` line.

## Bundle

```bash
python abt-tools.py bundler \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -p env
```

Writes `~/abt/run-norway/bundled/joined.mbtiles`. It worked if the output ends with `--- Bundler complete ---` and the run summary's path; check it for `NOTE: skipping` lines, which name any layer left out.

For a smaller "RBT Small" build, add a zoom cap and an output name of its own, since the bundler rebuilds its output from scratch and `-z` alone would overwrite the full-resolution `joined.mbtiles`:

```bash
python abt-tools.py bundler \
  -w ~/abt/run-norway \
  -s ../rbt-schema \
  -p env \
  -z 8 \
  -o rbt_small.mbtiles
```

## (Optional) Vundler

```bash
python abt-tools.py vundler \
  -w ~/abt/run-norway \
  -z 13
```

Converts the bundle into an Esri Compact Cache V2 tree at `~/abt/run-norway/bundled/vundled/p12/`. It needs `abt-vundler` on `PATH`. It worked if the output ends with `--- Vundler complete ---`. See [Vundler](../pipeline/vundler.md) for the flags and [vundler-rs](../reference/vundler-rs.md) for internals.

## Check the results

Print the status of every run in the working directory, one line per command you ran:

```bash
grep -H '"overall_status"' ~/abt/run-norway/logs/*/summary.json
```

Every line should read `"overall_status": "SUCCESS"`, apart from an `export` run that failed only on layers with no features in Norway. For any other line, open that `summary.json`: each failed task has its `error`, and most have the `log_file` to read. [Working Directory](../overview/working-directory.md#summaryjson) describes the file.

Then read the bundle's metadata:

```bash
sqlite3 ~/abt/run-norway/bundled/joined.mbtiles \
  "SELECT name, value FROM metadata;"
```

It should list the tileset's name, its `version` (the data version, today's UTC date plus `.0`), and a `json` row naming every layer. To look at the tiles, open `bundled/joined.mbtiles` in any MBTiles-aware viewer, such as QGIS.

## Next

- [Working Directory](../overview/working-directory.md): what each stage left in `~/abt/run-norway`, and what a rerun skips.
- [Troubleshooting](../reference/troubleshooting.md): a section for each stage, indexed by error message.
- [Adding a Layer](../schema/adding-a-layer.md) and [Carto SQL](../schema/carto-sql.md): changing the schema, which is what this small build is for.
- [Rebuilding a single layer](../pipeline/export.md#rebuilding-a-single-layer): re-exporting one layer after you change it.
- [PMTiles](../pipeline/pmtiles.md): converting the bundle to a single-file archive that a browser can read over HTTP.
- [Planet walkthrough](planet.md): the same sequence at full scale.
- [init.sh Orchestrator](init-sh.md): the production build, with three projections and a publish step.
