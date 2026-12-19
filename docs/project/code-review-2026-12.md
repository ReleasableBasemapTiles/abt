# Code Review, December 2026

A review of the whole monorepo, finished on 2026-12-17, starting from commit `431f59e`. It asked three questions:

1. Where do the Python, the SQL and the shell scripts lose time, and what would get it back?
2. Is the documentation accurate, clear and easy to find your way around?
3. Would converting the Python to Rust make a build faster or easier to deploy?

This page answers the first two. The third has a page of its own, the [Rust Assessment](rust-assessment.md). Performance findings are numbered P11 to P35, continuing from P10 in the [November review](code-review-2026-11.md). Nothing the earlier reviews record is repeated here; [Known Issues](known-issues.md) lists what is still open from all four.

!!! note "This page is a record"
    It describes the code as it was on 2026-12-17. [Known Issues](known-issues.md) is the page that is kept current.

## Summary

- **Python is not where the time goes.** `abt-tools.py` starts imposm, `ogr2ogr`, tippecanoe, `tile-join`, `pmtiles` and SQL, then waits. Its own work adds up to minutes of a multi-day planet build. The review found three Python items, and only the carto budget (P20) could matter.
- **The SQL had four changes that can't alter a tile,** and all four are made: a helper function the planner couldn't inline (P11), expressions it evaluated two to seven times per row (P12), a script that waited for another only to borrow a function (P13), and two computed columns nothing read (P14). On a laptop P11 made a query shaped like `003_road.sql`'s 8.6 times faster.
- **The gains are minutes, not hours.** Scaled from those laptop measurements, the SQL fixes save tens of CPU-minutes on a planet build. The larger candidates need a build host to measure and are left as recommendations: the carto CPU budget (P20), `009`'s serial passthrough (P21) and PostgreSQL 18's data checksums (P30).
- **The shell was already well tuned.** Two fixes make a build behave the same however it's started (P15) and stop a rerun from repeating finished Overture work (P16). Two more are small (P17, P18).
- **No planet timings exist yet.** This is the third review to say so. `bundler` and `publish` now record `duration_s` (P19), so the next build's `summary.json` files rank every stage but `vundler`. Capture them before acting on any recommendation below.
- **The documentation had about 30 claims the code contradicts,** mostly counts that had drifted, plus a log path that was wrong on three pages and a `vundler` rerun behaviour that was the reverse of the code. All are corrected.
- **Finding a page was harder than reading it.** What was still open lived in five places, and the pages an operator needs mid-build sat under three tabs. Each tab now opens on an index page, there is an Operate tab, and [Known Issues](known-issues.md) is the one list of what's open.
- **Rust: don't convert the Python.** It would not make a build faster, because Python only waits, and the conda environment would stay, because it supplies GDAL and PROJ. Rust fits the data path, where `abt-vundler` already is. A throwaway prototype of the next candidate, a replacement for `tile-join`, merged a test set about ten times faster on a laptop's 16 cores and produced the same tiles. The [Rust Assessment](rust-assessment.md) has the numbers, and says what to measure before building it.

## Before the next build

