#!/usr/bin/env bash
set -euo pipefail

# --- args ---
# --overture also fetches+tiles Overture buildings in the background (see
# rbt-schema/scripts/overture/README.md) and folds the result into each of
# the bundler runs below via -q/--additional-mbtiles. Optionally takes a
# space-separated EPSG code list as its own argument, e.g.
# --overture "3857 4087", equivalent to also passing --projections with
# that same list -- omit it to use --projections/its default instead.
# --overture-clean additionally deletes each projection's .fgb shards as soon
# as that projection is tiled, trading re-shard work on a later re-run for a
# much smaller disk footprint. Accepts the same optional projection-list
# argument as --overture.
# --projections overrides which EPSG codes [4/7]-[7/7] run for (space-
# separated, default "3857 3395 4087"). 3857 is the one case every derived
# path below special-cases (see workspace_for and friends); any other value
# is assumed metres-based and run through --projection-override, same as
# 3395/4087 always were.
# Every build has the contours in it: one standalone tileset per projection,
# built outside this repository, folded into that projection's bundle via -q
# (alongside Overture buildings if enabled). A run downloads them, as
# <ABT_CONTOURS_S3>/contours_<srs>.mbtiles, before its first stage (see
# CONTOURS_S3 below). --contours names a directory that already holds
# contours_<srs>.mbtiles instead, and then nothing is downloaded. With
# neither, the run stops before it starts any work.
# --from export skips [1/7]-[3/7] (download/import/carto) and jumps straight
# to [4/7], after a preflight verifies with ogrinfo that every projection's
# workspace already holds a complete, readable .fgb for each export layer --
# see the preflight below. Aborts up front, before touching Postgres or
# launching --overture's background pipeline, if any .fgb is missing or
# unreadable. Defaults to "download", i.e. the full pipeline from the top.
# --publish makes [7/7] write to S3. Without it [7/7] is a dry run: it checks
# the build and prints what publishing would do. A release is 3857, 3395 and
# 4087 together, so --publish needs all three listed. It also makes [1/7]
# save the aux downloads to the S3 cache (see AUX_CACHE below): the one other
# thing a run writes to S3, and like the release only under --publish.
# --no-upload stops after [6/7]: no publish step at all, not even the dry
# run, so nothing reads the bucket.
# --join-tool picks the program every [5/7] bundler joins the layers with:
# tile-join (the default, tippecanoe's) or tilejoin-rs, which runs
# abt-tilejoin (abtv2-tools/tilejoin-rs/). abt-tilejoin is experimental: it
# was measured on a laptop test set and has not joined a planet. It stops if
# two inputs bring a layer of the same name, where tile-join merges them.
# --lite also cuts the finished 3857 bundle into the RBT-LITE variants at
# [6/7]: RBT-LITE-Z10 (z0-z10) and RBT-LITE-Z9 (z0-z9), for programs that
# need a small RBT.mbtiles. They are cut from joined.mbtiles with
# `abt-tools.py trim`, not bundled again, and land in the 3857 workspace as
# bundled/variants/<variant>/RBT.mbtiles. Nothing publishes them yet, and
# the terrain each variant pairs with isn't made here (this pipeline doesn't
# build terrain). Needs 3857 in --projections.
# -h/--help prints the flags and the environment variables (see config).
usage() {
    cat <<'USAGE'
Usage: init.sh [options]

Runs download, import and carto once, then export and bundler for each
projection, the projections in parallel, then converts the 3857 and 4087
bundles to PMTiles and plans a publish to the S3 release layout. Nothing is
written to S3 without --publish. Only one init.sh can run per run directory
(ABT_RUN_DIR) at a time; a second exits before starting any work.

Every build has the contours bundled in. A run first downloads
<ABT_CONTOURS_S3>/contours_<srs>.mbtiles for each projection, which
needs the AWS CLI and credentials that can read it; --contours <dir> uses
local files instead. With neither, the run stops before starting any work.

An aux source whose own host is down is taken from the newest copy of it in
the S3 cache (ABT_AUX_CACHE), and the download step ends by naming every such
file. That read needs AWS credentials; without them the source fails the run,
as it did before there was a cache.
See docs/walkthroughs/init-sh.md.

Options:
  --projections "<codes>"       EPSG codes to export and bundle
                                (default "3857 3395 4087")
  --from download|export        download (the default) runs every stage;
                                export reuses each projection's .fgb files
                                and starts at export
  --overture ["<codes>"]        Also fetch and tile Overture buildings in the
                                background and bundle them in; a list sets
                                --projections too
  --overture-clean ["<codes>"]  As --overture, deleting each projection's
                                shards once it's tiled
  --contours <dir>              Bundle <dir>/contours_<srs>.mbtiles in, in
                                place of the contours downloaded from
                                ABT_CONTOURS_S3
  --publish                     Publish the build to S3: move the release in
                                latest/ to releases/, upload this one. Needs
                                all of 3857 3395 4087, and a styles version:
                                ABT_STYLES_VERSION, or else the one found for
                                it. Without it the last step is a dry run. Also
                                saves the aux downloads to the S3 cache, as
                                <ABT_AUX_CACHE>/<ABT_DATA_VERSION>/
  --no-upload                   Skip the publish step, dry run included
  --lite                        Also cut the finished 3857 bundle into the
                                RBT-LITE variants: RBT-LITE-Z10 (zooms 0-10)
                                and RBT-LITE-Z9 (zooms 0-9), as
                                bundled/variants/<variant>/RBT.mbtiles in the
                                3857 working directory. Not published. Needs
                                3857 in --projections
  --join-tool tile-join|tilejoin-rs
                                What the bundler joins the layers with:
                                tile-join (the default), or tilejoin-rs to
                                run abt-tilejoin, which is experimental
  -h, --help                    Show this help

Environment variables (default in brackets):
  ABT_WORKSPACE_DIR     Data root [/rbt]
  ABT_RUN_DIR           3857's working directory; each other projection's
                        is <dir>-<srs> [$ABT_WORKSPACE_DIR/run-planet]
  ABT_OVERTURE_DIR      Overture's working directory
                        [$ABT_WORKSPACE_DIR/overture]
  ABT_SCHEMA_DIR        Schema directory [rbt-schema next to init.sh]
  ABT_TOOLS             The CLI [abtv2-tools/abt-tools.py next to init.sh]
  ABT_JOBS              Workers per stage, and per projection [12]
  ABT_S3_BUCKET_PREFIX  Root of the release layout (latest/, releases/)
                        [s3://releasable-basemap-tiles]
  ABT_AUX_CACHE         S3 cache of the aux downloads, read when a source is
                        down and written by --publish; set it empty for no
                        cache [$ABT_S3_BUCKET_PREFIX/aux-cache]
  ABT_CONTOURS_S3       S3 folder of the contours every build bundles in,
                        one address for every projection: each is read as
                        <folder>/contours_<srs>.mbtiles and downloaded to
                        <ABT_RUN_DIR>/contours on every run. Required
                        unless --contours is passed [no default]
  ABT_DATA_VERSION      Version stamped on every bundle and published,
                        YYYY-MM-DD.N [today's UTC date, with .0]
  ABT_STYLES_VERSION    Styles version for the manifest, for --publish [the
                        one in latest/manifest.json, else the version of
                        the published RBT-GRAY style]
  ABT_SCHEMA_VERSION    Schema version for the manifest [this checkout's
                        git tag]
  ABT_IO_ENV_FILE       Tool I/O settings sourced before the first stage,
                        where the file is there: what setup_ubuntu.sh
                        writes for GDAL, SQLite and imposm. Set it empty to
                        source nothing [/etc/profile.d/99-abt-io-tuning.sh]
  AWS_DEFAULT_REGION    Region for the AWS calls [us-east-1]
  PYTHON                Python interpreter [python]
  PG_HOST PG_PORT PG_USER PG_PASSWORD PG_DB
                        Postgres connection, named as in setup_ubuntu.sh
                        [127.0.0.1 5432 rbt rbt rbt]
USAGE
}

# Exits unless the option in $1 was given a value ($2), so a trailing
# `--contours` fails with a message instead of set -u's "unbound variable".
need_value() {
    if [[ -z "$2" || "$2" == --* ]]; then
        echo "ERROR: $1 needs a value (see --help)" >&2
        exit 1
    fi
}

RUN_OVERTURE=false
CLEAN_OVERTURE_PARTS=false
PROJECTIONS=(3857 3395 4087)
CONTOURS_DIR=""
START_STAGE="download"
UPLOAD=true
PUBLISH=false
JOIN_TOOL="tile-join"
LITE=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --overture)
            RUN_OVERTURE=true
            # Optional shorthand: `--overture "3857 4087"` sets PROJECTIONS
            # directly, equivalent to `--overture --projections "3857 4087"`.
            # Only consumed when the next argument doesn't look like a flag,
            # so bare `--overture --contours ...` (no list) still parses.
            if [[ $# -ge 2 && "${2-}" != --* ]]; then
                read -r -a PROJECTIONS <<< "$2"
                shift 2
            else
                shift
            fi
            ;;
        --overture-clean)
            # Implies --overture: cleaning up after a pipeline that didn't run
            # would be a no-op, so this is accepted on its own. Same optional
            # projection-list shorthand as --overture, above.
            RUN_OVERTURE=true
            CLEAN_OVERTURE_PARTS=true
            if [[ $# -ge 2 && "${2-}" != --* ]]; then
                read -r -a PROJECTIONS <<< "$2"
                shift 2
            else
                shift
            fi
            ;;
        --projections)
            need_value "$1" "${2-}"
            read -r -a PROJECTIONS <<< "$2"
            shift 2
            ;;
        --contours)
            need_value "$1" "${2-}"
            CONTOURS_DIR="$2"
            shift 2
            ;;
        --from)
            need_value "$1" "${2-}"
            START_STAGE="$2"
            shift 2
            ;;
        --no-upload)
            UPLOAD=false
            shift
            ;;
        --publish)
            PUBLISH=true
            shift
            ;;
        --lite)
            LITE=true
            shift
            ;;
        --join-tool)
            need_value "$1" "${2-}"
            JOIN_TOOL="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "unknown option: $1 (see --help)" >&2
            exit 1
            ;;
    esac
