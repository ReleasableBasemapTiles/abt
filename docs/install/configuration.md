# Configuration

This page covers the two configuration surfaces you'll touch before running any pipeline stage: the PostgreSQL connection, and the `--schema-dir` you point the CLI at. It also documents every environment variable [`setup_ubuntu.sh`](ubuntu.md#automated-setup-setup_ubuntush) accepts.

## PostgreSQL connection

`import`, `carto`, `export` and `debug_aux_import` connect to Postgres, and each takes a `-p/--pg-config` flag with two forms:

- `-p env` (the default) — read the connection from environment variables: `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`. All five must be set.
- `-p "<host>,<port>,<username>,<password>,<database_name>"` — an explicit connection string in that exact comma-separated order. The command connects once to check it before it starts. A password that contains a comma can't be passed this way; use `-p env`.

`bundler` takes `-p` too. It never runs a query, but it reads the flag the same way: with `-p env` the five variables still have to be set, and an explicit string is still test-connected.

The [Norway walkthrough](../walkthroughs/norway.md) and [Planet walkthrough](../walkthroughs/planet.md) both export the five `PG*` variables once per shell session and then pass `-p env` to every command, e.g.:

```bash
--8<-- "docs/_snippets/pg-env.sh"
export PGDATABASE=rbt
```

See those pages for the full command sequence; this page only covers the connection mechanism itself. If a command can't connect, see [Connecting to Postgres](../operate/troubleshooting.md#connecting-to-postgres).

## `--schema-dir` layout

Every command that takes `-s/--schema-dir` (in practice your `rbt-schema` checkout) checks the directory before it does anything else. These five directories must exist:

- `import/`
- `import/osm/`
- `import/aux_data/`
- `export/`
- `carto_sql/`

If one is missing, the command stops with the error `Data schema directories are invalid.`, which names the missing directories and prints the layout it expects. The check is `DataSchema.validate_data_schema_directories` in `abtv2-tools/abt/schema.py`.

`tile-metadata/` isn't in this required list, but is required in practice — `bundler` fails outright if `tile-metadata/metadata.py` is missing. `static_data/` and `scripts/` (used by `rbt-schema` specifically) are conventions of that particular schema dir, not something the CLI itself enforces.

See the [Schema Reference overview](../schema/index.md) for the full file-format documentation of each subdirectory.

## Python environment: conda vs. pip

There are two ways to get a working Python environment for `abtv2-tools`:

