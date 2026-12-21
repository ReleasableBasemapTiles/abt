# init.sh Orchestrator

`init.sh`, at the root of the monorepo, is the production orchestrator: one command for the whole build. On a host set up by `setup_ubuntu.sh` it's in the checkout that script was run from, or at `/rbt/rbt/init.sh` if the script cloned the repository itself.

It runs `download`, `import` and `carto` once, then `export` and `bundler` for each projection in `--projections` (default `3857 3395 4087`), with the projections in parallel. It then converts the 3857 and 4087 bundles to PMTiles and plans a publish to the S3 release layout, which it carries out only with `--publish`.

It always builds the planet, with data under `/rbt` by default, and runs for hours to days. Environment variables override the paths, the worker count, the release destination and versions, and the Postgres connection (see [Configuration](#configuration)). `./init.sh --help` lists them with the flags, and is the only way to run the script that does nothing.

!!! tip "When to use this vs. the manual walkthroughs"
    `init.sh` is the all-in-one production path: multi-projection, publishes to S3 when asked, bundles in the contours, and optionally folds in Overture buildings. The [Norway](norway.md) and [Planet](planet.md) walkthroughs are the manual, single-projection, stage-by-stage path — reach for those when you're iterating on schema/SQL changes or debugging one stage in isolation, and reach for `init.sh` when you want the whole production build in one command.

## What it does

`init.sh` chains seven `abt-tools.py` stages, documented under [Pipeline Stages](../pipeline/download.md), as `[1/7]`–`[7/7]`:

| Stage | What runs | Notes |
|---|---|---|
| `[1/7] download` | `abt-tools.py download` | Skipped entirely if `--from export`. An aux source that is down is taken from the [aux cache](../pipeline/download.md#aux-cache); with `--publish` the downloads are also saved to it |
| `[2/7] import` | `abt-tools.py import` | Skipped entirely if `--from export` |
| `[3/7] carto` | `abt-tools.py carto` | Skipped entirely if `--from export` |
| `[4/7] export` | `abt-tools.py export`, once per projection | Runs every listed projection **in parallel** |
| `[5/7] bundler` | `abt-tools.py bundler`, once per projection | Runs in parallel; folds in the [contours](#contours), and Overture buildings when enabled, via `-q` |
| `[6/7] pmtiles` | [`abt-tools.py pmtiles`](../pipeline/pmtiles.md), for 3857 and 4087; with `--lite`, also `abt-tools.py trim` for each RBT-LITE variant | Runs in parallel once every bundler has finished. Skipped when neither projection is listed |
| `[7/7] publish` | [`abt-tools.py publish`](../pipeline/publish.md), once | A dry run: it checks the build and prints what publishing would do. Writes to S3 only with `--publish`. Skipped with `--no-upload`, and when the projections aren't `3857 3395 4087` |

Before `[1/7]`, a run downloads the [contours](#contours) every `[5/7]` bundler folds in, unless `--contours` names local ones.

`3857` (Web Mercator, the default) is the one case every derived path special-cases: it uses the unsuffixed `$WORKSPACE`, while every other listed projection gets its own `$WORKSPACE-<srs>` tree (via the script's `workspace_for()` helper) and is run through `--projection-override EPSG:<srs>` at `[4/7]`.

Each projection's `[4/7]`–`[6/7]` work runs as a background job; a `wait_jobs` helper waits for every one of them even after an earlier failure (so a fast failure never leaves a still-running sibling unreported or orphaned) and reports `ok`/`FAILED` per projection before the script aborts on any failure.

!!! note "Postgres connection"
    `init.sh` connects as `PG_USER`/`PG_PASSWORD` to `PG_DB` on `PG_HOST`:`PG_PORT`: the names, and the defaults (`rbt`/`rbt`/`rbt` on `127.0.0.1:5432`), that [`setup_ubuntu.sh`](../install/configuration.md) uses, so a host set up with other values runs `init.sh` with the same ones. It sets `PGHOST`/`PGPORT`/`PGUSER`/`PGPASSWORD`/`PGDATABASE` from them and ignores any already exported, so a shell still pointed at another database can't redirect the build into it. The [Planet walkthrough](planet.md) uses the same role and database; the [Norway walkthrough](norway.md) uses its own `rbt_norway` database, which `init.sh` never touches.

## Configuration

The values at the top of the script come from the environment where there's a variable for them, named as in [`setup_ubuntu.sh`](../install/configuration.md) where it has one. The code paths default to the checkout `init.sh` sits in, wherever that is, and the data paths to `$ABT_WORKSPACE_DIR`:

| Variable | Set from | Default |
|---|---|---|
| `ABT_TOOLS` | `ABT_TOOLS` | `abtv2-tools/abt-tools.py` next to `init.sh` |
| `SCHEMA` | `ABT_SCHEMA_DIR` | `rbt-schema` next to `init.sh` |
| `WORKSPACE` | `ABT_RUN_DIR` | `$ABT_WORKSPACE_DIR/run-planet`, with `ABT_WORKSPACE_DIR` defaulting to `/rbt` |
| `OVERTURE_DIR` | `ABT_OVERTURE_DIR` | `$ABT_WORKSPACE_DIR/overture` (only read when `--overture` is passed) |
| `JOBS` | `ABT_JOBS` | `12` |
| `S3_BUCKET_PREFIX` | `ABT_S3_BUCKET_PREFIX` | `s3://releasable-basemap-tiles`, the root of the release layout |
| `CONTOURS_S3` | `ABT_CONTOURS_S3` | none. The S3 folder the [contours](#contours) are downloaded from, as `<folder>/contours_<srs>.mbtiles`. Required unless `--contours` is passed |
| `AUX_CACHE` | `ABT_AUX_CACHE` | `$ABT_S3_BUCKET_PREFIX/aux-cache`, the [aux cache](../pipeline/download.md#aux-cache). Set it empty to run without one |
| `ABT_DATA_VERSION` | `ABT_DATA_VERSION` | the UTC date `init.sh` starts on, plus `.0` (e.g. `2026-12-16.0`) |
| — | `ABT_STYLES_VERSION` | for the manifest, with `--publish`: the `styles` in the bucket's `latest/manifest.json`, else the version the published RBT-GRAY style gives itself (see [the bucket check](#fail-fast-preflight-checks)) |
| — | `ABT_SCHEMA_VERSION` | the checkout's `git describe --tags`, for the manifest |
| `AWS_DEFAULT_REGION` | `AWS_DEFAULT_REGION` | `us-east-1` |
| `IO_ENV_FILE` | `ABT_IO_ENV_FILE` | `/etc/profile.d/99-abt-io-tuning.sh`, the tool I/O settings sourced before the first stage. Set it empty to source nothing |
| `PYTHON` | `PYTHON` | `python`, the interpreter every stage (and the Overture scripts) runs with |
| `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` | `PG_HOST`, `PG_PORT`, `PG_USER`, `PG_PASSWORD`, `PG_DB` | `127.0.0.1`, `5432`, `rbt`, `rbt`, `rbt` |
| `PROVIDER` | — | `env` (`--pg-config`) |
| `KIND` | — | `planet` (`--osm-key`) |
| `ZOOM` | — | `13` |
| `OVERTURE_SCRIPTS` | — | `$SCHEMA/scripts/overture` |

With the monorepo cloned to `/rbt` (`git clone ... /rbt && /rbt/setup_ubuntu.sh`), the defaults come to the values `init.sh` always had; from a clone anywhere else, the code paths follow the clone. A host set up with, say, `ABT_WORKSPACE_DIR=/data PG_DB=planet ./setup_ubuntu.sh` runs `ABT_WORKSPACE_DIR=/data PG_DB=planet ./init.sh`.

`init.sh` sources `/etc/profile.d/99-abt-io-tuning.sh` itself when that file is readable, and prints the values in effect as it starts. That's the file `setup_ubuntu.sh` writes with the host's [tool I/O settings](../operate/performance.md#tool-io-settings) for GDAL, SQLite and imposm, so a build started from cron or a systemd unit gets them without a login shell. The file sets only the variables that aren't already set, so a value you export yourself wins. A file written by a `setup_ubuntu.sh` from before this behaviour assigns each variable outright and replaces your value; re-run `setup_ubuntu.sh` once to rewrite it.

`init.sh` fixes one `ABT_DATA_VERSION` before any stage and exports it, so the three bundlers stamp the same version on their bundles even when they straddle midnight UTC, and `publish` finds one release. Set it yourself to rebuild on the same day (`2026-12-16.1`).

The published names don't depend on what the bundler names its output on disk (`bundled/joined.mbtiles`, with a `bundled/joined.btis` fallback kept only for a bundle produced before that was the standard name): `publish` uploads it as `latest/<srs>/RBT.mbtiles` for 3857 and 4087 and as `latest/3395/RBT.btis`, and `bundled/joined.pmtiles` as `latest/<srs>/RBT.pmtiles`. See [Publish](../pipeline/publish.md) for the layout, the manifest and the checks.

## Command-line flags

| Flag | Effect |
|---|---|
| `--overture [EPSG list]` | Also fetches and tiles Overture buildings in the background; folds the result into each projection's bundle. |
| `--overture-clean [EPSG list]` | Same as `--overture`, and additionally deletes each projection's FlatGeobuf shards as soon as it's tiled. |
| `--projections "<space-separated EPSG codes>"` | Overrides which EPSG codes `[4/7]`–`[6/7]` run for. Default: `3857 3395 4087`. |
| `--contours <dir>` | Folds `contours_<srs>.mbtiles` from the given directory into each projection's bundle, in place of the contours downloaded from `ABT_CONTOURS_S3`. |
| `--from {download\|export}` | Where to start the pipeline. Default: `download`. |
| `--lite` | Also cuts the finished 3857 bundle into the [RBT-LITE variants](#-lite) at `[6/7]`. Needs 3857 in `--projections`. |
| `--join-tool {tile-join\|tilejoin-rs}` | What each `[5/7]` bundler joins the layers with. Default: `tile-join`. `tilejoin-rs` runs [`abt-tilejoin`](../reference/tilejoin-rs.md), which is experimental. |
| `--publish` | Makes `[7/7]` publish: it passes `--execute` to `publish`. Needs `--projections` to be `3857 3395 4087`, in any order, and a styles version, which `init.sh` finds when `ABT_STYLES_VERSION` isn't set. Also makes `[1/7]` save the aux downloads to the aux cache (`download --update-aux-cache`). |
| `--no-upload` | Stops after `[6/7]`: no publish step, not even the dry run. Prints where each bundle and archive is instead. Can't be combined with `--publish`. |
| `-h`, `--help` | Prints the flags and environment variables. |

Every `--projections` entry must be a numeric EPSG code, and at least one must be given; `init.sh` validates both up front and exits before doing any work otherwise. `--projections`, `--contours`, `--from` and `--join-tool` exit with an error when their value is missing.

### `--overture` and `--overture-clean`

`--overture` fetches and tiles [Overture Buildings](../pipeline/overture.md) in the background, folding the result into each `[5/7]` bundler run via `-q`/`--additional-mbtiles`. Its optional list argument (e.g. `--overture "3857 4087"`) is shorthand for also passing that list to `--projections` — it's only consumed when the next argument doesn't look like a flag, so a bare `--overture --contours ...` (no list) still parses correctly.

A rerun doesn't repeat finished work. `init.sh` skips each listed projection whose `building_polygon_<srs>.mbtiles` already exists, and passes only the projections whose file is missing to `fetch.sh` and `tile.sh`. If every file exists, the multi-hour fetch+tile pipeline isn't started at all. That's useful with `--from export`, to reuse Overture output from an earlier run, and after a run in which one projection's tiling failed. To rebuild a projection's buildings, delete its file.

`--overture-clean` implies `--overture` and additionally deletes each projection's FlatGeobuf shards as soon as that projection is tiled, trading re-shard work on a later run for a much smaller disk footprint. It accepts the same optional projection-list shorthand as `--overture`. It does **not** lower peak disk usage, since `fetch.sh` shards every projection it's given before tiling starts on any of them — see [Overture Buildings](../pipeline/overture.md#reclaiming-disk).

### `--projections`

Overrides which EPSG codes `[4/7]`–`[6/7]` run for (default `3857 3395 4087`). Any code other than `3857` is assumed metres-based and run through `--projection-override`, exactly like `3395`/`4087` always were. `[6/7]` converts only 3857 and 4087, and `[7/7]` runs only for the default three together, since that's what a release is; any other list builds its bundles and prints where they are.

### `--contours`

Folds `contours_<srs>.mbtiles` from the given directory into each projection's bundle, in place of the contours a run otherwise downloads (see [Contours](#contours)). Nothing is downloaded, so the run needs neither `ABT_CONTOURS_S3` nor the AWS CLI. Every listed projection's file has to be in the directory, and each gets the same `crs` check as a downloaded one.

### `--from {download|export}`

`--from export` skips `[1/7]`–`[3/7]` and jumps straight to `[4/7]`, after a preflight that:

1. Reads every export layer's `layer_id` from `rbt-schema/export/*.json` (globbing `*.json`, so a disabled layer's `*.json.skip` is correctly excluded).
2. Verifies with `ogrinfo -so -al` that every listed projection's workspace already has a *readable* `.fgb` for each layer. That catches a missing or unreadable file, but not a truncated one: `ogrinfo` reads only the header, and it (and `tippecanoe`) exit 0 on a cut-off FlatGeobuf. `export` doesn't leave those behind, though: it writes each `.fgb` under `flatgeobuf/.partial/` and moves it into place only once `ogr2ogr` succeeds.

The whole preflight runs, and can abort, **before** touching Postgres or launching `--overture`'s background pipeline, so a missing/unreadable `.fgb` fails immediately rather than hours into `[4/7]`.

`[4/7]` then skips every `.fgb`, and every finished `.mbtiles`, already in place (see [Export](../pipeline/export.md)), so `--from export` after a complete run only re-bundles, reconverts and plans the publish again, for example to fold in Overture buildings or newer contours.

The default, `download`, runs the full pipeline from the top.

## Contours

Every build has the contours in it. They are standalone tilesets, one per projection, built outside this repository, and each `[5/7]` bundler is given its projection's file with `-q`, alongside Overture buildings if `--overture` is enabled. No flag builds without them: a run that is given no contours stops before it starts any work.

A run gets them in one of two ways:

- **From S3**, unless told otherwise. Set `ABT_CONTOURS_S3` to the one folder that holds every projection's file, side by side:

    ```bash
    ABT_CONTOURS_S3=s3://<your-contours-bucket>/contours/ ./init.sh
    ```

    From that one address `init.sh` works out each listed projection's object, `<folder>/contours_<srs>.mbtiles`, and prints the ones it settled on before it downloads them:

    ```text
    s3://<your-contours-bucket>/contours/contours_3857.mbtiles
    s3://<your-contours-bucket>/contours/contours_3395.mbtiles
    s3://<your-contours-bucket>/contours/contours_4087.mbtiles
    ```

    A trailing slash is optional, and a bucket with the files at its top level works too (`s3://<your-contours-bucket>`). It is the layout a `--contours` directory has.

    The variable has no default, because the bucket is private and this repository isn't: export it on the build host. Once the run holds [its lock](#one-run-at-a-time), and before `[1/7]`, `init.sh` downloads every listed projection's file at once with `aws s3 cp`, into `contours/` in the run directory. That needs the AWS CLI on `PATH` and credentials that can read the objects, which the CLI finds as it always does (environment, profile, instance role). Every run downloads them again, a `--from export` rerun included, and replaces the copies an earlier run left.

- **From a local directory**, with [`--contours <dir>`](#-contours).

Either way, each file's `crs` metadata row is checked before any stage starts. `3857` contours must carry no `crs` row; non-3857 contours are tagged in place via Overture's own `tag_crs.py` if untagged, or rejected outright if already tagged with a different EPSG code than the one being requested. A download is written under `contours/.partial/` and moved into place only once it passes, so a failed or interrupted download leaves nothing the bundler would take for a finished file.

A download that fails stops the run there, before `[1/7]`: see [Troubleshooting](../operate/troubleshooting.md#contours-download-failed). The folder has to hold a file for every listed projection, so a projection it has none for needs `--contours`.

## Publishing

A plain run never writes to S3. Its last step, `[7/7]`, is a dry run of [`publish`](../pipeline/publish.md): it checks that the three bundles and two archives are one release, reads the bucket if it has credentials, and prints what publishing would move and upload. A dry run that fails is reported and `init.sh` still exits 0, because every stage has run and the files are in place. The failure can be about the bucket (this data version is already published) or about the build (the bundles disagree), so read it before you publish. Without credentials the dry run says it couldn't read the bucket.

To publish that build afterwards, without rebuilding anything:

```bash
python abtv2-tools/abt-tools.py publish -w /rbt/run-planet --styles-version 1.4.0 --execute
```

`./init.sh --publish` does the same at `[7/7]`, and checks the bucket before it starts so that a multi-day build doesn't end in a refusal. With `--publish`, a failed publish fails the run. The build stays on disk, so fix the cause and run the command above.

### The aux cache

`[1/7]` gives `download` the [aux cache](../pipeline/download.md#aux-cache), `$ABT_S3_BUCKET_PREFIX/aux-cache` unless `ABT_AUX_CACHE` says otherwise. On any run, an aux source whose own host is down is taken from the newest snapshot of it there, and the step ends with a warning naming every such file, so a planet build doesn't stop because one host is out for the day. That read needs AWS credentials, and only when a source actually fails; without them the source fails the run as it did before there was a cache.

With `--publish`, `[1/7]` also uploads the aux downloads to `aux-cache/<ABT_DATA_VERSION>/`, the release they go into. This is the one thing a `--publish` run writes to S3 before `[7/7]`, and it stays in the bucket if the build fails later. The credentials therefore need to write under `aux-cache/` as well as `latest/` and `releases/`; the preflight below doesn't check that, and a refusal stops the run at `[1/7]`. `ABT_AUX_CACHE=` (empty) turns the cache off, for reading and writing.

### `--lite`

Some programs need a small `RBT.mbtiles` for testing and a first load. `--lite` cuts two from the finished 3857 bundle at `[6/7]`, beside the PMTiles conversions:

| Variant | Zooms | File, in the 3857 working directory |
|---|---|---|
| `RBT-LITE-Z10` | 0–10 | `bundled/variants/RBT-LITE-Z10/RBT.mbtiles` |
| `RBT-LITE-Z9` | 0–9 | `bundled/variants/RBT-LITE-Z9/RBT.mbtiles` |

Each is [`abt-tools.py trim`](../reference/cli.md#abt-tools-trim) on `bundled/joined.mbtiles`: one SQLite copy of the tiles up to the cap, rather than another bundler run, so the contours, data version and `crs` come with it. The metadata is fitted to the cut: `maxzoom` is the cap, and a layer that starts above it, such as Overture buildings at z11, is left out of `vector_layers`.

`publish` doesn't upload the variants, and the run lists where they are at the end. The terrain a variant pairs with isn't built by this pipeline, so it isn't made here either.

## Fail-fast preflight checks

Before any multi-hour work starts, `init.sh` runs these checks in this order, and exits at the first that fails:

1. **The flags.** Every `--projections` entry is a numeric EPSG code, `--from` is `download` or `export`, `--join-tool` is `tile-join` or `tilejoin-rs`, `--publish` isn't combined with `--no-upload` or with a projection list other than `3857 3395 4087`, and `--lite` comes with 3857 in the list.
2. **The configuration.** `ABT_JOBS` is a positive whole number, `ABT_DATA_VERSION` looks like `YYYY-MM-DD.N`, `$PYTHON` is on `PATH`, `$ABT_TOOLS` exists, and `$SCHEMA` has an `export/` directory. The run was given [contours](#contours): `--contours`, or an `ABT_CONTOURS_S3` that is an `s3://` address.
3. **`pmtiles`**, if 3857 or 4087 is listed: it's on `PATH`.
4. **`abt-tilejoin`**, if `--join-tool tilejoin-rs` was passed: it's on `PATH`.
5. **The Overture tools**, if `--overture` was passed: `duckdb`, `aws`, and `ogr2ogr` are on `PATH`. `ogr2ogr` is what `shard.sh` reprojects non-3857 targets with (see [Overture Buildings](../pipeline/overture.md#other-projections)).
6. **The contours.** `sqlite3` is on `PATH`, and so is `aws` unless `--contours` was passed. With `--contours`, every listed projection's file is in the directory and passes the `crs` check described [above](#contours).
7. **The FlatGeobuf files**, if `--from export` was passed: `ogrinfo` is on `PATH`, plus the `.fgb` existence and readability checks described [above](#-from-downloadexport).
8. **PROJ agreement**, whenever the projection list has a code other than `3857`, as the default list does. First, if `duckdb` is on `PATH`, `init.sh` runs `INSTALL spatial` in it, as it also does for `--overture`: DuckDB keeps its extensions per user and per DuckDB version, so a run as a user `setup_ubuntu.sh` didn't install it for, or after a DuckDB upgrade, has none. That step only warns if it fails. Then `check_proj_agreement.py` confirms that the reachable engines that reproject (the GDAL behind `ogr2ogr`, and PostGIS) agree with pyproj on that code's coordinates; DuckDB's result is only reported. This runs regardless of `--from`/`--overture` (see [Overture Buildings](../pipeline/overture.md#proj-version-agreement)).
9. **The bucket**, if `--publish` was passed. First, if `ABT_STYLES_VERSION` isn't set, `publish --find-styles-version` finds it and `init.sh` exports it, so `[7/7]` records the same one: the `styles` that `latest/manifest.json` records, else the `style:version` of `https://tileserver.releasablebasemaptiles.io/styles/RBT-GRAY/style.json`. The run stops if neither has one. Then `publish --preflight` has to pass. It reads the bucket with the credentials in use and fails if they're missing or lack access, if the styles version isn't semver, if this data version is already published, or if `latest/` holds files and no manifest. Credentials that expire during the build still fail at `[7/7]`; the build is finished by then, so run `abt-tools.py publish --execute` by hand with fresh ones.
10. **The run lock.** `flock` is on `PATH`, and no other `init.sh` is running on this run directory. See [One run at a time](#one-run-at-a-time).
11. **The contours download**, unless `--contours` was passed. It's the first thing a run does under its lock: every listed projection's file downloads, then passes the `crs` check described [above](#contours).

## One run at a time

Two `init.sh` runs sharing a run directory would download to the same files and write the same `flatgeobuf/`, `mbtiles/` and `bundled/`, and no stage would notice. So once its checks pass, `init.sh` takes a `flock` on `.init.lock` in the run directory (`ABT_RUN_DIR`, by default `$ABT_WORKSPACE_DIR/run-planet`) and holds it until it exits. A second run on the same run directory stops there, before starting any work:

```text
ERROR: another init.sh run is using /rbt/run-planet (PID 12345 holds /rbt/run-planet/.init.lock).
       Wait for it to finish, or stop it. If that PID has gone, something it started is still running:
       pgrep -af 'abt-tools.py|fetch.sh|shard.sh|tile.sh|duckdb|tippecanoe|pmtiles|aws s3'
```

The kernel releases the lock when the last process holding it exits, however that happens, so there's no stale lock file to clear. The stage commands, `publish` included, and the Overture scripts that `init.sh` starts hold the lock too. If `init.sh` itself is killed with `kill -9`, whichever of those it left running keeps the run directory locked until it finishes or you stop it.

The lock has four limits:

- **It covers `init.sh` only.** Nothing stops an `abt-tools.py` command you run by hand against the same working directory or database.
- **It doesn't cover the database.** Two runs with different run directories and the same `PG_DB` aren't stopped, and would import over each other. To run two builds on one host at once, give each its own `ABT_WORKSPACE_DIR`, which gives it its own run and Overture directories, and its own `PG_DB`.
- **The tools a stage starts don't hold it.** If a stage is killed and leaves imposm, `ogr2ogr`, tippecanoe, `tile-join`, `abt-tilejoin`, `aria2c` or `pmtiles` running, the lock is released while that tool is still writing. Check with `pgrep -af 'imposm|ogr2ogr|tippecanoe|tile-join|abt-tilejoin|aria2c|pmtiles'` before you start again.
- **It doesn't cover the bucket.** Two hosts running `init.sh --publish` against one destination race at `[7/7]`.

It needs `flock` from util-linux, which Ubuntu always has.

## Re-running

A second full run (`--from download`) against a database that already holds an OSM import stops at `[2/7]`: `import` won't overwrite one without `--force`, which `init.sh` doesn't pass, since a planet import takes 24+ hours. `init.sh` has no start between `download` and `export`, so to redo `carto` on an existing import, run it by hand, delete each projection's `flatgeobuf/` and `mbtiles/` directories, and run `export` and `bundler` by hand too (see the [Planet walkthrough](planet.md)).

`--from export` reruns only what's missing: `export` skips every `.fgb` and finished `.mbtiles` in place, and `--overture` skips every projection whose buildings file exists. [What reruns skip](../operate/working-directory.md#what-reruns-skip) has the rule for each stage.

## Cleanup on exit

`init.sh` installs `trap cleanup_overture EXIT INT TERM`. If `--overture` started a background fetch+tile pipeline and `init.sh` itself exits early for any reason — a normal Ctrl-C, or a `set -e` abort from a failure hours later at `[4/7]`–`[7/7]` — this trap kills that background pipeline's whole process group (not just the immediate subshell), so a failure doesn't leave an orphaned `fetch.sh` running to collide with a later re-run.

This trap only covers `init.sh` exiting normally enough to run it — a `kill -9` on `init.sh` itself still bypasses it. The orphaned pipeline then still holds the [run directory's lock](#one-run-at-a-time), so the next `init.sh` stops at once and tells you how to find it. The Overture scripts also take their own `flock` on the Overture directory: see the "Concurrency" section of [Overture Buildings](../pipeline/overture.md).

## Example invocations

```bash
./init.sh --help                             # flags and environment variables
export ABT_CONTOURS_S3=s3://<your-contours-bucket>/contours/  # the folder each run below downloads the contours from
./init.sh                                    # full planet, 3857/3395/4087, from download; ends with a publish dry run
./init.sh --publish                          # same, and publishes the release to S3, with the styles version it finds
ABT_STYLES_VERSION=2.1.0 ./init.sh --publish # same, with this styles version
./init.sh --overture --overture-clean        # same, plus Overture buildings, cleaning shards as it goes
./init.sh --from export                      # reuse existing .fgb files, skip straight to export/bundle/pmtiles
./init.sh --projections "3857" --contours /rbt/contours  # 3857 alone, with the contours in /rbt/contours and none downloaded
ABT_WORKSPACE_DIR=/data ./init.sh --no-upload  # data under /data, no publish step at all
```

## See also

- [Troubleshooting](../operate/troubleshooting.md#initsh): the errors `init.sh` gives. Each stage it runs has its own section there, and [Start here](../operate/troubleshooting.md) says which log to open.
- [Working Directory](../operate/working-directory.md#logs): the logs and `summary.json` each stage leaves in a run directory.
- [Publish](../pipeline/publish.md): the release layout, the manifest, and what to do if a publish stops part-way.
- [Performance & Sizing](../operate/performance.md): the host a planet build needs.
- [Ubuntu Setup](../install/ubuntu.md): setting that host up with `setup_ubuntu.sh`.
