# Overture buildings pipeline

Standard (EPSG:3857):
```bash
./fetch.sh /path/to/data_dir [jobs] [shard_threads]
./tile.sh /path/to/data_dir
# -> data_dir/building_polygon_3857.mbtiles
```

`jobs` (default 128) is how many `shard.sh` workers run at once, and how many
requests `aws s3 sync` makes at once while it downloads the parquet
(`max_concurrent_requests`; the AWS CLI's own default is 10). `shard_threads`
(default 1) is duckdb's thread count in each worker. Each worker may use up to
`SHARD_MEM` of RAM, so size `jobs` to the host -- see "Tuning" below. `init.sh
--overture` passes its own `ABT_JOBS` (12 by default) as `jobs`.

Any other projected SRS (reprojected in `shard.sh` via the system `ogr2ogr`/PROJ,
then tippecanoe is told with `--projection=EPSG:3857` to read the resulting
metres as-is rather than reproject them again -- tippecanoe ignores a
FlatGeobuf's own header CRS regardless of what it says, so this flag, not the
header, is what actually governs). Substitute the EPSG code — e.g. 3395
(World Mercator) or 4087 (World Equidistant Cylindrical):
```bash
SRS=4087
mkdir -p /path/to/data_dir/parts_$SRS
export SHARD_THREADS=1 TARGET_SRS=$SRS
ls /path/to/data_dir/overture-buildings/*.parquet | xargs -P 24 -n 1 bash shard.sh /path/to/data_dir/parts_$SRS
./tile.sh /path/to/data_dir $SRS
# -> data_dir/building_polygon_4087.mbtiles
```

`fetch.sh` itself can drive several projections in one call instead of the manual
sharding above -- set `SRS_LIST` to a space-separated list (default `"3857"`) and
it shards once per entry, into `parts/` for `3857` and `parts_<srs>/` for anything
else:
```bash
SRS_LIST="3857 3395 4087" ./fetch.sh /path/to/data_dir [jobs]
./tile.sh /path/to/data_dir 3857
./tile.sh /path/to/data_dir 3395
./tile.sh /path/to/data_dir 4087
```
[`init.sh --overture`](https://github.com/ReleasableBasemapTiles/abt/blob/main/init.sh) runs this exact combination in the
background, for whichever projections `--projections` lists (default: all
three), and feeds each output to its matching bundler run automatically.
`--overture` also accepts the list directly as its own argument, as
shorthand for passing both flags -- `--overture "3857 4087"` is equivalent
to `--overture --projections "3857 4087"`. `--overture-clean` takes the
same shorthand.

`fetch.sh` re-resolves the latest Overture release from S3 on every run -- set
`OVERTURE_RELEASE=<release>` to pin one instead and skip that lookup entirely. It
refuses to `sync` into a `data_dir` already populated from a *different* release,
so mixing two releases' parquet together takes an explicit `OVERTURE_RELEASE`
(or clearing the directory), not an accident.

Any non-3857 build ends by running `tag_crs.py`, which writes a `crs` key into the
mbtiles metadata -- the header itself says 3857, so downstream has no other way to
know. It touches only that key; tippecanoe's `bounds`/`center` are left alone.
Standard library only, so it runs under any python3 -- set `PYTHON` to pick a
different interpreter. To re-tag without rebuilding:
```bash
python3 tag_crs.py 4087 /path/to/data_dir/building_polygon_4087.mbtiles
```

[`init.sh --contours`](https://github.com/ReleasableBasemapTiles/abt/blob/main/init.sh) reuses this same script to tag
externally-produced, reprojected `contours_<srs>.mbtiles` files before
bundling -- see [init.sh Orchestrator](https://ReleasableBasemapTiles.github.io/abt/walkthroughs/init-sh/#command-line-flags) for that flag.

Parts dir is `parts_<srs>` and output is `building_polygon_<srs>.mbtiles` -- every
projection uses the same extension, so it's the `crs` metadata row `tag_crs.py`
writes (see above), not the filename, that marks a build as not web mercator. The
layer name is always `building_polygon`. `shard.sh` skips files already done, and
`fetch.sh`'s S3 download is an `aws s3 sync` rather than a plain recursive copy,
so the whole pipeline is safe to re-run after an interruption -- see
"Concurrency" below for what that guarantee depends on.

`tile.sh` builds each tileset at `data_dir/.partial/building_polygon_<srs>.mbtiles`
and moves it to `data_dir/building_polygon_<srs>.mbtiles` only once `tippecanoe`
has exited 0 and, for a reprojected build, `tag_crs.py` has tagged it. A
`building_polygon_<srs>.mbtiles` in the data dir is therefore always a finished
tileset: a `tile.sh` run that fails or is killed leaves the previous one (or
none) in place, and the next run overwrites the partial. That matters because
`init.sh --overture` decides by that file, one projection at a time: a
projection whose file exists is skipped and its file is bundled as it is, and
only the projections whose file is missing are passed to `fetch.sh` (as
`SRS_LIST`) and tiled. To rebuild a projection's buildings, delete its file.

`area` is always `ST_Area_Spheroid` off the source WGS84 geometry, so the zoom
filters in `tile.sh` mean the same thing in every projection.

Both `shard.sh`'s `TARGET_SRS` and `tile.sh`'s `srs` argument accept any numeric
EPSG code, not just 3395/4087 -- each rejects a non-numeric value outright rather
than silently mishandling a typo.

## PROJ version agreement

PROJ 9.8.0 added the ellipsoidal Equidistant Cylindrical method (EPSG:1028) --
see [PROJ#4654](https://github.com/OSGeo/PROJ/issues/4654) -- fixing a northing
error of tens of kilometers that older PROJ's spherical-only formulas produced
for EPSG:4087-style codes. DuckDB's bundled PROJ (9.1.1 as of duckdb 1.5.5)
predates that fix; this is exactly why `shard.sh` reprojects non-4326
`TARGET_SRS` through the system `ogr2ogr`/PROJ instead of DuckDB's own
`ST_Transform` -- see "Other projections" above. `abtv2-tools/env.yaml` pins
`proj>=9.8` so that engine stays correct too.

`check_proj_agreement.py` verifies this agreement at runtime: it transforms a
handful of fixed control points via every engine it can reach on this box and
compares each against `pyproj` (required). It fails if either engine that
actually reprojects disagrees by more than 1mm (`PROJ_AGREEMENT_TOLERANCE_M`
to change that): the GDAL behind the `ogr2ogr` on PATH, probed through the
`gdaltransform` next to it, and Postgres/PostGIS. `duckdb` is probed too, but
only reported, since it never reprojects; its bundled PROJ would otherwise
fail every 4087 run. Each engine is skipped, not failed, if unreachable. The
check refuses to run at all if `pyproj` itself links PROJ older than 9.8,
since a stale reference would agree with an equally stale GDAL:

```bash
python check_proj_agreement.py 4087 [3395 ...]
```

[`init.sh`](https://github.com/ReleasableBasemapTiles/abt/blob/main/init.sh) runs this for every non-3857 entry in
`--projections`, before either the background Overture pipeline or `[4/7]
export` starts -- see [init.sh Orchestrator](https://ReleasableBasemapTiles.github.io/abt/walkthroughs/init-sh/#command-line-flags).

## Concurrency

`fetch.sh` and `tile.sh` coordinate through a single `flock` on
`<data_dir>/.lock` (see `lock.sh`): `fetch.sh` takes it **exclusive** (it's
the only writer to the parts dirs), `tile.sh` takes it **shared** (parallel
`tile.sh` runs for different projections have always been safe -- see the
examples above -- but neither may overlap with a `fetch.sh` pass, which
would still be reading/writing the same parts dir). Acquiring the lock
fails fast rather than blocking, so a second run against the same data dir
gets an immediate, actionable error instead of silently interleaving with
the first one and corrupting its `.fgb` shards:

```
ERROR: could not acquire the exclusive lock on '/path/to/data_dir' (held by PID 12345).
       A concurrent fetch.sh/tile.sh run against this data dir corrupts its parts/*.fgb shards.
       See the 'Concurrency' section of rbt-schema/scripts/overture/README.md.
```

If you see this, there really is another run in progress against the same
data dir. Find it and either wait for it to finish or kill it:
```bash
pgrep -af 'fetch.sh|shard.sh|tile.sh|duckdb|tippecanoe'
```

[`init.sh --overture`](https://github.com/ReleasableBasemapTiles/abt/blob/main/init.sh) starts this pipeline in the
background and kills it (and its whole process tree, not just the
immediate subshell) if `init.sh` itself exits early for any other reason --
including a failure hours later at `[4/7] export` -- so that no longer
leaves an orphaned `fetch.sh` running behind it to collide with a
subsequent re-run. That protection only covers `init.sh` exiting normally
enough to run its own trap (including Ctrl-C), though; a `kill -9` on
`init.sh`'s own process, or a host crash, still bypasses it and can leave
the background pipeline running as an orphan. The lock above is what turns
that edge case into the loud error shown above on the next run, instead of
a second, silently corrupting writer.

A hard kill (`kill -9`, OOM, power loss) partway through a single `shard.sh`
worker is the ordinary case the "safe to re-run" claim above is about, and
needs no manual cleanup: `shard.sh`'s per-process temp file
(`.<name>.<pid>.tmp`) is simply left behind, and the next `fetch.sh` sweeps
any such leftovers for a projection before resharding it, since holding the
exclusive lock guarantees nothing else can be writing one at the same time.

## Reclaiming disk

There is one parts dir per projection and each holds a full FlatGeobuf copy of
every building footprint, so at planet scale they dominate the pipeline's disk
use. `CLEAN_PARTS=true` makes `tile.sh` delete the parts dir it just consumed:
```bash
CLEAN_PARTS=true ./tile.sh /path/to/data_dir 4087   # removes parts_4087/ on success
```
It runs only after tiling (and `tag_crs.py`) succeed, so a failed build keeps its
shards to retry from. Nothing regenerates them afterwards, though -- re-tiling
that projection later means re-sharding first, which is why this is opt-in rather
than the default. `overture-buildings/` (the downloaded parquet) is never touched:
it is shared by every projection, and re-downloading it costs far more than
re-sharding.

[`init.sh --overture-clean`](https://github.com/ReleasableBasemapTiles/abt/blob/main/init.sh) turns this on for every listed
projection. It shrinks the footprint left behind during bundling, but not the
peak -- `fetch.sh` shards every listed projection before tiling begins, so all
of them still coexist during that phase.

## Tuning

`shard.sh` runs one single-file duckdb job per input; `xargs -P` sets how many run
at once (`fetch.sh`'s `jobs` argument). Three env vars per worker:

| var | default | notes |
|---|---|---|
| `SHARD_THREADS` | 1 through `fetch.sh`, which sets it from its third argument; 4 when you run `shard.sh` yourself | duckdb threads *per worker*. Keep at 1 when `-P` is high. |
| `SHARD_MEM` | 8GB | duckdb `memory_limit` *per worker*. |
| `SHARD_TMP` | `<datadir>/duck_tmp` | duckdb spill dir, derived from the parts dir's parent. |

`SHARD_MEM` matters: duckdb's own default is ~80% of **system** RAM, which every
concurrent worker would claim in full, so they exhaust RAM before any of them
spills. Budget roughly `RAM / -P` and leave headroom: `fetch.sh`'s default of 128
jobs at 8 GB each allows for far more RAM than most hosts have, so pass a smaller
`jobs` or set a smaller `SHARD_MEM`.

`tile.sh` raises its own open-file limit (soft `ulimit -n`) before invoking
tippecanoe, and logs the result to stderr. tippecanoe opens roughly ten
descriptors per reader while it sets up, one reader per host CPU, so a
many-core box can need more than the usual default of 1024 -- without this,
tippecanoe dies partway through setup with `open vertexfile ...: Too many
open files` (exit 111) before reading a single feature. Same fix as
`abt/utils/rlimit.py` applies for the Python CLI. If a host's hard limit
still can't go high enough, set `TIPPECANOE_MAX_THREADS` to cap tippecanoe's
reader pool (and so its descriptor use) directly instead:
```bash
TIPPECANOE_MAX_THREADS=32 ./tile.sh /path/to/data_dir
```

# Overture land cover extract

`land_cover_extract.sh` builds the extract that
`import/aux_data/overture_land_cover.json` downloads: Overture's small-scale
land cover band and its detailed urban areas, from one `base/land_cover`
release. It runs once per release, outside the pipeline, and its zip is
hosted for builds to download like any other aux source. The pipeline itself
never reads Overture land cover.
```bash
./land_cover_extract.sh /path/to/data_dir [jobs]
# -> data_dir/overture_land_cover.fgb (+ .release)
#    data_dir/overture_land_cover_<release>.zip, to host
```

`jobs` (default 32) is the number of concurrent S3 requests the download
makes. The script needs the `aws` CLI and a `python3` with the `duckdb`
module; set `PYTHON` to use another interpreter.

The release defaults to the one the hosted zip was built from; set
`OVERTURE_RELEASE` to extract another, then host its zip and update the aux
config's `url`. The rows kept (~4% of the ~109 GB release) are spread
through every parquet row group, so streaming them from S3 means fetching
nearly all of it at DuckDB's ~7 MB/s: hours. The script downloads the
parquet with `aws s3 sync` instead, which saturates the link, and runs the
filter locally in minutes.

The script only touches `data_dir`. The parquet (~109 GB) is deleted after a
good extract unless `KEEP_PARQUET=1`.