| File | Purpose |
|---|---|
| `env.yaml` | The primary path — a micromamba/conda environment spec (Python 3.15, `gdal`, `proj>=9.8`, `pyproj`, `psycopg2`, `boto3`, and more). Used by both the manual [Ubuntu Setup](ubuntu.md#6-gdal-python-environment) conda/Miniforge steps and by `setup_ubuntu.sh`'s micromamba stage. The pipeline runs only GDAL's command-line tools, but it needs them built against PROJ 9.8 or later for the non-3857 projections, which this env pins. |
| `requirements-dev.txt` | A pip fallback listing pytest plus every third-party package `abt/` imports (excluding GDAL/numpy), for use in a plain pip/venv environment when a conda env isn't available or convenient — e.g. CI. Kept in sync with `env.yaml`'s non-GDAL dependencies by convention, not by tooling. |

See [Testing](../project/testing.md) for how `requirements-dev.txt` is actually used to run the test suite.

## Required Postgres extensions

| Extension | Why it's required |
|---|---|
| `postgis` | The pipeline is geospatial end to end — required throughout `import`, `carto`, and `export`. |
| `hstore` | imposm mappings store OSM tags in a `tags` column of imposm's `hstore_tags` type (see `rbt-schema/import/osm/*.yml`). |
| `dblink` | The water/land-cover dissolve scripts in `carto_sql` open parallel `dblink` worker connections to fan out a global polygon dissolve. `dblink` accepts their password-less connection strings only from a superuser, whatever `pg_hba.conf` says, so the pipeline's Postgres role must be one. |
| `pg_trgm` | Supplies the `%` similarity operator used across `carto_sql` for fuzzy-matching OSM tag values (e.g. typo-tolerant matching). |

See [Ubuntu Setup](ubuntu.md#create-a-database-and-role) for the `CREATE ROLE`/`CREATE EXTENSION` statements that set these up.

## `setup_ubuntu.sh` environment variables

All configuration for `setup_ubuntu.sh` is via environment variables — every one is optional. The defaults mostly match the manual [Ubuntu Setup](ubuntu.md) walkthrough; [How `setup_ubuntu.sh` differs](ubuntu.md#how-setup_ubuntush-differs) lists where they don't. Set any of them before invoking `./setup_ubuntu.sh`.

### Workspace & repo

| Variable | Default | Purpose |
|---|---|---|
| `ABT_WORKSPACE_DIR` | `/rbt` | Root dir for the repo checkout + run data. |
| `ABT_RUN_DIR` | `$ABT_WORKSPACE_DIR/run-planet` | Working directory for the default (Web Mercator) build. |
| `ABT_RUN_DIR_3395` | `${ABT_RUN_DIR}-3395` | The directory `setup_ubuntu.sh` creates for an EPSG:3395 (World Mercator) `--projection-override` build run by hand, as in the recipe its closing summary prints. It's kept apart from `ABT_RUN_DIR` because intermediate `.fgb` filenames don't encode the projection. `init.sh` doesn't read this variable: it gives every projection but 3857 the directory `<ABT_RUN_DIR>-<srs>`, so leave the default alone if you build with `init.sh`. |
| `ABT_MONOREPO_DIR` | The script's own directory, if `abtv2-tools/`/`rbt-schema/` already sit next to it; otherwise `$ABT_WORKSPACE_DIR/rbt` | Where the monorepo checkout lives (or already lives). |
| `ABT_REPO` | `git@abt:ReleasableBasemapTiles/abt.git` | Clone URL — the `abt` host is expected to be an SSH config `Host` alias for a deploy key (see [Ubuntu Setup](ubuntu.md#5-clone-the-repo)); the repository is public, so `https://github.com/ReleasableBasemapTiles/abt.git` works with no key at all. Only read when the script has to clone: run from a checkout, it uses that checkout. |
| `CLONE_REPO` | `true` | Set `false` to skip cloning `ABT_REPO` entirely. |
| `PIPELINE_USER` / `PIPELINE_GROUP` | The invoking user (or `$SUDO_USER`) / that user's primary group | Owner of `ABT_WORKSPACE_DIR`/`ABT_RUN_DIR` and everything cloned/written into them. |
| `LOG_FILE` | `$HOME/setup_ubuntu-<timestamp>.log` | Where the script mirrors its own output. The file is readable only by its owner. |

### PostgreSQL role & database

| Variable | Default | Purpose |
|---|---|---|
| `PG_DB` / `PG_USER` / `PG_PASSWORD` / `PG_PORT` | `rbt` / `rbt` / `rbt` / `5432` | Pipeline's database/role. `init.sh` reads the same variables, and it has to pass the same `PG_PASSWORD`, which `PG_AUTH_HOST=scram-sha-256` checks. The password can hold any characters, quotes and `$` included. A rerun sets the role's password to `PG_PASSWORD` again. |
| `PG_SERVICE_NAME` | `postgresql-rbt` | Name of the custom systemd unit wrapping `initdb`/`pg_ctl` (the script bypasses Debian's `postgresql-common` cluster tooling entirely). |
| `PG_APT_SOURCE` | `pgdg` | Where PostgreSQL's packages come from. `pgdg` adds the PostgreSQL project's own apt repository (`apt.postgresql.org`), which has each new major and PostGIS release before Ubuntu does. `ubuntu` installs what Ubuntu's archive has (PostgreSQL 18 and PostGIS 3.6 on 26.04). |
| `PG_MAJOR` | the existing cluster's major; on a host with no cluster, `latest` | The PostgreSQL major version to run: a number, or `latest` for the newest one the repository has with a PostGIS build. A newer server can't start on an older data directory, so a major that differs from the existing cluster's is refused unless `FORCE_REINIT_POSTGRES=true`. That starts a new, empty cluster, and `import` and `carto` have to run again. |
| `PG_DATA_DIR` | the existing cluster's directory, when it's under `ABT_WORKSPACE_DIR`; else `$ABT_WORKSPACE_DIR/pgdata/<major>` | PostgreSQL data directory. The database is most of a build's I/O, so it goes on the disks the downloads and extracts are on: the NVMe RAID0 array on a build host. A re-run reads the directory from `PG_SERVICE_NAME`'s unit. **A cluster outside the workspace is deleted.** That covers the unit's cluster and the `postgresql-common` `<major>/main` cluster that Ubuntu's `postgresql` package creates (the [manual setup](ubuntu.md#manual-setup) uses it). The script stops it, initializes a new, empty cluster under the workspace, and deletes the old one once the new one runs, so `import` and `carto` have to run again. Dump anything you need from it first. Only a `PG_DATA_DIR` set on this run keeps a cluster outside the workspace, so to keep one there, set it on every run. After a move to a new major without `PG_DATA_DIR` set, the old cluster's directory under the workspace is left in place. |
| `PG_LOG_FILE` | `/var/log/postgresql/postgresql-<major>-main.log` | The server log, which the unit hands to `pg_ctl -l`. |
| `PG_CTL_TIMEOUT` | `3600` | Seconds `pg_ctl` waits for Postgres to start and to stop; the unit gives systemd a minute more. A start can be a crash recovery through `max_wal_size` of WAL, and a stop writes out `shared_buffers` first. If systemd's wait ends before that, it kills the postmaster and the next start replays the same WAL again. |
| `FORCE_REINIT_POSTGRES` | `false` | Set `true` to allow wiping a non-empty `PG_DATA_DIR` before running `initdb` fresh, or to start a new cluster on a different `PG_MAJOR`; left `false` so the script fails loudly instead of silently deleting existing data. A move to another major wipes nothing unless `PG_DATA_DIR` is set to the old cluster's directory: the new cluster gets a directory of its own. A cluster outside the workspace is deleted without it: see `PG_DATA_DIR`. `true` is also what lets the script drop a `postgresql-common` `<major>/main` cluster of the major it installs whose data directory is under the workspace, data directory included; without it the script stops when it finds one. |
| `PG_AUTH_LOCAL` / `PG_AUTH_HOST` | `peer` / `scram-sha-256` | How a fresh cluster's `pg_hba.conf` authenticates connections over the local socket and over TCP from `127.0.0.1`/`::1`: a stock Ubuntu cluster's rules. `initdb` writes them, so they don't change an existing cluster. `trust` for both brings back an older `setup_ubuntu.sh`'s rules, which let any local user connect as any role without a password. `PG_AUTH_LOCAL` takes only `peer` or `trust`, because `carto`'s `dblink` sessions log in as `postgres` over the socket without a password, and `PG_AUTH_HOST` only `scram-sha-256` or `trust`. See [Postgres authentication](ubuntu.md#postgres-authentication). |

### PostgreSQL tuning

`PG_TIER=auto` (the default) sizes the settings below from this host's own cores and RAM. `planet` and `small` size them for the two [documented hardware tiers](../operate/performance.md#two-documented-hardware-tiers) instead, whatever this host has. Any variable you set yourself wins over its computed default. [How `setup_ubuntu.sh` sizes Postgres](../operate/performance.md#how-setup_ubuntush-sizes-postgres) lists what the formulas give on three hosts.

| Variable | Default | Purpose |
|---|---|---|
| `PG_TIER` | `auto` | `auto` (this host's cores and RAM), `planet` (48 vCPU / 384 GB) or `small` (8 vCPU / 32 GB). A fixed tier's RAM is capped to this host's, so its `shared_buffers` still fits. |
| `PG_SHARED_BUFFERS` | RAM/4, at most 128 GB | The script stops before installing anything if this is over 40% of RAM, since Postgres would then fail to start. |
| `PG_EFFECTIVE_CACHE_SIZE` | RAM/2 on a host of 128 GB or more (a `MemTotal` of at least 120 GiB), else 3/4 of RAM | A planner hint, not an allocation. |
| `PG_MAINTENANCE_WORK_MEM` | RAM/48, 2 to 16 GB | A parallel index build splits it between its workers. |
| `PG_WORK_MEM` | RAM / (4 × `PG_MAX_CONNECTIONS`), 16 to 256 MB | Per sort or hash, per backend. Postgres's own default is 4 MB, which is what the `carto` joins that set no `work_mem` of their own ran at (finding P4 of the [November review](../project/code-review-2026-11.md)). |
| `PG_AUTOVACUUM_WORK_MEM` | `1GB` | Unset in Postgres, each autovacuum worker may take all of `maintenance_work_mem`. |
| `PG_MAX_WORKER_PROCESSES` | cores − 4, at least 10 | Leaves a few cores for the OS and the pipeline's own tools. |
| `PG_MAX_PARALLEL_WORKERS` | cores − 8, at least 10 | |
| `PG_MAX_PARALLEL_WORKERS_PER_GATHER` | cores/2, 2 to 8 | |
| `PG_MAX_PARALLEL_MAINTENANCE_WORKERS` | cores/4, 2 to 8 | Parallel workers per `CREATE INDEX` (B-tree, BRIN and GIN; GiST builds are single-threaded). |
| `PG_MAX_WAL_SIZE` | RAM/6, 8 to 128 GB | Postgres's default of 1GB forces a checkpoint every few minutes during a bulk load. |
| `PG_MIN_WAL_SIZE` | a quarter of `PG_MAX_WAL_SIZE`, computed or set | Keeps recycled WAL segments for the next burst. |
| `PG_CHECKPOINT_TIMEOUT` | `30min` | |
| `PG_WAL_BUFFERS` | `64MB` | |
| `PG_IO_CONCURRENCY` | `200` | Sets both `effective_io_concurrency` and `maintenance_io_concurrency`; sized for SSD/NVMe. |
| `PG_HUGE_PAGES` | `try` | Huge pages for `shared_buffers`. `try` reserves them (`vm.nr_hugepages`, in `/etc/sysctl.d/99-abt-hugepages.conf`) when `shared_buffers` is 32 GB or more, and lets Postgres start without them when the kernel couldn't find the memory. `on` reserves them at any size and stops the script if it can't. `off` reserves none. Under `KERNEL_TUNE=false` the script reserves nothing, so `on` needs `vm.nr_hugepages` set some other way before Postgres will start. See [Huge pages](../operate/performance.md#huge-pages). |
| `PG_IO_METHOD` | `worker` | PostgreSQL 18 and later: how asynchronous reads are issued, `worker` (Postgres's default), `io_uring` or `sync`. PostgreSQL 17 is given the combine limit alone, and 16 none of the three I/O settings. |
| `PG_IO_WORKERS` | cores/4, 4 to 32 | Size of the I/O worker pool: `io_max_workers` on PostgreSQL 19, `io_workers` on 18. |
| `PG_IO_COMBINE_LIMIT_KB` | one RAID chunk, 128 to 1024 | Sets `io_combine_limit` and `io_max_combine_limit`, in kB, so a combined read lands on one member disk. 256 on a 256k-chunk array. PostgreSQL 17 has a fixed ceiling and is given at most 256. |
| `PG_BULK_LOAD` | `true` | Also sets `wal_level=minimal`, `max_wal_senders=0` and `synchronous_commit=off` — see [Performance & Sizing](../operate/performance.md#bulk-load-profile). Set `false` on a host that replicates or archives WAL; a rerun then resets those three to Postgres's defaults. |
| `PG_CRASH_UNSAFE` | `false` | `true` turns `fsync` and `full_page_writes` off. After an OS crash or a power cut the cluster may then be corrupt with no way to tell: run `initdb` again and re-import. |
| `PG_MAX_CONNECTIONS` | `400` | Raised unconditionally from Postgres's factory default (100) since concurrent `carto` groups can each open up to ~16 additional `dblink` worker connections for the water/land-cover dissolves; a too-low ceiling fails hard (`FATAL: sorry, too many clients already`) deep into a run rather than at startup. |
| `PG_MAX_FILES_PER_PROCESS` | `4096` | Matches the `NOFILE_LIMIT` ulimit tuning below. |

The script also always sets `random_page_cost = 1.1`, `jit = off`, and `wal_compression` to `lz4` (or `pglz` on a build without lz4).

### Kernel & ulimit tuning

| Variable | Default | Purpose |
|---|---|---|
| `KERNEL_TUNE` | `true` | Set `false` to skip all of the `/etc/sysctl.d`, `/etc/security/limits.d`, and systemd `LimitNOFILE` tuning below, and the huge-page reservation. |
| `VM_SWAPPINESS` | `1` | Kept above 0 (rather than fully disabled) since an outright swap-averse kernel makes the OOM killer more likely to strike instead. |
| `VM_OVERCOMMIT_MEMORY` | `2` | Strict memory accounting, per PostgreSQL's own recommendation, to keep the OOM killer from targeting the postmaster. |
| `VM_OVERCOMMIT_RATIO` | `80` | Caps allocations at swap + this percentage of RAM. |
| `VM_DIRTY_BACKGROUND_RATIO` / `VM_DIRTY_RATIO` | `3` / `10` | Flush dirty pages earlier and in smaller batches than Ubuntu's defaults (10%/20%), so large `COPY`/import bursts don't build up a huge writeback backlog. |
| `VM_MIN_FREE_KBYTES` | RAM/256, at most 2 GB, never below the kernel's current value | Memory the kernel keeps free for allocations that can't wait. Its own default is about 90 MB at 512 GB, which an NVMe array filling the page cache runs through before reclaim catches up. |
| `VM_WATERMARK_SCALE_FACTOR` | `50` | Wakes background reclaim with 0.5% of RAM still free (the kernel default is 0.1%), so the processes doing the I/O don't reclaim for themselves. |
| `FS_FILE_MAX` / `FS_AIO_MAX_NR` | `2097152` / `1048576` | System-wide ceilings on open file descriptors and on the kernel's native AIO events. `io_uring` isn't counted against `fs.aio-max-nr`. |
| `NOFILE_LIMIT` / `NPROC_LIMIT` | `1048576` / `65536` | Per-process/user open-file and process limits (`ulimit -n`/`ulimit -u`). |

The script also sets `vm.zone_reclaim_mode = 0`, `kernel.numa_balancing = 0` and `kernel.sched_autogroup_enabled = 0`.

### Storage

`setup_ubuntu.sh` finds the device under `ABT_WORKSPACE_DIR`. When that is an md RAID0 array, it tunes the array, its member disks and its ext4 filesystem for the array's own chunk size and disk count. It never creates, formats or unmounts a device, and never edits `/etc/fstab`. See [NVMe RAID0 and ext4](../operate/performance.md#nvme-raid0-and-ext4).

| Variable | Default | Purpose |
|---|---|---|
| `STORAGE_TUNE` | `true` | Set `false` to skip the block-layer and filesystem tuning. The array is still detected, because `PG_IO_COMBINE_LIMIT_KB` defaults from it. |
| `STORAGE_CHUNK_KB` / `STORAGE_DISKS` | `256` / `4` | The RAID0 chunk size and disk count to assume when the workspace is not on an md array. What the script detects wins. |
| `STORAGE_READAHEAD_KB` | four full stripes, 1024 to 16384 | Read-ahead on the array, in kB: 4096 on four disks with a 256k chunk. |
| `STORAGE_FS_TUNE` | `true` | Lets the script write the array's stride and stripe width into the ext4 superblock (`tune2fs -E`) and remount with `stripe=` when they don't match. `false` only prints the commands. |

### Tool I/O settings

| Variable | Default | Purpose |
|---|---|---|
| `TOOL_ENV_TUNE` | `true` | Writes `/etc/profile.d/99-abt-io-tuning.sh`, which login shells source: `OGR_PG_CURSOR_PAGE=10000`, `OGR_SQLITE_CACHE=1024`, `OGR_SQLITE_SYNCHRONOUS=OFF`, and `CPL_TMPDIR`/`SQLITE_TMPDIR` pointing at `ABT_TMP_DIR`. `init.sh` sources the file too, so a build it runs from cron or a systemd unit gets the settings; a stage run by hand outside a login shell has to source it itself. The file sets a variable only when it isn't already set, so your own export wins. A file written before the script did this assigns outright: re-run the script once to rewrite it. |
| `ABT_TMP_DIR` | `$ABT_WORKSPACE_DIR/tmp` | Where GDAL and SQLite put temp files, instead of `/tmp` on the root disk. |
| `IMPOSM_CACHE_CONFIG_FILE` | `/etc/abt/imposm-cache.json` | Written on a host of 128 GB or more and exported as `IMPOSM_CACHE_CONFIG`: larger LevelDB block caches and write buffers for imposm's node and way cache. Removed on a smaller host, where imposm keeps its defaults. |
| `ABT_PYTHON_JIT` | `false` | `true` exports `PYTHON_JIT=1`, CPython's experimental JIT. `abt-tools.py` spends its time waiting on subprocesses, so expect nothing measurable. |

`download -k planet` reads one variable of its own: `ABT_ARIA2_FILE_ALLOCATION`. See [`download`](../pipeline/download.md).

### Tool versions and build refs

| Variable | Default | Purpose |
|---|---|---|
| `UPGRADE_TOOLS` | `true` | Makes a re-run an upgrade: `apt-get upgrade`, and every tool the script builds or downloads moves to its newest release (or its pinned one). A stage that can ask what the newest release is compares it with what is installed and skips the work when they match; the AWS CLI and micromamba publish only a "latest" download, which is fetched and installed again. `false` leaves every installed tool and apt package at the version it has. Either way the PostGIS extension is brought level with its library. |
| `ABT_VERSIONS_DIR` | `/usr/local/share/abt/versions` | Where the script records what it built, to make that comparison: the commit for imposm and tippecanoe, the version for SQLite, a hash of the source for `abt-vundler` and for `abt-tilejoin`. |
| `IMPOSM_REF` / `TIPPECANOE_REF` | `master` / `main` | Git ref each tool is built from. |
| `FORCE_REBUILD_IMPOSM` / `FORCE_REBUILD_TIPPECANOE` | `false` | Rebuild even when the installed build is already at the ref's current commit. |
| `GO_VERSION` | `latest` | The Go toolchain imposm is built with: `latest`, or a version such as `1.27.5`. Downloaded from go.dev and checked against the SHA-256 its release list gives. Ubuntu's `golang-go` is too old for imposm's `master`. |
| `GO_INSTALL_DIR` | `/opt/abt` | The toolchain goes in `go/` under this directory, and is on `PATH` only for the imposm build. |
| `SQLITE_FROM_SOURCE` | `true` | Builds the newest SQLite release from sqlite.org, checked against its SHA3-256, and links tippecanoe and `tile-join` to it instead of Ubuntu's `libsqlite3`. Neither tool sets a cache size, so the build's compiled-in default is the only way to raise it from 2 MB. |
| `SQLITE_PREFIX` | `/opt/abt/sqlite` | Where that SQLite is installed. Nothing else on the host uses it. |
| `SQLITE_CACHE_KIB` | RAM/512, from `131072` (128 MiB) to `1048576` (1 GiB) | That build's default page cache per open database, in KiB. `tile-join` holds every layer's file open at once, about 62 of them, so together they can fill an eighth of RAM. |
| `RUSTUP_HOME` / `CARGO_HOME` | `/opt/rust/rustup` / `/opt/rust/cargo` | Shared (not per-user) Rust toolchain location, so the build works regardless of which user runs the script. |
| `FORCE_REBUILD_VUNDLER` | `false` | Rebuild `abt-vundler` (the Rust rewrite, see [vundler-rs](../reference/vundler-rs.md)) even if already built. |
| `FORCE_REBUILD_TILEJOIN` | `false` | Rebuild `abt-tilejoin` (see [tilejoin-rs](../reference/tilejoin-rs.md)) even if already built. Without it a re-run rebuilds when the crate's sources or its `.cargo/config.toml` have changed. |
| `DUCKDB_VERSION` | `latest` | duckdb CLI release to install: `latest`, or a tag such as `v1.5.6`. The script also pre-installs duckdb's `spatial` extension for `PIPELINE_USER`. |
| `PMTILES_VERSION` | `1.31.2` | `pmtiles` CLI (go-pmtiles) release to install. Pinned, because the [`pmtiles`](../pipeline/pmtiles.md) stage relies on how `pmtiles convert` behaves. A re-run replaces an installed `pmtiles` of another release. |
| `PMTILES_SHA256` | the 1.31.2 archive's, for this host's architecture | SHA-256 the downloaded archive must match. Set it when you change `PMTILES_VERSION`; another version without it is installed unverified, with a warning. |
| `FORCE_REINSTALL_AWSCLI` / `FORCE_REINSTALL_DUCKDB` / `FORCE_REINSTALL_PMTILES` | `false` | Reinstall even if the installed version is already the wanted one. |

!!! note "AWS CLI v2 and duckdb are for `init.sh`, not `abt-tools.py`"
    `init.sh` downloads the [contours](../walkthroughs/init-sh.md#contours) with the AWS CLI on every run that isn't given `--contours`, and `init.sh --overture` needs both (S3 access for Overture's own fetch). `abt-tools.py` itself needs neither: its [`publish`](../pipeline/publish.md) stage reaches S3 through boto3. See [Overture Buildings](../pipeline/overture.md).

### Conda/Python environment

| Variable | Default | Purpose |
|---|---|---|
| `MAMBA_ROOT_PREFIX` | `/opt/micromamba` | A single well-known, system-wide micromamba install location, regardless of which user runs the script or later activates the env. |
| `MICROMAMBA_BIN` | `$MAMBA_ROOT_PREFIX/bin/micromamba` | Where the `micromamba` binary itself is installed. |
| `CONDA_ENV_NAME` | `abtv2` | micromamba environment name. |

### Stage toggles

Set any of these to `false` to skip that stage entirely:

| Variable | Default |
|---|---|
| `INSTALL_POSTGRES` | `true` |
| `CONFIGURE_POSTGRES` | `true` |
| `INSTALL_IMPOSM` | `true` |
| `INSTALL_TIPPECANOE` | `true` |
| `INSTALL_VUNDLER` | `true` |
| `INSTALL_TILEJOIN` | `true` |
| `INSTALL_AWSCLI` | `true` |
| `INSTALL_DUCKDB` | `true` |
| `INSTALL_PMTILES` | `true` |
| `INSTALL_CONDA` | `true` |

The Rust toolchain is installed when either `INSTALL_VUNDLER` or `INSTALL_TILEJOIN` is `true`. `abt-tilejoin` is built although the pipeline doesn't use it by default, so that the host can take `--join-tool tilejoin-rs`.

For the exact reasoning behind any default, read the "Configuration" block at the top of `setup_ubuntu.sh` itself — every variable there has an inline comment explaining why its default is what it is.

## Where to go next

- [Ubuntu Setup](ubuntu.md) — the manual and automated provisioning steps these variables configure.
- [Performance & Sizing](../operate/performance.md) — what the Postgres sizing formulas give on three hosts, huge pages, and the RAID0 and ext4 tuning.
- [Schema Reference overview](../schema/index.md) — the full `--schema-dir` file-format documentation.