done

if [[ "${#PROJECTIONS[@]}" -eq 0 ]]; then
    echo "ERROR: --projections must list at least one EPSG code" >&2
    exit 1
fi
for srs in "${PROJECTIONS[@]}"; do
    if [[ ! "$srs" =~ ^[0-9]+$ ]]; then
        echo "ERROR: --projections entries must be numeric EPSG codes (e.g. 3857 3395 4087), got '$srs'" >&2
        exit 1
    fi
done
case "$START_STAGE" in
    download|export) ;;
    *)
        echo "ERROR: --from must be 'download' (default) or 'export', got '$START_STAGE'" >&2
        exit 1
        ;;
esac
case "$JOIN_TOOL" in
    tile-join|tilejoin-rs) ;;
    *)
        echo "ERROR: --join-tool must be 'tile-join' (default) or 'tilejoin-rs', got '$JOIN_TOOL'" >&2
        exit 1
        ;;
esac
if [[ "$PUBLISH" == true && "$UPLOAD" != true ]]; then
    echo "ERROR: --publish and --no-upload contradict each other" >&2
    exit 1
fi

# A release is these three projections together (abt/publish.py's
# RELEASE_FILES), so only a run that builds exactly this set can be
# published; any other list still builds, and [7/7] says why it stops there.
RELEASE_PROJECTIONS="3395 3857 4087"
# sort, not sort -u: a code listed twice runs twice in one working directory,
# and that isn't a build to publish.
listed_projections="$(printf '%s\n' "${PROJECTIONS[@]}" | sort | tr '\n' ' ')"
if [[ "${listed_projections% }" == "$RELEASE_PROJECTIONS" ]]; then
    IS_RELEASE_SET=true
else
    IS_RELEASE_SET=false
fi
if [[ "$PUBLISH" == true && "$IS_RELEASE_SET" != true ]]; then
    echo "ERROR: --publish needs --projections to be 3857 3395 4087, the three a release is made of (got '${PROJECTIONS[*]}')" >&2
    exit 1
fi
# --lite cuts the 3857 bundle, so a run without 3857 would only fail at
# [6/7], after hours of building; it stops here instead.
if [[ "$LITE" == true && " ${PROJECTIONS[*]} " != *" 3857 "* ]]; then
    echo "ERROR: --lite cuts the 3857 bundle, but --projections doesn't list 3857 (got '${PROJECTIONS[*]}')" >&2
    exit 1
fi
# The RBT-LITE variants --lite cuts at [6/7], as <name>:<max zoom>.
LITE_VARIANTS=(RBT-LITE-Z10:10 RBT-LITE-Z9:9)
# The projections that also ship a PMTiles archive, converted at [6/7].
PMTILES_PROJECTIONS=()
for srs in "${PROJECTIONS[@]}"; do
    [[ "$srs" != 3857 && "$srs" != 4087 ]] || PMTILES_PROJECTIONS+=("$srs")
done