1. **Re-run `setup_ubuntu.sh` before you rely on an override of a tool I/O setting.** `init.sh` now sources `/etc/profile.d/99-abt-io-tuning.sh` itself and prints the values in effect. The file an older `setup_ubuntu.sh` wrote assigns each variable outright, so sourcing it replaces a value you exported. The new file sets a variable only when it's unset. `ABT_IO_ENV_FILE=` (empty) makes `init.sh` source nothing.
2. **A rerun with `--overture` tiles only the projections whose file is missing.** Before, one missing `building_polygon_<srs>.mbtiles` re-tiled all of them. To rebuild a projection's buildings, delete its file.
3. **`fetch.sh` downloads the Overture parquet with `jobs` requests at once,** 12 under `init.sh`, where the AWS CLI's default is 10. Run alone it defaults to 128. See [Compute impact](#compute-impact) before you run it from a host behind a NAT gateway.
4. **Two columns are gone.** `export.road_line` has no `geom_len` and `water.water_surface` has no `area`. Neither was tiled or read by any script; a query of your own that names one will fail.
5. **`005b_water_line.sql` no longer waits for `005a_water_polygon.sql`.** `water.classify_water_type()` moved to `001_set_schema.sql`, and `execution_plan.yml` has 32 groups.
6. **The first Tests run after this merges rebuilds the cargo cache,** because the cache key now includes the compiler version.
7. **The docs build needs MkDocs 1.6,** and fails on a link to a heading that doesn't exist. The Docs workflow also runs on a pull request that edits `CLAUDE.md`. *Since:* the offline schema check that a docs page includes moved to `.claude/rules/schema.md`, and the workflow runs on that file instead.
8. **Merge with a merge commit, not a squash,** so each change keeps its own changelog line. [`CONTRIBUTING.md`](contributing.md#merge-with-a-merge-commit) now says so.

## Fixed

Each fix is one commit. None changes a tile.

### Performance

| ID | Where | Was | Now | Commit |
|---|---|---|---|---|
| P11 | `001_set_schema.sql` (`lifecycle_type`) | The function held two sub-SELECTs, so PostgreSQL couldn't inline it and ran it as a full function call: twice per row in `003`, `018` and `021`, once in `004`. A comment above it assumed it was inlined. | The sub-SELECTs are `CASE` chains in the same order. `EXPLAIN (VERBOSE)` shows the body inlined. A test fails if a per-row helper in `001` gains a sub-SELECT again. | `7062dad` |
| P12 | `009_land_cover.sql`, `005a_water_polygon.sql` | The planner pulled three subqueries up and copied their expressions to each place they were used. `export.landcover_polygon` ran `ST_Transform` three times and a geodesic `ST_Area` twice per row; `landcover.preprocessed` ran `ST_Transform` three times; the water export ran one geodesic area up to seven times. | Each subquery ends in `OFFSET 0`, the fence `005a` already used once, so each expression runs once per row. | `16a1b76` |
| P13 | `001`, `005a`, `005b`, `execution_plan.yml` | `005b` shared a group with `005a` only because `005a` created `water.classify_water_type()`, so it started after all of `005a`. | `001` creates the function, and `005b` is a group of its own. | `6d5e50e` |
| P14 | `003_road.sql`, `005a_water_polygon.sql` | `export.road_line.geom_len` cost an `ST_Transform` and an `ST_Length` per highway, and `water.water_surface.area` an `ST_Area` per polygon. Nothing read either. | Both columns are dropped. | `030b833` |
| P15 | `init.sh`, `setup_ubuntu.sh` | The GDAL, SQLite and imposm settings were in a profile script, so only a build started from a login shell got them. One started by cron, a systemd unit or `ssh host command` ran with imposm's and GDAL's defaults and said nothing. | `init.sh` sources the file when it can read it, and prints each setting's value. The file sets a variable only when it's unset. | `0159d67` |
| P16 | `init.sh` | A rerun skipped the Overture job only if every projection's file existed. After one projection failed, the others were tiled again. | It tiles the projections whose file is missing, and no others. | `d1201c9` |
| P17 | `scripts/overture/fetch.sh` | `aws s3 sync` ran at the CLI's default of 10 concurrent requests. `land_cover_extract.sh`, beside it, already raised that. | It uses the same temporary CLI config, with `max_concurrent_requests` set to `jobs`. | `020aa12`, `a905246` |
| P18 | `.github/workflows/tests.yml` | The cargo cache key held no compiler version, and the workflow installs floating `stable`. After a Rust release the cached `target` was stale, and an exact key hit is never saved again, so every run rebuilt every dependency. | The key includes `rustc`'s version. | `541036a` |
| P19 | `abt/cli_funcs/bundler.py`, `publish.py` | Neither recorded `duration_s`, so the bundler couldn't be ranked against the other stages. | Both record it for each task. | `0ad84e4` |

### Other fixes

| Where | Was | Now | Commit |
|---|---|---|---|
| `abt/utils/pg_config.py` | With `-p env` and a variable missing, the error named `HOST, PORT, …`, which are not the variables to set. | It names `PGHOST`, `PGPORT` and the rest. | `b9d8f11` |
| `carto_sql/003`, `006`, `023`, `025`, `026` | The `-- Sources:` headers disagreed with the tables the SQL reads, and [Database Schema](../schema/database.md) is generated from them (November's L19). | The headers are corrected, and a test in `tests/test_schema_guards.py` compares every header with its script. | `7014d47` |
| `setup_ubuntu.sh`, `carto_processing_model.py` | Three comments were stale: the repository was called private, the AWS CLI was said to serve the upload, and a docstring omitted `007` from the scripts that read `carto`'s settings. | Corrected. `ABT_REPO`'s default is unchanged: see [Report only](#report-only). | `63ba77a` |
| `scripts/overture/fetch.sh`, `land_cover_extract.sh` | The temporary CLI config holds only `[default]`, so with `AWS_PROFILE` naming a profile the CLI stopped before its first request. `land_cover_extract.sh` already did this; P17 brought it to `fetch.sh`, and the review of this branch caught it. | Both run the unsigned download with no profile. `fetch.sh` also accepts `0` jobs again. | `a905246` |

### Documentation

| Change | Commit |
|---|---|
| The merge rule is stated once, in `CONTRIBUTING.md`: a merge commit, never a squash | `f587662` |
| [Adding a Layer](../schema/adding-a-layer.md) is one checked procedure, with the field reference it and the Layer Registry used to point at each other for | `90fe331` |
| [Troubleshooting](../operate/troubleshooting.md) has a heading and an anchor per error message, in pipeline order, and opens with where to look first | `4486f1d` |
| [Overture](../pipeline/overture.md) documents the land cover extract and `fetch.sh`'s arguments | `8aba863` |
| `carto`'s phases are described once, on [Carto](../pipeline/carto.md) | `212b1dc` |
| [Ubuntu Setup](../install/ubuntu.md) leads with `setup_ubuntu.sh` and says what a re-run does | `5b3d8c4` |
| The walkthroughs say how to tell that each step worked | `7db55e8` |
| [Testing](testing.md) lists every test file and what fails each CI workflow | `a9273d8` |
| Log paths, rerun behaviour and counts are corrected against the code | `68f2a75` |
| The pages say that a tool I/O settings file from an older `setup_ubuntu.sh` overrides an exported value, and that `bundler` test-connects an explicit `-p` string | `6dbac38`, `9c97f6c` |
| Each tab opens on an index page, and there is an Operate tab | `c61368b` |

## Recommended, not implemented

Every gain is an *(estimate)*: nothing here was timed on a build host. "CPU budget" figures are for the 48 vCPU tier at the default `--carto-concurrency` of 8.

### Measure first

`carto` sends each script to Postgres as one multi-statement string, so `summary.json` holds a duration per script and nothing finer. Three things give more:

- **Per script:** the `carto_scripts` stage of `logs/<run_id>/summary.json`, which every run writes.
- **Per statement (P35):** run one script with `psql -f` and `\timing`, or load `auto_explain` with `log_min_duration_statement`. The `RAISE NOTICE 'z% dissolve start'` lines in `009` are never logged today.
- **Idle workers:** sample `pg_stat_activity` for the count of active `lc_w*` and `w*_w*` `dblink` sessions during `009` and `005a`.

### `carto`

| ID | Where | Finding | Recommendation | How to check |
|---|---|---|---|---|
| P20 | `abt/carto_processing_model.py:57-66`; `execution_plan.yml` (`weights:`) | The CPU budget slows only the scripts that read it. `003`, `005a`, `007`, `009` and `022` set `max_parallel_workers_per_gather` to their share, which is 2; every other script runs at the server's default of 8. `009` and `005a` get 8 dissolve shards each of a possible 16, while six groups that can't use shards are given 4 each. | Raise both weights to 6, which gives `009` and `005a` 14 shards each, and give the leader session `share - 1` parallel workers in place of `share // 4`. Each `009` worker may use 2 GB of `work_mem` and 16 GB of `maintenance_work_mem`, so check memory before raising the shard count on a host under 384 GB. | The durations of `009` and `005a` in `carto_scripts` before and after. Expect up to 1.75 times on their fan-out phases. |
| P21 | `009_land_cover.sql:381-404` | At each level the rows that aren't dissolved go through one `INSERT` on one connection, into a logged table. At z10 to z13 that is most of the layer, and it probably outlasts the shard workers, which then sit idle. | Give each worker a slice of the passthrough, by block range (`ctid`), as a second statement in its query. | Time the `lc_ctl` insert against the last `lc_w*` worker to finish. |
| P22 | `setup_ubuntu.sh` (the `ALTER SYSTEM` block) | Nothing sets `default_toast_compression`, so every geometry over about 2 kB is run through `pglz`, which rarely reaches its 25% threshold on coordinate data and discards the result. | `ALTER SYSTEM SET default_toast_compression = 'lz4'`, beside the `wal_compression` setting, where the script already checks that the server has lz4. | After a run: `SELECT pg_column_compression(geometry), count(*) FROM export.landcover_polygon WHERE pg_column_size(geometry) > 2000 GROUP BY 1`. Mostly `NULL` means the passes were wasted. |
| P23 | `009:146-150`, `005a:178-181`, `007:75-78`, `008:55-56`, `:94-95`, `005b:55-56`; every `export.*` index | At least 15 indexes on intermediate tables are read by no query, among them a GiST over all of `landcover.preprocessed`. The scripts build 192 indexes on export views, 64 of them GiST. `export` reads every view by sequential scan, and of the 137 that `010` to `035` build, `carto` reads two (`022_dam.sql`'s own). This extends September's item 9. | Drop them. `099_update_geometry.sql` rebuilds a missing GiST on every export view, serially and after the long poles, so change `099` in the same commit. | `pg_stat_user_indexes.idx_scan = 0` after a full run, export included. |
| P24 | `005a:124`, `:247`, `:534`, `:610`, `:772`, `:864`; `009:375` | Work is split by a hash of the row, so a fan-out ends when its slowest shard does, and each worker scans the whole source to find its rows (November's P3). | A jobs table, largest first, that workers claim from with `FOR UPDATE SKIP LOCKED`. | The idle-worker sample above gives the size of the tail. |
| P25 | `017_utility_point.sql:16-25`, `:65-73` | Each wind turbine is tested against Natural Earth's land, which is loaded as a few multipolygons that each span the globe, so the bounding-box test filters nothing. | Subdivide the land once into an indexed table (`ST_Subdivide`) and test against that. A point on a coastline could change sides, so compare `shore` before and after. | `EXPLAIN ANALYZE` of the script's first CTE. |
| P26 | `026_places.sql:55-65`, `:179-187` | The script builds an expression index on `lower(full_nm_nd)` and never runs `ANALYZE`, so the planner has no statistics for it. Two of its four indexes duplicate ones that already exist. | Drop the two duplicates and `ANALYZE` the table after the others. | `EXPLAIN` of the first `UNION` branch: look for a `BitmapOr` on `idx_geonames_pp_name`. |
| P27 | `035_bathymetry.sql:126-230` | The z1 to z4 generalization, added on 2026-12-15, dumps and measures every polygon once per level, and subtracts at full resolution, all on one core. | Dump and measure once, then join the levels. The input is a fixed Natural Earth release, so the result could also be built once and shipped as a file. | The script's `duration_s`. |
| P28 | `022_dam.sql:96-118`, `:187-213` | Both highway probes are `LATERAL … LIMIT 1` subqueries, which can't run in parallel workers, so the script's 10 workers and 16 GB of `maintenance_work_mem` buy nothing. The 20 m geography buffer is recomputed for each candidate highway. | `OFFSET 0` on the corridor subquery, and a set-based join in place of the lateral. | `EXPLAIN (VERBOSE)`: look for `st_buffer` in the lateral's filter and for `Gather` nodes. |
| P29 | `027_admin.sql:556-694`; `024_cemetery.sql:26-77`; `009a_land_cover_small.sql:92-126`; `005a:239-241`; `005b` | Smaller repeats. `027` reruns a per-country test for every admin row. `024` probes the same index twice and transforms each part three times. `009a` redoes its ring work for each of four levels. `005a` takes the intermittent-water area three times. `water.classify_water_type()` is PL/pgSQL, called for each waterway. | Compute each once: a materialized CTE in `027`, `0 AS contained` in `024`, a rings table in `009a`, and an SQL function the planner can inline in place of the PL/pgSQL one. | Each script's `duration_s`. Tens of seconds each. |

### Host and orchestration

| ID | Where | Finding | Recommendation | How to check |
|---|---|---|---|---|
| P30 | `setup_ubuntu.sh:1815` (`initdb`) | PostgreSQL 18 turns data checksums on by default. With them on, the first change to a page after a checkpoint writes the whole page to the WAL, hint bits included, which undoes part of what `wal_level=minimal` saves. | An opt-in `PG_DATA_CHECKSUMS=false` that passes `--no-data-checksums` for a new cluster. It gives up detection of silent corruption on a cluster that a re-import can rebuild, so it is a decision. | `SHOW data_checksums;` on the build host. A cluster made before PostgreSQL 18 already has them off. Then compare WAL volume (`pg_stat_wal`) across an import. |
| P31 | `init.sh` (the Overture job) | The background Overture job, 12 DuckDB processes and then three all-core tippecanoe runs, competes at equal priority with an import it has a day of slack against. | Start it under `nice -n 19` when the build starts from `download`. Not under `--from export`, where Overture is the long pole. | The `import` stage's `duration_s` with and without. |
| P32 | `setup_ubuntu.sh:434` (`PG_CRASH_UNSAFE`) | It defaults to `false`, so every new relation over 2 MB is fsynced at commit, on a workspace that is RAID0 and rebuilt from scratch anyway. | A decision. `true` turns `fsync` and `full_page_writes` off: after a power cut the cluster must be re-created and re-imported. | A few percent of `import` and `carto`. |
| P33 | `setup_ubuntu.sh:920`; `init.sh` (step 5) | SQLite's page cache is sized so that one `tile-join` can fill an eighth of RAM. `init.sh` runs three at once, so together they can ask for three eighths, under the strict overcommit limit (`vm.overcommit_memory=2`) that Postgres's allocations also count against. | Divide the cache by the number of projections, or correct the comment. This is about a failed allocation, not speed. | Peak `Committed_AS` in `/proc/meminfo` during step 5. |
| P34 | `abt/publish.py:601-614` | `publish --execute` uploads and copies one file at a time, 10 parts in flight, for a release of hundreds of GB. | Two or three files at once within each phase. Keep the phase order: copies verified before deletes, the manifest last. | `publish`'s `duration_s`, which P19 now records. |
| P35 | `abt/utils/pg_config.py` (`execute_sql`) | A script is one `execute`, so nothing records a statement's time and `pg_stat_activity` shows the whole script. | A `carto --timing` mode that splits on statement boundaries, or an `auto_explain` setting the docs name. | — |

### Not performance

- **`vundler` writes no `summary.json`,** so its time and outcome are in no run record. It is the only stage besides `debug_aux_import` without one.
- **`export` prints `--- Export complete ---` when layers failed.** The line that follows says so and the exit code is 1, but the first line reads as success.
- **A failed `carto` group doesn't stop the others.** They run to the end, and then the run fails without the suffix. November's O9 (`carto --only`, `--from`) would let the rerun skip what passed.

## Earlier findings

[Known Issues](known-issues.md) has the status of every open item from the three earlier reviews. What changed in this one:

- **Closed:** L19 (the `-- Sources:` headers), and the `geom_len` part of September's item 8.
- **Decided:** the merge policy that September and November both raised.
- **Partly done:** O8. Adding a layer is now one procedure with a verify step. There is still no scaffold script, no `validate-schema` command, and a layer's theme still lives in the docs build code.
- **Still open, and where the hours are:** September's items 1 (trim the building import), 3 (export once for all projections), 5 with November's P1 (tippecanoe's thread count) and 6 (split the longest layers). None can be done safely without timings.
- **Partly stale:** September's item 2. `034_barrier.sql` now reads the two barrier tables, so eight imposm tables and four aux tables are unread, not ten and five.

## Report only

These need a decision, or change what a tile holds.

- **`inland_water_intermittent_polygon` filters on an attribute it doesn't export.** `rbt-schema/export/inland_water_intermittent_polygon.json` has `"attributes": []`, and its tippecanoe filter tests `z_level`. The export query therefore selects only the geometry, and the z5, z6 and z7 arms of the filter can never match: the layer is empty below z8. Listing `z_level` under `attributes` fixes it and changes the tiles at z5 to z7.
- **`ABT_REPO` still defaults to an SSH alias.** `setup_ubuntu.sh` clones `git@abt:ReleasableBasemapTiles/abt.git` when it isn't run from a checkout, and a host without that alias in its SSH config can't. The repository is public, so the HTTPS URL would work everywhere. Changing the default changes how an existing deploy-key host clones.
- **P30 and P32** above trade safety for speed and are the operator's call.
- **Unchanged from earlier reviews:** R5 and R7 to R10, the SQL that changes output in September's list, L6 and L13.

## Verification

**Ran**

- Both pytest suites on Python 3.15: 571 passed and 1 skipped in `abtv2-tools/`, 240 passed at the root. Each new test was seen to fail before its change and pass after.
- `shellcheck` on `init.sh`, `setup_ubuntu.sh` and `subtree-sync.sh`, and `bash init.sh --help`.
- `mkdocs build --strict`, with link-anchor validation on, then `git diff --exit-code -- docs/`.
- A second review of the whole branch, by a reviewer with no part in the work. It found the `AWS_PROFILE` failure that P17 had introduced (fixed in `a905246`), line references on this page that the branch's own SQL edits had moved, and three claims on other pages. All are corrected.
- The Rust prototype against `tile-join`, on a laptop: see the [Rust Assessment](rust-assessment.md#the-prototype).
- The SQL changes, on a scratch PostgreSQL 18.7 with PostGIS 3.7.0 on a laptop, against generated rows shaped like the OSM tables:

| Fix | Check | Result |
|---|---|---|
| P11 | Old and new `lifecycle_type()` over 470,454 generated tag combinations that reach every state | No row differs. `EXPLAIN (VERBOSE)` shows a function call before and the inlined `CASE` after. A query shaped like `003`'s took 1.32 s before and 0.154 s after |
| P12 | Old and new statements over the same rows, counting calls with `track_functions` | Identical rows. `ST_Transform` calls fell from 89,794 to 40,000 for the land-cover export and from 71,539 to 39,143 for `preprocessed` |
| P13 | `005b` run after `001` alone | `export.water_line` identical, 24,578 rows |
| P14 | All of `003`, and `005a`'s `water_surface` section, old and new | Identical rows in every column that was kept |

**Did not run**

- **Any stage on real data.** No timing here comes from a build. The laptop figures show that a change works and roughly how much it saves per row.
- **The SQL against a planet database.**
- **`init.sh` and `setup_ubuntu.sh` end to end.** `init.sh` ran against stub tools in the test harness, and `setup_ubuntu.sh`'s functions were tested out of the script.
- **The cargo cache change.** Its first CI run will show it.
- **`fetch.sh` against S3.** The test checks the configuration it writes.

## Compute impact

- **Environment:** none. The review launched no workload and created no capacity. The scratch Postgres and the Rust prototype ran on a laptop.
- **P17 changes request concurrency, not bytes.** `fetch.sh` downloads the same Overture parquet, from Overture's public bucket in `us-west-2`, with more requests in flight. It is a bulk download from outside the build's region: run it from a host with direct internet egress, because through a NAT gateway every gigabyte is charged for processing.
- **P16 removes repeated work:** a rerun no longer re-tiles finished projections.
- **P20, P30 and P32, if adopted,** change the build host's configuration. They need no new capacity.
