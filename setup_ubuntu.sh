#!/usr/bin/env bash
#
# setup_ubuntu.sh
#
# Idempotent bootstrap script for a fresh Ubuntu 26.04 host to run the ABT
# (Army/Releasable Basemap Tiles) pipeline. This automates the manual setup
# in docs/install/ubuntu.md: system dependencies, the Postgres role/
# database/tuning, and the repo checkout. It leaves the host ready for the
# full planet run in docs/walkthroughs/planet.md
# (docs/walkthroughs/norway.md covers a smaller single-extract variant).
#
# imposm3 and tippecanoe are compiled from source (from their "master"/
# "main" branches by default, see IMPOSM_REF/TIPPECANOE_REF below) rather
# than installed from a pinned release. Python/GDAL dependencies are
# managed with micromamba rather than a full Miniforge/conda install.
# PostgreSQL and PostGIS come from the PostgreSQL project's own apt
# repository (PGDG), which carries the newest major before Ubuntu does. The
# cluster is initialized directly with initdb/pg_ctl rather than Debian's
# postgresql-common tooling (pg_createcluster/pg_ctlcluster), and runs under
# a small custom systemd unit; see section 3 below.
#
# Postgres and the kernel are sized from this host's own cores and RAM, and
# the block layer and ext4 filesystem are tuned for the md RAID0 array the
# workspace is on, when it is on one. The script never creates or formats a
# device: docs/operate/performance.md has the commands for building the
# array.
#
# Usage:
#   ./setup_ubuntu.sh
#
# All configuration is via environment variables; every one has a default,
# listed in docs/install/configuration.md. Re-running this script is safe,
# and by default it upgrades: each stage moves its tool to the newest release
# and skips the work when it is already there (UPGRADE_TOOLS=false skips
# whatever is installed, at any version). A re-run restarts Postgres, so
# never run it while a build is using the database.

set -euo pipefail

# --- Logging -------------------------------------------------------------------
#
# Mirrors all stdout/stderr to a local log file (in addition to the
# terminal) via process substitution rather than a literal `| tee` pipe, so
# the script's own exit code -- not tee's -- is what `set -e` and the caller
# see. One log file per run by default; override LOG_FILE to reuse/append to
# a fixed path instead.
#
# The log is created readable by its owner only, and an existing one is
# tightened to that. It holds everything this script and the tools it runs
# print: the role and database names, the paths, and whatever an error
# message quotes. Under the usual 022 umask every local user could read it.

# Only a regular file is tightened. LOG_FILE is the operator's to set, and
# under sudo `chmod 600 /dev/null` would take /dev/null away from every other
# user on the host, Postgres included.
private_log() {
    (umask 077 && : >> "$1") 2>/dev/null || true
    if [[ -f "$1" ]]; then
        chmod 600 "$1" 2>/dev/null || true
    fi
}

LOG_FILE="${LOG_FILE:-$HOME/setup_ubuntu-$(date +%Y%m%d-%H%M%S).log}"
mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
private_log "$LOG_FILE"
exec > >(tee -a "$LOG_FILE") 2>&1
echo "Logging full output to ${LOG_FILE}"

# --- Configuration (env vars, all overridable) ------------------------------

# Everything the pipeline touches -- the monorepo checkout (abtv2-tools/ and
# rbt-schema/ as subdirectories) and the working/data directories used for
# download+import+export runs -- lives under this one root rather than being
# split across $HOME and wherever this script happens to live. Override to
# relocate the whole tree, e.g. onto a dedicated data disk mounted elsewhere.
ABT_WORKSPACE_DIR="${ABT_WORKSPACE_DIR:-/rbt}"
ABT_RUN_DIR="${ABT_RUN_DIR:-$ABT_WORKSPACE_DIR/run-planet}"

# Separate workspace for the EPSG:3395 (World Mercator) `export`/`bundler`
# variant -- see init.sh's own comments for why this needs to be a distinct
# directory from ABT_RUN_DIR rather than a subdirectory of it (the
# intermediate .fgb filenames don't encode projection, so sharing a
# workspace would make a --projection-override export silently reuse the
# default build's Web Mercator .fgb files instead of reprojecting to 3395).
ABT_RUN_DIR_3395="${ABT_RUN_DIR_3395:-${ABT_RUN_DIR}-3395}"

# Defaults to wherever *this script* lives, if it's already sitting inside
# a checked-out copy of the monorepo (i.e. abtv2-tools/ and rbt-schema/ are
# right next to it) -- so `git clone ... /rbt && /rbt/setup_ubuntu.sh` just
# works with no other configuration, and CLONE_REPO below becomes a no-op
# rather than trying to clone into an already-populated directory. (init.sh
# finds abtv2-tools/ and rbt-schema/ next to itself the same way, so it
# works from either layout.) Falls back to the old nested
# "$ABT_WORKSPACE_DIR/rbt" default otherwise (e.g. running a standalone copy
# of this script before CLONE_REPO has anything to clone yet), so that flow
# still clones into a fresh, empty directory instead of colliding with
# ABT_WORKSPACE_DIR itself (already created, non-empty, by the time section
# 8's clone runs).
SETUP_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [[ -d "$SETUP_SCRIPT_DIR/abtv2-tools" && -d "$SETUP_SCRIPT_DIR/rbt-schema" ]]; then
    ABT_MONOREPO_DIR="${ABT_MONOREPO_DIR:-$SETUP_SCRIPT_DIR}"
else
    ABT_MONOREPO_DIR="${ABT_MONOREPO_DIR:-$ABT_WORKSPACE_DIR/rbt}"
fi

# Only read when this script has to clone: run from a checkout, it uses
# that checkout. The repository is public, so
# https://github.com/ReleasableBasemapTiles/abt.git clones with no
# credentials. The default below is older than that: an SSH URL for a deploy
# key, whose hostname ("abt") is not github.com itself -- it's expected to
# be a Host alias in ~/.ssh/config that points at ssh.github.com with its
# own IdentityFile, e.g.:
#
#   Host abt
#       HostName ssh.github.com
#       Port 443
#       User git
#       IdentityFile ~/.ssh/id_ed25519_abt
#       IdentitiesOnly yes
#
# Cloning via git@github.com:... directly would skip that alias and fall
# back to your default SSH identity, which a deploy key can't authenticate
# as. On a host with no such alias the default can't clone: set ABT_REPO to
# the HTTPS URL there.
ABT_REPO="${ABT_REPO:-git@abt:ReleasableBasemapTiles/abt.git}"
CLONE_REPO="${CLONE_REPO:-true}"

# The non-root user (and its primary group) that should own ABT_WORKSPACE_DIR/
# ABT_RUN_DIR and everything cloned/written into them, since the script itself
# runs plain `git clone`/`python` as this user but needs sudo to first create
# a root-level directory like /rbt.
PIPELINE_USER="${PIPELINE_USER:-${SUDO_USER:-$(id -un)}}"
PIPELINE_GROUP="${PIPELINE_GROUP:-$(id -gn "$PIPELINE_USER")}"

PG_DB="${PG_DB:-rbt}"
PG_USER="${PG_USER:-rbt}"
PG_PASSWORD="${PG_PASSWORD:-rbt}"
PG_PORT="${PG_PORT:-5432}"

# This script bypasses Debian's postgresql-common cluster tooling
# (pg_createcluster/pg_ctlcluster/pg_lsclusters) entirely and instead
# initializes and runs the cluster with the raw upstream initdb/pg_ctl
# binaries, wrapped in a small systemd unit named PG_SERVICE_NAME.
PG_SERVICE_NAME="${PG_SERVICE_NAME:-postgresql-rbt}"

# Where PostgreSQL's packages come from. "pgdg" (the default) adds
# apt.postgresql.org, the PostgreSQL project's own repository, which has
# each new major and PostGIS release months before an Ubuntu LTS picks them
# up, if it ever does. "ubuntu" installs what Ubuntu's own archive has.
PG_APT_SOURCE="${PG_APT_SOURCE:-pgdg}"
if [[ "$PG_APT_SOURCE" != "pgdg" && "$PG_APT_SOURCE" != "ubuntu" ]]; then
    echo "PG_APT_SOURCE must be pgdg or ubuntu (got '${PG_APT_SOURCE}')." >&2
    exit 1
fi

# The PostgreSQL major version to run: a number, or "latest" for the newest
# one the repository has with a PostGIS build. Unset (the default) means the
# major of the cluster this host already has, and "latest" on a host with
# none. A newer server can't start on an older data directory, so a major
# that differs from the existing cluster's is refused unless
# FORCE_REINIT_POSTGRES=true says to throw that cluster away: section 3.
PG_MAJOR="${PG_MAJOR:-}"
if [[ -n "$PG_MAJOR" && "$PG_MAJOR" != "latest" && ! "$PG_MAJOR" =~ ^[0-9]+$ ]]; then
    echo "PG_MAJOR must be a major version number or latest (got '${PG_MAJOR}')." >&2
    exit 1
fi

# Data directory for the cluster, initialized by `initdb` directly. Unset
# (the default) means the existing cluster's directory, read from
# PG_SERVICE_NAME's unit, when that is under ABT_WORKSPACE_DIR, and
# otherwise $ABT_WORKSPACE_DIR/pgdata/<major>: the database is most of a
# build's I/O, and it goes on the disks the downloads and extracts are on
# (the NVMe RAID0 array on a build host). A cluster outside the workspace,
# the unit's or the postgresql-common <major>/main one Ubuntu's package
# creates, is stopped and deleted, and a new, empty one initialized there;
# only a PG_DATA_DIR set on this run keeps a cluster elsewhere. See section 3.
PG_DATA_DIR="${PG_DATA_DIR:-}"

# Set to "true" to allow wiping a non-empty PG_DATA_DIR before running
# initdb fresh. Left "false" by default so the script fails loudly instead
# of silently deleting data that happens to already live at that path. A
# cluster outside ABT_WORKSPACE_DIR is deleted without it: see PG_DATA_DIR.
FORCE_REINIT_POSTGRES="${FORCE_REINIT_POSTGRES:-false}"

# How long, in seconds, pg_ctl waits for Postgres to start and to stop; the
# unit gives systemd a minute more than that. A start can be a crash
# recovery through max_wal_size of WAL, and a stop first writes out every
# dirty page of shared_buffers. A wait that ends before the work does is
# worse than a long one: systemd then kills the postmaster, and the next
# start replays the same WAL from the beginning.
PG_CTL_TIMEOUT="${PG_CTL_TIMEOUT:-3600}"
if [[ ! "$PG_CTL_TIMEOUT" =~ ^[0-9]+$ ]] || (( PG_CTL_TIMEOUT < 60 )); then
    echo "PG_CTL_TIMEOUT must be a number of seconds, 60 or more (got '${PG_CTL_TIMEOUT}')." >&2
    exit 1
fi

# How the pg_hba.conf that initdb writes for a fresh cluster authenticates
# connections: PG_AUTH_LOCAL over the Unix socket, PG_AUTH_HOST over TCP
# from 127.0.0.1 and ::1 (listen_addresses stays at localhost, so nothing
# else can connect). A bare initdb trusts both, which lets any local user
# or process connect as any role, postgres included, without a password.
# The defaults are a stock Ubuntu cluster's rules, and the pipeline runs
# under them: every stage connects over TCP as PG_USER with PG_PASSWORD,
# and the password-less dblink sessions carto opens log in as postgres
# over the socket, which peer lets through. "trust" for both restores the
# bare-initdb rules. initdb is the only place this script sets
# authentication, so these don't change an existing cluster, and section 4
# warns when one still has trust rules.
PG_AUTH_LOCAL="${PG_AUTH_LOCAL:-peer}"
PG_AUTH_HOST="${PG_AUTH_HOST:-scram-sha-256}"
# A local method that wants a password would break those dblink sessions
# ("fe_sendauth: no password supplied"), since they have none to give.
if [[ "$PG_AUTH_LOCAL" != "peer" && "$PG_AUTH_LOCAL" != "trust" ]]; then
    echo "PG_AUTH_LOCAL must be peer or trust (got '${PG_AUTH_LOCAL}'): carto's dblink sessions" >&2
    echo "log in as postgres over the local socket without a password." >&2
    exit 1
fi
if [[ "$PG_AUTH_HOST" != "scram-sha-256" && "$PG_AUTH_HOST" != "trust" ]]; then
    echo "PG_AUTH_HOST must be scram-sha-256 or trust (got '${PG_AUTH_HOST}')." >&2
    exit 1
fi

# Postgres's own factory default (100) is too low once carto runs multiple
# concurrent script groups (see abt carto --carto-concurrency), each able to
# open up to ~16 additional dblink worker connections for the water/land-cover
# dissolves -- raised here unconditionally since headroom is cheap and a
# too-low ceiling fails hard ("FATAL: sorry, too many clients already") deep
# into a run rather than at startup. Set before the sizing below, which
# divides work_mem's share of RAM by it.
PG_MAX_CONNECTIONS="${PG_MAX_CONNECTIONS:-400}"
if [[ ! "$PG_MAX_CONNECTIONS" =~ ^[1-9][0-9]*$ ]]; then
    echo "PG_MAX_CONNECTIONS must be a positive number (got '${PG_MAX_CONNECTIONS}')." >&2
    exit 1
fi

# Postgres sizing. "auto" (the default) sizes every setting below from this
# host's own cores and RAM. "planet" and "small" size them for the two hosts
# docs/operate/performance.md documents instead, 48 vCPU / 384 GB and
# 8 vCPU / 32 GB, whatever this host has. The tier only fills in defaults:
# any PG_* variable set explicitly wins.
#
# There used to be only the two fixed blocks, picked by RAM alone. A 64-core /
# 512 GB host got the 48 / 384 numbers, and a 16-core / 128 GB host got 44
# worker processes (finding P5 in docs/project/code-review-2026-11.md).
PG_TIER="${PG_TIER:-auto}"
MEM_TOTAL_KB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || true)"
HOST_NPROC="$(nproc 2>/dev/null || echo 1)"

# Prints "<nproc> <mem_kb>", the host tier $1's defaults are sized for, given
# this host's own cores ($2) and MemTotal in kB ($3, empty when it couldn't be
# read). A fixed tier's RAM is capped to this host's: sized for more than
# there is, shared_buffers wouldn't fit and Postgres wouldn't start.
# tests/test_setup_sizing.py calls this and pg_sizing on their own.
sizing_inputs() {
    local tier="$1" host_nproc="$2" host_mem_kb="$3" nproc mem_kb
    case "$tier" in
        auto)
            if [[ -z "$host_mem_kb" ]]; then
                echo "8 $((32 * 1024 * 1024))"
            else
                echo "${host_nproc} ${host_mem_kb}"
            fi
            return
            ;;
        planet) nproc=48; mem_kb=$((384 * 1024 * 1024)) ;;
        small) nproc=8; mem_kb=$((32 * 1024 * 1024)) ;;
        *) return 1 ;;
    esac
    if [[ -n "$host_mem_kb" ]] && (( host_mem_kb < mem_kb )); then
        mem_kb="$host_mem_kb"
    fi
    echo "${nproc} ${mem_kb}"
}

# Prints one NAME=value line per sizing default, for a host with $1 cores,
# $2 kB of RAM and max_connections $3. The formulas give the two documented
# blocks exactly when fed those hosts' nominal figures, so PG_TIER=planet and
# PG_TIER=small still mean what they did.
#
# Memory:
#   shared_buffers        a quarter of RAM, the PostgreSQL docs' starting
#                         point, and at most 128 GB: nothing larger has been
#                         run here, and what Postgres doesn't take is page
#                         cache for imposm, tippecanoe and its own reads.
#   effective_cache_size  half of RAM on a host of 128 GB or more (a MemTotal
#                         of 120 GiB, allowing for what firmware and the
#                         kernel keep), three quarters below that.
#   maintenance_work_mem  RAM/48, 2 to 16 GB. A parallel index build splits
#                         it between its workers.
#   work_mem              a quarter of RAM spread over max_connections, 16 to
#                         256 MB. It is per sort or hash, per backend, and
#                         unset it is 4 MB: the joins in the carto scripts
#                         that set none of their own spilled to disk
#                         (finding P4).
#   autovacuum_work_mem   1 GB. Unset, each autovacuum worker may take all of
#                         maintenance_work_mem.
#   max_wal_size          RAM/6, 8 to 128 GB. min_wal_size follows it: see
#                         pg_min_wal_size.
# Workers:
#   max_worker_processes  cores - 4, max_parallel_workers cores - 8, neither
#                         under 10: the rest are for the backends that lead
#                         the parallel queries, and for the pipeline's tools.
#   per gather            half the cores, 2 to 8. Past 8 a scan gains little
#                         and carto runs several groups at once.
#   maintenance           a quarter of the cores, 2 to 8.
#   I/O workers           a quarter of the cores, 4 to 32 (Postgres's maximum).
pg_sizing() {
    local nproc="$1" mem_mb=$(( $2 / 1024 )) max_connections="$3"
    local shared cache maintenance work wal entry value

    shared=$(( mem_mb / 4 ))
    shared=$(( shared > 128 * 1024 ? 128 * 1024 : shared ))
    if (( mem_mb >= 120 * 1024 )); then
        cache=$(( mem_mb / 2 ))
    else
        cache=$(( mem_mb * 3 / 4 ))
    fi
    maintenance=$(( mem_mb / 48 / 1024 ))
    maintenance=$(( maintenance < 2 ? 2 : (maintenance > 16 ? 16 : maintenance) ))
    work=$(( mem_mb / (4 * max_connections) ))
    work=$(( work < 16 ? 16 : (work > 256 ? 256 : work) ))
    wal=$(( mem_mb / 6 / 1024 ))
    wal=$(( wal < 8 ? 8 : (wal > 128 ? 128 : wal) ))

    # The two sizes that are a share of RAM are printed to the megabyte, as
    # whole GB when they are that: a quarter of 503 GiB is not 125 GB.
    for entry in "PG_SHARED_BUFFERS ${shared}" "PG_EFFECTIVE_CACHE_SIZE ${cache}"; do
        value="${entry#* }"
        if (( value % 1024 == 0 )); then
            value="$(( value / 1024 ))GB"
        else
            value="${value}MB"
        fi
        echo "${entry%% *}=${value}"
    done
    echo "PG_MAINTENANCE_WORK_MEM=${maintenance}GB"
    echo "PG_WORK_MEM=${work}MB"
    echo "PG_AUTOVACUUM_WORK_MEM=1GB"
    echo "PG_MAX_WORKER_PROCESSES=$(( nproc - 4 > 10 ? nproc - 4 : 10 ))"
    echo "PG_MAX_PARALLEL_WORKERS=$(( nproc - 8 > 10 ? nproc - 8 : 10 ))"
    echo "PG_MAX_PARALLEL_WORKERS_PER_GATHER=$(( nproc / 2 < 2 ? 2 : (nproc / 2 > 8 ? 8 : nproc / 2) ))"
    echo "PG_MAX_PARALLEL_MAINTENANCE_WORKERS=$(( nproc / 4 < 2 ? 2 : (nproc / 4 > 8 ? 8 : nproc / 4) ))"
    echo "PG_MAX_WAL_SIZE=${wal}GB"
    echo "PG_IO_WORKERS=$(( nproc / 4 < 4 ? 4 : (nproc / 4 > 32 ? 32 : nproc / 4) ))"
}

# Prints the default min_wal_size for a max_wal_size of $1 (64GB, 32000MB, a
# bare count of MB): a quarter of it, so recycled segments are there for the
# next burst. Taken from the max_wal_size in use, not the default one: a
# quarter of the default can be more than a PG_MAX_WAL_SIZE set below it.
# Printed in MB when the quarter isn't a whole number of GB. Fails for
# anything that isn't a size.
pg_min_wal_size() {
    local value="${1// /}" number unit
    number="${value%%[!0-9]*}"
    unit="${value#"$number"}"
    [[ -n "$number" ]] || return 1
    case "$unit" in
        TB) echo "$(( number * 256 ))GB" ;;
        GB)
            if (( number >= 4 )); then
                echo "$(( number / 4 ))GB"
            else
                echo "$(( number * 256 ))MB"
            fi
            ;;
        MB|"") echo "$(( number / 4 ))MB" ;;
        kB) echo "$(( number / 4 ))kB" ;;
        *) return 1 ;;
    esac
}

if ! SIZING_INPUTS="$(sizing_inputs "$PG_TIER" "$HOST_NPROC" "$MEM_TOTAL_KB")"; then
    echo "PG_TIER must be auto, planet or small (got '${PG_TIER}')." >&2
    exit 1
fi
if [[ "$PG_TIER" == "auto" && -z "$MEM_TOTAL_KB" ]]; then
    echo "Warning: could not read MemTotal from /proc/meminfo; sizing Postgres as PG_TIER=small." >&2
fi
read -r SIZING_NPROC SIZING_MEM_KB <<<"$SIZING_INPUTS"
PG_SIZING="$(pg_sizing "$SIZING_NPROC" "$SIZING_MEM_KB" "$PG_MAX_CONNECTIONS")"
# Prints the sizing default named $1.
sizing_default() {
    sed -n "s/^$1=//p" <<<"$PG_SIZING"
}
PG_SHARED_BUFFERS="${PG_SHARED_BUFFERS:-$(sizing_default PG_SHARED_BUFFERS)}"
PG_EFFECTIVE_CACHE_SIZE="${PG_EFFECTIVE_CACHE_SIZE:-$(sizing_default PG_EFFECTIVE_CACHE_SIZE)}"
PG_MAINTENANCE_WORK_MEM="${PG_MAINTENANCE_WORK_MEM:-$(sizing_default PG_MAINTENANCE_WORK_MEM)}"
PG_WORK_MEM="${PG_WORK_MEM:-$(sizing_default PG_WORK_MEM)}"
PG_AUTOVACUUM_WORK_MEM="${PG_AUTOVACUUM_WORK_MEM:-$(sizing_default PG_AUTOVACUUM_WORK_MEM)}"
PG_MAX_WORKER_PROCESSES="${PG_MAX_WORKER_PROCESSES:-$(sizing_default PG_MAX_WORKER_PROCESSES)}"
PG_MAX_PARALLEL_WORKERS="${PG_MAX_PARALLEL_WORKERS:-$(sizing_default PG_MAX_PARALLEL_WORKERS)}"
PG_MAX_PARALLEL_WORKERS_PER_GATHER="${PG_MAX_PARALLEL_WORKERS_PER_GATHER:-$(sizing_default PG_MAX_PARALLEL_WORKERS_PER_GATHER)}"
PG_MAX_PARALLEL_MAINTENANCE_WORKERS="${PG_MAX_PARALLEL_MAINTENANCE_WORKERS:-$(sizing_default PG_MAX_PARALLEL_MAINTENANCE_WORKERS)}"
PG_MAX_WAL_SIZE="${PG_MAX_WAL_SIZE:-$(sizing_default PG_MAX_WAL_SIZE)}"
if [[ -z "${PG_MIN_WAL_SIZE:-}" ]] && ! PG_MIN_WAL_SIZE="$(pg_min_wal_size "$PG_MAX_WAL_SIZE")"; then
    echo "PG_MAX_WAL_SIZE='${PG_MAX_WAL_SIZE}' isn't a size Postgres understands (e.g. 64GB, 32000MB)." >&2
    exit 1
