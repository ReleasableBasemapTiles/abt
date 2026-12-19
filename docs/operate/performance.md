# Performance & Sizing

This page covers how much hardware you need, how `setup_ubuntu.sh` sizes Postgres, the kernel and the storage stack for it, how the pipeline tunes itself to it, and how `carto`'s aggressive session-level Postgres tuning interacts with the rest of the box. To see where a build of your own spent its time, read the `duration_s` values in each run's [`summary.json`](working-directory.md#summaryjson); for a build that ran out of memory or disk, see [Troubleshooting](troubleshooting.md#memory-and-disk).

## Two documented hardware tiers

| Tier | vCPUs | RAM | Disk | Use case |
|---|---|---|---|---|
| **Planet** | 48 | 384 GB | 2+ TB NVMe | Full-planet builds — see the [Planet walkthrough](../walkthroughs/planet.md). This is the tier `abt-tools.py`'s auto-scaled `-n/--num-workers`/`--carto-concurrency` defaults are aimed at. 32+ vCPUs / 128+ GB RAM is a workable floor, but expect the `import` step alone to take 24+ hours even on hardware this size — the planet PBF alone is 80+ GB, before Postgres or tile output. |
| **Small extract** | 8 | 32 GB | 100 GB SSD | Single-country/small-region test builds — see the [Norway walkthrough](../walkthroughs/norway.md). Fast iteration on schema/SQL changes without planet-scale time or disk cost. |

A host between or beyond the two is sized the same way. The examples below add a 64 vCPU / 512 GB host with four NVMe drives in RAID0.

## How `setup_ubuntu.sh` sizes Postgres

`PG_TIER=auto` (the default) computes each setting from the host's own cores and RAM. Postgres itself should still get a much smaller share of RAM than the host has, since the `carto_sql` scripts' own per-session `work_mem`/`maintenance_work_mem` overrides (see [Why `carto` is expensive](#why-carto-is-expensive-even-for-a-small-extract)) are additive per concurrent `dblink` worker rather than shared, and what Postgres doesn't take is page cache for imposm, tippecanoe and its own reads.

| Setting | Formula | 8 vCPU / 32 GB | 48 vCPU / 384 GB | 64 vCPU / 512 GB |
|---|---|---|---|---|
| `shared_buffers` | RAM/4, at most 128 GB | 8GB | 96GB | 128GB |
| `effective_cache_size` | RAM/2 at 128 GB or more, else 3/4 of RAM | 24GB | 192GB | 256GB |
| `maintenance_work_mem` | RAM/48, 2 to 16 GB | 2GB | 8GB | 10GB |
| `work_mem` | RAM / (4 × `max_connections`), 16 to 256 MB | 20MB | 245MB | 256MB |
| `autovacuum_work_mem` | fixed | 1GB | 1GB | 1GB |
| `max_worker_processes` | cores − 4, at least 10 | 10 | 44 | 60 |
| `max_parallel_workers` | cores − 8, at least 10 | 10 | 40 | 56 |
| `max_parallel_workers_per_gather` | cores/2, 2 to 8 | 4 | 8 | 8 |
| `max_parallel_maintenance_workers` | cores/4, 2 to 8 | 2 | 8 | 8 |
| `max_wal_size` | RAM/6, 8 to 128 GB | 8GB | 64GB | 85GB |
| `min_wal_size` | a quarter of `max_wal_size` | 2GB | 16GB | 21GB |
| I/O workers (`io_max_workers`; `io_workers` on PostgreSQL 18) | cores/4, 4 to 32 | 4 | 12 | 16 |

Every host also gets `max_connections = 400`, `max_files_per_process = 4096`, `random_page_cost = 1.1` and the [bulk-load profile](#bulk-load-profile) below.

The columns use each host's nominal RAM. `auto` reads `MemTotal`, which is a few percent less, so the sizes that are a share of RAM come out a little lower: a 64 vCPU host that reports 503 GiB gets `shared_buffers = 128872MB`, `effective_cache_size = 257745MB`, `max_wal_size = 83GB`, `min_wal_size = 20GB` and the same worker counts.

`PG_TIER=planet` and `PG_TIER=small` apply the 48 vCPU / 384 GB and 8 vCPU / 32 GB columns on any host, with the RAM capped to what the host has. Override any single value with its `PG_*` variable:

```bash
export PG_SHARED_BUFFERS=64GB              # instead of a quarter of RAM
export PG_MAX_CONNECTIONS=400              # covers concurrent carto groups' dblink fan-out + import/export worker pools
./setup_ubuntu.sh
```

`PG_MAX_CONNECTIONS` matters more at this scale than for a small extract: running `carto` with `--carto-concurrency` greater than 1 means several script groups hold their own connection simultaneously, and the water/land-cover scripts each additionally fan out up to 16 `dblink` worker connections from within whichever group is running them.

On the smaller 8 vCPU / 32 GB single-extract tier, `carto` runs its scripts one at a time, so each dissolve gets all 16 `dblink` workers. Every `005a` worker sets `work_mem = 1GB`, and every `009` worker `work_mem = 2GB` and `maintenance_work_mem = 16GB`, inside the SQL itself rather than from `postgresql.conf`. Those are ceilings for each sort or hash, not allocations: a dissolve only gets near them on large inputs, which is why the [Norway walkthrough](../walkthroughs/norway.md) clips its aux data with `import -c`. See [Configuration](../install/configuration.md#setup_ubuntush-environment-variables) for the full `PG_*` environment-variable reference.

## Huge pages

With `shared_buffers` mapped in ordinary 4 kB pages, 128 GB is about 33 million page-table entries, and every backend that touches the buffers builds its own copy of them. In 2 MB huge pages it's about 65 thousand. `setup_ubuntu.sh` sets `huge_pages` to `PG_HUGE_PAGES` (default `try`) and, when `shared_buffers` is 32 GB or more, reserves the pages after it has written the other settings:

1. It stops Postgres and asks it for the exact count, with `postgres -D "$PG_DATA_DIR" -C shared_memory_size_in_huge_pages`.
2. It writes `vm.nr_hugepages` to `/etc/sysctl.d/99-abt-hugepages.conf` and applies it.
3. If the kernel reserves fewer pages than that, it compacts memory and asks once more. A host that has been up a while may not have enough contiguous free memory.

If the reservation is still short, `try` releases it, because Postgres can't use part of one, and starts Postgres on ordinary pages. The script's closing summary then says to reboot: the sysctl file reserves the pages at boot, before memory fragments. `PG_HUGE_PAGES=on` stops the script instead, and leaves Postgres stopped. Check what a running server got (PostgreSQL 17 or later) with:

```bash
PGPASSWORD=rbt psql -h 127.0.0.1 -U rbt -d rbt -c 'SHOW huge_pages_status'
```

Reserved huge pages are taken out of the memory everything else can use, whether Postgres is running or not. `PG_HUGE_PAGES=off` on a rerun releases them.

## NVMe RAID0 and ext4

The planet host's workspace (`/rbt`) is four NVMe drives in an md RAID0 array with a 256k chunk, formatted ext4. A full stripe is 4 × 256 kB = 1 MiB. `setup_ubuntu.sh` reads the level, chunk size and disk count of the array under `ABT_WORKSPACE_DIR` from sysfs and tunes for what it finds, so another geometry needs no configuration.

The script never creates or formats a device. To build the array it expects, on four empty drives:

!!! danger "These commands erase the drives they name"
    Check the device names with `lsblk` first.

```bash
sudo mdadm --create /dev/md0 --level=0 --raid-devices=4 --chunk=256K \
    /dev/nvme1n1 /dev/nvme2n1 /dev/nvme3n1 /dev/nvme4n1
sudo mkfs.ext4 -m 0 -T largefile \
    -E stride=64,stripe_width=256,lazy_itable_init=0,lazy_journal_init=0 /dev/md0
sudo mkdir -p /rbt
sudo mount -o noatime /dev/md0 /rbt
sudo mdadm --detail --scan | sudo tee -a /etc/mdadm/mdadm.conf
sudo update-initramfs -u
```

- `stride=64` is one chunk in 4 kB filesystem blocks, and `stripe_width=256` is one full stripe. ext4's allocator rounds large allocations to the stripe width, so a 1 MiB write is one write to each drive.
- `-m 0` reserves no blocks for root. The default keeps 5% of the array back.
- `-T largefile` makes one inode per MiB instead of one per 16 kB. The workspace holds few, large files.
- `lazy_itable_init=0,lazy_journal_init=0` writes the inode tables and the journal now, not in the background during the first build.

Mount it from `/etc/fstab` with `noatime,nofail`, by UUID (`sudo blkid /dev/md0`). `nofail` lets the host boot when the array doesn't assemble. RAID0 has no redundancy: one failed drive loses the workspace, which a rerun of the pipeline rebuilds.

On every run, for an md RAID0 array under the workspace, the script sets:

| Where | Setting | Why |
|---|---|---|
| The array | `read_ahead_kb` to four full stripes (4096 here; `STORAGE_READAHEAD_KB`) | A sequential read keeps every drive busy. |
| Each member drive | `scheduler=none`, `rq_affinity=2`, `add_random=0`, `wbt_lat_usec=0` | NVMe has a queue per CPU and nothing to reorder. Writeback throttling holds back the bulk writes a build is made of. |
| ext4 superblock | `stride` and `stripe_width`, with `tune2fs -E`, when they don't match the array; then a remount with `stripe=` | A filesystem made without the geometry allocates across stripe boundaries. `STORAGE_FS_TUNE=false` prints the commands instead. |
| `fstrim.timer` | enabled, when the array's filesystem is ext4 | One weekly TRIM pass, instead of the `discard` mount option's TRIM with every delete. |
| Postgres | `io_combine_limit` of one chunk (`PG_IO_COMBINE_LIMIT_KB`) | A combined read lands on one drive. |

The block-layer settings are written to sysfs for the running system and to `/etc/udev/rules.d/99-abt-storage.rules` for the next boot. The member rules match by the RAID signature on the disk, which is the same at every RAID level: they apply to any whole SSD in any md array on the host, and leave hard disks alone. For members that are partitions, rerun the script after a reboot. The script reports, but doesn't change, a mount without `noatime`, a mount with `discard`, and reserved blocks of 1% or more. It prints the `tune2fs -m 0` command for the last.

On a filesystem other than ext4, or an md array that isn't RAID0, the script leaves the filesystem alone and says so. It writes the udev rules either way. `STORAGE_TUNE=false` skips the block-layer and filesystem rows; the Postgres row still applies, because the array is detected either way.

The database is most of a build's I/O, so its cluster goes on the array too: on every host, array or not, the script keeps it under the workspace, at `$ABT_WORKSPACE_DIR/pgdata/<major>`. A cluster it finds anywhere else is deleted and replaced by an empty one there; see [`PG_DATA_DIR`](../install/configuration.md#postgresql-role-database).

## Tool I/O settings

`setup_ubuntu.sh` writes `/etc/profile.d/99-abt-io-tuning.sh` (`TOOL_ENV_TUNE=false` skips it). Two things read it:

- Every login shell sources it.
- [`init.sh`](../walkthroughs/init-sh.md) sources it itself when the file is readable, and prints the values in effect as it starts. A build started from cron or a systemd unit therefore gets the settings too.

A stage run by hand outside a login shell still has to source the file. The file sets only the variables that aren't already set, so a value you export yourself wins. A file written by a `setup_ubuntu.sh` from before this behaviour assigns each variable outright and replaces your value; re-run `setup_ubuntu.sh` once to rewrite it.

| Tool | Setting | Why |
|---|---|---|
| `ogr2ogr` (export) | `OGR_PG_CURSOR_PAGE=10000` | GDAL reads Postgres through a cursor, 500 rows per fetch by default. |
| GDAL's SQLite and GeoPackage drivers | `OGR_SQLITE_CACHE=1024`, `OGR_SQLITE_SYNCHRONOUS=OFF` | A 1 GB page cache, and no `fsync` per transaction, for intermediate files a rerun rebuilds. |
| GDAL, SQLite | `CPL_TMPDIR` and `SQLITE_TMPDIR` set to `$ABT_WORKSPACE_DIR/tmp` | Temp files go to the array. Unset, GDAL's go to `TMPDIR` or else the directory it was started in, and SQLite's to `/var/tmp` on the root disk. |
| imposm | `IMPOSM_CACHE_CONFIG=/etc/abt/imposm-cache.json`, on a host of 128 GB or more | Larger LevelDB block caches and write buffers for the node and way cache. |
| tippecanoe, `tile-join` | Linked to a SQLite built with a default page cache of RAM/512, from 128 MiB to 1 GiB, and 4 sort threads (`SQLITE_FROM_SOURCE`) | Neither tool sets a cache size, and SQLite's built-in default is 2 MB. The cache is per open file, and `tile-join` opens every layer's at once. |
| `aria2c` (`download -k planet`) | `--file-allocation=falloc --disk-cache=64M`, passed by `download` itself | Reserves the 80+ GB file at once, without writing it out as zeros first, and writes in larger batches. |
| duckdb (Overture) | The `spatial` extension is installed ahead of time | The parallel `shard.sh` workers don't each download it. `shard.sh` already sets its own threads, memory limit and temp directory. |

None of these has been timed on a planet build yet. Each is a setting the tool documents, chosen for large sequential I/O, and each has a switch in [Configuration](../install/configuration.md#setup_ubuntush-environment-variables) to turn it off.

## Bulk-load profile

Every stage bulk-loads: imposm and ogr2ogr `COPY` data in, and `carto` builds each `export.*` table with `CREATE TABLE`/`CREATE MATERIALIZED VIEW ... AS` plus its indexes. Postgres's defaults are sized for many small transactions, so `setup_ubuntu.sh` sets, on every host:

```conf
max_wal_size = 64GB            # RAM/6: see the sizing table above
min_wal_size = 16GB            # a quarter of max_wal_size
checkpoint_timeout = 30min
wal_compression = lz4          # pglz on a build without lz4
wal_buffers = 64MB
effective_io_concurrency = 200
maintenance_io_concurrency = 200
jit = off
```

With `PG_BULK_LOAD=true` (the default) it also sets:

```conf
wal_level = minimal
max_wal_senders = 0
synchronous_commit = off
```

Under `wal_level = minimal`, a table created in the same transaction that fills it writes no WAL for the data: on PostgreSQL 18, a 173 MB `CREATE TABLE ... AS` plus its index wrote 69 kB of WAL, against 206 MB at the default `wal_level = replica`. Every `export.*` materialized view `carto` builds, and its indexes, is created that way; the rows the water and land-cover `dblink` workers insert into their intermediate tables are still logged.

!!! warning "`PG_BULK_LOAD=true` rules out replication and WAL archiving"
    `wal_level = minimal` means no streaming replicas, no WAL archiving and no
    replication slots. Postgres refuses to start with `archive_mode` on or a
    replication slot present, so `setup_ubuntu.sh` checks for both first and
    stops if it finds either. `synchronous_commit = off` can lose the last
    moments of commits in a crash, never corrupt data; a pipeline rerun redoes
    them anyway. On a host that replicates or archives, run with
    `PG_BULK_LOAD=false`: the three settings above then go back to Postgres's
    defaults.

`PG_CRASH_UNSAFE=true` goes one step further and turns `fsync` and `full_page_writes` off. It's off by default: after an OS crash or a power cut the cluster may be corrupt with no way to tell, and the only safe recovery is `initdb` and a fresh `import`.

On PostgreSQL 18 and later the script also sets `io_method` (`PG_IO_METHOD`, default `worker`), the size of the I/O worker pool, and `io_combine_limit`. PostgreSQL 17 gets `io_combine_limit` alone, at no more than that version's 256 kB. The sizing table and [NVMe RAID0 and ext4](#nvme-raid0-and-ext4) above give the values.

## Auto-scaling on large single-host tiers

On a big single box, both the CLI and `carto_sql` itself scale up automatically rather than needing to be babysat per invocation. `-n/--num-workers` and `--carto-concurrency` both derive from `os.cpu_count()`, with a per-command divisor and floor:

| Command | Default formula | Floor |
|---|---|---|
| `download` (`-n`) | `cpu_count // 4` | 4 |
| `import` (`-n`) | `cpu_count // 2` | 4 |
| `export` (`-n`) | `cpu_count // 3` | 4 |
| `carto` (`-n/--carto-concurrency`) | `cpu_count // 6` | 1 |
| `vundler` (`-n`) | `cpu_count // 1` (one worker per core) | 4 |

Each divisor leaves more headroom for tasks that already spawn their own multi-threaded subprocess per worker (e.g. `tippecanoe` in `export`). All of these remain fully overridable via their `-n` flag; the auto-scaled value is only the default. On the documented 48 vCPU planet tier, `--carto-concurrency` computes to 8, and on a 64 vCPU host to 10; on the 8 vCPU small-extract tier, it computes to 1 (fully sequential, matching pre-concurrency behavior).

## Why `carto` is expensive even for a small extract

The `carto_sql` scripts set aggressive session tuning of their own, most visibly the water/land-cover dissolve scripts (`005a_water_polygon.sql`, `009_land_cover.sql`; `003_road.sql` and `022_dam.sql` set the same `work_mem`/`maintenance_work_mem`):

```sql
SET work_mem = '2GB';
SET maintenance_work_mem = '16GB';
SELECT set_config('max_parallel_workers_per_gather',
                   COALESCE(current_setting('abt.parallel_workers_per_gather', true), '10'),
                   false);
SET parallel_setup_cost = 100;
SET parallel_tuple_cost = 0.01;
SET jit = off;
SET synchronous_commit = off;
```

These scripts also open up to **16 parallel `dblink` worker connections** (`abt.dissolve_shards`) to dissolve water and land-cover polygons. The land-cover dissolve reads only `osm.osm_landcover_polygon`, so it shrinks with the extract. The water script also dissolves the global `aux_data.osm_ocean` polygons, the same size for every extract unless `import --clip-aux` (`-c`) clipped them to its bounding box.

`carto` scales `max_parallel_workers_per_gather` and the dissolve's shard count down automatically (via the `abt.parallel_workers_per_gather`/`abt.dissolve_shards` custom GUCs referenced above) when several concurrent script groups share the box — see [Carto concurrency and its GUCs](#carto-concurrency-and-its-gucs) below.

## Carto concurrency and its GUCs

When `carto_sql/execution_plan.yml` is present and `--carto-concurrency` is greater than 1, `carto` runs independent groups of scripts at once, between a sequential prefix and suffix. [Carto](../pipeline/carto.md#phases) describes the phases, and [Carto SQL](../schema/carto-sql.md) how `execution_plan.yml` groups the scripts.

Because several groups share the box at once, `carto` scales down two custom Postgres GUCs for the duration of the groups phase, rather than leaving every group free to claim the same fixed dissolve/parallel-worker counts:

- `abt.dissolve_shards` — the number of `dblink` worker connections a water/land-cover-style dissolve opens (read via `COALESCE(current_setting('abt.dissolve_shards', true)::int, 16)`, falling back to the historical hardcoded `16` if unset).
- `abt.parallel_workers_per_gather` — native Postgres parallel workers per query (same `COALESCE` fallback pattern, historically `10`).

`carto` sizes both for each group like this:

1. The core budget is `max(cpu_count - 4, cpu_count // 2)`.
2. The groups that start together, which are the first `--carto-concurrency` groups in the plan, split the budget in proportion to their `weights:` in `execution_plan.yml`. A weight defaults to 1, and a group's weight is its heaviest script's. A group that starts later gets the share its weight would have had among them.
3. `abt.dissolve_shards` is the group's share, rounded down, and never below 2 or above 16.
4. `abt.parallel_workers_per_gather` is a quarter of the share, never below 2 or above 10.

The upper limits are the scripts' own sequential defaults. Today `009_land_cover.sql` and `005a_water_polygon.sql` are weighted 2. On the 48 vCPU tier at the default concurrency of 8, the budget is 44 cores and the eight groups that start together weigh 10 in all:

| Group | Share of the budget | `abt.dissolve_shards` | `abt.parallel_workers_per_gather` |
|---|---|---|---|
| `009_land_cover.sql` or `005a_water_polygon.sql` (weight 2) | 44 × 2 / 10 | 8 | 2 |
| Any other group (weight 1) | 44 × 1 / 10 | 4 | 2 |
| Every group, if the plan had no weights | 44 / 8 | 5 | 2 |

This is a starting heuristic, not a precisely-derived optimum. If a run under- or over-subscribes the host, tune the weights, `--carto-concurrency` and the host's own `postgresql.conf`. Each run's `summary.json` records every script's duration in its `carto_scripts` stage, which shows where the long poles are. A script that reads neither GUC is unaffected.

## Where to go next

- [Ubuntu Setup](../install/ubuntu.md) — installing and tuning Postgres itself.
- [Configuration](../install/configuration.md) — the full `setup_ubuntu.sh` environment-variable reference, including every `PG_*`, `STORAGE_*` and tool variable.
- [Carto SQL](../schema/carto-sql.md) — `execution_plan.yml`'s format and how scripts are grouped.
- [Planet walkthrough](../walkthroughs/planet.md) and [Norway walkthrough](../walkthroughs/norway.md) — the two worked examples matching these tiers.