# --- config ---
# Everything but PROVIDER, KIND and ZOOM can be overridden from the
# environment (see usage above), under setup_ubuntu.sh's names where it has
# one: a host set up with, say, ABT_WORKSPACE_DIR=/data or PG_DB=planet runs
# init.sh with the same values. The code paths default to this checkout,
# wherever it is, and the data paths to $ABT_WORKSPACE_DIR -- at /rbt, as
# setup_ubuntu.sh lays a host out, both come to what they always were.
INIT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ABT_WORKSPACE_DIR="${ABT_WORKSPACE_DIR:-/rbt}"
ABT_TOOLS="${ABT_TOOLS:-$INIT_DIR/abtv2-tools/abt-tools.py}"
WORKSPACE="${ABT_RUN_DIR:-$ABT_WORKSPACE_DIR/run-planet}"
# No trailing slash. Every other projection's directory is "$WORKSPACE-<srs>",
# and publish works the same names out from the path, where /data/run/ and
# /data/run are one directory: left on, this script would build 3395 in
# /data/run/-3395 and publish would look for it in /data/run-3395.
while [[ "$WORKSPACE" == */ && "$WORKSPACE" != / ]]; do
    WORKSPACE="${WORKSPACE%/}"
done
SCHEMA="${ABT_SCHEMA_DIR:-$INIT_DIR/rbt-schema}"
JOBS="${ABT_JOBS:-12}"
# Exported because the Overture scripts read it too.
export PYTHON="${PYTHON:-python}"
PROVIDER="env"
KIND="planet"
ZOOM=13
# Root of the release layout [7/7] publishes to: latest/<srs>/RBT.* and
# releases/<data version>/ (see abt/publish.py). A Requester Pays bucket.
S3_BUCKET_PREFIX="${ABT_S3_BUCKET_PREFIX:-s3://releasable-basemap-tiles}"
# Where [1/7] keeps dated snapshots of the aux downloads, one folder per data
# version (see abt/download/aux_cache.py). The aux sources are other people's
# servers, and one of them being down used to stop a planet build at its
# first step: download now takes that source from the newest snapshot holding
# it and says so. Beside the release layout by default; `-` rather than `:-`,
# so an ABT_AUX_CACHE set to nothing means no cache.
AUX_CACHE="${ABT_AUX_CACHE-${S3_BUCKET_PREFIX%/}/aux-cache}"
# One data version for the whole run, fixed here rather than left to each
# bundler's own default (the UTC date it starts on): the three bundlers start
# together but can straddle midnight UTC, and publish refuses bundles that
# disagree. Fixing it up front is also what lets --publish's preflight check,
# before any work, that this version isn't already in the bucket. Exported
# because bundler and publish both read it.
export ABT_DATA_VERSION="${ABT_DATA_VERSION:-$(date -u +%Y-%m-%d).0}"
# Only read when --overture is passed.
OVERTURE_DIR="${ABT_OVERTURE_DIR:-$ABT_WORKSPACE_DIR/overture}"
OVERTURE_SCRIPTS="$SCHEMA/scripts/overture"
# Where the contours come from: one S3 folder that holds every projection's
# standalone tileset side by side, as <root>/contours_<srs>.mbtiles. That is
# the layout a --contours directory has, so the operator names one address
# and the script works out each projection's object from it (a trailing
# slash is dropped). They used to reach a build only when --contours was
# passed, with files put in place by hand, and a run without the flag
# published a release with no contours and said nothing. Now every run
# downloads them (below, once the run lock is held) unless --contours names
# local files. No default, on purpose: the bucket is private and this
# repository is public, so the host names it, and a run given neither stops
# here rather than build without contours.
CONTOURS_S3="${ABT_CONTOURS_S3:-}"
while [[ "$CONTOURS_S3" == */ ]]; do
    CONTOURS_S3="${CONTOURS_S3%/}"
done
if [[ -n "$CONTOURS_DIR" ]]; then
    CONTOURS_FROM_S3=false
elif [[ -z "$CONTOURS_S3" ]]; then
    echo "ERROR: every build bundles the contours in, and this run was given none: set ABT_CONTOURS_S3 to the S3 folder" >&2
    echo "       that holds contours_<srs>.mbtiles, or pass --contours <dir> for files already on this host" >&2
    exit 1