fi
PG_IO_WORKERS="${PG_IO_WORKERS:-$(sizing_default PG_IO_WORKERS)}"
PG_MAX_FILES_PER_PROCESS="${PG_MAX_FILES_PER_PROCESS:-4096}"

# Huge pages for shared_buffers. Mapped in 4 kB pages, 128 GB is 33 million
# page-table entries, and every backend that touches the buffers builds its
# own copy of them; in 2 MB pages it is 65 thousand. "try" (the default)
# reserves them when shared_buffers is 32 GB or more and lets Postgres start
# without them if the kernel couldn't find the memory, which on a host that
# has been up a while can take a reboot. "on" reserves them at any size and
# makes Postgres refuse to start without them. "off" reserves none.
# Section 5 reads the exact count from Postgres and writes vm.nr_hugepages.
PG_HUGE_PAGES="${PG_HUGE_PAGES:-try}"
if [[ "$PG_HUGE_PAGES" != "try" && "$PG_HUGE_PAGES" != "on" && "$PG_HUGE_PAGES" != "off" ]]; then
    echo "PG_HUGE_PAGES must be try, on or off (got '${PG_HUGE_PAGES}')." >&2
    exit 1
fi

# Asynchronous I/O (PostgreSQL 18 and later; 17 is given the combine limit
# below and nothing else). "worker" hands reads to a pool of I/O worker
# processes and is Postgres's own default. Nothing here has measured it
# against the others on this pipeline: "io_uring" (for a server built with
# liburing) and "sync" are there to do that with.
PG_IO_METHOD="${PG_IO_METHOD:-worker}"
if [[ "$PG_IO_METHOD" != "worker" && "$PG_IO_METHOD" != "io_uring" && "$PG_IO_METHOD" != "sync" ]]; then
    echo "PG_IO_METHOD must be worker, io_uring or sync (got '${PG_IO_METHOD}')." >&2
    exit 1
fi
# The largest read Postgres combines neighbouring blocks into, in kB. Unset,
# it is one RAID chunk (256 kB on the planet host's array), so a combined
# read lands on one member disk, kept within 128 kB (Postgres's default) and
# 1 MB (its maximum).
PG_IO_COMBINE_LIMIT_KB="${PG_IO_COMBINE_LIMIT_KB:-}"

# "true" turns fsync and full_page_writes off. A crash of Postgres alone
# loses nothing, but after an OS crash or a power cut the cluster may be
# corrupt with no way to tell: initdb again and re-import. Off by default;
# PG_BULK_LOAD below already takes the WAL out of most of the load.
PG_CRASH_UNSAFE="${PG_CRASH_UNSAFE:-false}"
if [[ "$PG_CRASH_UNSAFE" != "true" && "$PG_CRASH_UNSAFE" != "false" ]]; then
    echo "PG_CRASH_UNSAFE must be true or false (got '${PG_CRASH_UNSAFE}')." >&2
    exit 1
fi

# Bulk-load settings, the same on both tiers. Every pipeline stage writes
# far more WAL than Postgres's defaults are sized for (max_wal_size 1GB,
# checkpoint_timeout 5min), which forces a checkpoint every few minutes
# through a multi-hour import. The effective_io_concurrency/
# maintenance_io_concurrency values assume SSD/NVMe storage.
PG_CHECKPOINT_TIMEOUT="${PG_CHECKPOINT_TIMEOUT:-30min}"
PG_WAL_BUFFERS="${PG_WAL_BUFFERS:-64MB}"
PG_IO_CONCURRENCY="${PG_IO_CONCURRENCY:-200}"

# "true" (the default) also sets wal_level=minimal, max_wal_senders=0 and
# synchronous_commit=off. With wal_level=minimal a table created or
# truncated in the same transaction that loads it writes no WAL for the
# load -- carto's CREATE TABLE/MATERIALIZED VIEW ... AS and their index
# builds among them. It rules out streaming replication, WAL archiving and
# replication slots (Postgres refuses to start with a slot or archive_mode
# on), and synchronous_commit=off can lose the last moments of commits in
# a crash. Set "false" for a host that replicates or archives: a rerun then
# resets those three settings to Postgres's defaults.
PG_BULK_LOAD="${PG_BULK_LOAD:-true}"
if [[ "$PG_BULK_LOAD" != "true" && "$PG_BULK_LOAD" != "false" ]]; then
    echo "PG_BULK_LOAD must be true or false (got '${PG_BULK_LOAD}')." >&2
    exit 1
fi

# Set to "false" to skip the /etc/sysctl.d, /etc/security/limits.d, and
# systemd LimitNOFILE tuning below entirely.
KERNEL_TUNE="${KERNEL_TUNE:-true}"

# vm.swappiness: how aggressively the kernel moves process memory to swap
# (0-200, Ubuntu default 60). Kept above 0 rather than fully disabling swap,
# since an outright swap-averse kernel makes the OOM killer more likely to
# strike instead; low-but-nonzero is the standard PostgreSQL recommendation.
VM_SWAPPINESS="${VM_SWAPPINESS:-1}"

# vm.overcommit_memory=2 makes the kernel do strict accounting (deny
# allocations up front) instead of the default heuristic overcommit, which
# is what PostgreSQL's own docs recommend to keep the OOM killer from
# targeting the postmaster. overcommit_ratio caps allocations at
# swap + this percentage of RAM; lower it if this host has little/no swap.
VM_OVERCOMMIT_MEMORY="${VM_OVERCOMMIT_MEMORY:-2}"
VM_OVERCOMMIT_RATIO="${VM_OVERCOMMIT_RATIO:-80}"

# Flush dirty pages earlier and in smaller batches (Ubuntu defaults are 10%/
# 20% of RAM) so large COPY/import bursts and checkpoints don't build up a
# huge backlog that then stalls everything during synchronous writeback.
VM_DIRTY_BACKGROUND_RATIO="${VM_DIRTY_BACKGROUND_RATIO:-3}"
VM_DIRTY_RATIO="${VM_DIRTY_RATIO:-10}"

# vm.min_free_kbytes: the memory the kernel keeps free for allocations that
# can't wait. Its own default grows with the square root of RAM, about 90 MB
# at 512 GB, which an NVMe array filling the page cache at several GB/s runs
# through before reclaim catches up; allocations then stall in direct
# reclaim. Unset, section 2b uses RAM/256, at most 2 GB, and never less than
# the kernel already has.
VM_MIN_FREE_KBYTES="${VM_MIN_FREE_KBYTES:-}"

# vm.watermark_scale_factor: how far apart the kernel's free-memory
# watermarks sit, in ten-thousandths of RAM (default 10, 0.1%). At 50 kswapd
# wakes with 0.5% of RAM still free and reclaims in the background, instead
# of the processes doing the I/O reclaiming for themselves.
VM_WATERMARK_SCALE_FACTOR="${VM_WATERMARK_SCALE_FACTOR:-50}"

# System-wide ceilings: fs.file-max bounds total open file descriptors
# across all processes. fs.aio-max-nr bounds the events the kernel's native
# AIO (io_setup, libaio) may have reserved at once; io_uring, which
# PostgreSQL 18's io_method=io_uring uses, is not counted against it. Both
# need to comfortably exceed the per-process NOFILE_LIMIT below.
FS_FILE_MAX="${FS_FILE_MAX:-2097152}"
FS_AIO_MAX_NR="${FS_AIO_MAX_NR:-1048576}"

# Per-process/user open-file and process limits ("ulimit -n" / "ulimit -u").
NOFILE_LIMIT="${NOFILE_LIMIT:-1048576}"
NPROC_LIMIT="${NPROC_LIMIT:-65536}"

# Storage. The planet host's workspace is four NVMe drives in an md RAID0
# array with a 256k chunk, so a full stripe is 1 MiB. Section 1c reads the
# array's level, chunk and disk count from sysfs and tunes for what it
# finds: read-ahead on the array, the I/O scheduler on its members, and the
# stripe geometry ext4 allocates by. STORAGE_CHUNK_KB and STORAGE_DISKS are
# what it assumes when the workspace is not on an md array (the udev rules
# are still written, for an array assembled later); what it detects wins.
# STORAGE_TUNE=false skips the section.
STORAGE_TUNE="${STORAGE_TUNE:-true}"
STORAGE_CHUNK_KB="${STORAGE_CHUNK_KB:-256}"
STORAGE_DISKS="${STORAGE_DISKS:-4}"
# Read-ahead on the array, in kB. Unset, it is four full stripes (4096 on
# the planet host), within 1 and 16 MiB.
STORAGE_READAHEAD_KB="${STORAGE_READAHEAD_KB:-}"
# "true" (the default) lets section 1c write the array's stride and stripe
# width into the ext4 superblock with tune2fs, and remount with stripe=,
# when they don't match the array. Two superblock fields change; nothing is
# formatted. "false" only prints the commands.
STORAGE_FS_TUNE="${STORAGE_FS_TUNE:-true}"
for flag in STORAGE_TUNE STORAGE_FS_TUNE; do
    if [[ "${!flag}" != "true" && "${!flag}" != "false" ]]; then
        echo "${flag} must be true or false (got '${!flag}')." >&2
        exit 1
    fi
done
for number in STORAGE_CHUNK_KB STORAGE_DISKS; do
    if [[ ! "${!number}" =~ ^[1-9][0-9]*$ ]]; then
        echo "${number} must be a positive number (got '${!number}')." >&2
        exit 1
    fi
done

# "true" (the default) writes /etc/profile.d/99-abt-io-tuning.sh, the
# settings GDAL, SQLite and imposm read from the environment, and on a host
# of 128 GB or more /etc/abt/imposm-cache.json: section 2c. ABT_TMP_DIR is
# where those tools' temp files go instead of /tmp on the root disk.
TOOL_ENV_TUNE="${TOOL_ENV_TUNE:-true}"
ABT_TMP_DIR="${ABT_TMP_DIR:-$ABT_WORKSPACE_DIR/tmp}"
IMPOSM_CACHE_CONFIG_FILE="${IMPOSM_CACHE_CONFIG_FILE:-/etc/abt/imposm-cache.json}"
# "true" exports PYTHON_JIT=1, which turns on CPython 3.15's experimental
# JIT where the interpreter was built with one (conda-forge: x86-64 only).
# abt-tools.py spends its time waiting on subprocesses, so expect nothing
# measurable; off by default.
ABT_PYTHON_JIT="${ABT_PYTHON_JIT:-false}"

# "true" (the default) makes a re-run an upgrade: apt packages, and every
# tool below that is built or downloaded, move to the newest release (or to
# the pinned one, for those with a pin). A stage that can ask what the
# newest release is compares it with what is installed, and skips the work
# when they match; the AWS CLI and micromamba publish only a "latest"
# download, so theirs is fetched and installed over what is there. "false"
# leaves every installed tool and apt package at the version it has. Either
# way the PostGIS extension is brought level with its library (section 4).
UPGRADE_TOOLS="${UPGRADE_TOOLS:-true}"
if [[ "$UPGRADE_TOOLS" != "true" && "$UPGRADE_TOOLS" != "false" ]]; then
    echo "UPGRADE_TOOLS must be true or false (got '${UPGRADE_TOOLS}')." >&2
    exit 1
fi
# Where the script records what it built, one file per tool, to make that
# comparison: the commit for imposm and tippecanoe, the version for SQLite,
# a hash of the source tree for abt-vundler and for abt-tilejoin.
ABT_VERSIONS_DIR="${ABT_VERSIONS_DIR:-/usr/local/share/abt/versions}"

# The Go toolchain imposm3 is built with: "latest" (the newest stable
# release) or a version such as 1.27.5, downloaded from go.dev and checked
# against the sha256 its release list gives. Ubuntu's golang-go can't build
# imposm3's master: go.mod there asks for a newer Go than 26.04 ships, and
# Ubuntu's build sets GOTOOLCHAIN=local, so it won't fetch one. Installed
# under GO_INSTALL_DIR and put on PATH for that build only.
GO_VERSION="${GO_VERSION:-latest}"
GO_INSTALL_DIR="${GO_INSTALL_DIR:-/opt/abt}"

# imposm3 and tippecanoe are built from source at these git refs (branch,
# tag, or commit) rather than installed from a pinned release, so "master"/
# "main" always pull in the latest upstream code.
IMPOSM_REF="${IMPOSM_REF:-master}"
TIPPECANOE_REF="${TIPPECANOE_REF:-main}"

# Set to "true" to rebuild even if a binary is already installed. Useful
# since building from a moving branch has no fixed version to compare
# against for the usual "already installed, skip" check.
FORCE_REBUILD_IMPOSM="${FORCE_REBUILD_IMPOSM:-false}"
FORCE_REBUILD_TIPPECANOE="${FORCE_REBUILD_TIPPECANOE:-false}"

# "true" (the default) builds the newest SQLite from sqlite.org's source
# release into SQLITE_PREFIX and links tippecanoe and tile-join to it,
# rather than to Ubuntu's libsqlite3 (3.46 on 26.04). Neither tool sets a
# cache pragma, so they run with the page cache their SQLite was compiled
# with: 2 MB, for .mbtiles files of tens of GB. Compile-time defaults are
# the only way to change that from outside:
#   SQLITE_DEFAULT_CACHE_SIZE      SQLITE_CACHE_KIB, per open database. Unset,
#                                  RAM/512 within 128 MiB and 1 GiB: tile-join
#                                  holds every layer's file open at once.
#   SQLITE_DEFAULT_WORKER_THREADS  4, so the sort behind an index build uses
#                                  more than one core.
# The page size is left alone, so the .mbtiles files are unchanged. Nothing
# else on the host uses this build: Python's sqlite3 and GDAL have conda's.
SQLITE_FROM_SOURCE="${SQLITE_FROM_SOURCE:-true}"
SQLITE_PREFIX="${SQLITE_PREFIX:-/opt/abt/sqlite}"
SQLITE_CACHE_KIB="${SQLITE_CACHE_KIB:-}"

# AWS CLI v2 and the duckdb CLI are only needed by init.sh's --overture path
# (S3 access for Overture's own fetch; see init.sh's preflight checks) --
# not by abt-tools.py itself, whose publish stage goes through boto3. Installed
# as prebuilt binaries (an official installer script for AWS CLI, a release
# archive for duckdb) rather than built from source, since -- unlike imposm/
# tippecanoe above -- neither needs a newer toolchain than Ubuntu ships;
# there's just no apt package for AWS CLI v2, and Ubuntu 26.04's packaged
# duckdb lags well behind what the `spatial` extension used in
# rbt-schema/scripts/overture/shard.sh expects.
DUCKDB_VERSION="${DUCKDB_VERSION:-latest}"
FORCE_REINSTALL_AWSCLI="${FORCE_REINSTALL_AWSCLI:-false}"
FORCE_REINSTALL_DUCKDB="${FORCE_REINSTALL_DUCKDB:-false}"

# The pmtiles CLI (protomaps/go-pmtiles) is what `abt-tools.py pmtiles` runs
# to convert the 3857 and 4087 bundles to RBT.pmtiles; init.sh refuses to
# start without it whenever either projection is listed. A prebuilt release
# binary, like duckdb above: there is no apt package. Pinned to a release
# rather than "latest", because the stage depends on how `pmtiles convert`
# behaves (--tmpdir, and the output being written only at the end), and the
# archive is checked against the sha256 below. For another PMTILES_VERSION,
# set PMTILES_SHA256 to that release's Linux archive for this host's
# architecture; without it the download is installed unverified, with a
# warning.
PMTILES_VERSION="${PMTILES_VERSION:-1.31.2}"
PMTILES_SHA256="${PMTILES_SHA256:-}"
FORCE_REINSTALL_PMTILES="${FORCE_REINSTALL_PMTILES:-false}"

# abt-vundler (converts a bundled mbtiles into Esri Compact Cache V2 tile
# bundles) lives in-tree at abtv2-tools/vundler-rs/ rather than a separate
# upstream repo, so -- unlike imposm/tippecanoe above -- there's no _REF to
# pick; it's built from whatever commit ABT_REPO was cloned at (section 9
# below, after the monorepo clone in section 8). Rust toolchain via rustup
# rather than `apt install cargo`, same rationale as tippecanoe above:
# Ubuntu's packaged rustc lags behind, and the crate's 2024 edition needs a
# reasonably recent compiler. RUSTUP_HOME/CARGO_HOME point at a shared
# location under /opt rather than $HOME, mirroring MAMBA_ROOT_PREFIX below,
# so this works regardless of which user runs the script.
RUSTUP_HOME="${RUSTUP_HOME:-/opt/rust/rustup}"
CARGO_HOME="${CARGO_HOME:-/opt/rust/cargo}"
export RUSTUP_HOME CARGO_HOME
FORCE_REBUILD_VUNDLER="${FORCE_REBUILD_VUNDLER:-false}"

# abt-tilejoin (joins the per-layer mbtiles in place of tippecanoe's
# tile-join, when `bundler` or init.sh is given --join-tool tilejoin-rs) is
# in-tree too, at abtv2-tools/tilejoin-rs/, and is built the same way with
# the same toolchain. It's built by default although the pipeline doesn't use
# it by default: init.sh checks for the binary before a run that asks for it,
# and a host without it could not take the flag at all.
FORCE_REBUILD_TILEJOIN="${FORCE_REBUILD_TILEJOIN:-false}"

# /opt/micromamba rather than $HOME so it's a single well-known location
# regardless of which user runs this script or later activates the env, and
# so it can be shared/inspected system-wide (e.g. by a service account).
# MICROMAMBA_BIN follows the same "bin/" layout the official micromamba
# installer uses, i.e. living inside MAMBA_ROOT_PREFIX rather than
# /usr/local/bin, so a single directory add to PATH covers both.
MAMBA_ROOT_PREFIX="${MAMBA_ROOT_PREFIX:-/opt/micromamba}"
MICROMAMBA_BIN="${MICROMAMBA_BIN:-$MAMBA_ROOT_PREFIX/bin/micromamba}"
CONDA_ENV_NAME="${CONDA_ENV_NAME:-abtv2}"
export MAMBA_ROOT_PREFIX

INSTALL_POSTGRES="${INSTALL_POSTGRES:-true}"
CONFIGURE_POSTGRES="${CONFIGURE_POSTGRES:-true}"
INSTALL_IMPOSM="${INSTALL_IMPOSM:-true}"
INSTALL_TIPPECANOE="${INSTALL_TIPPECANOE:-true}"
INSTALL_VUNDLER="${INSTALL_VUNDLER:-true}"
INSTALL_TILEJOIN="${INSTALL_TILEJOIN:-true}"
INSTALL_AWSCLI="${INSTALL_AWSCLI:-true}"
INSTALL_DUCKDB="${INSTALL_DUCKDB:-true}"
INSTALL_PMTILES="${INSTALL_PMTILES:-true}"
INSTALL_CONDA="${INSTALL_CONDA:-true}"

# --- Helpers -----------------------------------------------------------------

CURRENT_STAGE="startup"

stage() {
    CURRENT_STAGE="$1"
    echo
    echo "==> $1"
}

on_error() {
    local exit_code=$?
    echo "!!! setup_ubuntu.sh failed during stage: ${CURRENT_STAGE} (exit code ${exit_code})" >&2
    exit "$exit_code"
}
trap on_error ERR

# PG_SERVICE_NAME (section 3 below) wraps pg_ctl, but nothing stops a
# postmaster from being started directly via `pg_ctl start -D PG_DATA_DIR`
# -- e.g. by hand, while debugging -- instead of `systemctl start
# PG_SERVICE_NAME`. systemd has no record of a unit it didn't start, so
# `systemctl start`/`restart` still run the unit's own ExecStart (pg_ctl
# start), which then fails outright because a postmaster is already bound
# to PG_DATA_DIR/PG_PORT. These helpers check for that out-of-band case
# directly via `pg_ctl status` rather than trusting systemd's view alone,
# so the rest of the script behaves the same regardless of how Postgres
# was last started/stopped. They depend on PG_SERVICE_NAME/PG_DATA_DIR/
# PG_BIN_DIR, which aren't assigned their final values until section 3.

pg_is_running() {
    sudo -u postgres env "PATH=${PG_BIN_DIR}:/usr/bin:/bin" \
        pg_ctl status -D "$PG_DATA_DIR" >/dev/null 2>&1
}

pg_service_stop() {
    # A checkpoint now leaves the shutdown checkpoint little to write, so the
    # stop is quick whatever was dirty in shared_buffers -- and on the first
    # run after an upgrade of this script it is still the old unit, with its
    # two-minute limit, that does the stopping. Best effort: nothing may be
    # listening, or not on the port PG_PORT now names.
    sudo -u postgres psql -p "$PG_PORT" -qAtc "CHECKPOINT" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "$PG_SERVICE_NAME" 2>/dev/null; then
        sudo systemctl stop "$PG_SERVICE_NAME"
    fi
    # Fallback: systemd only stopped something above if it was the one that
    # started it. A postmaster started directly via pg_ctl is invisible to
    # systemd and would otherwise still be left holding PG_DATA_DIR/PG_PORT.
    if pg_is_running; then
        echo "Stopping postmaster running against ${PG_DATA_DIR} (not managed by ${PG_SERVICE_NAME}.service)"
        sudo -u postgres env "PATH=${PG_BIN_DIR}:/usr/bin:/bin" \
            pg_ctl stop -D "$PG_DATA_DIR" -m fast -w -t "$PG_CTL_TIMEOUT" 2>/dev/null \
            || sudo kill "$(sudo head -n1 "$PG_DATA_DIR/postmaster.pid" 2>/dev/null)" 2>/dev/null \
            || true
    fi
}

pg_service_ensure_running() {
    if pg_is_running; then
        echo "Postgres is already running against ${PG_DATA_DIR}"
    else
        echo "${PG_SERVICE_NAME} is not running, starting it"
        sudo systemctl start "$PG_SERVICE_NAME"
    fi
}

# The cluster outside the workspace that section 3 replaces: PostgreSQL
# PG_REPLACE_MAJOR in PG_REPLACE_DIR (see pg_cluster_to_replace). Its own
# major's pg_ctl when that is still installed, since the new cluster's major
# may be another.
pg_replaced_ctl() {
    local bin="/usr/lib/postgresql/${PG_REPLACE_MAJOR}/bin"
    if [[ ! -x "$bin/pg_ctl" ]]; then
        bin="$PG_BIN_DIR"
    fi
    sudo -u postgres env "PATH=${bin}:/usr/bin:/bin" pg_ctl "$@"
}

