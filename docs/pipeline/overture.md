# Overture Buildings and Land Cover

`rbt-schema/scripts/overture/` holds two standalone sets of scripts that read
[Overture Maps](https://overturemaps.org) data. Most of this page is about the
buildings pipeline, which every `--overture` build runs. The
[land cover extract](#land-cover-extract) at the end is a one-off script that is
run once per Overture release.

The `building_polygon` layer isn't built by `abt-tools.py` at all. Instead,
`rbt-schema/scripts/overture/` is a standalone shell-script pipeline — `fetch.sh`,
`shard.sh`, `tile.sh`, plus `lock.sh`, `tag_crs.py` and `check_proj_agreement.py` —
that builds it from Overture building footprints entirely outside
`abt-tools.py`/Postgres: DuckDB reads Overture's GeoParquet directly from S3,
shards it to per-file FlatGeobuf, and tippecanoe tiles it straight to `.mbtiles`.
This is why the OSM-derived building layer is disabled — see the
[`.skip` convention](../schema/adding-a-layer.md) — buildings come from here
instead. The resulting `building_polygon_*` files aren't picked up by
`abt-tools.py` automatically; folding them into the pipeline's output happens via
[`bundler`](bundler.md), either by hand or automatically through
[`init.sh --overture`](../walkthroughs/init-sh.md).

## Basic usage (EPSG:3857)

```bash
./fetch.sh /path/to/data_dir [jobs] [shard_threads]
./tile.sh /path/to/data_dir
# -> data_dir/building_polygon_3857.mbtiles
```

`fetch.sh` takes two optional arguments:

| Argument | Default | What it sets |
|---|---|---|
| `jobs` | `128` | How many `shard.sh` workers run at once (`xargs -P`), and how many requests `aws s3 sync` makes at once while it downloads the parquet (`max_concurrent_requests`; the AWS CLI's own default is 10). |
| `shard_threads` | `1` | DuckDB threads in each worker, exported as `SHARD_THREADS`. |

Each worker may use up to `SHARD_MEM` of RAM (8 GB by default), so size `jobs` to
the host: see [Tuning](#tuning). [`init.sh --overture`](../walkthroughs/init-sh.md)
passes its own `ABT_JOBS` (12 by default) as `jobs`.

## Other projections

Any other projected SRS is reprojected in `shard.sh`, via the system `ogr2ogr`/
PROJ rather than DuckDB itself -- see [PROJ version agreement](#proj-version-agreement)
below for why -- and `tile.sh` then tells tippecanoe with `--projection=EPSG:3857`
to read the resulting metres as-is instead of reprojecting them again. tippecanoe
ignores a FlatGeobuf's own header CRS regardless of what it says, so this flag,
not the header, is what actually governs. Substitute the EPSG code — e.g. 3395
(World Mercator) or 4087 (World Equidistant Cylindrical). Manually, sharding each
Overture parquet file yourself:

```bash
SRS=4087
mkdir -p /path/to/data_dir/parts_$SRS
export SHARD_THREADS=1 TARGET_SRS=$SRS
ls /path/to/data_dir/overture-buildings/*.parquet | xargs -P 24 -n 1 bash shard.sh /path/to/data_dir/parts_$SRS
./tile.sh /path/to/data_dir $SRS
# -> data_dir/building_polygon_4087.mbtiles
```

`fetch.sh` itself can drive several projections in one call instead of the manual
sharding above — set `SRS_LIST` to a space-separated list (default `"3857"`) and
it shards once per entry, into `parts/` for `3857` and `parts_<srs>/` for anything
else:

```bash
SRS_LIST="3857 3395 4087" ./fetch.sh /path/to/data_dir [jobs]
./tile.sh /path/to/data_dir 3857
./tile.sh /path/to/data_dir 3395
./tile.sh /path/to/data_dir 4087
```

[`init.sh --overture`](../walkthroughs/init-sh.md) runs this exact combination in
the background, for whichever projections `--projections` lists (default: all
three), and feeds each output to its matching [`bundler`](bundler.md) run
automatically. `--overture` also accepts the list directly as its own argument,
as shorthand for passing both flags — `--overture "3857 4087"` is equivalent to
`--overture --projections "3857 4087"`. `--overture-clean` takes the same
shorthand.

!!! note "Both `TARGET_SRS` and `tile.sh`'s `srs` argument accept any numeric EPSG code"
    Not just 3395/4087 — each rejects a non-numeric value outright rather than
    silently mishandling a typo.

Parts dir is `parts_<srs>` and output is `building_polygon_<srs>.mbtiles` — every
projection uses the same extension, so it's the `crs` metadata row `tag_crs.py`
writes (see below), not the filename, that marks a build as not Web Mercator. The
layer name is always `building_polygon`. `area` is always `ST_Area_Spheroid` off
the source WGS84 geometry, so the zoom filters in `tile.sh` mean the same thing in
every projection.

## PROJ version agreement

PROJ 9.8.0 added the ellipsoidal Equidistant Cylindrical method (EPSG:1028) —
see [PROJ#4654](https://github.com/OSGeo/PROJ/issues/4654) — fixing a northing
error of tens of kilometers that older PROJ's spherical-only formulas produced
for EPSG:4087-style codes (zero at the equator, largest around 50-60 degrees
latitude). DuckDB's bundled PROJ (9.1.1 as of duckdb 1.5.5) predates that fix,
which is exactly why `shard.sh` reprojects through the system `ogr2ogr`/PROJ
instead of DuckDB's own `ST_Transform` for any non-4326 `TARGET_SRS` — see
[Other projections](#other-projections) above. `abtv2-tools/env.yaml` pins
`proj>=9.8` so that engine stays correct too.

The export path's own `--projection-override` reprojects inside PostGIS — a
second, independently-versioned PROJ install. `check_proj_agreement.py`
checks that both engines that reproject — the GDAL behind the `ogr2ogr` on
`PATH` (probed through the `gdaltransform` next to it) and Postgres/PostGIS —
agree with `pyproj` on a handful of fixed control-point transforms before
committing to hours of work on a given EPSG code:

```bash
python check_proj_agreement.py 4087 [3395 ...]
```

`duckdb` is probed as well, but its result is only reported, never failed
on: DuckDB doesn't reproject, and its bundled PROJ would otherwise fail every
EPSG:4087 run. Every engine except `pyproj` itself is optional: a missing
`ogr2ogr` or `duckdb` binary, or an unreachable Postgres, is reported as a
skipped check, not a failure, so this still runs standalone. `pyproj` is the
reference, so the check fails outright if it links PROJ older than 9.8: a
stale `pyproj` would agree with an equally stale GDAL. A reprojecting
engine that disagrees with `pyproj` by more than 1mm
(`PROJ_AGREEMENT_TOLERANCE_M` to change that) at any control point fails the
check, with a report naming both PROJ versions and the size of the
disagreement. [`init.sh`](../walkthroughs/init-sh.md) runs this automatically
for every non-`3857` entry in `--projections`, before either the background
Overture pipeline or `[4/7] export` starts.

## Pinning the Overture release

`fetch.sh` re-resolves the latest Overture release from S3 on every run. Set
`OVERTURE_RELEASE=<release>` to pin one instead and skip that lookup entirely. It
refuses to `sync` into a `data_dir` already populated from a *different* release,
so mixing two releases' parquet together takes an explicit `OVERTURE_RELEASE` (or
clearing the directory), not an accident.

## `tag_crs.py` and the `crs` metadata key

Any non-3857 build ends by running `tag_crs.py`, which writes a `crs` key into
the mbtiles metadata — the mbtiles header itself always says 3857, so downstream
tooling has no other way to know. It touches only that key; tippecanoe's
`bounds`/`center` are left alone. It's standard-library-only Python, so it runs
under any `python3` — set `PYTHON` to pick a different interpreter. To re-tag
without rebuilding:

```bash
python3 tag_crs.py 4087 /path/to/data_dir/building_polygon_4087.mbtiles
```

[`init.sh --contours`](../walkthroughs/init-sh.md) reuses this same script to tag
externally-produced, reprojected `contours_<srs>.mbtiles` files before bundling.

## Re-running

`shard.sh` skips files already done, and `fetch.sh`'s S3 download is an
`aws s3 sync` rather than a plain recursive copy, so the whole pipeline is safe to
re-run after an interruption — see [Concurrency](#concurrency) below for what
that guarantee depends on.

`tile.sh` builds each tileset at `<data_dir>/.partial/building_polygon_<srs>.mbtiles`
and moves it to `<data_dir>/building_polygon_<srs>.mbtiles` only once `tippecanoe`
has exited 0 and, for a reprojected build, `tag_crs.py` has tagged it. A
`building_polygon_<srs>.mbtiles` in the data dir is therefore always a finished
tileset: a `tile.sh` run that fails or is killed leaves the previous one (or
none) in place, and the next run overwrites the partial.

That matters because `init.sh --overture` decides by that file, one projection at
a time. A projection whose `building_polygon_<srs>.mbtiles` exists is skipped and
its file is bundled as it is. Only the projections whose file is missing are
passed to `fetch.sh` (as `SRS_LIST`) and tiled, so a rerun after one projection
failed doesn't shard and tile the others again. To rebuild a projection's
buildings, delete its file.

## Concurrency

`fetch.sh` and `tile.sh` coordinate through a single `flock` on
`<data_dir>/.lock` (see `lock.sh`): `fetch.sh` takes it **exclusive** (it's the
only writer to the parts dirs), `tile.sh` takes it **shared** (parallel
`tile.sh` runs for different projections have always been safe — see the
examples above — but neither may overlap with a `fetch.sh` pass, which would
still be reading/writing the same parts dir). Acquiring the lock fails fast
rather than blocking, so a second run against the same data dir gets an
immediate, actionable error instead of silently interleaving with the first one
and corrupting its `.fgb` shards:

```text
ERROR: could not acquire the exclusive lock on '/path/to/data_dir' (held by PID 12345).
       A concurrent fetch.sh/tile.sh run against this data dir corrupts its parts/*.fgb shards.
       See the 'Concurrency' section of rbt-schema/scripts/overture/README.md.
```

!!! warning "If you see this error"
    There really is another run in progress against the same data dir. Find it
    and either wait for it to finish or kill it:

    ```bash
    pgrep -af 'fetch.sh|shard.sh|tile.sh|duckdb|tippecanoe'
    ```

[`init.sh --overture`](../walkthroughs/init-sh.md) starts this pipeline in the
background and kills it (and its whole process tree, not just the immediate
subshell) if `init.sh` itself exits early for any other reason — including a
failure hours later at its own export step — so that no orphaned `fetch.sh` is
left running behind it to collide with a subsequent re-run. That protection only
covers `init.sh` exiting normally enough to run its own trap (including Ctrl-C),
though; a `kill -9` on `init.sh`'s own process, or a host crash, still bypasses
it and can leave the background pipeline running as an orphan. The lock above is
what turns that edge case into the loud error shown above on the next run,
instead of a second, silently corrupting writer.

A hard kill (`kill -9`, OOM, power loss) partway through a single `shard.sh`
worker is the ordinary case the "safe to re-run" claim above is about, and needs
no manual cleanup: `shard.sh`'s per-process temp file (`.<name>.<pid>.tmp`) is
simply left behind, and the next `fetch.sh` sweeps any such leftovers for a
projection before resharding it, since holding the exclusive lock guarantees
nothing else can be writing one at the same time.

## Reclaiming disk

There is one parts dir per projection, and each holds a full FlatGeobuf copy of
every building footprint, so at planet scale they dominate the pipeline's disk
use. `CLEAN_PARTS=true` makes `tile.sh` delete the parts dir it just consumed:

```bash
CLEAN_PARTS=true ./tile.sh /path/to/data_dir 4087   # removes parts_4087/ on success
```

It runs only after tiling (and `tag_crs.py`) succeed, so a failed build keeps its
shards to retry from. Nothing regenerates them afterwards, though — re-tiling
that projection later means re-sharding first, which is why this is opt-in
rather than the default. `overture-buildings/` (the downloaded parquet) is never
touched: it's shared by every projection, and re-downloading it costs far more
than re-sharding.

[`init.sh --overture-clean`](../walkthroughs/init-sh.md) turns this on for every
listed projection. It shrinks the footprint left behind during bundling, but not
the peak — `fetch.sh` shards every listed projection before tiling begins, so
all of them still coexist during that phase.

## Tuning

`shard.sh` runs one single-file DuckDB job per input; `xargs -P` sets how many
run at once (`fetch.sh`'s `jobs` argument). Three env vars control each worker:

| Variable | Default | Notes |
|---|---|---|
| `SHARD_THREADS` | `1` through `fetch.sh`, which sets it from its third argument; `4` when you run `shard.sh` yourself | DuckDB threads *per worker*. Keep at `1` when `-P` is high. |
| `SHARD_MEM` | `8GB` | DuckDB `memory_limit` *per worker*. |
| `SHARD_TMP` | `<datadir>/duck_tmp` | DuckDB spill dir, derived from the parts dir's parent. |

`SHARD_MEM` matters: DuckDB's own default is ~80% of **system** RAM, which every
concurrent worker would claim in full — so they exhaust RAM before any of them
spills. Budget roughly `RAM / -P` and leave headroom: `fetch.sh`'s default of 128
jobs at 8 GB each allows for far more RAM than most hosts have, so pass a smaller
`jobs` or set a smaller `SHARD_MEM`.

`tile.sh` raises its own open-file limit (soft `ulimit -n`) before invoking
tippecanoe, and logs the result to stderr. tippecanoe opens roughly ten
descriptors per reader while it sets up — one reader per host CPU — so a
many-core box can need more than the usual default of 1024; without this,
tippecanoe dies partway through setup with `open vertexfile ...: Too many open
files` (exit 111) before reading a single feature. (The same fix applies for the
Python CLI's own `abt/utils/rlimit.py`.) If a host's hard limit still can't go
high enough, set `TIPPECANOE_MAX_THREADS` to cap tippecanoe's reader pool (and
so its descriptor use) directly instead:

```bash
TIPPECANOE_MAX_THREADS=32 ./tile.sh /path/to/data_dir
```

## Integrating with the rest of the pipeline

Since `abt-tools.py` never invokes this pipeline itself, its output has to be
folded into a projection's tileset explicitly — by hand, via that
[`bundler`](bundler.md) run's `-q`/`--additional-mbtiles`:

```bash
python abt-tools.py bundler -w <working_dir> -s ../rbt-schema -p env \
  -q /path/to/data_dir/building_polygon_3857.mbtiles
```

or automatically via [`init.sh --overture`/`--overture-clean`](../walkthroughs/init-sh.md),
which fetch/tile Overture buildings in the background alongside the rest of the
pipeline and pass each projection's output to its matching `bundler` run
automatically.

## Land cover extract

`land_cover_extract.sh`, in the same directory, has nothing to do with buildings.
It builds the file that the `overture_land_cover` aux source downloads
(`import/aux_data/overture_land_cover.json`): Overture's small-scale land cover
band and its detailed urban areas, from one `base/land_cover` release. `import`
loads it as `aux_data.overture_land_cover`, which `009a_land_cover_small.sql` and
`007_builtup_area.sql` read.

No build runs the script. It's run once per Overture release, and its zip is hosted
for builds to download like any other aux source.

```bash
./land_cover_extract.sh /path/to/data_dir [jobs]
# -> data_dir/overture_land_cover.fgb           the extract
#    data_dir/overture_land_cover.fgb.release   the release it came from
#    data_dir/overture_land_cover_<release>.zip the two above, to host
```

- **It needs the `aws` CLI and a `python3` with the `duckdb` module.** Set `PYTHON`
  to use another interpreter.
- **`jobs` (default `32`) is the number of concurrent S3 requests** `aws s3 sync`
  downloads the parquet with.
- **The release is pinned.** It defaults to the release the hosted zip was built
  from. To move to a newer one, set `OVERTURE_RELEASE`, host the new zip, and point
  the aux config's `url` at it.
- **It downloads the whole land cover release first**, about 109 GB, into
  `data_dir/overture-land-cover-<release>/`. The rows it keeps are a few percent of
  the release but are spread through every parquet row group, so reading them
  straight from S3 fetches nearly all of it anyway, slowly. The local filter then
  takes minutes.
- **The parquet is deleted after a good extract** unless `KEEP_PARQUET=1`. The
  script reads and writes only `data_dir`.

## See also

- [Bundler](bundler.md) — the `-q`/`--additional-mbtiles` flag this pipeline's
  output is folded in through.
- [`init.sh` Orchestrator](../walkthroughs/init-sh.md) — `--overture`,
  `--overture-clean`, `--projections`, and `--contours` flags that automate this
  entire section.
- [Adding a Layer](../schema/adding-a-layer.md) — the `.skip` convention that
  disables the OSM-derived `building_polygon` layer in favor of this pipeline.
- [Planet walkthrough](../walkthroughs/planet.md) — Overture buildings in
  context as part of a full planet build.
- [Auxiliary Data](../schema/aux-data.md) — the aux config format that the land
  cover extract is downloaded through.
- [Troubleshooting](../reference/troubleshooting.md) — where `init.sh --overture`
  logs. Its sections cover [`Too many open files`](../reference/troubleshooting.md#export),
  which `tile.sh` can hit too, the [`init.sh` run lock](../reference/troubleshooting.md#initsh),
  and the [disk the shards take](../reference/troubleshooting.md#memory-and-disk).