elif [[ ! "$CONTOURS_S3" =~ ^s3://[^/]+ ]]; then
    echo "ERROR: ABT_CONTOURS_S3 must be an S3 address, s3://<bucket>[/<prefix>] (got '$CONTOURS_S3')" >&2
    exit 1
else
    CONTOURS_FROM_S3=true
    # In the run directory, so the run lock below covers the download, and
    # a directory an operator keeps contours in for --contours (the docs'
    # /rbt/contours, say) is never written to.
    CONTOURS_DIR="$WORKSPACE/contours"
fi

if [[ ! "$JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: ABT_JOBS must be a positive whole number, got '$JOBS'" >&2
    exit 1
fi
if [[ ! "$ABT_DATA_VERSION" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+$ ]]; then
    echo "ERROR: ABT_DATA_VERSION must look like YYYY-MM-DD.N, e.g. 2026-10-08.0 (got '$ABT_DATA_VERSION')" >&2
    exit 1
fi
command -v "$PYTHON" >/dev/null 2>&1 || { echo "ERROR: $PYTHON is not on PATH (activate the abtv2 env, or set PYTHON)" >&2; exit 1; }
[[ -f "$ABT_TOOLS" ]] || { echo "ERROR: no abt-tools.py at $ABT_TOOLS (set ABT_TOOLS)" >&2; exit 1; }
[[ -d "$SCHEMA/export" ]] || { echo "ERROR: no export/ directory in $SCHEMA, so it isn't rbt-schema (set ABT_SCHEMA_DIR)" >&2; exit 1; }

# Per-projection paths, derived by convention from the EPSG code instead of
# one hardcoded variable per projection. 3857 (Web Mercator, the default) is
# the one case every derived path below special-cases: its workspace keeps
# the unsuffixed $WORKSPACE (the box's already-populated default must keep
# working), while every other projection gets its own $WORKSPACE-<srs> tree.
workspace_for() {
    if [[ "$1" == 3857 ]]; then echo "$WORKSPACE"; else echo "$WORKSPACE-$1"; fi
}

overture_for() {
    echo "$OVERTURE_DIR/building_polygon_$1.mbtiles"
}

# Prints each listed projection whose Overture buildings output isn't there
# yet -- used below to fetch and tile only those, while every projection's
# file, old or new, is still folded into [5/7] via -q. tile.sh itself always
# runs tippecanoe with --force and has no such check, so without this a
# re-run of --overture (e.g. alongside --from export) would re-tile
# buildings from scratch every time. Per projection rather than all or
# nothing: a run that stopped with one projection tiled used to start all of
# them again, and with --overture-clean had to shard the finished one again
# too. Existence is enough to go on: tile.sh builds under .partial/ and
# moves the tileset to this name only once it's finished, so a run
# cleanup_overture killed leaves nothing here.
overture_untiled() {
    local srs
    for srs in "${PROJECTIONS[@]}"; do
        [[ -f "$(overture_for "$srs")" ]] || echo "$srs"
    done
}

contours_for() {
    echo "$CONTOURS_DIR/contours_$1.mbtiles"
}

# The object a projection's contours are downloaded from, and where the
# download is written until it has been checked (see the download below).
contours_source_for() {
    echo "$CONTOURS_S3/contours_$1.mbtiles"
}

contours_partial_for() {
    echo "$CONTOURS_DIR/.partial/contours_$1.mbtiles"
}

# The connection every stage uses (-p env). Set from PG_* rather than taken
# from any PG* already exported, so a shell still pointed at another
# database (the Norway walkthrough's, say) can't send this build into it.
export PGHOST="${PG_HOST:-127.0.0.1}"
export PGPORT="${PG_PORT:-5432}"
export PGUSER="${PG_USER:-rbt}"
export PGPASSWORD="${PG_PASSWORD:-rbt}"
export PGDATABASE="${PG_DB:-rbt}"

# Region for the AWS calls ([7/7], and --overture's aws CLI): the one
# already exported, else us-east-1. Both follow S3's redirect to a bucket in
# another region.
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"

# The tool I/O settings setup_ubuntu.sh writes for login shells: ogr2ogr's
# fetch size, GDAL's and SQLite's temp directory, imposm's cache config.
# Sourced here because a build started from cron, a systemd unit or
# `ssh host 'bash init.sh'` is not a login shell: it ran with ogr2ogr's
# 500-row fetches and its temp files on the root disk, and nothing said so.
# The file sets only what isn't set already, so a value exported for this
# run wins (a file from an older setup_ubuntu.sh assigns outright, until
# that script is re-run). `-` rather than `:-`, so ABT_IO_ENV_FILE set to nothing sources
# nothing. Without nounset while it's read: /etc/profile sources it that
# way, and a line added by hand that works there must not stop a build.
IO_ENV_FILE="${ABT_IO_ENV_FILE-/etc/profile.d/99-abt-io-tuning.sh}"
IO_SETTINGS=(OGR_PG_CURSOR_PAGE OGR_SQLITE_CACHE OGR_SQLITE_SYNCHRONOUS CPL_TMPDIR SQLITE_TMPDIR IMPOSM_CACHE_CONFIG PYTHON_JIT)
if [[ -n "$IO_ENV_FILE" && -r "$IO_ENV_FILE" ]]; then
    set +u
    # shellcheck source=/dev/null
    . "$IO_ENV_FILE"
    set -u
    io_settings_from="from $IO_ENV_FILE"
elif [[ -n "$IO_ENV_FILE" ]]; then
    io_settings_from="(no $IO_ENV_FILE on this host, so the tools' own defaults unless set here)"
else
    io_settings_from="(ABT_IO_ENV_FILE is empty, so none sourced)"
fi
io_settings=""
for name in "${IO_SETTINGS[@]}"; do
    io_settings+=" $name=${!name-(unset)}"
done
echo "[config] tool I/O settings $io_settings_from:$io_settings"

# No AWS credential variables are checked here. [7/7] goes through boto3's
# own credential chain (environment, profile, instance role), so long-lived
# keys with no AWS_SESSION_TOKEN work, and a run without --publish needs no
# credentials at all: its dry run says it could not read the bucket and
# carries on. With --publish, credentials are proved by using them, in the
# publish preflight further down.

# Same fail-fast rationale as the other tool checks, for [6/7]: without this
# a host that was set up before setup_ubuntu.sh installed pmtiles would only
# find out after the bundler, a day or more in.
if [[ "${#PMTILES_PROJECTIONS[@]}" -gt 0 ]]; then
    command -v pmtiles >/dev/null 2>&1 || { echo "pmtiles is required to convert the ${PMTILES_PROJECTIONS[*]} bundle(s) at [6/7] but was not found on PATH (setup_ubuntu.sh installs it)" >&2; exit 1; }
fi

# Same fail-fast rationale again, for [5/7] under --join-tool tilejoin-rs:
# the bundler would only fail to start abt-tilejoin once every export had
# finished. Nothing checks for tile-join here, as nothing did before the
# flag: it is installed with tippecanoe, which [4/7] needs first.
if [[ "$JOIN_TOOL" == tilejoin-rs ]]; then
    command -v abt-tilejoin >/dev/null 2>&1 || { echo "abt-tilejoin is required for --join-tool tilejoin-rs but was not found on PATH (setup_ubuntu.sh builds it from abtv2-tools/tilejoin-rs unless INSTALL_TILEJOIN=false)" >&2; exit 1; }
fi

# Same fail-fast rationale again, for the Overture pipeline's own
# dependencies. Only this pipeline needs duckdb:
# setup_ubuntu.sh installs it unless INSTALL_DUCKDB=false, and a host set up
# by hand may not have it. The pipeline runs in the background (see below),
# so a missing binary would otherwise only surface in
# $OVERTURE_DIR/overture.log at the [5/7] wait_jobs join instead of here.
# ogr2ogr (from the same GDAL install --from export's own ogrinfo check
# below already relies on) is what shard.sh now uses to reproject non-3857
# targets -- see rbt-schema/scripts/overture/README.md's "Other projections"
# section for why DuckDB's own bundled PROJ can't be trusted for that.
if [[ "$RUN_OVERTURE" == true ]]; then
    command -v duckdb >/dev/null 2>&1 || { echo "duckdb is required for --overture but was not found on PATH" >&2; exit 1; }
    command -v aws >/dev/null 2>&1 || { echo "aws CLI is required for --overture but was not found on PATH" >&2; exit 1; }
    command -v ogr2ogr >/dev/null 2>&1 || { echo "ogr2ogr is required for --overture but was not found on PATH" >&2; exit 1; }
fi

# Same fail-fast rationale again, for the contours, which every run bundles
# in: sqlite3 reads each file's crs below, and aws downloads them unless
# --contours named local files. Without this a host set up with
# INSTALL_AWSCLI=false, or by hand, would only find out once the lock was
# held and the download started.
command -v sqlite3 >/dev/null 2>&1 || { echo "sqlite3 is required to check the contours but was not found on PATH" >&2; exit 1; }
if [[ "$CONTOURS_FROM_S3" == true ]]; then
    command -v aws >/dev/null 2>&1 || { echo "aws CLI is required to download the contours from $CONTOURS_S3 but was not found on PATH (setup_ubuntu.sh installs it unless INSTALL_AWSCLI=false; --contours <dir> bundles local files instead)" >&2; exit 1; }
fi

# Checks one contours file's crs against the projection it is to be bundled
# as, here rather than left to the bundler: an untagged reprojected contours
# file would otherwise only surface as a bundler ValueError at [5/7], hours
# in. 3857 contours must carry no crs row, matching the convention
# Overture/export output already follow for the default projection; non-3857
# contours get tagged in place if bare, or rejected if already tagged with
# some other EPSG code than requested. $3 is what the messages call the
# file: the object it was downloaded from, where it was. Every failure
# returns 1 explicitly, because a caller that tests the result switches
# set -e off in here, and a file sqlite3 can't read (a download cut short,
# say) would otherwise pass as one with no crs row.
check_contours_crs() {
    local srs="$1" contours_file="$2" shown="${3:-$2}" current_crs
    current_crs="$(sqlite3 "$contours_file" "SELECT value FROM metadata WHERE name = 'crs';")" || {
        echo "ERROR: could not read the metadata of $shown (above): not an mbtiles, or not all of one" >&2
        return 1
    }
    if [[ "$srs" == 3857 ]]; then
        if [[ -n "$current_crs" ]]; then
            echo "ERROR: $shown claims crs=$current_crs but 3857 inputs must carry no crs row" >&2
            return 1
        fi
    elif [[ -z "$current_crs" ]]; then
        echo "[contours] tagging $contours_file as EPSG:$srs"
        "$PYTHON" "$OVERTURE_SCRIPTS/tag_crs.py" "$srs" "$contours_file" || return 1
    elif [[ "$current_crs" != "EPSG:$srs" ]]; then
        echo "ERROR: $shown claims crs=$current_crs, cannot bundle it as EPSG:$srs" >&2
        return 1
    fi
}

# --contours: the files are on this host already, so they are checked here,
# before the lock, like every other input a run is handed. Existence first:
# Bundler.tile_list *drops* a -q path that doesn't exist, printing only a
# NOTE rather than erroring, so a missing/misnamed contours file would
# otherwise ship a bundle with no contours instead of failing loudly.
# Downloaded contours get the same check once they are here (below).
if [[ "$CONTOURS_FROM_S3" != true ]]; then
    echo "[contours] bundling the files in $CONTOURS_DIR (--contours): nothing is downloaded"
    for srs in "${PROJECTIONS[@]}"; do
        contours_file="$(contours_for "$srs")"
        if [[ ! -f "$contours_file" ]]; then
            echo "ERROR: no contours file at $contours_file" >&2
            exit 1
        fi
        check_contours_crs "$srs" "$contours_file" || exit 1
    done
fi

# Same fail-fast rationale again, for --from export: verified here, before
# the Overture launch below, so a missing or truncated .fgb aborts before a
# multi-hour background fetch+tile pipeline ever starts, rather than only
# once [4/7] is reached.
if [[ "$START_STAGE" == export ]]; then
    command -v ogrinfo >/dev/null 2>&1 || { echo "ogrinfo is required for --from export but was not found on PATH" >&2; exit 1; }
fi

# Layer ids for the --from export preflight below, read from each export
# JSON's own "layer_id" field rather than derived from its filename: six of
# them disagree (e.g. adm0_labels.json declares layer_id "adm0_label"), and
# the .fgb on disk is always named after layer_id, not the JSON's filename
# (see TileLayer.ogr_export_filename). Globs *.json exactly like
# DataSchema.export_layers does, so a disabled layer's *.json.skip (e.g.
# building_polygon.json.skip) is correctly excluded.
export_layer_ids() {
    "$PYTHON" - "$SCHEMA/export" <<'PY'
import json, sys
from pathlib import Path
for path in sorted(Path(sys.argv[1]).glob("*.json")):
    print(json.loads(path.read_text())["layer_id"])
PY
}

# Verifies every export layer's .fgb exists and is readable in one
# projection's workspace, printing every offender rather than just the
# first -- same intent as wait_jobs below -- so a single run reports the
# whole picture instead of a fix-one-rerun cycle per missing file.
# `ogrinfo -so` is a header-only read for FlatGeobuf (envelope and feature
# count both live in the header), so this stays cheap even at planet scale.
# It catches a missing or unreadable file, but not a truncated one: with
# GDAL 3.13, a no-index .fgb cut in half still reported its full feature
# count and exited 0, and tippecanoe tiled what was left and exited 0 too.
# Truncation is prevented where the files are written instead: export
# stages each .fgb under flatgeobuf/.partial/ and moves it into place only
# after ogr2ogr succeeds.
verify_fgb_for() {
    local srs="$1" fgb_dir layer_id fgb status=0
    fgb_dir="$(workspace_for "$srs")/flatgeobuf"
    for layer_id in "${EXPORT_LAYER_IDS[@]}"; do
        fgb="$fgb_dir/$layer_id.fgb"
        if [[ ! -f "$fgb" ]]; then
            echo "  MISSING:    $fgb" >&2
            status=1
        elif ! ogrinfo -so -al "$fgb" >/dev/null 2>&1; then
            echo "  UNREADABLE: $fgb" >&2
            status=1
        fi
    done
    return "$status"
}

if [[ "$START_STAGE" == export ]]; then
    # A failed `python` here doesn't trip set -e (the failure is inside the
    # process substitution), so the empty-array check below doubles as this
    # preflight's error path for that case -- without it, a broken
    # export_layer_ids would silently verify zero layers and vacuously pass.
    mapfile -t EXPORT_LAYER_IDS < <(export_layer_ids)
    if [[ "${#EXPORT_LAYER_IDS[@]}" -eq 0 ]]; then
        echo "ERROR: no export layer JSONs found in $SCHEMA/export" >&2
        exit 1
    fi
    echo "[preflight] verifying .fgb files for --from export (${PROJECTIONS[*]})"
    fgb_status=0
    for srs in "${PROJECTIONS[@]}"; do
        verify_fgb_for "$srs" || fgb_status=1
    done
    if [[ "$fgb_status" -ne 0 ]]; then
        echo "ERROR: --from export requires a complete, readable .fgb set for every projection; see above" >&2
        exit 1
    fi
    echo "[preflight] all .fgb files present and readable"
fi

# Same fail-fast rationale again: verifies every non-3857 projection's PROJ
# transform agrees between pyproj and whichever reprojecting engines are
# reachable (the GDAL behind shard.sh's ogr2ogr, and PostGIS; DuckDB is only
# reported) before either the background Overture pipeline or [4/7] export
# spends hours producing coordinates that later turn out to disagree by
# tens of kilometers -- see check_proj_agreement.py and this pipeline's
# README.md for the PROJ 9.8.0 ellipsoidal-eqc background that motivates
# this. Runs regardless of --overture/--from: [4/7] export's own PostGIS
# ST_Transform is just as exposed to a stale PROJ as the Overture pipeline
# is, so this isn't specific to either one. A mismatch aborts here via
# check_proj_agreement.py's own nonzero exit plus this script's set -e,
# same as every other preflight/stage command below.
NON_3857_PROJECTIONS=()
for srs in "${PROJECTIONS[@]}"; do
    [[ "$srs" == 3857 ]] || NON_3857_PROJECTIONS+=("$srs")
done
# DuckDB keeps its extensions per user and per DuckDB version, so a run as
# another user than setup_ubuntu.sh installed `spatial` for, or after a
# DuckDB upgrade, has none: the check below then skips DuckDB, and every
# shard.sh worker downloads it at once. INSTALL does nothing when it's
# there. Only a warning when it fails: the check only reports DuckDB, and
# shard.sh installs it itself.
if command -v duckdb >/dev/null 2>&1 && [[ "${#NON_3857_PROJECTIONS[@]}" -gt 0 || "$RUN_OVERTURE" == true ]]; then
    echo "[preflight] installing duckdb's spatial extension"
    duckdb -c "INSTALL spatial;" >/dev/null \
        || echo "Warning: could not install duckdb's spatial extension; the PROJ check skips duckdb, and shard.sh tries again" >&2
fi
if [[ "${#NON_3857_PROJECTIONS[@]}" -gt 0 ]]; then
    echo "[preflight] checking PROJ agreement across engines for ${NON_3857_PROJECTIONS[*]}"
    "$PYTHON" "$OVERTURE_SCRIPTS/check_proj_agreement.py" "${NON_3857_PROJECTIONS[@]}"
fi

# Same fail-fast rationale again, for --publish: everything [7/7] would
# refuse on that can be known before the build exists -- no credentials, no
# access to the bucket, a data version that is already published, latest/
# left without a manifest by an interrupted publish, a bad styles version.
# Read-only. Credentials that expire during the run still fail at [7/7], with
# the build finished and `abt-tools.py publish` there to run again.
# Found once and exported, so the preflight and [7/7] record the same one.
# A failed lookup stops the run here, under set -e.
if [[ "$PUBLISH" == true && -z "${ABT_STYLES_VERSION:-}" ]]; then
    echo "[preflight] ABT_STYLES_VERSION is not set: looking it up"
    ABT_STYLES_VERSION="$("$PYTHON" "$ABT_TOOLS" publish -w "$WORKSPACE" --destination "$S3_BUCKET_PREFIX" --find-styles-version)"
    export ABT_STYLES_VERSION
    echo "[preflight] styles version $ABT_STYLES_VERSION"
fi
if [[ "$PUBLISH" == true ]]; then
    echo "[preflight] checking $S3_BUCKET_PREFIX can take release $ABT_DATA_VERSION"
    "$PYTHON" "$ABT_TOOLS" publish -w "$WORKSPACE" --destination "$S3_BUCKET_PREFIX" --preflight
fi

# One init.sh at a time per run directory. Two runs sharing $WORKSPACE
# download to the same files and write the same flatgeobuf/, mbtiles/ and
# bundled/ (and each other projection's <dir>-<srs>, which is named after
# it), and no stage below notices. Taken here, after the checks above and
# before the first thing that starts real work (the Overture launch below).
#
# The lock is in the run directory, not the data root, because that is what
# a run is certain to write. With ABT_RUN_DIR set, nothing has to exist at
# $ABT_WORKSPACE_DIR, and two runs given one ABT_RUN_DIR collide whatever
# their data roots are. It does not cover the database: two runs with
# different run directories and the same PG_DB still collide. Nor the
# bucket: two runs with --publish race at [7/7].
#
# Same shape as rbt-schema/scripts/overture/lock.sh: fail at once rather than
# wait, name the holder, and let the kernel release the lock however this
# process ends. Descriptor 8, since the Overture scripts take their own lock
# on 9. Every command init.sh starts below inherits the descriptor,
# deliberately: if init.sh is killed outright, a stage (abt-tools.py,
# publish included) or an Overture script it left running still holds the lock. The
# tools a stage starts do not, because Python closes inherited descriptors
# in its children: an imposm, tippecanoe or pmtiles orphaned by a killed
# stage keeps writing with the lock released.
command -v flock >/dev/null 2>&1 || { echo "ERROR: flock (util-linux) is required to lock $WORKSPACE but was not found on PATH" >&2; exit 1; }
INIT_LOCK="$WORKSPACE/.init.lock"
mkdir -p "$WORKSPACE" || { echo "ERROR: cannot create the run directory $WORKSPACE (set ABT_RUN_DIR, or ABT_WORKSPACE_DIR for the default)" >&2; exit 1; }
# <> (read-write, no truncate), as in lock.sh: a failed acquire still has to
# read the holder's PID out of the file.
exec 8<>"$INIT_LOCK"
if ! flock -n 8; then
    lock_holder="$(cat "$INIT_LOCK" 2>/dev/null || true)"
    echo "ERROR: another init.sh run is using $WORKSPACE (PID ${lock_holder:-unknown} holds $INIT_LOCK)." >&2
    echo "       Wait for it to finish, or stop it. If that PID has gone, something it started is still running:" >&2
    echo "       pgrep -af 'abt-tools.py|fetch.sh|shard.sh|tile.sh|duckdb|tippecanoe|pmtiles|aws s3'" >&2
    exit 1
fi
truncate -s 0 "$INIT_LOCK"
echo "$$" >&8

# Waits for each given "label:pid" background job and reports its outcome.
# Always waits for every one of them -- even after an earlier failure --
# so a fast failure never leaves a still-running sibling job unreported or
# orphaned. Returns non-zero (aborting the script, via set -e, once every
# job has finished) if any job failed. A bare `wait` with no arguments
# can't be used here since it discards individual jobs' exit statuses.
wait_jobs() {
    local status=0 entry label pid
    for entry in "$@"; do
        label="${entry%%:*}"
        pid="${entry#*:}"
        if wait "$pid"; then
            echo "  ok:     $label"
        else
            echo "  FAILED: $label" >&2
            status=1
        fi
    done
    return "$status"
}

# Resolves the bundler's output file for a workspace. bundler always names
# it joined.mbtiles now; the joined.btis fallback here only matters for a
# bundle built before that was the case. Same lookup order as
# resolve_input() in abt/cli_funcs/vundler.py.
resolve_bundled() {
    local workspace="$1" candidate
    for candidate in "$workspace/bundled/joined.mbtiles" "$workspace/bundled/joined.btis"; do
        if [[ -f "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    echo "No joined.mbtiles or joined.btis found in $workspace/bundled" >&2
    return 1
}

# Cleans up the background Overture job (if one was started) on any exit --
# normal, Ctrl-C, or an aborting `set -e` elsewhere in this script. Without
# this, a failure at [4/7]-[7/7] would leave fetch.sh/tile.sh (and their own
# xargs/duckdb/tippecanoe children) running unattended, and a second init.sh
# run started afterward would then race that orphan for the same data dir --
# exactly the corruption rbt-schema/scripts/overture/lock.sh's flock exists
# to catch. Better not to create the orphan than to rely on the lock
# catching it after the fact. A no-op whenever --overture was never passed
# (pid_overture stays unset) or the job already finished on its own.
cleanup_overture() {
    local pid="${pid_overture:-}"
    [[ -n "$pid" ]] || return 0
    kill -0 "$pid" 2>/dev/null || return 0
    echo "[overture] cleaning up background fetch+tile pipeline (pid $pid)" >&2
    # Negative PID signals the whole process group -- xargs and its
    # shard.sh/duckdb/tippecanoe children die too, not just the subshell
    # directly under $pid_overture (see `set -m` at the launch site below).
    # Falls back to the bare PID on the off chance the group signal itself
    # errors.
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}
trap cleanup_overture EXIT INT TERM

# The contours, downloaded on every run that wasn't handed local ones with
# --contours: no copy an earlier run left is reused, since it may be older
# than the object in the bucket and nothing here could tell. Here, as the
# first thing done under the lock and in the foreground, because it is the
# one input that comes from outside and is only read at [5/7]: an object
# that isn't there, credentials that can't read it, or a file tagged as
# another projection stops the run in its first minutes rather than a day or
# more in. The projections download at once.
#
# Each file is written under .partial/, checked there, and only then moved
# to the name [5/7] reads (as export and tile.sh stage theirs), so a run
# killed mid-download leaves nothing that looks finished. The old copy goes
# first, which keeps the peak at one copy per projection.
#
# Plain `aws s3 cp`, with the operator's own AWS configuration and
# credential chain (environment, profile, instance role): the bucket is
# private, so unlike fetch.sh's unsigned sync this can't run with a
# throwaway AWS_CONFIG_FILE and no profile to raise the request count.
if [[ "$CONTOURS_FROM_S3" == true ]]; then
    echo "[contours] downloading from $CONTOURS_S3 (${PROJECTIONS[*]}, in parallel)"
    mkdir -p "$CONTOURS_DIR/.partial"
    pids=()
    for srs in "${PROJECTIONS[@]}"; do
        # Says which object the one address came to for this projection, so
        # a wrong folder shows in the log's first lines.
        echo "[contours]   $(contours_source_for "$srs")"
        rm -f "$(contours_for "$srs")" "$(contours_partial_for "$srs")"
        aws s3 cp --only-show-errors "$(contours_source_for "$srs")" "$(contours_partial_for "$srs")" &
        pids+=("$srs:$!")
    done
    if ! wait_jobs "${pids[@]}"; then
        echo "ERROR: could not download the contours from $CONTOURS_S3 (above). Each projection needs" >&2
        echo "       contours_<srs>.mbtiles in that folder, and the AWS credentials in use have to be able to read it." >&2
        echo "       --contours <dir> bundles files already on this host instead." >&2
        exit 1
    fi
    for srs in "${PROJECTIONS[@]}"; do
        check_contours_crs "$srs" "$(contours_partial_for "$srs")" "$(contours_source_for "$srs")" || exit 1
        mv "$(contours_partial_for "$srs")" "$(contours_for "$srs")"
    done
fi

# Overture buildings pipeline (rbt-schema/scripts/overture/) is entirely
# independent of the Postgres-based stages below -- DuckDB reads Overture's
# GeoParquet straight from S3 and tippecanoe tiles it, no import/carto
# involved. Started here, in the background, so its multi-hour fetch+shard
# time overlaps with [1/7]-[4/7] instead of adding to the critical path.
# Output is redirected to a log file rather than the console: shard.sh emits
# one done/skip line per input file (there are thousands), which would
# otherwise bury the [n/7] progress markers below. Joined via wait_jobs just
# before [5/7] -- the first stage that actually needs its output -- so a
# failed Overture run aborts the script there instead of silently bundling
# without buildings.
if [[ "$RUN_OVERTURE" == true ]]; then
    mapfile -t OVERTURE_TODO < <(overture_untiled)
    if [[ "${#OVERTURE_TODO[@]}" -eq 0 ]]; then
        echo "[overture] skipping fetch+tile: building_polygon output already exists for every projection (${PROJECTIONS[*]})"
    else
        if [[ "${#OVERTURE_TODO[@]}" -lt "${#PROJECTIONS[@]}" ]]; then
            echo "[overture] building_polygon output already exists for some of ${PROJECTIONS[*]}: fetching and tiling only ${OVERTURE_TODO[*]}"
        fi
        echo "[overture] starting in background (log: $OVERTURE_DIR/overture.log)"
        mkdir -p "$OVERTURE_DIR"
        # With --overture-clean, each tile.sh drops its own parts dir as it finishes,
        # so every shard set is gone well before [5/7]/[6/7] need room for the
        # bundles and archives. Note it does not lower the *peak*: fetch.sh shards every
        # projection it is given before any tiling starts, so all of them still coexist
        # during that phase. Interleaving fetch and tile per projection would be the fix
        # if peak, not tail, is what's tight.
        set -m    # own process group, so cleanup_overture (above) can signal the whole tree
        (
            SRS_LIST="${OVERTURE_TODO[*]}" bash "$OVERTURE_SCRIPTS/fetch.sh" "$OVERTURE_DIR" "$JOBS"
            for srs in "${OVERTURE_TODO[@]}"; do
                CLEAN_PARTS="$CLEAN_OVERTURE_PARTS" bash "$OVERTURE_SCRIPTS/tile.sh" "$OVERTURE_DIR" "$srs"
            done
        ) > "$OVERTURE_DIR/overture.log" 2>&1 &
        pid_overture=$!
        set +m
    fi
fi

if [[ "$START_STAGE" == download ]]; then
    # The cache is read on every run and written only by one that publishes,
    # so "nothing is written to S3 without --publish" stays true. The
    # snapshot is named by $ABT_DATA_VERSION, exported above, which is the
    # release it is the input of.
    aux_cache_flags=()
    if [[ -n "$AUX_CACHE" ]]; then
        aux_cache_flags=(--aux-cache "$AUX_CACHE")
        if [[ "$PUBLISH" == true ]]; then
            aux_cache_flags+=(--update-aux-cache)
        fi
    fi

    echo "[1/7] download"
    "$PYTHON" "$ABT_TOOLS" download -w "$WORKSPACE" -s "$SCHEMA" -d all -k "$KIND" -n "$JOBS" "${aux_cache_flags[@]}"

    echo "[2/7] import"
    "$PYTHON" "$ABT_TOOLS" import -w "$WORKSPACE" -s "$SCHEMA" -d all -n "$JOBS" -p "$PROVIDER" -k "$KIND"

    echo "[3/7] carto"
    "$PYTHON" "$ABT_TOOLS" carto -w "$WORKSPACE" -s "$SCHEMA" -p "$PROVIDER"
else
    echo "[1-3/7] skipped (--from export): reusing verified .fgb files"
fi

# Every listed projection -- 3857 (Web Mercator, no override) plus any others
# via --projection-override -- only reads the carto'd `export` schema and
# writes to its own workspace (workspace_for above -- required, not just
# tidy: export's intermediate .fgb filenames don't encode projection, so
# sharing a workspace would make one run silently skip regenerating .fgb
# files another projection already produced, instead of reprojecting them).
# Nothing about the projections conflicts, so run them all concurrently
# instead of back to back. NOTE: each still fans out its own $JOBS-worker
# pool, so this briefly runs up to len(PROJECTIONS)x $JOBS worker processes
# at once -- lower $JOBS if that would oversubscribe this host's CPU/IO/
# Postgres connections.
echo "[4/7] export (${PROJECTIONS[*]}, in parallel)"
pids=()
for srs in "${PROJECTIONS[@]}"; do
    proj_flag=()
    if [[ "$srs" != 3857 ]]; then
        proj_flag=(--projection-override "EPSG:$srs")
    fi
    "$PYTHON" "$ABT_TOOLS" export -w "$(workspace_for "$srs")" -s "$SCHEMA" -n "$JOBS" -p "$PROVIDER" -z "$ZOOM" "${proj_flag[@]}" &
    pids+=("$srs:$!")
done
wait_jobs "${pids[@]}"

if [[ -n "${pid_overture:-}" ]]; then
    echo "[overture] waiting for background fetch+tile pipeline"
    wait_jobs "overture:$pid_overture"
fi

# The contours (always) and Overture buildings (when --overture was passed)
# get folded into each projection's bundle below via -q/--additional-mbtiles.
# overture_for/contours_for both point at .mbtiles regardless of projection;
# each contours file was checked above, where it was downloaded or, with
# --contours, in the preflight. Bundler.tile_list *drops* any -q path that
# doesn't exist, printing only a NOTE rather than erroring, so a wrong path
# here would produce a bundle missing a layer instead of failing loudly.
echo "[5/7] bundler (${PROJECTIONS[*]}, in parallel, joining with $JOIN_TOOL)"
# tile-join is the bundler's own default, so a run that joins with it passes
# no --join-tool: the bundler command is then what it was before the flag
# existed, and still works with an $ABT_TOOLS that predates it.
join_tool_args=()
if [[ "$JOIN_TOOL" != tile-join ]]; then
    join_tool_args=(--join-tool "$JOIN_TOOL")
fi
pids=()
for srs in "${PROJECTIONS[@]}"; do
    q=()
    if [[ "$RUN_OVERTURE" == true ]]; then
        q+=(-q "$(overture_for "$srs")")
    fi
    q+=(-q "$(contours_for "$srs")")
    "$PYTHON" "$ABT_TOOLS" bundler -w "$(workspace_for "$srs")" -s "$SCHEMA" -p "$PROVIDER" "${join_tool_args[@]}" "${q[@]}" &
    pids+=("$srs:$!")
done
wait_jobs "${pids[@]}"

# 3857 and 4087 also ship as a PMTiles archive, converted from the bundle
# the bundler just finished (3395 ships as .btis only). The stage runs
# `pmtiles convert` with --tmpdir set to bundled/, where the archive is
# written, so its temp file -- about the size of the archive -- lands on the
# build volume rather than in /tmp; each conversion needs about twice its
# archive's size free there. Both run at once, each in its own workspace.
#
# With --lite, the RBT-LITE variants are cut from the 3857 bundle alongside
# the conversions: each reads joined.mbtiles and writes its own file, so
# they don't get in each other's way. --lite needs 3857, so there is always
# a conversion to run them beside.
if [[ "${#PMTILES_PROJECTIONS[@]}" -gt 0 ]]; then
    echo "[6/7] pmtiles (${PMTILES_PROJECTIONS[*]}, in parallel)"
    pids=()
    for srs in "${PMTILES_PROJECTIONS[@]}"; do
        "$PYTHON" "$ABT_TOOLS" pmtiles -w "$(workspace_for "$srs")" &
        pids+=("$srs:$!")
    done
    if [[ "$LITE" == true ]]; then
        echo "[6/7] lite variants (3857: ${LITE_VARIANTS[*]%%:*}, in parallel)"
        for variant in "${LITE_VARIANTS[@]}"; do
            "$PYTHON" "$ABT_TOOLS" trim -w "$WORKSPACE" -z "${variant#*:}" \
                -o "$WORKSPACE/bundled/variants/${variant%%:*}/RBT.mbtiles" &
            pids+=("${variant%%:*}:$!")
        done
    fi
    wait_jobs "${pids[@]}"
else
    echo "[6/7] pmtiles skipped: only 3857 and 4087 get a PMTiles archive, and neither is listed"
fi

# Prints what the run built, for the cases below that stop short of the
# publish step. resolve_bundled exits non-zero (aborting, via set -e) on a
# workspace with no bundle.
print_built() {
    local srs bundle
    for srs in "${PROJECTIONS[@]}"; do
        bundle="$(resolve_bundled "$(workspace_for "$srs")")"
        echo "  $srs: $bundle"
        if [[ "$srs" == 3857 || "$srs" == 4087 ]]; then
            echo "  $srs: $(workspace_for "$srs")/bundled/joined.pmtiles"
        fi
    done
}

# The publish step is abt-tools.py publish, which also runs on its own
# against these same directories. It names the files (RBT.btis for 3395,
# RBT.mbtiles and RBT.pmtiles for 3857 and 4087), checks every bundle carries
# $ABT_DATA_VERSION and its projection's crs, moves the release in latest/ to
# releases/, uploads, and writes latest/manifest.json last. It only writes
# with --execute, which it gets here only from --publish.
if [[ "$UPLOAD" != true ]]; then
    echo "[7/7] publish skipped (--no-upload); built:"
    print_built
elif [[ "$IS_RELEASE_SET" != true ]]; then
    echo "[7/7] publish skipped: a release is 3857 3395 4087 together, and this run built ${PROJECTIONS[*]}; built:"
    print_built
elif [[ "$PUBLISH" == true ]]; then
    echo "[7/7] publish release $ABT_DATA_VERSION to $S3_BUCKET_PREFIX"
    "$PYTHON" "$ABT_TOOLS" publish -w "$WORKSPACE" --destination "$S3_BUCKET_PREFIX" --execute
else
    echo "[7/7] publish (dry run: nothing is written to $S3_BUCKET_PREFIX without --publish)"
    # Every stage has finished and nothing was going to be written, so a
    # refusal here is reported, not fatal. It can be about the bucket (this
    # data version is already published) or about the build (the bundles
    # disagree), so the message doesn't say the build is fine.
    "$PYTHON" "$ABT_TOOLS" publish -w "$WORKSPACE" --destination "$S3_BUCKET_PREFIX" \
        || echo "  the publish dry run failed (above): this build can't be published as it stands; its files are in place" >&2
fi

# publish doesn't upload the RBT-LITE variants, so a run that cut them names
# them here, whichever way [7/7] went.
if [[ "$LITE" == true ]]; then
    echo "RBT-LITE variants (not published):"
    for variant in "${LITE_VARIANTS[@]}"; do
        echo "  ${variant%%:*}: $WORKSPACE/bundled/variants/${variant%%:*}/RBT.mbtiles"
    done
fi

echo "done."