# pg_service_stop stops the replaced cluster while the unit still runs it.
# This also stops one started with pg_ctl directly, and fails if it is
# still up: the new cluster takes the same port.
pg_replaced_stop() {
    if pg_replaced_ctl status -D "$PG_REPLACE_DIR" >/dev/null 2>&1; then
        echo "Stopping the postmaster running against ${PG_REPLACE_DIR}"
        pg_replaced_ctl stop -D "$PG_REPLACE_DIR" -m fast -w -t "$PG_CTL_TIMEOUT" || true
    fi
    ! pg_replaced_ctl status -D "$PG_REPLACE_DIR" >/dev/null 2>&1
}

# Deletes the replaced cluster once the new one is running, so a run that
# fails before then leaves it intact, and the unit still pointing at it.
# The checks repeat what chose it: whatever else, never the cluster this run
# set up, one under the workspace, or one that is running. The contents go
# first, as the FORCE_REINIT_POSTGRES wipe does them, then the directory,
# which stays when it is a mount point.
pg_replaced_delete() {
    # pg_dropcluster has already removed it when it was also the
    # postgresql-common <major>/main cluster's directory.
    if ! sudo test -d "$PG_REPLACE_DIR"; then
        return 0
    fi
    if [[ -z "$PG_REPLACE_DIR" || "$PG_REPLACE_DIR" == "$PG_DATA_DIR" ]] \
        || path_under "$ABT_WORKSPACE_DIR" "$PG_REPLACE_DIR" \
        || pg_replaced_ctl status -D "$PG_REPLACE_DIR" >/dev/null 2>&1; then
        echo "Warning: not deleting ${PG_REPLACE_DIR:-the replaced cluster}: it is running, or it is this run's cluster." >&2
        return 0
    fi
    echo "Deleting the PostgreSQL ${PG_REPLACE_MAJOR} cluster at ${PG_REPLACE_DIR}, outside ${ABT_WORKSPACE_DIR}"
    sudo find "${PG_REPLACE_DIR:?}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
    sudo rmdir "$PG_REPLACE_DIR" 2>/dev/null || true
}

# Everything below, down to section 1, reads its arguments or stdin and
# prints its answer: no sudo, no network, nothing written. That is what lets
# tests/test_setup_*.py lift each function out with sed and call it with a
# made-up host. To stay liftable a function must not hold a line that is
# only "}" before its last.

# Prints vm.min_free_kbytes for a host with $1 kB of RAM: RAM/256, at most
# 2 GB. See VM_MIN_FREE_KBYTES.
vm_min_free_kbytes() {
    local kb=$(( $1 / 256 ))
    echo $(( kb > 2097152 ? 2097152 : kb ))
}

# Succeeds when huge pages should be reserved, for PG_HUGE_PAGES=$1 and a
# shared_buffers of $2 kB. See PG_HUGE_PAGES.
huge_pages_wanted() {
    case "$1" in
        on) return 0 ;;
        try) (( $2 >= 32 * 1024 * 1024 )) ;;
        *) return 1 ;;
    esac
}

# Prints "<level> <chunk_kb> <raid_disks>" for the md array block device $1
# (md0, or a partition of it such as md0p1), read from sysfs under $2
# (default /sys). Fails for a device that is not an md array.
md_geometry() {
    local name="$1" root="${2:-/sys}" md chunk disks
    md="${root}/block/${name}/md"
    if [[ ! -d "$md" && "$name" =~ ^(md[0-9]+)p[0-9]+$ ]]; then
        md="${root}/block/${BASH_REMATCH[1]}/md"
    fi
    [[ -r "$md/level" ]] || return 1
    chunk="$(cat "$md/chunk_size" 2>/dev/null || echo 0)"
    disks="$(cat "$md/raid_disks" 2>/dev/null || echo 0)"
    echo "$(<"$md/level") $(( chunk / 1024 )) ${disks}"
}

# Reads `tune2fs -l` output on stdin and prints "<block_size> <stride>
# <stripe_width> <reserved_percent>". tune2fs leaves the two RAID lines out
# when they were never set, which reads as 0 here.
ext4_geometry() {
    awk -F': *' '
        /^Block count:/ { blocks = $2 }
        /^Reserved block count:/ { reserved = $2 }
        /^Block size:/ { size = $2 }
        /^RAID stride:/ { stride = $2 }
        /^RAID stripe width:/ { width = $2 }
        END {
            if (size == "") exit 1
            percent = blocks > 0 ? int(reserved * 100 / blocks + 0.5) : 0
            printf "%d %d %d %d\n", size, stride, width, percent
        }'
}

# Prints "<stride> <stripe_width>" in filesystem blocks for an array with a
# chunk of $1 kB over $2 data disks and a filesystem block of $3 bytes: the
# stride is one chunk, the stripe width one full stripe. 64 and 256 for the
# planet host's 256k chunk, four disks and 4 kB blocks.
ext4_stripe_target() {
    local stride=$(( $1 * 1024 / $3 ))
    echo "${stride} $(( stride * $2 ))"
}

# Prints the read-ahead for an array with a chunk of $1 kB over $2 disks:
# four full stripes, within 1 and 16 MiB. md's own default is two.
storage_readahead_kb() {
    local kb=$(( $1 * $2 * 4 ))
    echo $(( kb < 1024 ? 1024 : (kb > 16384 ? 16384 : kb) ))
}

# Prints /etc/udev/rules.d/99-abt-storage.rules, with a read-ahead of $1 kB.
# The members are matched by the RAID signature blkid finds on them, not by
# name: NVMe names move between boots. The signature is the same at every
# RAID level, so the member rules apply to any whole SSD in any md array on
# the host, and rotational==0 keeps them off hard disks, which need their
# scheduler. One attribute per rule, so a write that fails (wbt_lat_usec is
# absent on a kernel built without writeback throttling) can't take the
# others on its line with it.
udev_storage_rules() {
    cat <<EOF
# Managed by setup_ubuntu.sh -- block-layer settings for md RAID0 arrays, and
# for the SSDs any md array is built from. Re-running the script regenerates
# this file.

# The array: read ahead in whole stripes, so a sequential read keeps every
# member busy.
ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="md*", ATTR{md/level}=="raid0", ATTR{queue/read_ahead_kb}="$1"

# Whole SSDs that are members of an md array, at any RAID level. No I/O
# scheduler: NVMe has a queue per CPU and nothing to reorder for. Complete
# each request on the CPU that submitted it. Don't feed the entropy pool
# from I/O timing. No writeback throttling: it holds back the bulk writes a
# build is made of to protect latency nothing here needs.
ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", ENV{ID_FS_TYPE}=="linux_raid_member", ATTR{queue/rotational}=="0", ATTR{queue/scheduler}="none"
ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", ENV{ID_FS_TYPE}=="linux_raid_member", ATTR{queue/rotational}=="0", ATTR{queue/rq_affinity}="2"
ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", ENV{ID_FS_TYPE}=="linux_raid_member", ATTR{queue/rotational}=="0", ATTR{queue/add_random}="0"
ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", ENV{ID_FS_TYPE}=="linux_raid_member", ATTR{queue/rotational}=="0", ATTR{queue/wbt_lat_usec}="0"
EOF
}

# Succeeds when the comma-separated mount options $1 hold $2 as a whole
# option: "discard" is not in "nodiscard".
has_mount_option() {
    [[ ",$1," == *",$2,"* ]]
}

# Prints /etc/profile.d/99-abt-io-tuning.sh: the settings the pipeline's
# tools take from the environment. $1 is the temp directory, $2 the imposm
# cache config to point imposm at (empty for none), $3 "true" to turn the
# Python JIT on. Written for sh, which is what /etc/profile sources it with.
# Every line is NAME="${NAME:-value}": init.sh sources the file on each
# start, and a plain assignment there would put back a value the caller
# exported to try another one.
io_tuning_env() {
    local tmp_dir="$1" imposm_config="$2" python_jit="$3"
    cat <<EOF
# Managed by setup_ubuntu.sh -- I/O settings for the ABT pipeline's tools.
# Re-running the script regenerates this file. Login shells source it, and
# so does init.sh. Each variable is set only when it isn't already, so a
# value you export yourself wins.

# ogr2ogr reads Postgres through a cursor, 500 rows per fetch by default:
# one round trip per 500 features of every layer export writes.
export OGR_PG_CURSOR_PAGE="\${OGR_PG_CURSOR_PAGE:-10000}"

# GDAL's own SQLite/GeoPackage reads and writes: a 1 GB page cache instead
# of 2 MB, and no fsync per transaction. The files are intermediates that a
# rerun rebuilds.
export OGR_SQLITE_CACHE="\${OGR_SQLITE_CACHE:-1024}"
export OGR_SQLITE_SYNCHRONOUS="\${OGR_SQLITE_SYNCHRONOUS:-OFF}"

# GDAL's and SQLite's temp files. Unset, GDAL writes them to TMPDIR or else
# the directory it was started in, and SQLite to /var/tmp or /tmp on the
# root disk. Only while the directory is there: GDAL fails outright on a
# CPL_TMPDIR that isn't.
if [ -d "${tmp_dir}" ]; then
    export CPL_TMPDIR="\${CPL_TMPDIR:-${tmp_dir}}"
    export SQLITE_TMPDIR="\${SQLITE_TMPDIR:-${tmp_dir}}"
fi
EOF
    if [[ -n "$imposm_config" ]]; then
        echo
        echo "# imposm reads its LevelDB cache settings from this file at start."
        echo "export IMPOSM_CACHE_CONFIG=\"\${IMPOSM_CACHE_CONFIG:-${imposm_config}}\""
    fi
    if [[ "$python_jit" == "true" ]]; then
        echo
        echo "# CPython's experimental JIT (ABT_PYTHON_JIT=true)."
        echo "export PYTHON_JIT=\"\${PYTHON_JIT:-1}\""
    fi
}

# Prints imposm's cache config (JSON) for a host with $1 kB of RAM, or
# nothing for one under 128 GB, which keeps imposm's own defaults. Those are
# a 16 MB block cache, 32 MB table files and 64 open files per LevelDB,
# sized for a laptop: a planet's node-coordinate cache is tens of GB, which
# at 32 MB a file is thousands of files, of which LevelDB may hold 64 open.
# The keys are the ones imposm3's cache/config.go decodes; one it doesn't
# know is ignored without an error. Indented so that no line is only "}".
imposm_cache_config() {
    (( $1 >= 120 * 1024 * 1024 )) || return 0
    cat <<'EOF'
  {
    "Coords":      {"CacheSizeM": 2048, "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096},
    "Nodes":       {"CacheSizeM": 512,  "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096},
    "Ways":        {"CacheSizeM": 1024, "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096},
    "Relations":   {"CacheSizeM": 512,  "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096},
    "CoordsIndex": {"CacheSizeM": 1024, "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096},
    "WaysIndex":   {"CacheSizeM": 1024, "WriteBufferSizeM": 256, "MaxFileSizeM": 256, "MaxOpenFiles": 4096}
  }
EOF
}

# Prints the page cache, in KiB, that the SQLite built for tippecanoe gets
# on a host with $1 kB of RAM: RAM/512, within 128 MiB and 1 GiB. The cache
# is per open database, and tile-join holds every layer's file open at once
# (about 62), so between them they can fill an eighth of RAM. A flat 1 GiB
# each was half of a 128 GB host, under vm.overcommit_memory=2. See
# SQLITE_FROM_SOURCE.
sqlite_cache_kib() {
    local kib=$(( $1 / 512 ))
    echo $(( kib < 131072 ? 131072 : (kib > 1048576 ? 1048576 : kib) ))
}

# Reads `apt-cache search --names-only` output on stdin and prints the
# newest PostgreSQL major that has both a server package and a PostGIS 3
# build for it. A new major reaches the repository before its PostGIS does.
resolve_pg_major() {
    awk '
        $1 ~ /^postgresql-[0-9]+$/ { split($1, part, "-"); server[part[2]] = 1 }
        $1 ~ /^postgresql-[0-9]+-postgis-3$/ { split($1, part, "-"); postgis[part[2]] = 1 }
        END {
            best = 0
            for (major in server) if ((major in postgis) && major + 0 > best) best = major + 0
            if (!best) exit 1
            print best
        }'
}

# Prints the PostgreSQL major to run. $1 is PG_MAJOR as the operator set it
# (empty, "latest" or a number), $2 the major of the cluster this host
# already has (empty for none), $3 the newest major available, $4
# FORCE_REINIT_POSTGRES. An existing cluster keeps its major unless the
# operator names another and says to reinitialize: a newer server can't
# start on an older data directory, and this is asked before anything is
# stopped.
pg_major_choice() {
    local requested="$1" existing="$2" latest="$3" force="$4" target
    case "$requested" in
        "") target="${existing:-$latest}" ;;
        latest) target="$latest" ;;
        *) target="$requested" ;;
    esac
    if [[ -z "$target" ]]; then
        echo "Could not work out which PostgreSQL major to install; set PG_MAJOR." >&2
        return 1
    fi
    if [[ -n "$existing" && "$target" != "$existing" && "$force" != "true" ]]; then
        echo "This host's cluster is PostgreSQL ${existing}, and PG_MAJOR asks for ${target}. PostgreSQL ${target} can't" >&2
        echo "start on a ${existing} data directory. Unset PG_MAJOR to keep ${existing}, or set" >&2
        echo "PG_MAJOR=${target} FORCE_REINIT_POSTGRES=true to initialize a new, empty ${target} cluster" >&2
        echo "(the database is then gone: run import and carto again)." >&2
        return 1
    fi
    echo "$target"
}

# Reads a systemd unit written by section 3 on stdin and prints the data
# directory it runs.
unit_pgdata() {
    sed -n 's/^Environment=PGDATA=//p' | head -n1
}

# Succeeds when the path $2 is the directory $1 or below it. A sibling that
# shares the prefix (/rbt2 beside /rbt) isn't.
path_under() {
    [[ -n "$2" && "${2%/}/" == "${1%/}/"* ]]
}

# Succeeds when the run has to stop: PG_SERVICE_NAME's unit names the data
# directory $2, no cluster is in it ($3 is "true" when PG_VERSION is there),
# and the operator neither named a directory ($1, PG_DATA_DIR) nor asked for
# a new cluster ($4, FORCE_REINIT_POSTGRES). That is what a host looks like
# while the filesystem its cluster is on isn't mounted. Read as a fresh
# host, it would get the newest major and an empty cluster on whatever disk
# is there, and the unit would be rewritten to run that one. Only a
# directory under the workspace $5 counts: one outside it would be replaced
# by a new cluster under the workspace even if its cluster were there.
pg_cluster_missing() {
    [[ -z "$1" && -n "$2" && "$3" != "true" && "$4" != "true" ]] && path_under "$5" "$2"
}

# Prints the data directory $2 that PG_SERVICE_NAME's unit runs, and
# succeeds, when that cluster is to be stopped and deleted: there is one
# ($3 is "true" when PG_VERSION is there), it is outside the workspace $4,
# and PG_DATA_DIR ($1) doesn't name it on this run. The cluster belongs on
# the disks the downloads are on; an operator who wants one elsewhere sets
# PG_DATA_DIR every run.
pg_cluster_to_replace() {
    local named="$1" unit_dir="$2" has_cluster="$3" workspace="$4"
    if [[ -n "$unit_dir" && "$has_cluster" == "true" && "$unit_dir" != "$named" ]] \
        && ! path_under "$workspace" "$unit_dir"; then
        echo "$unit_dir"
        return 0
    fi
    return 1
}

# Prints the data directory to use when PG_DATA_DIR is unset: the existing
# cluster's ($3) when its major ($4) is the one to run ($2), else
# <workspace $1>/pgdata/<major>. A cluster outside the workspace never gets
# here as the existing one: pg_cluster_to_replace has marked it for deletion.
pg_default_data_dir() {
    local workspace="$1" major="$2" existing_dir="$3" existing_major="$4"
    if [[ -n "$existing_dir" && "$existing_major" == "$major" ]]; then
        echo "$existing_dir"
    else
        echo "${workspace%/}/pgdata/${major}"
    fi
}

# Reads `pg_lsclusters -h` on stdin. $1 is the major being installed, $2
# FORCE_REINIT_POSTGRES. A postgresql-common "main" cluster of that major is
# on the port this script's own cluster takes, so one of the two has to go.
# Prints its data directory when it is to be dropped, and nothing when there
# is none. pg_dropcluster deletes the data directory, and on a host set up
# by hand (Ubuntu's postgresql package, then an import) that cluster is the
# database. Outside the workspace $3 it goes all the same, like any cluster
# there (see PG_DATA_DIR). Under it, it was put there on purpose, and
# without FORCE_REINIT_POSTGRES this fails instead.
pg_main_cluster_to_drop() {
    local major="$1" force="$2" workspace="$3" dir
    dir="$(awk -v v="$major" '$1 == v && $2 == "main" { print $6; exit }')"
    if [[ -z "$dir" ]]; then
        return 0
    fi
    if [[ "$force" != "true" ]] && path_under "$workspace" "$dir"; then
        echo "This host has a postgresql-common ${major}/main cluster at ${dir}. This script runs its own" >&2
        echo "cluster on the same port, so that one has to be dropped, and its data goes with it. Nothing has" >&2
        echo "been dropped or stopped. Dump anything you need from it, then drop it yourself" >&2
        echo "(sudo pg_dropcluster --stop ${major} main) and rerun, or rerun with FORCE_REINIT_POSTGRES=true," >&2
        echo "which drops it and initializes this script's cluster from empty." >&2
        return 1
    fi
    echo "$dir"
}

# Prints the major to configure when INSTALL_POSTGRES=false installs none:
# the cluster's own ($2, from its PG_VERSION) when there is one, since only
# that major's binaries can run it; else PG_MAJOR as the operator set it
# ($1); else the client's ($3, from psql), which with two majors installed
# is the newer one's and not necessarily the server's.
pg_major_without_install() {
    local requested="$1" cluster="$2" client="$3"
    if [[ -n "$cluster" ]]; then
        if [[ -n "$requested" && "$requested" != "latest" && "$requested" != "$cluster" ]]; then
            echo "PG_MAJOR=${requested}, but the cluster is PostgreSQL ${cluster}: configuring it as ${cluster}." >&2
        fi
        echo "$cluster"
    elif [[ -n "$requested" && "$requested" != "latest" ]]; then
        echo "$requested"
    else
        echo "$client"
    fi
}

# Prints PG_SERVICE_NAME's unit: PostgreSQL $1 on the data directory $2,
# with its binaries in $3, logging to $4, an open-file limit of $5, and $6
# seconds for pg_ctl to wait on a start or a stop (PG_CTL_TIMEOUT).
#
# RequiresMountsFor orders the unit after the filesystem the data directory
# is on, and keeps it from starting without it. local-fs.target does
# neither for an array mounted with nofail, and Postgres started on the
# empty mount point finds no cluster. systemd waits a minute longer than
# pg_ctl: when pg_ctl gives up first it only reports the failure, but
# systemd kills a postmaster that is still replaying WAL or writing its
# shutdown checkpoint, and the next start replays it all again.
pg_unit_file() {
    local major="$1" data_dir="$2" bin_dir="$3" log_file="$4" nofile="$5" seconds="$6"
    cat <<EOF
# Managed by setup_ubuntu.sh -- wraps pg_ctl directly rather than using
# postgresql-common's cluster tooling, since this cluster was initialized
# with a plain initdb instead of pg_createcluster.
[Unit]
Description=PostgreSQL ${major} (${data_dir}, managed by setup_ubuntu.sh)
After=network.target
RequiresMountsFor=${data_dir}

[Service]
Type=forking
User=postgres
Group=postgres
Environment=PGDATA=${data_dir}
Environment=PATH=${bin_dir}:/usr/bin:/bin
ExecStart=${bin_dir}/pg_ctl start -D ${data_dir} -l ${log_file} -w -t ${seconds}
ExecStop=${bin_dir}/pg_ctl stop -D ${data_dir} -m fast -t ${seconds}
ExecReload=${bin_dir}/pg_ctl reload -D ${data_dir}
TimeoutStartSec=$(( seconds + 60 ))
TimeoutStopSec=$(( seconds + 60 ))
LimitNOFILE=${nofile}

[Install]
WantedBy=multi-user.target
EOF
}

# Prints the chunk size $1 (kB) as an io_combine_limit, within Postgres's
# default of 128 kB and its maximum of 1 MB.
io_combine_limit_kb() {
    echo $(( $1 < 128 ? 128 : ($1 > 1024 ? 1024 : $1) ))
}

# Prints the ALTER SYSTEM statements for I/O. $1 lists the settings this
# server has (names from pg_settings, space or newline separated), so each
# is set only where it exists: PostgreSQL 17 has io_combine_limit and none
# of the AIO settings, 18 sizes its I/O workers with io_workers, and 19
# replaced that with a pool that grows to io_max_workers. A name the server
# doesn't know fails the whole batch. $2 is io_method, $3 the worker count,
# $4 the combine limit in kB, $5 PG_CRASH_UNSAFE.
pg_io_sql() {
    local gucs=" ${1//$'\n'/ } " method="$2" workers="$3" combine_kb="$4" crash_unsafe="$5"
    if [[ "$gucs" == *" io_method "* ]]; then
        echo "ALTER SYSTEM SET io_method = '${method}';"
    fi
    if [[ "$gucs" == *" io_max_workers "* ]]; then
        echo "ALTER SYSTEM SET io_max_workers = ${workers};"
    elif [[ "$gucs" == *" io_workers "* ]]; then
        echo "ALTER SYSTEM SET io_workers = ${workers};"
    fi
    # The ceiling along with the limit: Postgres quietly lowers a limit that
    # is above its ceiling. A server without the ceiling setting (17) has a
    # fixed one of 256 kB, and refuses a limit above that outright.
    if [[ "$gucs" == *" io_max_combine_limit "* ]]; then
        echo "ALTER SYSTEM SET io_max_combine_limit = '${combine_kb}kB';"
    elif (( combine_kb > 256 )); then
        combine_kb=256
    fi
    if [[ "$gucs" == *" io_combine_limit "* ]]; then
        echo "ALTER SYSTEM SET io_combine_limit = '${combine_kb}kB';"
    fi
    # RESET rather than nothing, so a rerun without PG_CRASH_UNSAFE turns
    # both back on.
    if [[ "$crash_unsafe" == "true" ]]; then
        echo "ALTER SYSTEM SET fsync = off;"
        echo "ALTER SYSTEM SET full_page_writes = off;"
    else
        echo "ALTER SYSTEM RESET fsync;"
        echo "ALTER SYSTEM RESET full_page_writes;"
    fi
}

# Reads go.dev's release list (https://go.dev/dl/?mode=json&include=all) on
# stdin and prints "<version> <sha256>" for the Linux archive of Go $1
# ("latest" for the newest stable release, else a version such as go1.27.5)
# on architecture $2 (amd64 or arm64). Fails when the list has no such
# archive, rather than leave the caller to install one unchecked.
go_release() {
    jq -r --arg want "$1" --arg arch "$2" '
        [.[] | select(if $want == "latest" then .stable else .version == $want end)][0]
        | select(. != null)
        | .version as $version
        | .files[]
        | select(.os == "linux" and .arch == $arch and .kind == "archive")
        | "\($version) \(.sha256)"' | grep .
}

# Reads sqlite.org's download page on stdin and prints "<version>
# <relative-url> <sha3-256>" for the newest sqlite-autoconf source release.
# The page carries a CSV comment for scripts: PRODUCT,VERSION,RELATIVE-URL,
# SIZE-IN-BYTES,SHA3-HASH.
sqlite_release() {
    awk -F, '
        $1 == "PRODUCT" && $3 ~ /sqlite-autoconf-[0-9]+\.tar\.gz$/ { print $2, $3, $5; found = 1; exit }
        END { if (!found) exit 1 }'
}

# Prints the name of duckdb's Linux CLI archive for the release tag $1
# (v2.0.1; empty when "latest" couldn't be resolved) on architecture $2
# (amd64 or arm64). 2.0.0 renamed the archive and made it a tarball, and the
# old name is a 404 on every release since. A 1.x release has only the zip.
duckdb_asset() {
    local major="${1#v}"
    major="${major%%.*}"
    if [[ "$major" =~ ^[0-9]+$ ]] && (( major < 2 )); then
        echo "duckdb_cli-linux-$2.zip"
    else
        echo "duckdb-cli-linux-$2.tar.gz"
    fi
}

# Reads what `pmtiles version` prints on stdin ("pmtiles 1.31.2, commit ...,
# built at ...") and prints the release, to compare with PMTILES_VERSION.
pmtiles_release() {
    sed -n 's/^pmtiles \([^, ]*\).*/\1/p' | head -n1
}

# Reads a conda env file on stdin and prints the Python it pins, as
# major.minor.
env_python_minor() {
    sed -n 's/^ *- *python=\([0-9]*\.[0-9]*\).*/\1/p' | head -n1
}

# Prints a hash of the files cargo builds abt-tilejoin from, for the crate in
# directory $1. A re-run rebuilds when it differs from the hash recorded at
# the last build.
#
# .cargo/config.toml is one of those files: it holds the SQLite compile flags
# the join's speed at many threads depends on, and nothing under src/ changes
# when they do. target/ (build output), tests/ and bench/ are left out: they
# don't change the binary, and hashing them would rebuild on a README edit.
# tests/test_setup_tilejoin_hash.py calls this function on its own.
tilejoin_source_hash() {
    (cd "$1" && find Cargo.toml Cargo.lock .cargo src -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
}

# --- 1. OS check --------------------------------------------------------------

stage "Checking OS"
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    if [[ "${ID:-}" != "ubuntu" || "${VERSION_ID:-}" != "26.04" ]]; then
        echo "Warning: this script targets Ubuntu 26.04; detected ${PRETTY_NAME:-an unrecognized OS}. Continuing anyway." >&2
    fi
else
    echo "Warning: /etc/os-release not found; cannot verify OS. Continuing anyway." >&2
fi

# --- 1a. Postgres sizing check ------------------------------------------------
#
# Prints the SQL that creates role $1 if it's missing, then sets its
# attributes and its password ($2) either way. Run by section 4, as the
# postgres superuser.
#
# Both values are the operator's, so they're quoted here rather than pasted
# in. A ' in the old `PASSWORD '${PG_PASSWORD}'` ended the literal, and the
# rest of the password ran as SQL. Doubling the quote character is all SQL
# asks of an identifier or a literal once standard_conforming_strings is on,
# which the first statement sees to. The role was also created inside a DO
# block, whose dollar-quoted body a password containing $$ closed early, so
# this uses \gexec for the "if it's missing" instead.
#
# Printed for psql's stdin, not handed to `psql -v`: sudo logs the command
# line it runs and `ps` shows it, and the password belongs in neither.
# tests/test_setup_role_sql.py calls this function on its own.
pg_role_sql() {
    local single="'" double='"' role_ident role_literal password_literal
    role_ident="${double}${1//$double/$double$double}${double}"
    role_literal="${single}${1//$single/$single$single}${single}"
    password_literal="${single}${2//$single/$single$single}${single}"
    cat <<SQL
SET standard_conforming_strings = on;
SELECT format('CREATE ROLE %I', ${role_literal}::text)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = ${role_literal}) \gexec
ALTER ROLE ${role_ident} WITH LOGIN SUPERUSER PASSWORD ${password_literal};
SQL
}

# Postgres won't start (and a rerun can't recover it) if shared_buffers
# doesn't fit, e.g. the planet tier's 96GB on a 32 GB host -- and under
# vm.overcommit_memory=2 (section 2b) even a smaller overshoot fails. So
# this stops before anything is installed, rather than after the restart
# in section 5.

# Prints a Postgres memory setting (e.g. 96GB, 512MB, 16384kB, or a bare
# count of 8 kB pages) in kB; fails for anything else.
pg_size_kb() {
    local value="$1" number unit
    number="${value%%[!0-9]*}"
    unit="${value#"$number"}"
    [[ -n "$number" ]] || return 1
    case "${unit,,}" in
        kb) echo "$number" ;;
        mb) echo $((number * 1024)) ;;
        gb) echo $((number * 1024 * 1024)) ;;
        tb) echo $((number * 1024 * 1024 * 1024)) ;;
        "") echo $((number * 8)) ;;
        *) return 1 ;;
    esac
}

