# Planet Walkthrough

This builds a complete tileset for the entire planet (Geofabrik/OSM key `planet`, PBF currently 80+ GB).

!!! note "Prerequisites"
    This walkthrough assumes you've already provisioned a host per [Ubuntu Setup](../install/ubuntu.md), and it's written against the 48 vCPU / 384 GB tier described in [Performance & Sizing](../install/performance.md). Every `-n`/worker-count and timing figure below is calibrated to that tier — scale them down for smaller hardware.

For a much faster, lower-cost way to exercise this exact same pipeline on a single small extract instead, see the [Norway walkthrough](norway.md). For the production, multi-projection, S3-uploading path that wraps all of the stages below into one script, see [init.sh Orchestrator](init-sh.md).

## Configure the database connection

The paths below follow the manual [Ubuntu Setup](../install/ubuntu.md#manual-setup): the repo cloned to `~/abt`, a conda env, and each run's working directory inside the clone (git ignores `run-*/`). On a host [`setup_ubuntu.sh`](../install/ubuntu.md#automated-setup-setup_ubuntush) set up, activate the env with `micromamba activate abtv2` and `cd` into the `abtv2-tools/` of the checkout you ran it from (`/rbt/abtv2-tools` if you cloned to `/rbt`); every other command is the same.

```bash
conda activate abtv2
cd ~/abt/abtv2-tools

--8<-- "docs/_snippets/pg-env.sh"
export PGDATABASE=rbt
```

With these exported, every command below can use `-p env` for `--pg-config`.

Each command ends by printing `Run summary: <path>` and exits 0 when every task in it succeeded. On anything else, stop and read the summary before you start the next stage: see [How to tell a step worked](norway.md#how-to-tell-a-step-worked). At this scale a stage that fails late costs hours, so run the [Norway walkthrough](norway.md) first on a new host.

## Download

```bash
python abt-tools.py download \
  -w ~/abt/run-planet \
  -s ../rbt-schema \
  -d all \
  -k planet \
  -n 12
```

- `-k planet` is actually the default `--osm-key` and could be omitted, but it's spelled out for clarity.
- `-d all` downloads both the planet PBF and every auxiliary dataset ([Data Sources](../overview/data-sources.md) lists them) — none get clipped for a planet build.
- The planet PBF comes from several public mirrors at once through `aria2c`, and its MD5 is checked before the file is accepted. [Download](../pipeline/download.md#notable-behavior-edge-cases) explains how.
- Output: `~/abt/run-planet/osm/pbf/planet-latest.osm.pbf` (80+ GB) and `~/abt/run-planet/aux_downloads/`.
- Skips files that already exist, so it's safe to re-run if interrupted; `aria2c` itself resumes a partial download and re-validates its checksum on resume.
- `-n/--num-workers` (`12`) matches this tier's auto-computed default for `download` (`cpu_count // 4`); it's optional everywhere below — `import` defaults to `cpu_count // 2`, `export` to `cpu_count // 3`.

It worked if the command exits 0 and `ls -lh ~/abt/run-planet/osm/pbf/` shows `planet-latest.osm.pbf` with no `.aria2` file beside it.

## Import

```bash
python abt-tools.py import \
  -w ~/abt/run-planet \
  -s ../rbt-schema \
  -d all \
  -n 24 \
  -p env \
  -k planet
```

- No `-c`/`--clip-aux` — it's a no-op for `-k planet` (there's no bounding box to clip aux data against for the whole planet).
- OSM data goes in via `imposm import` into the `osm` schema; aux data via `ogr2ogr` in parallel into the `aux_data` schema (dropped and recreated first).

!!! warning "Longest step of a planet build"
    Expect 24+ hours even on the 48 vCPU / 384 GB tier. Re-running `import` after OSM data has already loaded aborts with an error unless `-f`/`--force` is added.

It worked if the output has `--- OSM import complete ---` and the command exits 0.

## Carto (SQL transform)

```bash
python abt-tools.py carto \
  -w ~/abt/run-planet \
  -s ../rbt-schema \
  -p env
```

Runs every file in `rbt-schema/carto_sql/*.sql`, building the `export` schema from `osm`/`aux_data`. On this tier's 48 vCPUs it runs 8 independent groups of scripts at once by default; pass `-n 1` for one script at a time. [Carto](../pipeline/carto.md#phases) describes the phases, and [Performance & Sizing](../install/performance.md#carto-concurrency-and-its-gucs) how each group is sized.

Every run rebuilds everything. A failed prefix or suffix script stops the run at once. When a group fails, the other groups still run to the end, and the run then fails without running the suffix. See the [`carto` section of Troubleshooting](../reference/troubleshooting.md#carto-stage).

It worked if the output has `--- SQL processing complete ---`. The ten slowest scripts are listed just above the `Run summary` line.

## Export to tiles

```bash
python abt-tools.py export \
  -w ~/abt/run-planet \
  -s ../rbt-schema \
  -n 16 \
  -p env \
  -z 13
```

For each layer defined in `rbt-schema/export/*.json` (the [Layer Registry](../schema/layers.md) lists them): `export.<layer>` → `flatgeobuf/<layer>.fgb` (via `ogr2ogr`) → `mbtiles/<layer>.mbtiles` (via `tippecanoe`, up to zoom 13). Both steps skip if their output file already exists — a partial re-run only redoes missing layers.

It worked if the command exits 0. On a failure the summary names the layers; fix the cause and run the same command again, and it redoes only those.

!!! warning "Disk budget"
    This is the most disk-hungry step at global scale (`flatgeobuf/` and `mbtiles/` each hold a full planet's worth of geometry per layer) — budget against the 2+ TB NVMe in [Performance & Sizing](../install/performance.md).

## Bundle

```bash
python abt-tools.py bundler \
  -w ~/abt/run-planet \
  -s ../rbt-schema \
  -p env
```

Runs `tile-join` across every per-layer `.mbtiles` file, stamping metadata from `rbt-schema/tile-metadata/metadata.py`, and writes `~/abt/run-planet/bundled/joined.mbtiles`. Reads every layer's full-planet `.mbtiles` at once and always rebuilds from scratch — budget real time and disk headroom.

It worked if the output ends with `--- Bundler complete ---` and the run summary's path. Check it for `NOTE: skipping` lines: each names a layer that was left out of the bundle.

Add `-z`/`--max-zoom` (e.g. `-z 8`) for a smaller, zoom-capped "RBT Small" package — each input is pre-trimmed with SQLite before `tile-join` runs. Give it a name of its own with `-o rbt_small.mbtiles`, or it replaces `joined.mbtiles`.

## (Optional) Vundler — Esri tile bundle

```bash
python abt-tools.py vundler \
  -w ~/abt/run-planet \
  -z 13
```

Converts `bundled/joined.mbtiles` into an Esri Compact Cache V2 bundle tree at `bundled/vundled/p12/`, converting its 128×128-tile bundles concurrently (one worker per core by default — 48 here). This is not a complete `.vtpk` (no `conf.xml`/`root.json`/styles), just the raw tile bundle structure plus a bare `metadata.json`. It worked if the output ends with `--- Vundler complete ---`. See [Vundler](../pipeline/vundler.md) for the flags and [vundler-rs](../reference/vundler-rs.md) for internals.

## (Optional) PMTiles

```bash
python abt-tools.py pmtiles \
  -w ~/abt/run-planet
```

Converts `bundled/joined.mbtiles` into `bundled/joined.pmtiles`, a single-file archive that a client reads over HTTP range requests with no tile server. It needs the `pmtiles` CLI on `PATH`, and about twice the archive's size free in `bundled/` while it runs. It worked if the output has `--- PMTiles complete ---`. See [PMTiles](../pipeline/pmtiles.md).

## Check the results

Print the status of every run in the working directory, one line per command you ran:

```bash
grep -H '"overall_status"' ~/abt/run-planet/logs/*/summary.json
```

Every line should read `"overall_status": "SUCCESS"`. For any other, open that `summary.json`: each failed task has its `error`, and most have the `log_file` to read. [Working Directory](../overview/working-directory.md#summaryjson) describes the file.

Then read the bundle's metadata:

```bash
sqlite3 ~/abt/run-planet/bundled/joined.mbtiles \
  "SELECT name, value FROM metadata;"
```

It should list the tileset's name, its `version` (the data version, today's UTC date plus `.0`), and a `json` row naming every layer. Or open `bundled/joined.mbtiles` in any MBTiles-aware viewer (QGIS, tileserver-gl, Mapbox Studio's local preview) to visually confirm global coverage.

## Publishing

This walkthrough builds one projection, EPSG:3857. A release is three projections together (3857, 3395 and 4087), each built in its own working directory, with a PMTiles archive for 3857 and 4087. [`publish`](../pipeline/publish.md) checks all of that and refuses anything less, so a release is built with [`init.sh`](init-sh.md), which runs the three projections and ends with a `publish` dry run.

!!! warning "`publish --execute` replaces the release every consumer reads"
    Without `--execute`, `publish` only reads the bucket and prints what it would do. Read [Publish](../pipeline/publish.md) before you pass it, and try a change against a scratch `--destination` first.

## Next

- [Working Directory](../overview/working-directory.md): what each stage left in `~/abt/run-planet`, and what a rerun skips.
- [Troubleshooting](../reference/troubleshooting.md): a section for each stage, indexed by error message, and [Memory and disk](../reference/troubleshooting.md#memory-and-disk) for a host that runs out of either.
- [Performance & Sizing](../install/performance.md): what to tune once `duration_s` in the summaries shows where the time went.
- [Overture Buildings](../pipeline/overture.md): the buildings layer, which this sequence doesn't build, and how `bundler -q` folds it in.
- [init.sh Orchestrator](init-sh.md): this whole sequence for three projections in one command, with PMTiles and the publish step.
- [Publish](../pipeline/publish.md): the S3 release layout and the checks a release has to pass.