if [[ "$CONFIGURE_POSTGRES" == "true" ]]; then
    stage "Checking Postgres sizing (PG_TIER=${PG_TIER}, shared_buffers=${PG_SHARED_BUFFERS})"
    if ! SHARED_BUFFERS_KB="$(pg_size_kb "$PG_SHARED_BUFFERS")"; then
        echo "PG_SHARED_BUFFERS='${PG_SHARED_BUFFERS}' isn't a size Postgres understands (e.g. 8GB, 512MB)." >&2
        exit 1
    fi
    if [[ -z "$MEM_TOTAL_KB" ]]; then
        echo "Warning: could not read MemTotal; skipping the shared_buffers size check." >&2
    elif (( SHARED_BUFFERS_KB * 10 > MEM_TOTAL_KB * 4 )); then
        echo "PG_SHARED_BUFFERS=${PG_SHARED_BUFFERS} is more than 40% of this host's $((MEM_TOTAL_KB / 1024 / 1024)) GiB of RAM," >&2
        echo "so Postgres would fail to start after tuning. Unset it to get the tier's default, which fits" >&2
        echo "this host, or set it to about 25% of RAM (see docs/operate/performance.md)." >&2
        exit 1
    fi
fi

# --- 1b. ABT root directory ----------------------------------------------------
#
# Creates /rbt (or wherever ABT_WORKSPACE_DIR points) up front, before
# anything tries to clone into it or write pipeline output there. A plain
# `mkdir` would fail for a root-level path like /rbt, so this uses sudo and
# then hands ownership to PIPELINE_USER so every later step (git clone,
# micromamba, python abt-tools.py) can write there without sudo.

stage "Ensuring ABT root directory ${ABT_WORKSPACE_DIR} exists"
sudo mkdir -p "$ABT_WORKSPACE_DIR" "$ABT_RUN_DIR" "$ABT_RUN_DIR_3395"
sudo chown "${PIPELINE_USER}:${PIPELINE_GROUP}" "$ABT_WORKSPACE_DIR" "$ABT_RUN_DIR" "$ABT_RUN_DIR_3395"

if ! mountpoint -q "$ABT_WORKSPACE_DIR" && ! mountpoint -q "$(dirname "$ABT_WORKSPACE_DIR")"; then
    echo "Warning: neither ${ABT_WORKSPACE_DIR} nor its parent directory is a separate mount point." >&2
    echo "If this is meant to live on dedicated/fast storage, mount it there before re-running." >&2
fi

# --- 1c. Storage: md RAID0 array, block layer, ext4 ----------------------------
#
# Finds the device under ABT_WORKSPACE_DIR. When it is an md RAID0 array,
# its chunk and disk count replace STORAGE_CHUNK_KB/STORAGE_DISKS, and with
# STORAGE_TUNE=true the array, its member disks and its ext4 filesystem are
# tuned for it. Nothing here creates, formats or unmounts anything, and
# /etc/fstab is never edited: what can't be changed on a mounted filesystem
# is printed as a command to run instead.
#
# The detection runs even with STORAGE_TUNE=false. It only reads, and
# section 5 uses it to size io_combine_limit.

WORKSPACE_SOURCE="$(findmnt -n -o SOURCE -T "$ABT_WORKSPACE_DIR" 2>/dev/null || true)"
# A bind mount or subvolume is listed as /dev/md0[/path].
WORKSPACE_SOURCE="${WORKSPACE_SOURCE%%\[*}"
WORKSPACE_MOUNT="$(findmnt -n -o TARGET -T "$ABT_WORKSPACE_DIR" 2>/dev/null || true)"
WORKSPACE_FSTYPE="$(findmnt -n -o FSTYPE -T "$ABT_WORKSPACE_DIR" 2>/dev/null || true)"
WORKSPACE_OPTIONS="$(findmnt -n -o OPTIONS -T "$ABT_WORKSPACE_DIR" 2>/dev/null || true)"
WORKSPACE_DEVICE=""
WORKSPACE_BLOCK_NAME=""
WORKSPACE_ON_ARRAY=false
MD_NAME=""
MD_LEVEL=""
if [[ "$WORKSPACE_SOURCE" == /dev/* ]]; then
    # /dev/md/<name> is a symlink to /dev/md127.
    WORKSPACE_DEVICE="$(readlink -f "$WORKSPACE_SOURCE")"
    WORKSPACE_BLOCK_NAME="$(basename "$WORKSPACE_DEVICE")"
    if MD_GEOMETRY="$(md_geometry "$WORKSPACE_BLOCK_NAME")"; then
        read -r MD_LEVEL MD_CHUNK_KB MD_DISKS <<<"$MD_GEOMETRY"
        if [[ "$MD_LEVEL" == "raid0" ]] && (( MD_CHUNK_KB > 0 && MD_DISKS > 0 )); then
            # md0 for md0, and for its partition md0p1.
            MD_NAME="${WORKSPACE_BLOCK_NAME%p[0-9]*}"
            WORKSPACE_ON_ARRAY=true
            STORAGE_CHUNK_KB="$MD_CHUNK_KB"
            STORAGE_DISKS="$MD_DISKS"
        fi
    fi
fi
STORAGE_READAHEAD_KB="${STORAGE_READAHEAD_KB:-$(storage_readahead_kb "$STORAGE_CHUNK_KB" "$STORAGE_DISKS")}"
PG_IO_COMBINE_LIMIT_KB="${PG_IO_COMBINE_LIMIT_KB:-$(io_combine_limit_kb "$STORAGE_CHUNK_KB")}"

if [[ "$STORAGE_TUNE" == "true" ]]; then
    stage "Tuning storage under ${ABT_WORKSPACE_DIR}"
    if [[ "$WORKSPACE_ON_ARRAY" == "true" ]]; then
        echo "${ABT_WORKSPACE_DIR} is on /dev/${MD_NAME}: RAID0, ${STORAGE_DISKS} disks, ${STORAGE_CHUNK_KB}k chunk, $(( STORAGE_CHUNK_KB * STORAGE_DISKS ))k full stripe"
    elif [[ -n "$MD_LEVEL" ]]; then
        echo "${ABT_WORKSPACE_DIR} is on an md ${MD_LEVEL} array, not RAID0: its read-ahead and filesystem are left alone."
        echo "The udev rules written below still take the I/O scheduler off its SSDs from the next boot."
    else
        echo "${ABT_WORKSPACE_DIR} is on ${WORKSPACE_SOURCE:-a device findmnt could not name}, which is not an md array."
        echo "Only the udev rules are written: they apply to any md array on this host, now or later."
    fi

    udev_storage_rules "$STORAGE_READAHEAD_KB" | sudo tee /etc/udev/rules.d/99-abt-storage.rules >/dev/null
    sudo chmod 644 /etc/udev/rules.d/99-abt-storage.rules
    sudo udevadm control --reload 2>/dev/null || true
    echo "Wrote /etc/udev/rules.d/99-abt-storage.rules (read-ahead ${STORAGE_READAHEAD_KB} kB on RAID0 arrays; no scheduler on any md array's SSDs)"

    if [[ "$WORKSPACE_ON_ARRAY" == "true" ]]; then
        # The rules take effect when udev next sees the devices, which is the
        # next boot. The same values are written to sysfs here so this boot
        # has them too, rather than replaying events for every block device.
        # A write that fails is a queue attribute this kernel doesn't have.
        echo "$STORAGE_READAHEAD_KB" | sudo tee "/sys/block/${MD_NAME}/queue/read_ahead_kb" >/dev/null 2>&1 || true
        for member in "/sys/block/${MD_NAME}/slaves"/*; do
            [[ -e "$member" ]] || continue
            MEMBER_DISK="$(basename "$(readlink -f "$member")")"
            # A member that is a partition has its queue on the disk it is a
            # partition of, one directory up in sysfs.
            if [[ -e "/sys/class/block/${MEMBER_DISK}/partition" ]]; then
                MEMBER_DISK="$(basename "$(dirname "$(readlink -f "/sys/class/block/${MEMBER_DISK}")")")"
            fi
            for setting in scheduler=none rq_affinity=2 add_random=0 wbt_lat_usec=0; do
                echo "${setting#*=}" | sudo tee "/sys/block/${MEMBER_DISK}/queue/${setting%%=*}" >/dev/null 2>&1 || true
            done
            echo "  ${MEMBER_DISK}: scheduler $(cat "/sys/block/${MEMBER_DISK}/queue/scheduler" 2>/dev/null || echo unknown)"
        done

        if [[ "$WORKSPACE_FSTYPE" != "ext4" ]]; then
            echo "Warning: ${WORKSPACE_MOUNT} is ${WORKSPACE_FSTYPE:-a filesystem findmnt could not name}, not ext4. This script aligns ext4 only," >&2
            echo "so the filesystem is left as it is." >&2
        elif ! EXT4_GEOMETRY="$(sudo tune2fs -l "$WORKSPACE_DEVICE" 2>/dev/null | ext4_geometry)"; then
            echo "Warning: tune2fs could not read the ext4 superblock on ${WORKSPACE_DEVICE}; the filesystem is left as it is." >&2
        else
            read -r FS_BLOCK_SIZE FS_STRIDE FS_STRIPE_WIDTH FS_RESERVED_PERCENT <<<"$EXT4_GEOMETRY"
            read -r WANT_STRIDE WANT_STRIPE_WIDTH <<<"$(ext4_stripe_target "$STORAGE_CHUNK_KB" "$STORAGE_DISKS" "$FS_BLOCK_SIZE")"
            TUNE2FS_GEOMETRY="stride=${WANT_STRIDE},stripe_width=${WANT_STRIPE_WIDTH}"

            # stride is one chunk and stripe_width one full stripe, both in
            # filesystem blocks. ext4's allocator rounds large allocations
            # to the stripe width, so a 1 MiB write is one write to each
            # member instead of straddling two stripes. mkfs.ext4 sets both
            # when it is given them (or finds the array's geometry itself);
            # tune2fs sets them afterwards, on a mounted filesystem too, by
            # rewriting those two superblock fields.
            if (( FS_STRIDE == WANT_STRIDE && FS_STRIPE_WIDTH == WANT_STRIPE_WIDTH )); then
                echo "ext4 on ${WORKSPACE_DEVICE} matches the array: stride ${FS_STRIDE}, stripe width ${FS_STRIPE_WIDTH} (${FS_BLOCK_SIZE}-byte blocks)"
            elif [[ "$STORAGE_FS_TUNE" != "true" ]]; then
                echo "Warning: ext4 on ${WORKSPACE_DEVICE} has stride ${FS_STRIDE} and stripe width ${FS_STRIPE_WIDTH}; the array needs ${WANT_STRIDE} and ${WANT_STRIPE_WIDTH}." >&2
                echo "STORAGE_FS_TUNE=false, so nothing was changed. To set them:" >&2
                echo "  sudo tune2fs -E ${TUNE2FS_GEOMETRY} ${WORKSPACE_DEVICE}" >&2
            elif sudo tune2fs -E "$TUNE2FS_GEOMETRY" "$WORKSPACE_DEVICE" >/dev/null; then
                echo "ext4 on ${WORKSPACE_DEVICE}: stride ${FS_STRIDE} -> ${WANT_STRIDE}, stripe width ${FS_STRIPE_WIDTH} -> ${WANT_STRIPE_WIDTH} (tune2fs -E ${TUNE2FS_GEOMETRY})"
            else
                echo "Warning: tune2fs -E ${TUNE2FS_GEOMETRY} ${WORKSPACE_DEVICE} failed; the filesystem is unchanged." >&2
                echo "Run it by hand, with the filesystem unmounted if it says so." >&2
            fi

            # A mounted filesystem took its stripe from the superblock when
            # it was mounted, so one changed just now is not in use until a
            # remount says so. The stripe in use is read from ext4's own
            # list of the mount's options, which has stripe= whenever it
            # isn't 0.
            LIVE_STRIPE="$(sed -n 's/^stripe=//p' "/proc/fs/ext4/${WORKSPACE_BLOCK_NAME}/options" 2>/dev/null || true)"
            if [[ "${LIVE_STRIPE:-0}" != "$WANT_STRIPE_WIDTH" ]]; then
                if [[ "$STORAGE_FS_TUNE" != "true" ]]; then
                    echo "  sudo mount -o remount,stripe=${WANT_STRIPE_WIDTH} ${WORKSPACE_MOUNT}" >&2
                elif sudo mount -o "remount,stripe=${WANT_STRIPE_WIDTH}" "$WORKSPACE_MOUNT"; then
                    echo "Remounted ${WORKSPACE_MOUNT} with stripe=${WANT_STRIPE_WIDTH} (was ${LIVE_STRIPE:-0})"
                else
                    echo "Warning: could not remount ${WORKSPACE_MOUNT} with stripe=${WANT_STRIPE_WIDTH}; it applies from the next mount." >&2
                fi
            fi

            # Reported, never changed: these are the operator's mount
            # options and their /etc/fstab.
            if ! has_mount_option "$WORKSPACE_OPTIONS" noatime; then
                echo "Note: ${WORKSPACE_MOUNT} is not mounted noatime, so reading a file can still write its inode."
            fi
            if has_mount_option "$WORKSPACE_OPTIONS" discard; then
                echo "Note: ${WORKSPACE_MOUNT} is mounted with discard, which sends a TRIM with every delete: the temp files"
                echo "tippecanoe removes, the tables carto drops. fstrim.timer (enabled below) trims in one weekly pass instead."
            fi
            if (( FS_RESERVED_PERCENT >= 1 )); then
                echo "Note: ext4 keeps ${FS_RESERVED_PERCENT}% of ${WORKSPACE_DEVICE} for root. On a filesystem that holds only pipeline data:"
                echo "  sudo tune2fs -m 0 ${WORKSPACE_DEVICE}"
            fi
            echo "Suggested /etc/fstab options for ${WORKSPACE_MOUNT}: noatime,nofail (this script does not edit /etc/fstab)"
            sudo systemctl enable --now fstrim.timer >/dev/null 2>&1 || true
        fi
    fi
else
    stage "Skipping storage tuning (STORAGE_TUNE=false)"
fi

# --- 2. Base apt packages ------------------------------------------------------

stage "Installing base apt packages"
# sudo resets the environment, so an exported DEBIAN_FRONTEND never reached
# apt-get: the variables go on its command line instead. NEEDRESTART_MODE=l
# makes needrestart list the services a library upgrade left on old code
# instead of restarting them, so nothing restarts Postgres behind this
# script's back; the summary at the end says when a reboot is due.
APT_GET=(sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get)
"${APT_GET[@]}" update
if [[ "$UPGRADE_TOOLS" == "true" ]]; then
    # Keeps a changed config file as it is, rather than stop to ask.
    "${APT_GET[@]}" upgrade -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold
fi
# With UPGRADE_TOOLS=false an install adds what is missing and leaves an
# installed package at its version. A plain `apt-get install` moves every
# package it names to the newest, PostgreSQL and PostGIS among them.
APT_INSTALL=("${APT_GET[@]}" install -y)
if [[ "$UPGRADE_TOOLS" != "true" ]]; then
    APT_INSTALL+=(--no-upgrade)
fi
# jq reads go.dev's release list (section 6); openssl checks SQLite's
# SHA3-256 (section 7), which coreutils has no tool for.
"${APT_INSTALL[@]}" \
    build-essential git curl wget unzip aria2 jq openssl ca-certificates \
    libsqlite3-dev zlib1g-dev sqlite3

# --- 2b. Kernel tuning for PostgreSQL / high I/O workloads ----------------------
#
# Placed before PostgreSQL is installed below so the cluster's very first
# start already picks up the systemd LimitNOFILE override.

if [[ "$KERNEL_TUNE" == "true" ]]; then
    stage "Tuning kernel parameters for PostgreSQL and high I/O (/etc/sysctl.d)"

    # Regenerated from current env vars on every run rather than checked for
    # prior existence first, same idempotency approach as the ALTER SYSTEM
    # SET tuning below: safe to re-run, always reflects current settings.
    SYSCTL_CONF="/etc/sysctl.d/99-abt-postgres.conf"

    # RAM/256 unless set, and never below what the kernel already has (its
    # own default, or a larger value from another sysctl.d file).
    if [[ -z "$VM_MIN_FREE_KBYTES" && -n "$MEM_TOTAL_KB" ]]; then
        VM_MIN_FREE_KBYTES="$(vm_min_free_kbytes "$MEM_TOTAL_KB")"
        CURRENT_MIN_FREE_KBYTES="$(cat /proc/sys/vm/min_free_kbytes 2>/dev/null || echo 0)"
        if (( CURRENT_MIN_FREE_KBYTES > VM_MIN_FREE_KBYTES )); then
            VM_MIN_FREE_KBYTES="$CURRENT_MIN_FREE_KBYTES"
        fi
    fi
    MIN_FREE_LINE="# vm.min_free_kbytes: MemTotal could not be read, left at the kernel's default"
    if [[ -n "$VM_MIN_FREE_KBYTES" ]]; then
        MIN_FREE_LINE="vm.min_free_kbytes = ${VM_MIN_FREE_KBYTES}"
    fi

    sudo tee "$SYSCTL_CONF" >/dev/null <<EOF
# Managed by setup_ubuntu.sh -- tuning for PostgreSQL + high I/O ETL
# workloads. Re-running the script regenerates this file from the current
# VM_*/FS_* env vars; edit those instead of this file directly.

vm.swappiness = ${VM_SWAPPINESS}

vm.overcommit_memory = ${VM_OVERCOMMIT_MEMORY}
vm.overcommit_ratio = ${VM_OVERCOMMIT_RATIO}

vm.dirty_background_ratio = ${VM_DIRTY_BACKGROUND_RATIO}
vm.dirty_ratio = ${VM_DIRTY_RATIO}

# Keep a reserve of free memory, and start background reclaim early, so a
# burst of page-cache writes doesn't stall allocations in direct reclaim.
${MIN_FREE_LINE}
vm.watermark_scale_factor = ${VM_WATERMARK_SCALE_FACTOR}

# NUMA: don't let per-zone reclaim throttle allocations just because the
# local zone looks full of reclaimable cache.
vm.zone_reclaim_mode = 0

# NUMA: no automatic page migration. It unmaps pages to see who touches
# them, and under a shared_buffers every backend touches that costs more
# than it finds. No effect on a single-node host. The "-" lets sysctl carry
# on when a kernel has no such key.
-kernel.numa_balancing = 0

# Don't group tasks by session for scheduling (autogroup, a desktop
# feature). Each Postgres backend is its own session, while a whole pipeline
# stage (dozens of ogr2ogr, tippecanoe and imposm processes) shares its
# shell's, and is weighed as one task against each backend. It only applies
# to tasks outside a cpu cgroup, so this costs nothing where it doesn't.
-kernel.sched_autogroup_enabled = 0

fs.file-max = ${FS_FILE_MAX}
fs.aio-max-nr = ${FS_AIO_MAX_NR}
EOF
    sudo sysctl --system >/dev/null
    echo "Applied $(basename "$SYSCTL_CONF") via sysctl --system"

    stage "Raising open-file/process limits (ulimit -n / -u) permanently"

    # /etc/sysctl.d only controls kernel-wide parameters (like fs.file-max
    # above); per-process/user ulimits are a separate mechanism. Login
    # sessions (SSH, sudo, su) get theirs from PAM via /etc/security/limits.d.
    LIMITS_CONF="/etc/security/limits.d/99-abt-postgres.conf"
    sudo tee "$LIMITS_CONF" >/dev/null <<EOF
# Managed by setup_ubuntu.sh -- raises nofile/nproc for PostgreSQL and the
# ABT pipeline user via PAM. Only applies to login sessions; systemd
# services (e.g. PostgreSQL's own unit) ignore this file entirely and get
# their LimitNOFILE baked directly into their [Service] block instead.
postgres        soft    nofile  ${NOFILE_LIMIT}
postgres        hard    nofile  ${NOFILE_LIMIT}
postgres        soft    nproc   ${NPROC_LIMIT}
postgres        hard    nproc   ${NPROC_LIMIT}
${PIPELINE_USER}        soft    nofile  ${NOFILE_LIMIT}
${PIPELINE_USER}        hard    nofile  ${NOFILE_LIMIT}
${PIPELINE_USER}        soft    nproc   ${NPROC_LIMIT}
${PIPELINE_USER}        hard    nproc   ${NPROC_LIMIT}
EOF

    # systemd services don't consult /etc/security/limits.* at all -- each
    # needs its own Limit* directive. PostgreSQL's own systemd unit
    # (PG_SERVICE_NAME, written in section 3 below) bakes LimitNOFILE
    # directly into its [Service] block rather than needing a drop-in here.

    # Global fallback so anything else that doesn't set its own Limit* still
    # gets a high ceiling instead of systemd's built-in default. Unlike unit
    # drop-ins, system.conf.d changes require daemon-reexec (not just
    # daemon-reload) to take effect.
    sudo mkdir -p /etc/systemd/system.conf.d
    sudo tee /etc/systemd/system.conf.d/99-abt-nofile.conf >/dev/null <<EOF
# Managed by setup_ubuntu.sh
[Manager]
DefaultLimitNOFILE=${NOFILE_LIMIT}
EOF

    sudo systemctl daemon-reload
    sudo systemctl daemon-reexec || true
    echo "Wrote ${LIMITS_CONF} and systemd LimitNOFILE=${NOFILE_LIMIT} overrides"
    echo "Note: sign out/in (or reconnect SSH) for interactive shells to pick up the new PAM limits."
else
    stage "Skipping kernel/ulimit tuning (KERNEL_TUNE=false)"
fi

# --- 2c. Tool I/O settings (GDAL, SQLite, imposm) -------------------------------
#
# The tools the pipeline runs take these from the environment, so they go in
# /etc/profile.d next to the PATH files below. A login shell has them, and
# init.sh sources the file itself, so a build it runs from cron or a systemd
# unit has them too. A stage run by hand outside a login shell has to source
# the file first.

if [[ "$TOOL_ENV_TUNE" == "true" ]]; then
    stage "Writing tool I/O settings (/etc/profile.d/99-abt-io-tuning.sh)"
    sudo mkdir -p "$ABT_TMP_DIR"
    sudo chown "${PIPELINE_USER}:${PIPELINE_GROUP}" "$ABT_TMP_DIR"

    # Sized by this host's RAM whatever PG_TIER says: the tier is about
    # Postgres, and imposm runs with the memory there is.
    IMPOSM_CACHE_JSON="$(imposm_cache_config "${MEM_TOTAL_KB:-0}")"
    if [[ -n "$IMPOSM_CACHE_JSON" ]]; then
        sudo mkdir -p "$(dirname "$IMPOSM_CACHE_CONFIG_FILE")"
        echo "$IMPOSM_CACHE_JSON" | sudo tee "$IMPOSM_CACHE_CONFIG_FILE" >/dev/null
        sudo chmod 644 "$IMPOSM_CACHE_CONFIG_FILE"
        IMPOSM_CACHE_CONFIG_EXPORT="$IMPOSM_CACHE_CONFIG_FILE"
        echo "Wrote ${IMPOSM_CACHE_CONFIG_FILE}"
    else
        # Under 128 GB imposm keeps its defaults, so a file from a run on a
        # larger host (or a copied disk image) must not stay behind.
        sudo rm -f "$IMPOSM_CACHE_CONFIG_FILE"
        IMPOSM_CACHE_CONFIG_EXPORT=""
    fi

    io_tuning_env "$ABT_TMP_DIR" "$IMPOSM_CACHE_CONFIG_EXPORT" "$ABT_PYTHON_JIT" \
        | sudo tee /etc/profile.d/99-abt-io-tuning.sh >/dev/null
    sudo chmod 644 /etc/profile.d/99-abt-io-tuning.sh
else
    stage "Skipping tool I/O settings (TOOL_ENV_TUNE=false)"
fi

# --- 3. PostgreSQL + PostGIS ----------------------------------------------------
#
# Deliberately does NOT let Debian's postgresql-common auto-create a "main"
# cluster (via pg_createcluster under the hood) the way a plain
# `apt-get install postgresql-contrib` normally does. Instead:
#   1. create_main_cluster=false stops that auto-creation before it happens.
#   2. initdb populates PG_DATA_DIR directly.
#   3. pg_ctl (via a small custom systemd unit, PG_SERVICE_NAME) starts it.
# This gives full control over exactly where/how the cluster is initialized,
# at the cost of bypassing postgresql-common's own cluster management --
# pg_lsclusters/pg_ctlcluster/etc. won't know about this cluster at all.

if [[ "$INSTALL_POSTGRES" == "true" ]]; then
    stage "Installing PostgreSQL and PostGIS"

    # postgresql-common alone doesn't create any cluster (that only happens
    # in the postinst of a specific postgresql-<version> package below), so
    # this is safe to install and configure before pulling that in.
    "${APT_INSTALL[@]}" postgresql-common
    sudo mkdir -p /etc/postgresql-common
    sudo tee /etc/postgresql-common/createcluster.conf >/dev/null <<'EOF'
# Managed by setup_ubuntu.sh -- this pipeline initializes its own cluster
# via initdb/pg_ctl instead, so don't auto-create one on package install.
create_main_cluster = false
EOF

    if [[ "$PG_APT_SOURCE" == "pgdg" ]]; then
        # postgresql-common ships the script that adds apt.postgresql.org:
        # it installs the repository's signing key, writes the source for
        # this release's codename and runs apt-get update. -y answers its
        # one prompt. Safe to repeat.
        sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y
    fi

    # The cluster this host already has, if any: the one at PG_DATA_DIR when
    # that is set, else the one PG_SERVICE_NAME's unit runs (this script
    # wrote it, PGDATA included). PG_VERSION is the marker initdb leaves, and
    # holds the major. Read through sudo: the directory is 0700 postgres.
    PG_UNIT_FILE="/etc/systemd/system/${PG_SERVICE_NAME}.service"
    UNIT_PG_DATA_DIR=""
    if [[ -r "$PG_UNIT_FILE" ]]; then
        UNIT_PG_DATA_DIR="$(unit_pgdata < "$PG_UNIT_FILE")"
    fi
    EXISTING_PG_DATA_DIR="${PG_DATA_DIR:-$UNIT_PG_DATA_DIR}"
    EXISTING_HAS_CLUSTER=false
    if [[ -n "$EXISTING_PG_DATA_DIR" ]] && sudo test -f "$EXISTING_PG_DATA_DIR/PG_VERSION"; then
        EXISTING_HAS_CLUSTER=true
    fi
    # Before anything is installed or stopped: see pg_cluster_missing.
    if pg_cluster_missing "$PG_DATA_DIR" "$UNIT_PG_DATA_DIR" "$EXISTING_HAS_CLUSTER" "$FORCE_REINIT_POSTGRES" "$ABT_WORKSPACE_DIR"; then
        echo "${PG_UNIT_FILE} runs a cluster at ${UNIT_PG_DATA_DIR}, and none is there (no PG_VERSION)." >&2
        echo "If its filesystem isn't mounted, mount it and rerun; Postgres has not been touched. To start a" >&2
        echo "new, empty cluster instead, set PG_DATA_DIR to where it should go, or FORCE_REINIT_POSTGRES=true" >&2
        echo "for the default location." >&2
        exit 1
    fi
    EXISTING_PG_MAJOR=""
    if [[ "$EXISTING_HAS_CLUSTER" == "true" ]]; then
        EXISTING_PG_MAJOR="$(sudo cat "$EXISTING_PG_DATA_DIR/PG_VERSION")"
    else
        EXISTING_PG_DATA_DIR=""
    fi

    # The unit's cluster, when it is outside the workspace, is replaced: it
    # is stopped, and deleted once a new one runs. See pg_cluster_to_replace.
    # When it was the existing cluster, the host is read as having none. The
    # new cluster keeps its major unless PG_MAJOR names another, which then
    # needs no FORCE_REINIT_POSTGRES: no data is kept either way.
    UNIT_HAS_CLUSTER=false
    if [[ -n "$UNIT_PG_DATA_DIR" ]] && sudo test -f "$UNIT_PG_DATA_DIR/PG_VERSION"; then
        UNIT_HAS_CLUSTER=true
    fi
    PG_REPLACE_MAJOR=""
    if PG_REPLACE_DIR="$(pg_cluster_to_replace "$PG_DATA_DIR" "$UNIT_PG_DATA_DIR" "$UNIT_HAS_CLUSTER" "$ABT_WORKSPACE_DIR")"; then
        PG_REPLACE_MAJOR="$(sudo cat "$PG_REPLACE_DIR/PG_VERSION")"
        if [[ "$EXISTING_PG_DATA_DIR" == "$PG_REPLACE_DIR" ]]; then
            EXISTING_PG_DATA_DIR=""
            EXISTING_PG_MAJOR=""
            PG_MAJOR="${PG_MAJOR:-$PG_REPLACE_MAJOR}"
        fi
    fi

    # The major used to be read back from `psql --version` after installing
    # Ubuntu's postgresql metapackage. That is the newest *client* on the
    # host, which with two majors installed is not the server's.
    if ! PG_LATEST_MAJOR="$(apt-cache search --names-only '^postgresql-[0-9]+(-postgis-3)?$' | resolve_pg_major)"; then
        echo "apt has no postgresql-<major> package with a matching postgresql-<major>-postgis-3" >&2
        echo "(PG_APT_SOURCE=${PG_APT_SOURCE}). Check the apt sources and rerun." >&2
        exit 1
    fi
    if ! PG_MAJOR="$(pg_major_choice "$PG_MAJOR" "$EXISTING_PG_MAJOR" "$PG_LATEST_MAJOR" "$FORCE_REINIT_POSTGRES")"; then
        exit 1
    fi
    echo "PostgreSQL major version: ${PG_MAJOR} (newest available: ${PG_LATEST_MAJOR}; existing cluster: ${EXISTING_PG_MAJOR:-none})"
    if [[ "$EXISTING_PG_MAJOR" == "$PG_MAJOR" && "$PG_MAJOR" != "$PG_LATEST_MAJOR" ]]; then
        echo "Keeping the PostgreSQL ${PG_MAJOR} cluster at ${EXISTING_PG_DATA_DIR}. To move to ${PG_LATEST_MAJOR}, rerun with"
        echo "PG_MAJOR=${PG_LATEST_MAJOR} FORCE_REINIT_POSTGRES=true: that initializes a new, empty cluster, so import and carto"
        echo "have to run again."
    fi

    # A postgresql-common "main" cluster of this major, from before
    # create_main_cluster was disabled above: see pg_main_cluster_to_drop.
    # Asked here, before the packages below are installed, so a refusal
    # leaves that cluster running as it was. `|| true`: under pipefail a
    # failing pg_lsclusters would otherwise read as a refusal.
    PG_PACKAGED_MAIN_DIR=""
    if command -v pg_lsclusters >/dev/null 2>&1; then
        if ! PG_PACKAGED_MAIN_DIR="$({ pg_lsclusters -h 2>/dev/null || true; } | pg_main_cluster_to_drop "$PG_MAJOR" "$FORCE_REINIT_POSTGRES" "$ABT_WORKSPACE_DIR")"; then
            exit 1
        fi
    fi

    # The versioned packages, not the postgresql metapackage, which always
    # pulls the repository's newest major. dblink, hstore and pg_trgm are
    # part of postgresql-<major> itself.
    "${APT_INSTALL[@]}" \
        "postgresql-${PG_MAJOR}" "postgresql-client-${PG_MAJOR}" "postgresql-${PG_MAJOR}-postgis-3"

    if [[ -n "$PG_PACKAGED_MAIN_DIR" ]]; then
        if path_under "$ABT_WORKSPACE_DIR" "$PG_PACKAGED_MAIN_DIR"; then
            echo "FORCE_REINIT_POSTGRES=true: dropping the postgresql-common ${PG_MAJOR}/main cluster at ${PG_PACKAGED_MAIN_DIR}"
        else
            echo "Dropping the postgresql-common ${PG_MAJOR}/main cluster at ${PG_PACKAGED_MAIN_DIR}, outside ${ABT_WORKSPACE_DIR}."
            echo "Its database goes with it: import and carto have to run again."
        fi
        sudo pg_dropcluster --stop "$PG_MAJOR" main
    fi

    # postgresql-common also ships a generic postgresql.service (aggregating
    # a per-cluster postgresql@<version>-main.service instance) that starts
    # any *already-registered* cluster on every boot and package
    # install/upgrade, independently of create_main_cluster/pg_dropcluster
    # above. Left enabled, it brings back a postmaster bound to the same
    # PGDATA/port as our own initdb/pg_ctl-managed cluster -- which is
    # exactly what caused initdb's bootstrap backend to fail below with
    # "pre-existing shared memory block ... is still in use". Stop, disable,
    # and mask it so it can never come back; PG_SERVICE_NAME owns the
    # cluster's lifecycle instead.
    sudo systemctl stop postgresql "postgresql@${PG_MAJOR}-main" 2>/dev/null || true
    sudo systemctl disable postgresql "postgresql@${PG_MAJOR}-main" 2>/dev/null || true
    sudo systemctl mask postgresql 2>/dev/null || true

    # initdb/pg_ctl (unlike psql/pg_dump/etc.) aren't exposed on PATH by
    # Debian's update-alternatives wrappers, so add them explicitly -- both
    # for the rest of this script and permanently for future shells.
    PG_BIN_DIR="/usr/lib/postgresql/${PG_MAJOR}/bin"
    export PATH="${PG_BIN_DIR}:${PATH}"
    sudo tee /etc/profile.d/99-abt-postgresql-path.sh >/dev/null <<EOF
# Managed by setup_ubuntu.sh
export PATH="${PG_BIN_DIR}:\$PATH"
EOF
    sudo chmod 644 /etc/profile.d/99-abt-postgresql-path.sh

    if [[ -z "$PG_DATA_DIR" ]]; then
        # The database is most of a build's I/O: a new cluster goes on the
        # disks the downloads and extracts are on. See pg_default_data_dir.
        PG_DATA_DIR="$(pg_default_data_dir "$ABT_WORKSPACE_DIR" "$PG_MAJOR" "$EXISTING_PG_DATA_DIR" "$EXISTING_PG_MAJOR")"
        if [[ -n "$EXISTING_PG_DATA_DIR" && "$EXISTING_PG_DATA_DIR" != "$PG_DATA_DIR" ]]; then
            # A move to another major wipes only a PG_DATA_DIR the operator
            # named. The old major's directory was never named, so it stays.
            echo "The PostgreSQL ${EXISTING_PG_MAJOR} cluster at ${EXISTING_PG_DATA_DIR} is left in place; the ${PG_MAJOR} cluster goes to"
            echo "${PG_DATA_DIR}. Remove the old directory by hand once nothing needs it."
        fi
    fi
    if [[ -n "$PG_REPLACE_DIR" ]]; then
        echo "The PostgreSQL ${PG_REPLACE_MAJOR} cluster at ${PG_REPLACE_DIR} is outside ${ABT_WORKSPACE_DIR}. It is stopped now, and"
        echo "deleted once the cluster at ${PG_DATA_DIR} runs. Its database goes with it: import and carto have to"
        echo "run again."
    fi
    PG_LOG_FILE="${PG_LOG_FILE:-/var/log/postgresql/postgresql-${PG_MAJOR}-main.log}"
    stage "Initializing PostgreSQL ${PG_MAJOR} data directory at ${PG_DATA_DIR} (initdb)"

    # findmnt needs a path that exists, and on a fresh host the data
    # directory doesn't yet: ask about the nearest directory above it that
    # does.
    PG_DATA_ANCESTOR="$PG_DATA_DIR"
    while [[ "$PG_DATA_ANCESTOR" != "/" ]] && ! sudo test -e "$PG_DATA_ANCESTOR"; do
        PG_DATA_ANCESTOR="$(dirname "$PG_DATA_ANCESTOR")"
    done
    if [[ "$(findmnt -n -o TARGET -T "$PG_DATA_ANCESTOR" 2>/dev/null || true)" == "/" ]]; then
        echo "Warning: ${PG_DATA_DIR} is on the root filesystem. If the database is meant to live on" >&2
        echo "dedicated NVMe storage, mount that at ${ABT_WORKSPACE_DIR} (or set PG_DATA_DIR to a path on it)" >&2
        echo "before re-running." >&2
    fi

    # PG_VERSION is the canonical marker initdb leaves behind; its presence
    # is what "already initialized" means here (pg_lsclusters can't tell us,
    # since this data directory isn't registered with postgresql-common).
    # The tests run through sudo so they see PG_DATA_DIR as root does. It's
    # 0700 postgres, so a plain [[ -f ]] from a non-root invoker can't see
    # inside it, and would read an initialized cluster as a non-empty
    # directory with no marker, whose error below says to wipe it.
    #
    # That refusal comes before the stop below: stopping Postgres only to
    # refuse would leave it down. PG_SERVICE_NAME's unit file is rewritten
    # only further down, so on a re-run with a new PG_DATA_DIR the unit still
    # runs the previous cluster, and that's the one the stop would take down.
    if [[ "$FORCE_REINIT_POSTGRES" != "true" ]] && ! sudo test -f "$PG_DATA_DIR/PG_VERSION"; then
        if sudo test -d "$PG_DATA_DIR" && [[ -n "$(sudo find "$PG_DATA_DIR" -maxdepth 1 -mindepth 1 2>/dev/null)" ]]; then
            echo "Error: ${PG_DATA_DIR} already exists, is not empty, and has no PG_VERSION marker." >&2
            echo "Set FORCE_REINIT_POSTGRES=true to wipe it and initdb fresh, or set PG_DATA_DIR to a different path." >&2
            exit 1
        fi
    fi

    # Stop any server already running against this data directory (e.g. left
    # over from a previous run of this script, or started directly via
    # pg_ctl rather than systemctl) before touching its contents. initdb
    # runs its own temporary "bootstrap" backend to populate template1, and
    # if an old postmaster for this same data dir/port is still attached to
    # a shared memory segment -- even after FORCE_REINIT_POSTGRES wipes its
    # files out from under it -- that bootstrap backend fails with "pre-
    # existing shared memory block ... is still in use". It runs for an
    # already-initialized cluster too: `systemctl enable --now` below only
    # starts a stopped unit, so this stop is what makes a re-run pick up a
    # changed PG_PORT or unit file when the cluster starts again.
    echo "Stopping any server already running against ${PG_DATA_DIR} before (re)initializing it"
    pg_service_stop
    if [[ -n "$PG_REPLACE_DIR" ]] && ! pg_replaced_stop; then
        echo "The PostgreSQL ${PG_REPLACE_MAJOR} cluster at ${PG_REPLACE_DIR} is still running, and the new cluster takes" >&2
        echo "its port (${PG_PORT}). Stop it and rerun; nothing has been deleted." >&2
        exit 1
    fi

    if sudo test -f "$PG_DATA_DIR/PG_VERSION" && [[ "$FORCE_REINIT_POSTGRES" != "true" ]]; then
        echo "Data directory already initialized (found ${PG_DATA_DIR}/PG_VERSION), leaving it in place"
    else
        if sudo test -d "$PG_DATA_DIR" && [[ -n "$(sudo find "$PG_DATA_DIR" -maxdepth 1 -mindepth 1 2>/dev/null)" ]]; then
            # The check above already refused a non-empty directory without
            # FORCE_REINIT_POSTGRES=true. The flag is tested again so nothing
            # is wiped without it; unset, initdb refuses the directory instead.
            if [[ "$FORCE_REINIT_POSTGRES" == "true" ]]; then
                echo "FORCE_REINIT_POSTGRES=true: wiping existing contents of ${PG_DATA_DIR}"
                # find lists the directory as root, dotfiles included (initdb
                # refuses those too). A "${PG_DATA_DIR}"/* glob would expand
                # as the invoking user, and from a non-root invoker it stays a
                # literal '*': nothing is removed, and initdb then fails on
                # the still non-empty directory.
                sudo find "${PG_DATA_DIR:?}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
            fi
        fi

        sudo mkdir -p "$PG_DATA_DIR"
        sudo chown postgres:postgres "$PG_DATA_DIR"
        sudo chmod 700 "$PG_DATA_DIR"
        # initdb runs as postgres, which must be able to reach the directory:
        # under the workspace its parent was just created by root, mode 755,
        # and the workspace itself is the pipeline user's.
        if ! sudo -u postgres test -x "$(dirname "$PG_DATA_DIR")"; then
            echo "The postgres user can't reach $(dirname "$PG_DATA_DIR"): every directory above PG_DATA_DIR needs o+x." >&2
            exit 1
        fi

        echo "Running initdb for a fresh cluster at ${PG_DATA_DIR} (auth: local ${PG_AUTH_LOCAL}, host ${PG_AUTH_HOST})"
        sudo -u postgres env "PATH=${PG_BIN_DIR}:/usr/bin:/bin" \
            initdb -D "$PG_DATA_DIR" --encoding=UTF8 --locale=C.UTF-8 \
            --auth-local="$PG_AUTH_LOCAL" --auth-host="$PG_AUTH_HOST"
    fi

    # Ensure the configured port is what postgresql.conf actually has,
    # regardless of which branch above ran (a freshly initdb'd cluster
    # always has the compiled-in default of 5432, and PG_PORT may differ
    # from that even on an already-initialized data directory if it was
    # changed since the last run).
    if sudo grep -qE '^port\s*=' "$PG_DATA_DIR/postgresql.conf"; then
        sudo sed -i "s/^port\s*=.*/port = ${PG_PORT}/" "$PG_DATA_DIR/postgresql.conf"
    else
        echo "port = ${PG_PORT}" | sudo tee -a "$PG_DATA_DIR/postgresql.conf" >/dev/null
    fi

    stage "Starting PostgreSQL ${PG_MAJOR} via ${PG_SERVICE_NAME}.service (pg_ctl)"
    sudo mkdir -p "$(dirname "$PG_LOG_FILE")"
    sudo chown postgres:postgres "$(dirname "$PG_LOG_FILE")"

    # Regenerated from current env vars on every run, same idempotency
    # approach as the sysctl.d/limits.d files above: safe to re-run, always
    # reflects current settings. daemon-reload picks up any change; the
    # actual start/restart happens further down once tuning is applied too.
    pg_unit_file "$PG_MAJOR" "$PG_DATA_DIR" "$PG_BIN_DIR" "$PG_LOG_FILE" "$NOFILE_LIMIT" "$PG_CTL_TIMEOUT" \
        | sudo tee "/etc/systemd/system/${PG_SERVICE_NAME}.service" >/dev/null

    sudo systemctl daemon-reload
    sudo systemctl enable --now "$PG_SERVICE_NAME"
    if [[ -n "$PG_REPLACE_DIR" ]]; then
        pg_replaced_delete
    fi
else
    stage "Skipping PostgreSQL install (INSTALL_POSTGRES=false)"
    # Nothing is installed here, so the cluster is asked what it is: the one
    # at PG_DATA_DIR, or else the one PG_SERVICE_NAME's unit runs. Only
    # without one is the major the operator's PG_MAJOR or the client's. See
    # pg_major_without_install.
    PG_UNIT_FILE="/etc/systemd/system/${PG_SERVICE_NAME}.service"
    if [[ -z "$PG_DATA_DIR" && -r "$PG_UNIT_FILE" ]]; then
        PG_DATA_DIR="$(unit_pgdata < "$PG_UNIT_FILE")"
    fi
    CLUSTER_PG_MAJOR=""
    if [[ -n "$PG_DATA_DIR" ]] && sudo test -f "$PG_DATA_DIR/PG_VERSION"; then
        CLUSTER_PG_MAJOR="$(sudo cat "$PG_DATA_DIR/PG_VERSION")"
    fi
    CLIENT_PG_MAJOR="$(psql --version 2>/dev/null | grep -oE '[0-9]+' | head -n1 || true)"
    PG_MAJOR="$(pg_major_without_install "$PG_MAJOR" "$CLUSTER_PG_MAJOR" "$CLIENT_PG_MAJOR")"
    PG_DATA_DIR="${PG_DATA_DIR:-/var/lib/postgresql/${PG_MAJOR}/main}"
    PG_BIN_DIR="${PG_BIN_DIR:-/usr/lib/postgresql/${PG_MAJOR}/bin}"
    PG_LOG_FILE="${PG_LOG_FILE:-/var/log/postgresql/postgresql-${PG_MAJOR}-main.log}"
fi

# --- 4 & 5. Role / database / extensions / tuning -------------------------------

if [[ "$CONFIGURE_POSTGRES" == "true" ]]; then
    # A cluster can be correctly *initialized* without actually being
    # *started* -- e.g. after a reboot. Everything from here on needs a
    # live connection, so explicitly check and start it rather than
    # assuming the enable --now above (section 3) left it running.
    stage "Ensuring Postgres is running"
    pg_service_ensure_running

    # Every psql/createdb below passes -p "$PG_PORT". Without it they dial
    # libpq's default, 5432: sudo's env_reset drops an exported PGPORT, and
    # postgresql-common's pg_wrapper (/usr/bin/psql) takes a port only from
    # a registered cluster, and section 3 never registers its own. On any
    # other PG_PORT they fail, or they configure whatever other server
    # answers on 5432. The flag is repeated rather than put in a helper
    # function: the ERR trap isn't inherited by functions (no set -E), so a
    # call failing inside one would exit without on_error's "failed during
    # stage" line.

    # initdb (section 3) is the only place this script sets authentication,
    # so a cluster initialized before PG_AUTH_LOCAL/PG_AUTH_HOST existed, or
    # by something else, keeps the pg_hba.conf it has. Warn about its trust
    # rules rather than rewrite a live cluster's rules, which may be
    # deliberate. pg_hba_file_rules parses the file the way the server does,
    # so a commented-out rule doesn't count.
    if [[ "$PG_AUTH_LOCAL" != "trust" && "$PG_AUTH_HOST" != "trust" ]]; then
        trust_rules="$(sudo -u postgres psql -p "$PG_PORT" -tAc "SELECT count(*) FROM pg_hba_file_rules WHERE auth_method = 'trust'")"
        if [[ "$trust_rules" != "0" ]]; then
            hba_file="$(sudo -u postgres psql -p "$PG_PORT" -tAc "SHOW hba_file")"
            echo "Warning: ${hba_file} has ${trust_rules} trust rule(s), so the connections they match need no" >&2
            echo "password. A cluster from an older setup_ubuntu.sh trusts every local connection: any local user" >&2
            echo "can connect as any role, postgres included. This script never edits an existing pg_hba.conf;" >&2
            echo "to tighten it by hand, see \"Postgres authentication\" in docs/install/ubuntu.md." >&2
        fi
    fi

    stage "Creating role '${PG_USER}' and database '${PG_DB}'"

    # The SQL goes in on stdin, with both values quoted: see pg_role_sql.
    pg_role_sql "$PG_USER" "$PG_PASSWORD" | sudo -u postgres psql -p "$PG_PORT" -v ON_ERROR_STOP=1 -q

    if ! sudo -u postgres psql -p "$PG_PORT" -tAc "SELECT 1 FROM pg_database WHERE datname = '${PG_DB}'" | grep -q 1; then
        sudo -u postgres createdb -p "$PG_PORT" -O "${PG_USER}" "${PG_DB}"
    fi

    stage "Creating extensions in '${PG_DB}'"
    # dblink is required because rbt-schema/carto_sql/005a_water_polygon.sql
    # and 009_land_cover.sql open password-less dblink_connect() sessions to
    # fan out a parallel polygon dissolve. dblink refuses a connection string
    # without a password from any role but a superuser, whatever pg_hba.conf
    # says, which is why PG_USER above is created WITH ... SUPERUSER rather
    # than a restricted role. The connection strings name no user either, so
    # each session logs in as postgres over the local socket, which
    # PG_AUTH_LOCAL's peer rule lets through (trust does too; see its
    # comment). See the dblink item under "Report only" in
    # docs/project/code-review-2026-09.md.
    # pg_trgm supplies the "%" similarity operator used throughout carto_sql
    # (e.g. 004_railway.sql's LOWER(service) % 'siding') for fuzzy-matching
    # OSM tag values/typos; it ships in postgresql-contrib but still needs
    # to be activated per-database like the others.
    sudo -u postgres psql -p "$PG_PORT" -v ON_ERROR_STOP=1 -q -d "${PG_DB}" <<'SQL'
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS hstore;
CREATE EXTENSION IF NOT EXISTS dblink;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL

    # A PostGIS package upgrade replaces the library, but the database keeps
    # the SQL objects of the version it was created with until this runs.
    # It does nothing when they already match. Run whatever UPGRADE_TOOLS
    # says: the package can have moved by another route (an earlier run,
    # unattended-upgrades), and the mismatch is what needs mending.
    sudo -u postgres psql -p "$PG_PORT" -v ON_ERROR_STOP=1 -q -d "${PG_DB}" -tAc "SELECT postgis_extensions_upgrade();"

    stage "Tuning postgresql.conf via ALTER SYSTEM (PG_TIER=${PG_TIER}, PG_BULK_LOAD=${PG_BULK_LOAD})"

    # lz4 when this build has it (Ubuntu's does), else the always-available pglz.
    if sudo -u postgres psql -p "$PG_PORT" -tAc "SELECT 'lz4' = ANY(enumvals) FROM pg_settings WHERE name = 'wal_compression'" | grep -qx t; then
        PG_WAL_COMPRESSION=lz4
    else
        PG_WAL_COMPRESSION=pglz
    fi

    if [[ "$PG_BULK_LOAD" == "true" ]]; then
        replication_slots="$(sudo -u postgres psql -p "$PG_PORT" -tAc "SELECT count(*) FROM pg_replication_slots")"
        archive_mode="$(sudo -u postgres psql -p "$PG_PORT" -tAc "SHOW archive_mode")"
        if [[ "$replication_slots" != "0" || "$archive_mode" != "off" ]]; then
            echo "PG_BULK_LOAD=true sets wal_level=minimal, and Postgres won't start with that while replication" >&2
            echo "slots exist (${replication_slots} here) or archive_mode is on (${archive_mode} here). Drop the" >&2
            echo "slots and turn archiving off, or rerun with PG_BULK_LOAD=false." >&2
            exit 1
        fi
        BULK_LOAD_SQL="ALTER SYSTEM SET wal_level = 'minimal';
ALTER SYSTEM SET max_wal_senders = 0;
ALTER SYSTEM SET synchronous_commit = 'off';"
    else
        BULK_LOAD_SQL="ALTER SYSTEM RESET wal_level;
ALTER SYSTEM RESET max_wal_senders;
ALTER SYSTEM RESET synchronous_commit;"
    fi

    # Which of the I/O settings this server has: see pg_io_sql.
    PG_IO_GUCS="$(sudo -u postgres psql -p "$PG_PORT" -tAc "SELECT name FROM pg_settings WHERE name IN ('io_method', 'io_workers', 'io_min_workers', 'io_max_workers', 'io_combine_limit', 'io_max_combine_limit')")"
    PG_IO_SQL="$(pg_io_sql "$PG_IO_GUCS" "$PG_IO_METHOD" "$PG_IO_WORKERS" "$PG_IO_COMBINE_LIMIT_KB" "$PG_CRASH_UNSAFE")"
    if [[ "$PG_CRASH_UNSAFE" == "true" ]]; then
        echo "Warning: PG_CRASH_UNSAFE=true turns fsync and full_page_writes off. After an OS crash or a power cut," >&2
        echo "treat the cluster as corrupt: initdb again (FORCE_REINIT_POSTGRES=true) and re-import." >&2
    fi

    sudo -u postgres psql -p "$PG_PORT" -v ON_ERROR_STOP=1 -q <<SQL
ALTER SYSTEM SET shared_buffers = '${PG_SHARED_BUFFERS}';
ALTER SYSTEM SET huge_pages = '${PG_HUGE_PAGES}';
ALTER SYSTEM SET effective_cache_size = '${PG_EFFECTIVE_CACHE_SIZE}';
ALTER SYSTEM SET maintenance_work_mem = '${PG_MAINTENANCE_WORK_MEM}';
-- Unset, work_mem is 4MB and each autovacuum worker may take all of
-- maintenance_work_mem.
ALTER SYSTEM SET work_mem = '${PG_WORK_MEM}';
ALTER SYSTEM SET autovacuum_work_mem = '${PG_AUTOVACUUM_WORK_MEM}';
ALTER SYSTEM SET max_worker_processes = ${PG_MAX_WORKER_PROCESSES};
ALTER SYSTEM SET max_parallel_workers = ${PG_MAX_PARALLEL_WORKERS};
ALTER SYSTEM SET max_parallel_workers_per_gather = ${PG_MAX_PARALLEL_WORKERS_PER_GATHER};
ALTER SYSTEM SET max_parallel_maintenance_workers = ${PG_MAX_PARALLEL_MAINTENANCE_WORKERS};
ALTER SYSTEM SET max_connections = ${PG_MAX_CONNECTIONS};
ALTER SYSTEM SET random_page_cost = 1.1;
-- Complements the NOFILE_LIMIT ulimit raised via systemd LimitNOFILE above:
-- Postgres itself still caps how many files each backend/worker keeps open.
ALTER SYSTEM SET max_files_per_process = ${PG_MAX_FILES_PER_PROCESS};
-- Bulk loading: fewer, larger checkpoints and compressed full-page writes.
ALTER SYSTEM SET max_wal_size = '${PG_MAX_WAL_SIZE}';
ALTER SYSTEM SET min_wal_size = '${PG_MIN_WAL_SIZE}';
ALTER SYSTEM SET checkpoint_timeout = '${PG_CHECKPOINT_TIMEOUT}';
ALTER SYSTEM SET wal_compression = '${PG_WAL_COMPRESSION}';
ALTER SYSTEM SET wal_buffers = '${PG_WAL_BUFFERS}';
ALTER SYSTEM SET effective_io_concurrency = ${PG_IO_CONCURRENCY};
ALTER SYSTEM SET maintenance_io_concurrency = ${PG_IO_CONCURRENCY};
-- The pipeline's queries are few and long-running; JIT compiling them only
-- adds planning time (carto's heaviest scripts already turn it off).
ALTER SYSTEM SET jit = off;
${BULK_LOAD_SQL}
-- Asynchronous I/O, sized for the array: see PG_IO_METHOD.
${PG_IO_SQL}
SQL

    stage "Restarting PostgreSQL to apply tuning"
    pg_service_stop

    # Huge pages are reserved between the stop and the start. Postgres works
    # out its whole shared memory segment (shared_buffers plus its own
    # bookkeeping) from the settings just written, and prints it in huge
    # pages, but only while it is not running. The count goes in a
    # sysctl.d file of its own: section 2b rewrites its file before
    # Postgres is even installed, when there is no count to write.
    HUGE_PAGES_CONF="/etc/sysctl.d/99-abt-hugepages.conf"
    HUGE_PAGES_PENDING=false
    if ! huge_pages_wanted "$PG_HUGE_PAGES" "$SHARED_BUFFERS_KB"; then
        # A reservation this script made earlier, for a larger shared_buffers
        # or before PG_HUGE_PAGES=off, would pin that RAM for nothing.
        if [[ -f "$HUGE_PAGES_CONF" ]]; then
            sudo rm -f "$HUGE_PAGES_CONF"
            sudo sysctl -w vm.nr_hugepages=0 >/dev/null || true
            echo "Released the huge pages reserved by an earlier run (PG_HUGE_PAGES=${PG_HUGE_PAGES}, shared_buffers=${PG_SHARED_BUFFERS})"
        fi
    elif [[ "$KERNEL_TUNE" != "true" ]]; then
        echo "KERNEL_TUNE=false: not reserving huge pages. Postgres uses them if vm.nr_hugepages already covers"
        echo "\$(postgres -D ${PG_DATA_DIR} -C shared_memory_size_in_huge_pages)."
    else
        HUGE_PAGES_NEEDED="$(sudo -u postgres env "PATH=${PG_BIN_DIR}:/usr/bin:/bin" \
            postgres -D "$PG_DATA_DIR" -C shared_memory_size_in_huge_pages 2>/dev/null || true)"
        if [[ ! "$HUGE_PAGES_NEEDED" =~ ^[0-9]+$ ]] || (( HUGE_PAGES_NEEDED == 0 )); then
            echo "Warning: Postgres did not report a huge page count (got '${HUGE_PAGES_NEEDED}'); none are reserved." >&2
        else
            sudo tee "$HUGE_PAGES_CONF" >/dev/null <<EOF
# Managed by setup_ubuntu.sh -- huge pages for PostgreSQL's shared memory
# (shared_buffers = ${PG_SHARED_BUFFERS}), the count Postgres itself reports
# with: postgres -D ${PG_DATA_DIR} -C shared_memory_size_in_huge_pages
vm.nr_hugepages = ${HUGE_PAGES_NEEDED}
EOF
            sudo sysctl -w "vm.nr_hugepages=${HUGE_PAGES_NEEDED}" >/dev/null || true
            HUGE_PAGES_RESERVED="$(cat /proc/sys/vm/nr_hugepages 2>/dev/null || echo 0)"
            if (( HUGE_PAGES_RESERVED < HUGE_PAGES_NEEDED )); then
                # Each huge page is 2 MB of contiguous memory, which a host
                # that has been up a while may not have until it compacts.
                echo "The kernel reserved ${HUGE_PAGES_RESERVED} of ${HUGE_PAGES_NEEDED} huge pages; compacting memory and asking again"
                echo 1 | sudo tee /proc/sys/vm/compact_memory >/dev/null 2>&1 || true
                sudo sysctl -w "vm.nr_hugepages=${HUGE_PAGES_NEEDED}" >/dev/null || true
                HUGE_PAGES_RESERVED="$(cat /proc/sys/vm/nr_hugepages 2>/dev/null || echo 0)"
            fi
            if (( HUGE_PAGES_RESERVED >= HUGE_PAGES_NEEDED )); then
                echo "Reserved ${HUGE_PAGES_RESERVED} huge pages for shared_buffers=${PG_SHARED_BUFFERS} (${HUGE_PAGES_CONF})"
            elif [[ "$PG_HUGE_PAGES" == "on" ]]; then
                echo "The kernel could reserve only ${HUGE_PAGES_RESERVED} of the ${HUGE_PAGES_NEEDED} huge pages shared_buffers=${PG_SHARED_BUFFERS} needs, and" >&2
                echo "with PG_HUGE_PAGES=on Postgres won't start without them. ${HUGE_PAGES_CONF} asks for them at" >&2
                echo "boot, when memory is not yet fragmented: reboot, then rerun this script. Postgres is stopped." >&2
                exit 1
            else
                # A partial reservation is the worst outcome: Postgres can't
                # use it, falls back to ordinary pages, and the reserved RAM
                # is lost to everything else as well. Give it back; the
                # sysctl.d file asks again at boot.
                sudo sysctl -w vm.nr_hugepages=0 >/dev/null || true
                HUGE_PAGES_PENDING=true
                echo "Warning: the kernel could reserve only ${HUGE_PAGES_RESERVED} of ${HUGE_PAGES_NEEDED} huge pages, so none are held and" >&2
                echo "Postgres starts on ordinary pages. ${HUGE_PAGES_CONF} reserves them at the next boot: reboot" >&2
                echo "before a planet build." >&2
            fi
        fi
    fi

    # Started through systemctl even when pg_service_stop's fallback is what
    # stopped it, so a postmaster that was started by hand ends up under
    # systemd again.
    sudo systemctl start "$PG_SERVICE_NAME"
else
    stage "Skipping PostgreSQL role/database/tuning configuration (CONFIGURE_POSTGRES=false)"
fi

# --- 6. imposm -------------------------------------------------------------------

# imposm and tippecanoe are built from a branch, which has no version to
# compare an installed binary against. So each build records the commit it
# was made from in ABT_VERSIONS_DIR, and a re-run asks the remote where the
# ref points now (one `git ls-remote`, no clone) and rebuilds only when that
# moved. A binary with no record, from before this script kept one, is
# rebuilt once. With no answer from the remote the installed binary stays.

if [[ "$INSTALL_IMPOSM" == "true" ]]; then
    stage "Building imposm3 from ${IMPOSM_REF}"
    IMPOSM_REPO="https://github.com/omniscale/imposm3.git"
    IMPOSM_REMOTE_COMMIT="$(git ls-remote "$IMPOSM_REPO" "$IMPOSM_REF" 2>/dev/null | awk 'NR == 1 {print $1}' || true)"
    # ls-remote lists branches and tags. A commit id is its own answer.
    if [[ -z "$IMPOSM_REMOTE_COMMIT" && "$IMPOSM_REF" =~ ^[0-9a-f]{40}$ ]]; then
        IMPOSM_REMOTE_COMMIT="$IMPOSM_REF"
    fi
    IMPOSM_BUILT_COMMIT="$(cat "$ABT_VERSIONS_DIR/imposm" 2>/dev/null || true)"
    IMPOSM_BUILD_REASON=""
    if ! command -v imposm >/dev/null 2>&1; then
        IMPOSM_BUILD_REASON="not installed"
    elif [[ "$FORCE_REBUILD_IMPOSM" == "true" ]]; then
        IMPOSM_BUILD_REASON="FORCE_REBUILD_IMPOSM=true"
    elif [[ "$UPGRADE_TOOLS" == "true" && -n "$IMPOSM_REMOTE_COMMIT" && "$IMPOSM_REMOTE_COMMIT" != "$IMPOSM_BUILT_COMMIT" ]]; then
        IMPOSM_BUILT_SHORT="${IMPOSM_BUILT_COMMIT:0:12}"
        IMPOSM_BUILD_REASON="${IMPOSM_REF} is at ${IMPOSM_REMOTE_COMMIT:0:12}, the installed build is from ${IMPOSM_BUILT_SHORT:-an unrecorded commit}"
    fi

    if [[ -z "$IMPOSM_BUILD_REASON" ]]; then
        echo "imposm at $(command -v imposm) is up to date with ${IMPOSM_REF} (${IMPOSM_BUILT_COMMIT:0:12}), skipping (set FORCE_REBUILD_IMPOSM=true to rebuild)"
    else
        echo "Building imposm: ${IMPOSM_BUILD_REASON}"
        # The C libraries imposm3 binds to through cgo: LevelDB for its node
        # cache, GEOS for geometry processing.
        "${APT_INSTALL[@]}" libleveldb-dev libgeos-dev

        # Go from go.dev, checked against the sha256 in its release list:
        # see GO_VERSION.
        case "$(uname -m)" in
            x86_64) GO_ARCH="amd64" ;;
            aarch64|arm64) GO_ARCH="arm64" ;;
            *)
                echo "Unsupported architecture for Go: $(uname -m)" >&2
                exit 1
                ;;
        esac
        GO_WANTED="$GO_VERSION"
        if [[ "$GO_WANTED" != "latest" && "$GO_WANTED" != go* ]]; then
            GO_WANTED="go${GO_WANTED}"
        fi
        if ! GO_RELEASE="$(curl -fsSL 'https://go.dev/dl/?mode=json&include=all' | go_release "$GO_WANTED" "$GO_ARCH")"; then
            echo "go.dev's release list has no linux-${GO_ARCH} archive for GO_VERSION=${GO_VERSION} (or could not be fetched)." >&2
            exit 1
        fi
        read -r GO_RELEASE_VERSION GO_RELEASE_SHA256 <<<"$GO_RELEASE"
        GO_ROOT="${GO_INSTALL_DIR}/go"
        if [[ "$(head -n1 "$GO_ROOT/VERSION" 2>/dev/null || true)" == "$GO_RELEASE_VERSION" ]]; then
            echo "${GO_RELEASE_VERSION} already at ${GO_ROOT}"
        else
            GO_TMP_DIR="$(mktemp -d)"
            (
                cd "$GO_TMP_DIR"
                curl -fsSL "https://go.dev/dl/${GO_RELEASE_VERSION}.linux-${GO_ARCH}.tar.gz" -o go.tar.gz
                echo "${GO_RELEASE_SHA256}  go.tar.gz" | sha256sum -c -
                # The archive unpacks to go/. Go's own instructions: remove
                # the old tree first, never unpack over it.
                sudo mkdir -p "$GO_INSTALL_DIR"
                sudo rm -rf "${GO_ROOT:?}"
                sudo tar -C "$GO_INSTALL_DIR" -xzf go.tar.gz
            )
            rm -rf "$GO_TMP_DIR"
        fi
        "$GO_ROOT/bin/go" version

        IMPOSM_TMP_DIR="$(mktemp -d)"
        (
            cd "$IMPOSM_TMP_DIR"
            # init + fetch rather than `clone --branch`, which takes a branch
            # or a tag but refuses a commit id (finding L8).
            git init -q imposm3
            cd imposm3
            git fetch -q --depth 1 "$IMPOSM_REPO" "$IMPOSM_REF"
            git checkout -q FETCH_HEAD
            PATH="${GO_ROOT}/bin:${PATH}" make build
            sudo install -m 755 imposm /usr/local/bin/imposm
        )
        rm -rf "$IMPOSM_TMP_DIR"
        imposm version
        if [[ -n "$IMPOSM_REMOTE_COMMIT" ]]; then
            sudo mkdir -p "$ABT_VERSIONS_DIR"
            echo "$IMPOSM_REMOTE_COMMIT" | sudo tee "$ABT_VERSIONS_DIR/imposm" >/dev/null
        fi
    fi
else
    stage "Skipping imposm install (INSTALL_IMPOSM=false)"
fi

# --- 7. tippecanoe ---------------------------------------------------------------

if [[ "$INSTALL_TIPPECANOE" == "true" ]]; then
    # "system" when tippecanoe links Ubuntu's libsqlite3, else the prefix of
    # the SQLite built here. It is part of tippecanoe's build record below,
    # so changing SQLITE_FROM_SOURCE relinks it.
    TIPPECANOE_SQLITE="system"
    if [[ "$SQLITE_FROM_SOURCE" == "true" ]]; then
        stage "Building SQLite for tippecanoe into ${SQLITE_PREFIX}"
        if [[ -z "$SQLITE_CACHE_KIB" ]]; then
            SQLITE_CACHE_KIB="$(sqlite_cache_kib "${MEM_TOTAL_KB:-0}")"
        fi
        SQLITE_BUILT="$(cat "$ABT_VERSIONS_DIR/sqlite" 2>/dev/null || true)"
        SQLITE_RELEASE=""
        if [[ -z "$SQLITE_BUILT" || "$UPGRADE_TOOLS" == "true" ]]; then
            SQLITE_RELEASE="$(curl -fsSL https://www.sqlite.org/download.html 2>/dev/null | sqlite_release || true)"
        fi
        read -r SQLITE_RELEASE_VERSION SQLITE_RELEASE_PATH SQLITE_RELEASE_SHA3 <<<"$SQLITE_RELEASE" || true
        # The record holds the cache size too: it is compiled in, so a new
        # SQLITE_CACHE_KIB means a new build.
        SQLITE_WANTED="${SQLITE_RELEASE_VERSION} cache=${SQLITE_CACHE_KIB}"

        if [[ -z "$SQLITE_RELEASE_VERSION" && -n "$SQLITE_BUILT" && -x "$SQLITE_PREFIX/bin/sqlite3" ]]; then
            # Not asked for, or sqlite.org didn't answer: keep the build
            # there is.
            echo "SQLite ${SQLITE_BUILT} already built at ${SQLITE_PREFIX}"
            TIPPECANOE_SQLITE="$SQLITE_PREFIX"
        elif [[ -z "$SQLITE_RELEASE_VERSION" ]]; then
            echo "Warning: could not read the current SQLite release from sqlite.org/download.html, and there is no" >&2
            echo "earlier build at ${SQLITE_PREFIX}. tippecanoe is linked to Ubuntu's libsqlite3 instead." >&2
        elif [[ "$SQLITE_BUILT" == "$SQLITE_WANTED" && -x "$SQLITE_PREFIX/bin/sqlite3" ]]; then
            echo "SQLite ${SQLITE_BUILT} at ${SQLITE_PREFIX} is the current release, skipping"
            TIPPECANOE_SQLITE="$SQLITE_PREFIX"
        else
            echo "Building SQLite ${SQLITE_RELEASE_VERSION} with a ${SQLITE_CACHE_KIB} KiB default page cache"
            SQLITE_TMP_DIR="$(mktemp -d)"
            (
                cd "$SQLITE_TMP_DIR"
                curl -fsSL "https://www.sqlite.org/${SQLITE_RELEASE_PATH}" -o sqlite.tar.gz
                # sqlite.org publishes a SHA3-256, which sha256sum can't check.
                SQLITE_DOWNLOAD_SHA3="$(openssl dgst -sha3-256 -r sqlite.tar.gz | cut -d' ' -f1)"
                if [[ "$SQLITE_DOWNLOAD_SHA3" != "$SQLITE_RELEASE_SHA3" ]]; then
                    echo "SQLite download does not match the SHA3-256 on sqlite.org/download.html" >&2
                    echo "  expected ${SQLITE_RELEASE_SHA3}" >&2
                    echo "  got      ${SQLITE_DOWNLOAD_SHA3}" >&2
                    exit 1
                fi
                tar -xzf sqlite.tar.gz --strip-components=1
                # A negative SQLITE_DEFAULT_CACHE_SIZE is in KiB; a positive
                # one would be a page count.
                CFLAGS="-O2 -DSQLITE_DEFAULT_CACHE_SIZE=-${SQLITE_CACHE_KIB} -DSQLITE_DEFAULT_WORKER_THREADS=4" \
                    ./configure --prefix="$SQLITE_PREFIX"
                make -j"$(nproc)"
                sudo make install
            )
            rm -rf "$SQLITE_TMP_DIR"
            sudo mkdir -p "$ABT_VERSIONS_DIR"
            echo "$SQLITE_WANTED" | sudo tee "$ABT_VERSIONS_DIR/sqlite" >/dev/null
            "$SQLITE_PREFIX/bin/sqlite3" --version
            TIPPECANOE_SQLITE="$SQLITE_PREFIX"
        fi
    fi

    stage "Building tippecanoe from ${TIPPECANOE_REF}"
    # Do NOT `apt install tippecanoe` -- Ubuntu 26.04 ships 2.53.0, below the
    # >=2.76 the pipeline requires. Build the requested branch from source.
    # Rebuilt when the branch moved, like imposm above.
    TIPPECANOE_REPO="https://github.com/felt/tippecanoe.git"
    TIPPECANOE_REMOTE_COMMIT="$(git ls-remote "$TIPPECANOE_REPO" "$TIPPECANOE_REF" 2>/dev/null | awk 'NR == 1 {print $1}' || true)"
    if [[ -z "$TIPPECANOE_REMOTE_COMMIT" && "$TIPPECANOE_REF" =~ ^[0-9a-f]{40}$ ]]; then
        TIPPECANOE_REMOTE_COMMIT="$TIPPECANOE_REF"
    fi
    TIPPECANOE_BUILT="$(cat "$ABT_VERSIONS_DIR/tippecanoe" 2>/dev/null || true)"
    TIPPECANOE_WANTED="${TIPPECANOE_REMOTE_COMMIT} sqlite=${TIPPECANOE_SQLITE}"
    TIPPECANOE_BUILD_REASON=""
    if ! command -v tippecanoe >/dev/null 2>&1; then
        TIPPECANOE_BUILD_REASON="not installed"
    elif [[ "$FORCE_REBUILD_TIPPECANOE" == "true" ]]; then
        TIPPECANOE_BUILD_REASON="FORCE_REBUILD_TIPPECANOE=true"
    elif [[ "$UPGRADE_TOOLS" == "true" && -n "$TIPPECANOE_REMOTE_COMMIT" && "$TIPPECANOE_WANTED" != "$TIPPECANOE_BUILT" ]]; then
        TIPPECANOE_BUILD_REASON="wanted ${TIPPECANOE_REF} at ${TIPPECANOE_REMOTE_COMMIT:0:12} with sqlite=${TIPPECANOE_SQLITE}, the installed build is ${TIPPECANOE_BUILT:-unrecorded}"
    fi

    if [[ -z "$TIPPECANOE_BUILD_REASON" ]]; then
        echo "tippecanoe at $(command -v tippecanoe) is up to date with ${TIPPECANOE_REF}, skipping (set FORCE_REBUILD_TIPPECANOE=true to rebuild)"
    else
        echo "Building tippecanoe: ${TIPPECANOE_BUILD_REASON}"
        TIPPECANOE_TMP_DIR="$(mktemp -d)"
        (
            cd "$TIPPECANOE_TMP_DIR"
            git init -q tippecanoe
            cd tippecanoe
            git fetch -q --depth 1 "$TIPPECANOE_REPO" "$TIPPECANOE_REF"
            git checkout -q FETCH_HEAD
            if [[ "$TIPPECANOE_SQLITE" != "system" ]]; then
                # In the environment, not on make's command line: the
                # Makefile appends its own flags to both, and a command-line
                # value would replace them. The rpath is what makes the
                # installed binaries find this libsqlite3 at run time.
                export CXXFLAGS="-I${TIPPECANOE_SQLITE}/include"
                export LDFLAGS="-L${TIPPECANOE_SQLITE}/lib -Wl,-rpath,${TIPPECANOE_SQLITE}/lib"
            fi
            make -j"$(nproc)"
            sudo make install
        )
        rm -rf "$TIPPECANOE_TMP_DIR"
        tippecanoe --version
        # tile-join has no -v/--version flag (only tippecanoe itself does),
        # so just confirm the binary landed on PATH rather than probing it.
        command -v tile-join >/dev/null
        echo "tile-join installed at $(command -v tile-join)"
        if [[ "$TIPPECANOE_SQLITE" != "system" && "$(ldd "$(command -v tippecanoe)" 2>/dev/null || true)" != *"${TIPPECANOE_SQLITE}/lib"* ]]; then
            echo "Warning: tippecanoe did not link ${TIPPECANOE_SQLITE}/lib/libsqlite3; it is using the system's, with its 2 MB cache." >&2
        fi
        if [[ -n "$TIPPECANOE_REMOTE_COMMIT" ]]; then
            sudo mkdir -p "$ABT_VERSIONS_DIR"
            echo "$TIPPECANOE_WANTED" | sudo tee "$ABT_VERSIONS_DIR/tippecanoe" >/dev/null
        fi
    fi
else
    stage "Skipping tippecanoe install (INSTALL_TIPPECANOE=false)"
fi

# --- 7b. AWS CLI v2 ----------------------------------------------------------------
#
# Needed by init.sh on every run, which downloads the contours with
# `aws s3 cp` (signed, from the bucket ABT_CONTOURS_S3 names) unless
# --contours hands it local files, and by the Overture scripts: fetch.sh,
# which init.sh's --overture runs, and land_cover_extract.sh, which both
# sync from Overture's public bucket with it, unsigned. init.sh checks for
# `aws` before it starts in either case. No abt-tools.py stage shells out
# to it: download's aux cache and Overture aux sources, and publish at
# init.sh's last step, all go through boto3. Installed via
# the official installer rather than `apt install awscli`, which ships the
# older v1 line on Ubuntu 26.04.

if [[ "$INSTALL_AWSCLI" == "true" ]]; then
    stage "Installing AWS CLI v2"
    # Amazon publishes one "latest" installer and no version to ask about
    # first, so an upgrading re-run downloads it and lets its --update decide.
    if command -v aws >/dev/null 2>&1 && [[ "$FORCE_REINSTALL_AWSCLI" != "true" && "$UPGRADE_TOOLS" != "true" ]]; then
        echo "aws CLI already installed at $(command -v aws), skipping (UPGRADE_TOOLS=false): $(aws --version 2>&1)"
    else
        # awscli.amazonaws.com only publishes x86_64/aarch64 builds -- same
        # two architectures micromamba's own installer below distinguishes,
        # so fail the same way it does on anything else instead of quietly
        # fetching the wrong binary.
        case "$(uname -m)" in
            x86_64) AWSCLI_ARCH="x86_64" ;;
            aarch64|arm64) AWSCLI_ARCH="aarch64" ;;
            *)
                echo "Unsupported architecture for AWS CLI v2: $(uname -m)" >&2
                exit 1
                ;;
        esac

        AWSCLI_TMP_DIR="$(mktemp -d)"
        (
            cd "$AWSCLI_TMP_DIR"
            curl -sSL "https://awscli.amazonaws.com/awscli-exe-linux-${AWSCLI_ARCH}.zip" -o awscliv2.zip
            unzip -q awscliv2.zip
            # --update is required (and otherwise rejected) when a previous
            # install already exists.
            install_args=(./aws/install)
            command -v aws >/dev/null 2>&1 && install_args+=(--update)
            sudo "${install_args[@]}"
        )
        rm -rf "$AWSCLI_TMP_DIR"
        aws --version
    fi
else
    stage "Skipping AWS CLI install (INSTALL_AWSCLI=false)"
fi

# --- 7c. duckdb CLI ------------------------------------------------------------------
#
# Only needed for init.sh's --overture, which reads Overture's GeoParquet
# straight from S3 via duckdb's own `spatial` extension (see
# rbt-schema/scripts/overture/shard.sh) -- Ubuntu 26.04's packaged duckdb
# lags well behind what that extension expects, so this installs the
# prebuilt CLI release directly from GitHub instead, mirroring how imposm/
# tippecanoe above are fetched from upstream rather than apt.
if [[ "$INSTALL_DUCKDB" == "true" ]]; then
    stage "Installing duckdb CLI (${DUCKDB_VERSION})"
    # The release to have: DUCKDB_VERSION, or for "latest" the tag GitHub's
    # releases/latest redirects to. `duckdb --version` prints that tag first,
    # so the two compare directly, and the tag is also what names the archive
    # (see duckdb_asset). Empty when GitHub couldn't be asked.
    DUCKDB_TAG="$DUCKDB_VERSION"
    if [[ "$DUCKDB_VERSION" == "latest" ]]; then
        DUCKDB_TAG="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/duckdb/duckdb/releases/latest 2>/dev/null | sed -n 's|.*/releases/tag/||p' || true)"
    fi
    DUCKDB_INSTALLED_TAG="$(duckdb --version 2>/dev/null | awk '{print $1}' || true)"
    if command -v duckdb >/dev/null 2>&1 && [[ "$FORCE_REINSTALL_DUCKDB" != "true" ]] \
        && [[ "$UPGRADE_TOOLS" != "true" || -z "$DUCKDB_TAG" || "$DUCKDB_TAG" == "$DUCKDB_INSTALLED_TAG" ]]; then
        if [[ "$UPGRADE_TOOLS" != "true" ]]; then
            echo "duckdb ${DUCKDB_INSTALLED_TAG} already installed at $(command -v duckdb), skipping (UPGRADE_TOOLS=false)"
        elif [[ -z "$DUCKDB_TAG" ]]; then
            echo "Warning: could not read duckdb's newest release from GitHub; keeping duckdb ${DUCKDB_INSTALLED_TAG}." >&2
        else
            echo "duckdb ${DUCKDB_INSTALLED_TAG} at $(command -v duckdb) is up to date, skipping (set FORCE_REINSTALL_DUCKDB=true to reinstall)"
        fi
    else
        # duckdb publishes glibc release assets for these two architectures
        # only -- same set micromamba's own installer below distinguishes.
        case "$(uname -m)" in
            x86_64) DUCKDB_ARCH="amd64" ;;
            aarch64|arm64) DUCKDB_ARCH="arm64" ;;
            *)
                echo "Unsupported architecture for duckdb CLI: $(uname -m)" >&2
                exit 1
                ;;
        esac

        # The release's own URL when the tag is known, GitHub's
        # release-alias redirect when it isn't. Pin DUCKDB_VERSION (e.g.
        # "v1.5.6") to fetch a specific release instead.
        DUCKDB_ASSET="$(duckdb_asset "$DUCKDB_TAG" "$DUCKDB_ARCH")"
        if [[ -n "$DUCKDB_TAG" ]]; then
            DUCKDB_URL="https://github.com/duckdb/duckdb/releases/download/${DUCKDB_TAG}/${DUCKDB_ASSET}"
        else
            DUCKDB_URL="https://github.com/duckdb/duckdb/releases/latest/download/${DUCKDB_ASSET}"
        fi

        DUCKDB_TMP_DIR="$(mktemp -d)"
        (
            cd "$DUCKDB_TMP_DIR"
            # -f: a 404 must fail here and name the URL, not leave an error
            # page for tar or unzip to choke on.
            curl -fsSL "$DUCKDB_URL" -o "$DUCKDB_ASSET"
            case "$DUCKDB_ASSET" in
                *.tar.gz) tar -xzf "$DUCKDB_ASSET" ;;
                *) unzip -q "$DUCKDB_ASSET" ;;
            esac
            sudo install -m 755 duckdb /usr/local/bin/duckdb
        )
        rm -rf "$DUCKDB_TMP_DIR"
        duckdb --version
    fi

    # shard.sh runs `INSTALL spatial; LOAD spatial;` in each of its parallel
    # duckdb processes. INSTALL downloads the extension into the user's
    # ~/.duckdb on first use, so on a fresh host every shard worker would
    # fetch and write the same file at once. Extensions are per duckdb
    # version, so this runs after an upgrade too. It needs the network; a
    # failure is only the loss of the head start.
    if [[ "$(id -un)" == "$PIPELINE_USER" ]]; then
        duckdb -c "INSTALL spatial;" >/dev/null 2>&1 || echo "Warning: could not pre-install duckdb's spatial extension; shard.sh installs it on first use." >&2
    else
        sudo -u "$PIPELINE_USER" -H duckdb -c "INSTALL spatial;" >/dev/null 2>&1 || echo "Warning: could not pre-install duckdb's spatial extension; shard.sh installs it on first use." >&2
    fi
else
    stage "Skipping duckdb install (INSTALL_DUCKDB=false)"
fi

# --- 7d. pmtiles CLI -----------------------------------------------------------------
#
# Needed by `abt-tools.py pmtiles`, init.sh's [6/7]: it converts the 3857
# and 4087 bundles to the PMTiles archives a release ships next to the
# .mbtiles. See PMTILES_VERSION above for why this one is pinned and
# checksummed.
if [[ "$INSTALL_PMTILES" == "true" ]]; then
    stage "Installing pmtiles CLI (${PMTILES_VERSION})"
    # An installed pmtiles of another release is replaced by the pinned one,
    # unless UPGRADE_TOOLS=false keeps whatever is there.
    PMTILES_INSTALLED="$(pmtiles version 2>/dev/null | pmtiles_release || true)"
    if command -v pmtiles >/dev/null 2>&1 && [[ "$FORCE_REINSTALL_PMTILES" != "true" ]] \
        && [[ "$UPGRADE_TOOLS" != "true" || "$PMTILES_INSTALLED" == "$PMTILES_VERSION" ]]; then
        if [[ "$PMTILES_INSTALLED" == "$PMTILES_VERSION" ]]; then
            echo "pmtiles ${PMTILES_INSTALLED} at $(command -v pmtiles) is the pinned release, skipping (set FORCE_REINSTALL_PMTILES=true to reinstall)"
        else
            echo "pmtiles ${PMTILES_INSTALLED:-of an unknown version} already installed at $(command -v pmtiles), skipping (UPGRADE_TOOLS=false; the pin is ${PMTILES_VERSION})"
        fi
    else
        # go-pmtiles publishes Linux archives for these two architectures,
        # named go-pmtiles_<version>_Linux_<arch>.tar.gz. The checksums are
        # the v1.31.2 assets' sha256 as GitHub reports them.
        case "$(uname -m)" in
            x86_64)
                PMTILES_ARCH="x86_64"
                PMTILES_PINNED_SHA256="3ed7dbf4ec2e6dfe5e25b6f70d1ffc932729f93c86db353bf514dd71010a312f"
                ;;
            aarch64|arm64)
                PMTILES_ARCH="arm64"
                PMTILES_PINNED_SHA256="f8bd47e7ea866863489cad588fbaf2f31f42e5821f7a03f009b3769f05801cb1"
                ;;
            *)
                echo "Unsupported architecture for pmtiles CLI: $(uname -m)" >&2
                exit 1
                ;;
        esac
        if [[ -z "$PMTILES_SHA256" && "$PMTILES_VERSION" == "1.31.2" ]]; then
            PMTILES_SHA256="$PMTILES_PINNED_SHA256"
        fi
        PMTILES_URL="https://github.com/protomaps/go-pmtiles/releases/download/v${PMTILES_VERSION}/go-pmtiles_${PMTILES_VERSION}_Linux_${PMTILES_ARCH}.tar.gz"

        PMTILES_TMP_DIR="$(mktemp -d)"
        (
            cd "$PMTILES_TMP_DIR"
            # -f: a 404 for a version that doesn't exist must fail here, not
            # leave an HTML error page for tar to choke on.
            curl -fsSL "$PMTILES_URL" -o pmtiles.tar.gz
            if [[ -n "$PMTILES_SHA256" ]]; then
                echo "${PMTILES_SHA256}  pmtiles.tar.gz" | sha256sum -c -
            else
                echo "WARNING: no checksum known for pmtiles ${PMTILES_VERSION}; installing it unverified (set PMTILES_SHA256 to check it)" >&2
            fi
            tar -xzf pmtiles.tar.gz pmtiles
            sudo install -m 755 pmtiles /usr/local/bin/pmtiles
        )
        rm -rf "$PMTILES_TMP_DIR"
        pmtiles version
    fi
else
    stage "Skipping pmtiles install (INSTALL_PMTILES=false)"
fi

# --- 8. Clone the abt monorepo (abtv2-tools/ + rbt-schema/) ------------------------

if [[ "$CLONE_REPO" == "true" ]]; then
    stage "Cloning abt monorepo into ${ABT_MONOREPO_DIR}"
    if [[ ! -d "$ABT_MONOREPO_DIR" ]]; then
        git clone "$ABT_REPO" "$ABT_MONOREPO_DIR"
    else
        # Expected, not just a resume case: if you manually cloned this repo
        # yourself (e.g. to /rbt) and are running its own setup_ubuntu.sh,
        # ABT_MONOREPO_DIR's auto-detection above already points here, so
        # this is every run's normal path -- not a leftover from a prior
        # interrupted run.
        echo "abt monorepo already present at ${ABT_MONOREPO_DIR}, skipping clone"
    fi
else
    stage "Skipping repo cloning (CLONE_REPO=false)"
fi

ABT_TOOLS_DIR="$ABT_MONOREPO_DIR/abtv2-tools"
ABT_SCHEMA_DIR="$ABT_MONOREPO_DIR/rbt-schema"
ENV_YAML="$ABT_TOOLS_DIR/env.yaml"
VUNDLER_CRATE_DIR="$ABT_TOOLS_DIR/vundler-rs"
TILEJOIN_CRATE_DIR="$ABT_TOOLS_DIR/tilejoin-rs"

# --- 8b. CA intermediates that aux source hosts leave out -----------------------
#
# A host that sends its certificate without the intermediate that signed it
# fails every OpenSSL client on this host (wget, curl, the AWS CLI) with
# "unable to get local issuer certificate", where a browser fetches the
# intermediate itself. www.acq.osd.mil, the DISDI/MIRTA host, is one.
# `download` trusts each through its source's ca_cert; this adds the same
# files to the system store for the other tools. Each is a public CA
# certificate, trusted only because it chains to a root the store already
# holds. Written through openssl x509 to drop the files' comment headers, and
# as .crt, the only name update-ca-certificates reads. Rerunning changes
# nothing.
CA_CERTS_DIR="$ABT_SCHEMA_DIR/import/aux_data/certs"
if compgen -G "$CA_CERTS_DIR/*.pem" >/dev/null; then
    stage "Adding the aux hosts' missing CA intermediates to the system trust store"
    for pem in "$CA_CERTS_DIR"/*.pem; do
        sudo openssl x509 -in "$pem" -out "/usr/local/share/ca-certificates/$(basename "${pem%.pem}").crt"
    done
    sudo update-ca-certificates
else
    stage "No CA intermediates to add (nothing in ${CA_CERTS_DIR})"
fi

# --- 9. Rust toolchain + abt-vundler + abt-tilejoin ------------------------------
#
# Placed after the monorepo clone (section 8) rather than alongside
# imposm/tippecanoe above, since -- unlike those -- there's nothing to
# fetch from a separate upstream repo here: the source is ABT_REPO's own
# abtv2-tools/vundler-rs/ and abtv2-tools/tilejoin-rs/, so they can only be
# built once that clone exists.

# One toolchain builds both, so it's installed when either is wanted.
if [[ "$INSTALL_VUNDLER" == "true" || "$INSTALL_TILEJOIN" == "true" ]]; then
    stage "Installing Rust toolchain (rustup) for abt-vundler and abt-tilejoin"

    sudo mkdir -p "$(dirname "$RUSTUP_HOME")"
    sudo chown "${PIPELINE_USER}:${PIPELINE_GROUP}" "$(dirname "$RUSTUP_HOME")"

    export PATH="${CARGO_HOME}/bin:${PATH}"
    sudo tee /etc/profile.d/99-abt-rust-path.sh >/dev/null <<EOF
# Managed by setup_ubuntu.sh
export RUSTUP_HOME="${RUSTUP_HOME}"
export CARGO_HOME="${CARGO_HOME}"
export PATH="${CARGO_HOME}/bin:\$PATH"
EOF
    sudo chmod 644 /etc/profile.d/99-abt-rust-path.sh

    if command -v cargo >/dev/null 2>&1; then
        if [[ "$UPGRADE_TOOLS" == "true" ]] && command -v rustup >/dev/null 2>&1; then
            echo "cargo already installed at $(command -v cargo), updating the stable toolchain"
            rustup update stable
        else
            echo "cargo already installed at $(command -v cargo), skipping rustup install"
        fi
    else
        curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
            | sh -s -- -y --default-toolchain stable --no-modify-path
        cargo --version
    fi
fi

if [[ "$INSTALL_VUNDLER" == "true" ]]; then
    stage "Building abt-vundler from ${VUNDLER_CRATE_DIR}"
    if [[ ! -d "$VUNDLER_CRATE_DIR" ]]; then
        echo "Cannot find ${VUNDLER_CRATE_DIR} -- set ABT_WORKSPACE_DIR/ABT_MONOREPO_DIR, or leave CLONE_REPO=true so the monorepo gets checked out first." >&2
        exit 1
    fi

    # The source is in this checkout, so "did it change" is a hash of the
    # files cargo builds from, uncommitted edits included. An installed
    # binary used to be kept whatever the checkout had moved to.
    VUNDLER_SOURCE_HASH="$(cd "$VUNDLER_CRATE_DIR" && find Cargo.toml Cargo.lock src -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)"
    VUNDLER_BUILT_HASH="$(cat "$ABT_VERSIONS_DIR/abt-vundler" 2>/dev/null || true)"
    if command -v abt-vundler >/dev/null 2>&1 && [[ "$FORCE_REBUILD_VUNDLER" != "true" ]] \
        && [[ "$UPGRADE_TOOLS" != "true" || "$VUNDLER_SOURCE_HASH" == "$VUNDLER_BUILT_HASH" ]]; then
        echo "abt-vundler at $(command -v abt-vundler) is up to date, skipping (set FORCE_REBUILD_VUNDLER=true to rebuild)"
    else
        # rusqlite's "bundled" feature compiles its own vendored SQLite from
        # source instead of linking the system library, so build-essential
        # (already installed in section 2) covers this crate's only native
        # build dependency -- nothing further to install here.
        (
            cd "$VUNDLER_CRATE_DIR"
            cargo build --release
            sudo install -m 755 target/release/abt-vundler /usr/local/bin/abt-vundler
        )
        abt-vundler --version
        sudo mkdir -p "$ABT_VERSIONS_DIR"
        echo "$VUNDLER_SOURCE_HASH" | sudo tee "$ABT_VERSIONS_DIR/abt-vundler" >/dev/null
    fi
else
    stage "Skipping abt-vundler build (INSTALL_VUNDLER=false)"
fi

if [[ "$INSTALL_TILEJOIN" == "true" ]]; then
    stage "Building abt-tilejoin from ${TILEJOIN_CRATE_DIR}"
    if [[ ! -d "$TILEJOIN_CRATE_DIR" ]]; then
        echo "Cannot find ${TILEJOIN_CRATE_DIR} -- set ABT_WORKSPACE_DIR/ABT_MONOREPO_DIR, or leave CLONE_REPO=true so the monorepo gets checked out first." >&2
        exit 1
    fi

    TILEJOIN_SOURCE_HASH="$(tilejoin_source_hash "$TILEJOIN_CRATE_DIR")"
    TILEJOIN_BUILT_HASH="$(cat "$ABT_VERSIONS_DIR/abt-tilejoin" 2>/dev/null || true)"
    if command -v abt-tilejoin >/dev/null 2>&1 && [[ "$FORCE_REBUILD_TILEJOIN" != "true" ]] \
        && [[ "$UPGRADE_TOOLS" != "true" || "$TILEJOIN_SOURCE_HASH" == "$TILEJOIN_BUILT_HASH" ]]; then
        echo "abt-tilejoin at $(command -v abt-tilejoin) is up to date, skipping (set FORCE_REBUILD_TILEJOIN=true to rebuild)"
    else
        # Built from inside the crate's directory, not with --manifest-path:
        # cargo reads .cargo/config.toml from the directory it runs in, and
        # that file sets the flags the vendored SQLite is compiled with.
        # Without them every connection in the process shares one page-cache
        # lock, and a 16-thread join took 25.1 s where it takes 6.8 s. An
        # exported LIBSQLITE3_FLAGS would win over the file, so the build
        # runs without one.
        #
        # --locked: the dependency versions are the ones in the committed
        # Cargo.lock, which are the ones CI tested.
        (
            cd "$TILEJOIN_CRATE_DIR"
            env -u LIBSQLITE3_FLAGS cargo build --release --locked
            sudo install -m 755 target/release/abt-tilejoin /usr/local/bin/abt-tilejoin
        )
        abt-tilejoin --version
        sudo mkdir -p "$ABT_VERSIONS_DIR"
        echo "$TILEJOIN_SOURCE_HASH" | sudo tee "$ABT_VERSIONS_DIR/abt-tilejoin" >/dev/null
    fi
else
    stage "Skipping abt-tilejoin build (INSTALL_TILEJOIN=false)"
fi

# --- 10. micromamba + env ------------------------------------------------------------

if [[ "$INSTALL_CONDA" == "true" ]]; then
    stage "Installing micromamba"

    # /opt requires root to create, same as ABT_WORKSPACE_DIR above; hand
    # ownership to PIPELINE_USER afterward so env creation/activation below
    # (and any later `micromamba install`) doesn't need sudo.
    sudo mkdir -p "$MAMBA_ROOT_PREFIX"
    sudo chown "${PIPELINE_USER}:${PIPELINE_GROUP}" "$MAMBA_ROOT_PREFIX"

    # Permanent PATH entry for MAMBA_ROOT_PREFIX/bin, mirroring how the
    # PostgreSQL bin dir is added above -- both for this script (immediately)
    # and for future login shells.
    export PATH="${MAMBA_ROOT_PREFIX}/bin:${PATH}"
    sudo tee /etc/profile.d/99-abt-micromamba-path.sh >/dev/null <<EOF
# Managed by setup_ubuntu.sh
export PATH="${MAMBA_ROOT_PREFIX}/bin:\$PATH"
EOF
    sudo chmod 644 /etc/profile.d/99-abt-micromamba-path.sh

    # micro.mamba.pm serves only "latest", so an upgrading re-run fetches it
    # again: the binary is a few MB, and replacing it in place is all an
    # upgrade is.
    MICROMAMBA_PRESENT=false
    if [[ -x "$MICROMAMBA_BIN" ]]; then
        MICROMAMBA_PRESENT=true
    fi
    if [[ "$MICROMAMBA_PRESENT" == "true" && "$UPGRADE_TOOLS" != "true" ]]; then
        echo "micromamba already installed at ${MICROMAMBA_BIN}, skipping installer (UPGRADE_TOOLS=false)"
    else
        # micro.mamba.pm serves per-architecture builds under different path
        # segments (e.g. linux-64 for x86_64, linux-aarch64 for arm64) --
        # hardcoding linux-64 here would silently fetch an x86_64 binary onto
        # an arm64 host and fail at run time with "Exec format error" rather
        # than at download time, so pick the segment from uname -m instead.
        case "$(uname -m)" in
            x86_64) MICROMAMBA_PLATFORM="linux-64" ;;
            aarch64|arm64) MICROMAMBA_PLATFORM="linux-aarch64" ;;
            ppc64le) MICROMAMBA_PLATFORM="linux-ppc64le" ;;
            *)
                echo "Unsupported architecture for micromamba: $(uname -m)" >&2
                exit 1
                ;;
        esac
        echo "Detected architecture $(uname -m), fetching micromamba for ${MICROMAMBA_PLATFORM}"

        MICROMAMBA_TMP_DIR="$(mktemp -d)"
        (
            cd "$MICROMAMBA_TMP_DIR"
            curl -Ls "https://micro.mamba.pm/api/micromamba/${MICROMAMBA_PLATFORM}/latest" | tar -xvj bin/micromamba
            sudo mkdir -p "$(dirname "$MICROMAMBA_BIN")"
            sudo install -m 755 bin/micromamba "$MICROMAMBA_BIN"
        )
        rm -rf "$MICROMAMBA_TMP_DIR"

        "$MICROMAMBA_BIN" --version

        # Writes shell init into *this* user's ~/.bashrc (run without sudo,
        # so $HOME resolves correctly); takes effect in new shells. Once: an
        # upgrade doesn't need it again.
        if [[ "$MICROMAMBA_PRESENT" != "true" ]]; then
            "$MICROMAMBA_BIN" shell init -s bash -r "$MAMBA_ROOT_PREFIX"
        fi
    fi

    stage "Creating/updating environment '${CONDA_ENV_NAME}'"
    if [[ ! -f "$ENV_YAML" ]]; then
        echo "Cannot find ${ENV_YAML} -- set ABT_WORKSPACE_DIR/ABT_MONOREPO_DIR, or leave CLONE_REPO=true so the monorepo gets checked out first." >&2
        exit 1
    fi

    if [[ -d "$MAMBA_ROOT_PREFIX/envs/$CONDA_ENV_NAME" ]]; then
        ENV_PYTHON_WANTED="$(env_python_minor < "$ENV_YAML")"
        ENV_PYTHON_INSTALLED="$("$MICROMAMBA_BIN" run -n "$CONDA_ENV_NAME" python -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
        if [[ "$UPGRADE_TOOLS" == "true" && -n "$ENV_PYTHON_WANTED" && "$ENV_PYTHON_WANTED" != "$ENV_PYTHON_INSTALLED" ]]; then
            # env.yaml moved to another Python minor. Every package in the env
            # is built for one minor, so the whole env is replaced rather
            # than solved across the change.
            echo "env.yaml pins Python ${ENV_PYTHON_WANTED} and the env has ${ENV_PYTHON_INSTALLED:-none}: recreating '${CONDA_ENV_NAME}'"
            "$MICROMAMBA_BIN" env remove -y -n "$CONDA_ENV_NAME"
            "$MICROMAMBA_BIN" create -y -n "$CONDA_ENV_NAME" -f "$ENV_YAML"
        else
            # install only adds what env.yaml asks for and the env lacks: a
            # package that is there stays at its version. update --all then
            # moves the rest to the newest builds for the Python minor the
            # env has, which micromamba holds unless told --no-py-pin.
            "$MICROMAMBA_BIN" install -y -n "$CONDA_ENV_NAME" -f "$ENV_YAML"
            if [[ "$UPGRADE_TOOLS" == "true" ]]; then
                "$MICROMAMBA_BIN" update -y -n "$CONDA_ENV_NAME" --all
            fi
        fi
    else
        "$MICROMAMBA_BIN" create -y -n "$CONDA_ENV_NAME" -f "$ENV_YAML"
    fi
else
    stage "Skipping micromamba install (INSTALL_CONDA=false)"
fi

# --- 11. Verification ----------------------------------------------------------------

stage "Verifying installation"

run_in_env() {
    if [[ "$INSTALL_CONDA" == "true" ]]; then
        "$MICROMAMBA_BIN" run -n "$CONDA_ENV_NAME" "$@"
    else
        "$@"
    fi
}

echo "abt_root:    ${ABT_WORKSPACE_DIR} (monorepo: ${ABT_MONOREPO_DIR}, run dir: ${ABT_RUN_DIR}, run dir [3395]: ${ABT_RUN_DIR_3395})"
echo "python:      $(run_in_env python --version 2>&1 || echo 'not available')"
echo "psql:        $(psql --version 2>&1 || echo 'not available')"
echo "initdb:      $("${PG_BIN_DIR}/initdb" --version 2>&1 || echo 'not available')"
echo "pg_ctl:      $("${PG_BIN_DIR}/pg_ctl" --version 2>&1 || echo 'not available')"
if [[ -n "${PG_DATA_DIR:-}" ]]; then
    echo "pg_data_dir: ${PG_DATA_DIR} ($(systemctl is-active "$PG_SERVICE_NAME" 2>/dev/null || echo 'unknown'))"
fi
if [[ "$KERNEL_TUNE" == "true" ]]; then
    echo "swappiness:  $(cat /proc/sys/vm/swappiness 2>&1 || echo 'not available')"
    echo "min_free:    $(cat /proc/sys/vm/min_free_kbytes 2>&1 || echo 'not available') kB"
    echo "huge pages:  $(cat /proc/sys/vm/nr_hugepages 2>&1 || echo 'not available') reserved"
    echo "nofile(pg):  $(systemctl show -p LimitNOFILE --value "$PG_SERVICE_NAME" 2>/dev/null || echo 'not available')"
fi
if [[ "$CONFIGURE_POSTGRES" == "true" ]]; then
    echo "postgis:     $(PGPASSWORD="$PG_PASSWORD" psql -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" -d "$PG_DB" -tAc 'SELECT postgis_version();' 2>&1 || echo 'connection failed')"
    # What the server is running with after the restart, not what was asked
    # for. huge_pages_status (PostgreSQL 17 and later) says whether the
    # reservation above was actually used.
    echo "pg tuning:   $(PGPASSWORD="$PG_PASSWORD" psql -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" -d "$PG_DB" -tAc "SELECT string_agg(name || '=' || current_setting(name), ', ' ORDER BY name) FROM pg_settings WHERE name IN ('shared_buffers', 'work_mem', 'max_worker_processes', 'huge_pages_status', 'io_method', 'io_workers', 'io_max_workers', 'io_combine_limit')" 2>&1 || echo 'connection failed')"
fi
if [[ "$WORKSPACE_ON_ARRAY" == "true" ]]; then
    echo "array:       /dev/${MD_NAME} RAID0, ${STORAGE_DISKS} x ${STORAGE_CHUNK_KB}k, read-ahead $(cat "/sys/block/${MD_NAME}/queue/read_ahead_kb" 2>/dev/null || echo unknown) kB, ext4 $(sed -n 's/^stripe=/stripe=/p' "/proc/fs/ext4/${WORKSPACE_BLOCK_NAME}/options" 2>/dev/null || echo 'stripe unknown')"
fi
echo "ogr2ogr:     $(run_in_env ogr2ogr --version 2>&1 || echo 'not available')"
echo "aria2c:      $(aria2c --version 2>&1 | head -n1 || echo 'not available')"
echo "imposm:      $(imposm version 2>&1 || echo 'not available')"
echo "tippecanoe:  $(tippecanoe --version 2>&1 || echo 'not available')"
echo "tile-join:   $(command -v tile-join 2>&1 || echo 'not available')"
echo "  sqlite:    $(ldd "$(command -v tippecanoe 2>/dev/null || echo /nonexistent)" 2>/dev/null | awk '/libsqlite3/ {print $3}' || echo 'not available') ($(cat "$ABT_VERSIONS_DIR/sqlite" 2>/dev/null || echo 'system build'))"
echo "aws:         $(aws --version 2>&1 || echo 'not available')"
echo "duckdb:      $(duckdb --version 2>&1 || echo 'not available')"
echo "pmtiles:     $(pmtiles version 2>&1 | head -n1 || echo 'not available')"
echo "abt-vundler: $(abt-vundler --version 2>&1 || echo 'not available')"
echo "abt-tilejoin: $(abt-tilejoin --version 2>&1 || echo 'not available')"

stage "Setup complete"

# The next steps below go to the terminal and into LOG_FILE, so they show
# the password only when it's the default, which this script and the docs
# already publish. One the operator chose is theirs to paste back in.
if [[ "$PG_PASSWORD" == "rbt" ]]; then
    SUMMARY_PGPASSWORD="rbt"
else
    SUMMARY_PGPASSWORD="<the PG_PASSWORD you ran this script with>"
fi

# A reboot is due when the huge pages could not be reserved on a running
# host, or when the apt upgrade installed a kernel or a library that only a
# reboot puts in use (Ubuntu leaves this marker file).
REBOOT_NOTE=""
if [[ "${HUGE_PAGES_PENDING:-false}" == "true" ]]; then
    REBOOT_NOTE="
REBOOT BEFORE A PLANET BUILD: the huge pages for shared_buffers could not be reserved on the
running host, and Postgres is on ordinary pages until a reboot reserves them."
elif [[ -e /var/run/reboot-required ]]; then
    REBOOT_NOTE="
A reboot is due (/var/run/reboot-required): the package upgrade installed a kernel or a library
that is not in use yet."
fi

cat <<SUMMARY

Full log saved to: ${LOG_FILE}

Postgres tuned for PG_TIER=${PG_TIER}: sized for ${SIZING_NPROC} cores and $((SIZING_MEM_KB / 1024 / 1024)) GiB of RAM
(shared_buffers ${PG_SHARED_BUFFERS}, work_mem ${PG_WORK_MEM}, huge_pages ${PG_HUGE_PAGES}), PG_BULK_LOAD=${PG_BULK_LOAD}.
${REBOOT_NOTE}

Next steps (see docs/walkthroughs/planet.md for the full planet walkthrough):

  # Open a new shell (or reconnect SSH) so this session picks up the raised
  # ulimit -n from /etc/security/limits.d (confirm with: ulimit -n), the
  # initdb/pg_ctl PATH addition from /etc/profile.d (confirm with: which initdb)
  # and the tool I/O settings (confirm with: echo \$OGR_PG_CURSOR_PAGE)

  # micromamba shell init already wrote to ~/.bashrc; open a new shell, or:
  eval "\$(${MICROMAMBA_BIN} shell hook -s bash)"
  micromamba activate ${CONDA_ENV_NAME}
  cd ${ABT_TOOLS_DIR}

  export PGHOST=127.0.0.1
  export PGPORT=${PG_PORT}
  export PGUSER=${PG_USER}
  export PGPASSWORD='${SUMMARY_PGPASSWORD}'
  export PGDATABASE=${PG_DB}

  # -n/--num-workers is optional -- it now defaults to a value scaled to
  # this host's core count; pass it explicitly to override.
  python abt-tools.py download -w ${ABT_RUN_DIR} -s ${ABT_SCHEMA_DIR} -d all -k planet
  python abt-tools.py import   -w ${ABT_RUN_DIR} -s ${ABT_SCHEMA_DIR} -d all -p env -k planet
  python abt-tools.py carto    -w ${ABT_RUN_DIR} -s ${ABT_SCHEMA_DIR} -p env
  python abt-tools.py export   -w ${ABT_RUN_DIR} -s ${ABT_SCHEMA_DIR} -p env -z 13
  python abt-tools.py bundler  -w ${ABT_RUN_DIR} -s ${ABT_SCHEMA_DIR} -p env

  # Optional EPSG:3395 (World Mercator) variant, reusing the same carto'd
  # export schema -- written into its own workspace (${ABT_RUN_DIR_3395})
  # rather than ${ABT_RUN_DIR} itself; see init.sh's comments for why.
  python abt-tools.py export   -w ${ABT_RUN_DIR_3395} -s ${ABT_SCHEMA_DIR} -p env -z 13 --projection-override EPSG:3395
  python abt-tools.py bundler  -w ${ABT_RUN_DIR_3395} -s ${ABT_SCHEMA_DIR} -p env

  # For a smaller single-extract test build instead (e.g. Norway), see
  # docs/walkthroughs/norway.md -- swap in -k norway -c and a separate database.

SUMMARY