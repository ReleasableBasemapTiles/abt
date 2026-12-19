# Troubleshooting

Start with the run's `summary.json`, which names each failed task and its error, then look the message up in the [symptom index](#symptom-index). After the index, the sections follow the pipeline, then `init.sh` and `setup_ubuntu.sh`. Problems that can hit any stage (Postgres connections, memory, disk) come last.

## Start here

1. **Read the summary.** Every command except `vundler` and `debug_aux_import` ends by writing `<working_dir>/logs/<run_id>/summary.json` and printing `Run summary: <path>`. (`publish --preflight` reads no build, so it writes none.) Each task has a `status`, and a failed one has an `error`. A step recorded as `not attempted (<stage> failed)` never ran: the error to read is the earlier step's.
2. **Open the task's log.** The table below says where each command puts its tools' output. `<run_id>` is the time the command started, so each command of a build has its own folder (see [Working Directory](working-directory.md#logs)).
3. **Fix the cause and rerun the command.** `download` and `export` skip what they finished. `carto` always starts again from its first script.

| Command | Logs are in | Files |
|---|---|---|
| `download` | `logs/<run_id>/download/` | `<file>_download.log` for each source. `planet_download.log` lists every mirror a planet download asked. |
| `import` | `logs/<run_id>/import/` | `<layer>_<layer>_import.log` for each aux layer, and one named after the PBF for imposm. |
| `carto` | `logs/<run_id>/carto/` | `<database>_pgconfig.log` records each script as it starts and ends, with the error of one that fails. The group scheduler's log is beside it when groups run concurrently. |
| `export` | `logs/<run_id>/` | `<layer_id>_export_to_fgb.log` (`ogr2ogr`) and `<layer_id>_export_to_mbtiles.log` (`tippecanoe`). The `fgb/` and `mbtiles/` folders beside them hold no layer logs. |
| `bundler` | `<working_dir>/bundled/` | `joined_bundler.log` (`tile-join`, or `abt-tilejoin` under `--join-tool tilejoin-rs`). |
| `vundler` | `<output dir>/logs/`, which is `bundled/vundled/p12/logs/` by default | `vundler_vundler.log`. There is no `summary.json`. |
| `pmtiles` | `logs/<run_id>/` | `<archive name>_pmtiles.log`. |
| `publish` | none | The console and `summary.json`. |
| `init.sh --overture` | the Overture directory | `overture.log`. |

## Symptom index

| Message or symptom | From |
|---|---|
| [`download` or `import` fetches the whole planet](#whole-planet) | `download`, `import` |
| [A planet `download` may be using one mirror](#planet-mirrors) | `download` |
| [`fallocate failed`](#fallocate-failed) | `download` (`aria2c`) |
| [`CERTIFICATE_VERIFY_FAILED`](#certificate-verify-failed) | `download` |
| [`WARNING: N aux sources are cached copies, because their own host failed`](#cached-copies) | `download` |
| [`and no snapshot in s3://... holds <file>`, or `and the S3 cache could not be read`](#aux-cache-miss) | `download` |
| [`AccessDenied` at the `aux_cache` step](#aux-cache-access-denied) | `download` |
| [`OSM schema already contains data`](#osm-schema-already-contains-data) | `import`, `init.sh` at `[2/7]` |
| [Reusing a working directory from an older abt-tools](#older-working-directory) | `download`, `export` |
| [`password or GSSAPI delegated credentials required`, or `fe_sendauth: no password supplied`](#dblink-connect) | `carto` (`dblink_connect`) |
| [`operator does not exist: text % unknown`](#pg-trgm) | `carto` |
| [`relation "aux_data.mirtalocations_a" does not exist`](#aux-table-missing) | `carto` |
| [`N of M carto group(s) failed, suffix not run`](#carto-group-failed) | `carto` |
| [Rebuilding only one export layer](#one-layer) | `export` |
| [`Too many open files`, exit status 111](#too-many-open-files) | `export` (`tippecanoe`), Overture `tile.sh` |
| [`Missing required environment variables: PGHOST, …`](#missing-pg-variables) | `bundler`, any command with `-p env` |
| [`No such file or directory: 'abt-tilejoin'`, or `abt-tilejoin is required`](#abt-tilejoin-not-found) | `bundler`, `init.sh` |
| [`layer "…" is declared by both`](#tilejoin-shared-layer) | `bundler --join-tool tilejoin-rs` |
| [`this join keeps N inputs open on each of M threads`](#tilejoin-open-files) | `bundler --join-tool tilejoin-rs` |
| [`this abt-tilejoin was built with SQLite's shared page cache`](#tilejoin-shared-page-cache) | `bundler --join-tool tilejoin-rs` |
| [`No joined.mbtiles or joined.btis found in`](#no-joined-bundle) | `vundler` |
| [`No such file or directory: 'abt-vundler'`](#abt-vundler-not-found) | `vundler` |
| [`No such file or directory: 'pmtiles'`, or `pmtiles is required`](#pmtiles-not-found) | `pmtiles`, `init.sh` |
| [`no space left on device` from `pmtiles`](#pmtiles-no-space) | `pmtiles` |
| [`latest/ holds N file(s) but no manifest.json`](#latest-no-manifest) | `publish` |
| [`AccessDenied` on a bucket you can read in the console](#publish-access-denied) | `publish` |
| [`the bundles carry different data versions`](#different-data-versions) | `publish` |
| [`ERROR: another init.sh run is using`](#another-init-run) | `init.sh` |
| [`ERROR: every build bundles the contours in, and this run was given none`](#no-contours-given) | `init.sh` |
| [`ERROR: could not download the contours from`](#contours-download-failed) | `init.sh` |
| [`This host's cluster is PostgreSQL 18, and PG_MAJOR asks for 19`](#pg-major-mismatch) | `setup_ubuntu.sh` |
| [`runs a cluster at ..., and none is there (no PG_VERSION)`](#no-cluster-at-data-dir) | `setup_ubuntu.sh` |
| [`This host has a postgresql-common 18/main cluster at`](#packaged-main-cluster) | `setup_ubuntu.sh` |
| [`the kernel could reserve only N of M huge pages`](#huge-pages) | `setup_ubuntu.sh` |
| [A tool is newer than the build was tested with](#newer-tool) | `setup_ubuntu.sh` |
| [`Peer authentication failed for user "rbt"`](#peer-authentication) | any stage |
| [`password authentication failed for user "rbt"`](#password-authentication) | any stage |
| [`sorry, too many clients already`](#too-many-clients) | `carto`, any stage |
| [`Cannot allocate memory`, `out of memory`, `std::bad_alloc`](#cannot-allocate-memory) | any stage |
| [`No space left on device`](#no-space-left) | any stage |
| [`Unknown OSM key`](#unknown-osm-key) | `download`, `import` |

## `download` and `import`

### `download` or `import` fetches the whole planet { #whole-planet }

**Cause.** `-k`/`--osm-key` defaults to `planet` when it's left out.

**Fix.** Always pass the key: `-k norway`, or your target Geofabrik key. See the [Norway walkthrough](../walkthroughs/norway.md) and [Geofabrik keys](#geofabrik-keys).

### A planet `download` may be using one mirror, not several { #planet-mirrors }

**Cause.** A planet download asks several mirrors and takes the file only when they agree. If too few mirrors answer, or they disagree on the file's MD5, timestamp or size, the download raises rather than fall back to a single unverified source: checksum verification is mandatory for `-k planet`.

**Log.** `logs/<run_id>/download/planet_download.log`. `discover_planet_sources` (`abt/download/planet_mirrors.py`) logs every mirror it asked and the URLs it handed to `aria2c`.

### `fallocate failed` from `aria2c` in a planet `download` { #fallocate-failed }

**Cause.** `download` has `aria2c` reserve the planet file with `fallocate`, which the working directory's filesystem doesn't support (NFS before 4.2, most FUSE mounts).

**Fix.** Set `ABT_ARIA2_FILE_ALLOCATION=prealloc` in the environment (or `trunc`, or `none`) and rerun; `aria2c` resumes what it has. See [`download`](../pipeline/download.md).

### `CERTIFICATE_VERIFY_FAILED` for one source { #certificate-verify-failed }

**Cause.** Downloads verify TLS certificates. A host that sends an incomplete certificate chain fails that check even though a browser, which fetches the missing intermediate itself, loads the page fine: `www.acq.osd.mil`, the MIRTA host, is one.

**Fix.** If the chain is broken on the server's side, add the missing intermediate as that source's `ca_cert`, as `disdi_mirta.json` does (see [Auxiliary Data](../schema/aux-data.md)):

1. `curl -sk -w '%{certs}' -o /dev/null <url>` shows the host's certificate. Its `CA Issuers` URL serves the intermediate.
2. Convert the intermediate to PEM, for example with `openssl pkcs7 -inform DER -print_certs` for a `.p7c` file.
3. Check it with `openssl verify -CAfile "$(python -m certifi)" <file>`: it has to chain to a root the store already trusts.
4. Put it in `import/aux_data/certs/`, and run `setup_ubuntu.sh` again so wget and curl on the host trust it too.

As a last resort, `"verify_tls": false` turns verification off for that one source, and `download` logs a warning on every run. `ABT_INSECURE_DOWNLOADS=1` turns verification off for every source, so keep it to a one-off run.

### `WARNING: N aux sources are cached copies, because their own host failed` { #cached-copies }

For a single source the line reads `WARNING: 1 aux source is a cached copy, because its own host failed`.

**Cause.** Those sources were down, so `download` took each file from the newest snapshot of it in the [aux cache](../pipeline/download.md#aux-cache). The build can carry on. Each line under the warning names the snapshot and, where the cache recorded it, when the file was fetched from its source, which is how old that source's data is.

**Fix.** Nothing is needed for the build to finish. The file stays the cached copy on every rerun, because `download` skips a file that's in place. Once the source is back, delete `<working_dir>/aux_downloads/<file>` and, for a zip, `<name>_extracted/` and `.<name>_extracted.complete` beside it, then rerun `download -d aux`, `import -d aux` and `carto`.

### `...; and no snapshot in s3://... holds <file>`, or `...; and the S3 cache could not be read: ...` { #aux-cache-miss }

**Cause.** The source's own download failed (the first half of the error) and the aux cache couldn't stand in (the second half).

- `no snapshot ... holds` means no run has saved that file yet. Only a run with `--update-aux-cache`, which `init.sh` passes under `--publish`, writes to the cache, and a source added since the last one isn't in it.
- `could not be read` is about access. `Unable to locate credentials` means the run has no AWS credentials, and `AccessDenied` that they lack `s3:ListBucket` or `s3:GetObject` on the cache's prefix.

**Fix.** Wait for the source, or put the file in `aux_downloads/` by hand and rerun; `download` skips a file that's in place. To take it from a snapshot yourself:

```bash
aws s3 cp --request-payer requester \
  s3://releasable-basemap-tiles/aux-cache/<data version>/<file> <working_dir>/aux_downloads/
```

### `AccessDenied` at the `aux_cache` step of `download` { #aux-cache-access-denied }

**Cause.** `--update-aux-cache` (from `init.sh --publish`) uploads each aux download to the cache, and the credentials in use can't write there.

**Fix.** A role that may write `latest/` and `releases/` also needs `s3:PutObject` under `aux-cache/`. The downloads themselves are in place, so the rerun only uploads.

### `OSM schema already contains data. Re-importing will overwrite it and can take 24+ hours. Pass --force to proceed.` { #osm-schema-already-contains-data }

**Cause.** A safety check: `import` won't replace a populated `osm` schema unasked. `init.sh` never passes `--force`, so running it a second time from the start stops here, at `[2/7]`.

**Fix.** Pass `-f`/`--force` to import again. After a complete `init.sh` run, use `init.sh --from export`; otherwise run the remaining stages with `abt-tools.py` yourself (see the [Planet walkthrough](../walkthroughs/planet.md)).

### Reusing a working directory from an older abt-tools { #older-working-directory }

**Cause.** Downloads, FlatGeobufs and MBTiles are written under a temporary name (`<file>.part`, `flatgeobuf/.partial/`, `mbtiles/.partial/`) and moved into place only once complete, and an extracted archive gets a `.<folder>.complete` marker beside it. Older versions wrote straight to the final path, so a run that was killed or lost its connection could leave a truncated file there, and every later run skips a file that exists. `ogrinfo` doesn't catch a truncated `.fgb`, and `tippecanoe` tiles one without complaint.

**Fix.** If a run with an older version was ever interrupted, delete the files it may have cut short before reusing the directory: the aux downloads and Geofabrik extract it was fetching, and `flatgeobuf/*.fgb` and `mbtiles/*.mbtiles` if it died during `export`. Extractions without a marker are redone once on their own. The planet download is unaffected: `aria2c` resumes a partial planet file and checks it against its MD5.

## `carto` stage

### `password or GSSAPI delegated credentials required`, or `fe_sendauth: no password supplied`, from `dblink_connect` { #dblink-connect }

**Cause.** The `carto` scripts open `dblink` connections back to their own database with a connection string that names only `dbname`, `port`, and `options`: no host, user, or password. That works only when both of these hold:

- **The pipeline's role (`rbt` by default) is a superuser.** `dblink` refuses a password-less connection string from any other role with `ERROR: password or GSSAPI delegated credentials required`, whatever `pg_hba.conf` says.
- **The server accepts a password-less connection on its local socket.** With no user named, each `dblink` session logs in as the operating-system user the server runs as, normally `postgres`. A stock Ubuntu cluster and one that `setup_ubuntu.sh` created both let `postgres` in through `peer`, and a cluster from an older `setup_ubuntu.sh` trusts every local connection. If `pg_hba.conf` asks for a password on local connections instead, the session fails with `ERROR: could not establish connection` and `fe_sendauth: no password supplied`.

**Fix.**

- For the first, make the role a superuser: `sudo -u postgres psql -c 'ALTER ROLE rbt SUPERUSER;'` (see [Ubuntu Setup](../install/ubuntu.md)). No `pg_hba.conf` entry can stand in for this.
- For the second, put a `local all postgres peer` line ahead of any stricter `local` line, and reload Postgres. An entry for `127.0.0.1/32` or for the pipeline's role doesn't help.

On a host set up by `setup_ubuntu.sh`, `pg_hba.conf` is in `PG_DATA_DIR` (`sudo -u postgres psql -c 'SHOW hba_file'` prints its path) and the unit is `postgresql-rbt`: `sudo systemctl reload postgresql-rbt`. On a manual install it's `/etc/postgresql/<version>/main/pg_hba.conf` and `sudo systemctl reload postgresql`. Naming a user in the connection strings would break `peer`; see the `dblink` item under "Report only" in the [September 2026 review](../project/code-review-2026-09.md#latent-problems-and-limitations).

### `operator does not exist: text % unknown` at `004_railway.sql` or `014_energy.sql` { #pg-trgm }

**Cause.** The database has no `pg_trgm` extension, which supplies the `%` similarity operator those two scripts use. No script creates it. `carto` creates it itself only when it runs script groups concurrently; at `-n 1`, which is the default on a host with fewer than 12 vCPUs, it runs the scripts in filename order and creates no extensions. So this appears on a small host with a database that was made without the extension, typically by a bare `createdb`.

**Fix.** Add it, then rerun `carto`:

```bash
sudo -u postgres psql -d <database> -c 'CREATE EXTENSION IF NOT EXISTS pg_trgm'
```

A database needs all four of `postgis`, `hstore`, `dblink` and `pg_trgm`; see [Create a database and role](../install/ubuntu.md#create-a-database-and-role).

### `relation "aux_data.mirtalocations_a" does not exist` in `023_military.sql`, or another missing `aux_data.*` table { #aux-table-missing }

**Cause.** That aux source failed to download or import. Either stage exits non-zero and records the source as `FAILED` in its `summary.json`, but running the next stage anyway leaves the gap for `carto` to find. The MIRTA/DISDI installations dataset in particular is fetched from `www.acq.osd.mil` (see `rbt-schema/import/aux_data/disdi_mirta.json`) and may be unreachable from some networks.

**Log.** That source's log from the earlier commands, under their `logs/<run_id>/download/` and `logs/<run_id>/import/`.

**Fix.** Get the source loaded: rerun `download -d aux` and `import -d aux`, or load the one file with `debug_aux_import` (see [Import stage](../pipeline/import.md)). Then rerun `carto`. Its scripts are re-runnable, and it always starts from `000_*.sql` again.

### `N of M carto group(s) failed, suffix not run: <group>: <error>` { #carto-group-failed }

**Cause.** One or more script groups failed. Between the sequential prefix (`000`, `001`) and the suffix (`099`), each group (see [Carto SQL](../schema/carto-sql.md) and [Performance & Sizing](performance.md)) fails on its own: the other groups still run to completion, and the message names each failed group with its error, for example `023_military: ...`. A failure in the prefix or the suffix aborts the whole run instead.

**Fix.** Fix the cause the message names, then rerun `carto`. Every script drops and recreates its own tables, so rerunning the whole stage, including the groups that succeeded, is safe. It's just not the cheapest option when only one layer needs a fix.

## `export`

### Rebuilding only one export layer { #one-layer }

**Fix.** Delete its `flatgeobuf/<layer>.fgb` and/or `mbtiles/<layer>.mbtiles`, then rerun `export` (see [Export stage](../pipeline/export.md)). Deleting only the `.mbtiles` and keeping the `.fgb` skips straight to the `tippecanoe` step.

### `Too many open files`: every layer's `tippecanoe` step fails with exit status 111 { #too-many-open-files }

**Cause.** Exit 111 is tippecanoe's "couldn't open a file". It starts one reader per CPU core and opens about ten files for each before it reads any input, so on a many-core host it needs more open files than the limit allows, and every layer fails the same way within seconds. `abt-tools.py` already raises its soft limit to the hard limit when it starts, and prints the result as `--- Open file limit: <now> (was <before>) ---`, so what's too low is the hard limit: check it with `ulimit -Hn`.

**Log.** `logs/<run_id>/<layer_id>_export_to_mbtiles.log`.

**Fix.**

- On a host `setup_ubuntu.sh` set up, the raised limit applies only to login sessions started after the script ran. Log out and back in (or reconnect SSH), confirm with `ulimit -Hn`, and rerun `export`.
- Elsewhere, raise `nofile` for the user that runs the pipeline in `/etc/security/limits.d/` and log in again, or cap tippecanoe's readers for one run: `TIPPECANOE_MAX_THREADS=16 python abt-tools.py export ...`.

The rerun skips the layers that finished. The Overture `tile.sh` hits the same limit and takes the same two fixes.

## `bundler` and `vundler`

### `Missing required environment variables: PGHOST, …` from `bundler` { #missing-pg-variables }

**Cause.** `bundler` loads the export layers the same way `export` does, and that needs a Postgres configuration, although `bundler` never queries the database. The message lists each `PG*` variable that isn't set. Any command run with `-p env` raises it; `bundler` is where it surprises.

**Fix.** With the default `-p env`, set `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` and `PGDATABASE` as you would for the other stages; `bundler` doesn't connect. An explicit `-p <host>,<port>,<user>,<password>,<dbname>` is tested with a real connection, so Postgres must be up for that form.

### `No such file or directory: 'abt-tilejoin'`, or `abt-tilejoin is required for --join-tool tilejoin-rs but was not found on PATH` { #abt-tilejoin-not-found }

The first is from `bundler --join-tool tilejoin-rs`, the second from `init.sh`, which checks before it starts any stage.

**Cause.** The `abt-tilejoin` binary isn't on `PATH`.

**Fix.** `setup_ubuntu.sh` builds it and installs it to `/usr/local/bin` unless `INSTALL_TILEJOIN=false`; on a manual install, see step 7 of [Ubuntu Setup](../install/ubuntu.md#7-rust-abt-vundler-and-abt-tilejoin). Or leave `--join-tool` out: the default, `tile-join`, needs no such binary.

### `layer "…" is declared by both … and …` { #tilejoin-shared-layer }

**Cause.** `bundler --join-tool tilejoin-rs` was given two inputs that hold a layer of the same name, such as a `-q` file whose layer an export layer already has. [`abt-tilejoin`](../reference/tilejoin-rs.md#what-differs-from-tile-join) joins layers without merging their features, so it stops before it reads a tile. `tile-join` merges such inputs.

**Fix.** Run the bundler without `--join-tool`, or leave one of the two files out.

**Log.** `bundled/joined_bundler.log`.

### `this join keeps N inputs open on each of M threads` { #tilejoin-open-files }

**Cause.** `abt-tilejoin` keeps a connection to every input on every thread, and the user's hard open-file limit is lower than that. It has already raised its own soft limit as far as the hard one.

**Fix.** Raise the hard limit (`ulimit -Hn` shows it) for the user that runs the build. `setup_ubuntu.sh` sets it to 1,048,576 unless `KERNEL_TUNE=false`, and a new login picks that up. The bundler passes no `--threads`, so the value the message suggests helps only when you run `abt-tilejoin join` yourself.

### `warning: this abt-tilejoin was built with SQLite's shared page cache` { #tilejoin-shared-page-cache }

**Cause.** The binary was built by a cargo that ran outside `abtv2-tools/tilejoin-rs/`, or with `LIBSQLITE3_FLAGS` exported, so the crate's SQLite build flags didn't apply. The bundle it writes is correct, but the join is several times slower at many threads.

**Fix.** Rebuild it from inside the crate's directory and install it again: see [Building](../reference/tilejoin-rs.md#building).

**Log.** `bundled/joined_bundler.log`.

### `No joined.mbtiles or joined.btis found in <working_dir>/bundled` from `vundler` { #no-joined-bundle }

**Cause.** `vundler` converts the bundle that `bundler` wrote, and looks for it under those two names.

**Fix.** Run `bundler` first. If the bundle has another name (`bundler -o`), pass it with `-i`/`--input-path`.

### `No such file or directory: 'abt-vundler'` { #abt-vundler-not-found }

**Cause.** The `abt-vundler` binary isn't on `PATH`.

**Fix.** `setup_ubuntu.sh` builds it and installs it to `/usr/local/bin` unless `INSTALL_VUNDLER=false`; on a manual install, see step 7 of [Ubuntu Setup](../install/ubuntu.md#7-rust-abt-vundler-and-abt-tilejoin). A re-run of `setup_ubuntu.sh` rebuilds an installed `abt-vundler` only when `vundler-rs/` has changed since, and with `UPGRADE_TOOLS=false` not even then: `FORCE_REBUILD_VUNDLER=true` rebuilds it regardless, or run `cargo build --release` yourself.

## `pmtiles` and `publish`

### `No such file or directory: 'pmtiles'`, or `pmtiles is required to convert the ... bundle(s) at [6/7] but was not found on PATH` { #pmtiles-not-found }

The first is from the `pmtiles` command, the second from `init.sh`, which checks before it starts any stage.

**Cause.** The `pmtiles` CLI isn't on `PATH`.

**Fix.** `setup_ubuntu.sh` installs it to `/usr/local/bin` unless `INSTALL_PMTILES=false`. A host set up before it did needs one more run of the script, or step 9 of [Ubuntu Setup](../install/ubuntu.md#9-pmtiles-cli-optional).

### `no space left on device` from `pmtiles` { #pmtiles-no-space }

**Cause.** The conversion needs about twice the archive's size free in the directory it writes to, `bundled/` by default, because `pmtiles` keeps a temp file there while it writes the archive. The failed run removes that temp file. See [PMTiles](../pipeline/pmtiles.md#what-it-runs).

**Fix.** Free the space (see [`No space left on device`](#no-space-left)) and rerun `pmtiles`.

**Log.** `logs/<run_id>/<archive name>_pmtiles.log`.

### `latest/ holds N file(s) but no manifest.json` from `publish` { #latest-no-manifest }

**Cause.** An earlier publish stopped part-way, or files were put in `latest/` by hand.

**Fix.** [If a publish stops part-way](../pipeline/publish.md#if-a-publish-stops-part-way) says how to finish or undo it.

### `AccessDenied` from `publish`, on a bucket you can read in the console { #publish-access-denied }

**Cause.** The release bucket is Requester Pays. `publish` marks every request as paid by the caller, so the identity it runs as needs the bucket's permissions itself.

**Fix.** Grant that identity `s3:ListBucket`, and `s3:GetObject`, `s3:PutObject` and `s3:DeleteObject` on the objects. The dry run prints the identity in use.

### `the bundles carry different data versions: ...` from `publish` { #different-data-versions }

**Cause.** The three bundlers each defaulted to the UTC date they started on, and the run crossed midnight, or one projection was rebuilt on a later day.

**Fix.** Rebuild the bundles with one `ABT_DATA_VERSION` (or `bundler --data-version`), then run `pmtiles` again for 3857 and 4087. `init.sh` sets one for the whole run.

## `init.sh`

### `ERROR: another init.sh run is using <run directory> (PID <pid> holds <run directory>/.init.lock).` { #another-init-run }

**Cause.** `init.sh` allows one run per run directory (`ABT_RUN_DIR`, `/rbt/run-planet` by default) and the lock is held, either by the run whose PID the message gives or, if that PID has gone, by a stage or Overture script it left running.

**Fix.** Wait for that run, or stop it. The message includes the `pgrep` command that finds what's still running. See [One run at a time](../walkthroughs/init-sh.md#one-run-at-a-time).

### `ERROR: every build bundles the contours in, and this run was given none` { #no-contours-given }

**Cause.** `init.sh` bundles the contours into every build and has no default place to get them: `ABT_CONTOURS_S3` isn't set in the environment the run was started from, and `--contours` wasn't passed. A variable exported in a login shell doesn't reach a run started from cron, a systemd unit or `sudo`.

**Fix.** Export `ABT_CONTOURS_S3` as the S3 folder that holds `contours_<srs>.mbtiles` for every projection, or pass `--contours <dir>` for files already on the host. See [Contours](../walkthroughs/init-sh.md#contours).

### `ERROR: could not download the contours from <root> (above).` { #contours-download-failed }

**Cause.** One of the `aws s3 cp` downloads `init.sh` starts with failed, and the `FAILED: <srs>` lines above the message say for which projections. The AWS CLI's own error is above those:

- `Unable to locate credentials` means the CLI found none. `init.sh` checks no AWS variable itself: the CLI reads the environment, a profile or the instance role.
- `An error occurred (403) when calling the HeadObject operation: Forbidden` means the credentials can't read the object, or it isn't there and they can't list the bucket either.
- `An error occurred (404) when calling the HeadObject operation: Not Found` means the folder has no `contours_<srs>.mbtiles` for that projection. The files sit side by side in it, not in a directory per projection.

**Fix.** Check the folder and the credentials with `aws s3 ls "${ABT_CONTOURS_S3%/}/"`, as the user and in the environment the run starts with: it should list a `contours_<srs>.mbtiles` for each projection the run builds. For a projection the folder has no file for, pass `--contours <dir>` with a directory that has one. Nothing was built, so start the run again.

## `setup_ubuntu.sh`

### `This host's cluster is PostgreSQL 18, and PG_MAJOR asks for 19.` { #pg-major-mismatch }

**Cause.** A newer PostgreSQL can't start on an older major's data directory, and the script doesn't run `pg_upgrade`. Without `PG_MAJOR` it keeps the major the cluster has.

**Fix.** Unset `PG_MAJOR` to stay on the current major. To move, rerun with `PG_MAJOR=19 FORCE_REINIT_POSTGRES=true`: that initializes a new, empty cluster, so `import` and `carto` have to run again. The old cluster's directory is left in place unless `PG_DATA_DIR` names it.

### `<unit file> runs a cluster at <data directory>, and none is there (no PG_VERSION).` { #no-cluster-at-data-dir }

The unit file is `/etc/systemd/system/postgresql-rbt.service` unless the service was given another name.

**Cause.** The unit names a data directory that holds no cluster, which is what an array that isn't mounted looks like. The script stops before it installs or stops anything: carrying on would create an empty cluster on whatever disk is there and point the unit at it.

Only a data directory under the workspace (`ABT_WORKSPACE_DIR`) stops the run. When the unit names one outside it, the script starts a new cluster under the workspace whatever that directory holds.

**Fix.** Check with `findmnt /rbt` and `cat /proc/mdstat`, mount the filesystem, and rerun. If the cluster really is gone, rerun with `PG_DATA_DIR` set to where a new one should go, or with `FORCE_REINIT_POSTGRES=true` for the default location, `$ABT_WORKSPACE_DIR/pgdata/<major>`.

For the same reason the unit won't start at boot without that filesystem (`RequiresMountsFor=`). `systemctl status postgresql-rbt` then shows a failed dependency, not a Postgres error.

### `This host has a postgresql-common 18/main cluster at /rbt/pgdata/18.` { #packaged-main-cluster }

**Cause.** That is a cluster of the kind Ubuntu's `postgresql` package creates, as in the [manual steps](../install/ubuntu.md), and `pg_lsclusters` lists it. The script runs its own cluster on the same port under `postgresql-rbt`, so the packaged one has to go, and `pg_dropcluster` deletes its data directory. One outside the workspace (`ABT_WORKSPACE_DIR`), such as the usual `/var/lib/postgresql/18/main`, is dropped without asking: see [`PG_DATA_DIR`](../install/configuration.md#postgresql-role-database). One under the workspace was put there on purpose, so for that one the script stops before it installs, stops or drops anything.

**Fix.** If that cluster holds a database you need, dump it first (`pg_dump`). Then drop it yourself with `sudo pg_dropcluster --stop 18 main` and rerun, or rerun with `FORCE_REINIT_POSTGRES=true`, which drops it and also initializes the script's own cluster from empty.

### `Warning: the kernel could reserve only N of M huge pages`, or `The kernel could reserve only N of the M huge pages` under `PG_HUGE_PAGES=on` { #huge-pages }

**Cause.** A huge page is 2 MB of contiguous memory, and a host that has been up a while may not have enough of it left.

**Fix.** `/etc/sysctl.d/99-abt-hugepages.conf` reserves the pages at boot, so reboot. Under the default `PG_HUGE_PAGES=try` Postgres is already running on ordinary pages, and uses huge pages after the reboot. Under `on` the script stopped with Postgres down: reboot, then rerun it. `SHOW huge_pages_status` (PostgreSQL 17 or later) says what a running server got. See [Huge pages](performance.md#huge-pages).

### A tool the script built or downloaded is newer than the build was tested with { #newer-tool }

**Cause.** By default every run moves each tool to its newest release.

**Fix.** Pin what you need to hold back and rerun:

- `IMPOSM_REF` or `TIPPECANOE_REF` set to a tag or commit.
- `DUCKDB_VERSION` (`v1.5.6` is the last 1.x release).
- `SQLITE_FROM_SOURCE=false` for Ubuntu's SQLite.
- `GO_VERSION` is read only when imposm is built, so pair it with `FORCE_REBUILD_IMPOSM=true`.
- `UPGRADE_TOOLS=false` leaves everything that is already installed alone, apt packages included.

PostgreSQL never changes major on its own: `PG_MAJOR=18` picks the major for a host's first run, and an existing cluster keeps the one it has. See [Configuration](../install/configuration.md#setup_ubuntush-environment-variables).

## Connecting to Postgres

### `Peer authentication failed for user "rbt"` { #peer-authentication }

**Cause.** The client connected over the local socket, where a cluster that `setup_ubuntu.sh` created, like a stock Ubuntu cluster, admits a role only for the operating-system user of the same name (`peer`).

**Fix.** Connect over TCP instead: `psql -h 127.0.0.1 -U rbt`, or with `-p env`, `PGHOST=127.0.0.1` rather than a socket directory such as `/var/run/postgresql`. `init.sh` connects to `PG_HOST`, which is `127.0.0.1` unless you set it. To connect as `postgres`, use `sudo -u postgres psql`. See [Postgres authentication](../install/ubuntu.md#postgres-authentication).

### `password authentication failed for user "rbt"` { #password-authentication }

**Cause.** The client's password isn't the role's. A cluster that `setup_ubuntu.sh` created checks it on every TCP connection (`PG_AUTH_HOST=scram-sha-256`), where a cluster from an older `setup_ubuntu.sh` trusted those connections and never checked it.

**Fix.** Pass the `PG_PASSWORD` the host was set up with (`rbt` by default): as `PGPASSWORD` for `-p env`, in the `-p` host string, or as `init.sh`'s `PG_PASSWORD`. Or set the role's password to the one you pass, with `sudo -u postgres psql -c "ALTER ROLE rbt PASSWORD '<password>'"`.

### `sorry, too many clients already` { #too-many-clients }

**Cause.** Postgres has run out of connection slots (`max_connections`). `carto` is the heavy user: each group running concurrently holds a connection, and the water and land-cover scripts (`005a`, `009`) each open up to 16 more through `dblink` for their dissolves. Stock Postgres allows 100; both setup paths in [Ubuntu Setup](../install/ubuntu.md) raise it to 400.

**Fix.** Check the limit with `psql -h 127.0.0.1 -U rbt -d <database> -c 'SHOW max_connections'`, and look for other sessions holding slots (another build, or idle clients) with `SELECT count(*), state FROM pg_stat_activity GROUP BY state`. Then either raise the limit, which needs a restart:

```bash
sudo -u postgres psql -c 'ALTER SYSTEM SET max_connections = 400'
sudo systemctl restart postgresql-rbt   # postgresql on a manual install
```

or run fewer groups at once with a lower `carto -n`. Rerun `carto` afterwards; it starts from the first script again.

## Memory and disk

### `Cannot allocate memory`, `out of memory` or `std::bad_alloc` while `free` shows memory to spare { #cannot-allocate-memory }

**Cause.** `setup_ubuntu.sh` sets `vm.overcommit_memory=2`, which makes the kernel refuse an allocation up front once the memory every process has *reserved* reaches a fixed limit, rather than let the OOM killer pick a victim later. That limit is swap plus `vm.overcommit_ratio` percent of RAM (80 by default), and Postgres's `shared_buffers` counts against it. Where huge pages are reserved for `shared_buffers`, they come out of the RAM the limit is a percentage of instead. So a build can be refused memory with plenty of it unused. Postgres reports `ERROR: out of memory` or `could not fork new process for connection: Cannot allocate memory`; tippecanoe and the other tools report `Cannot allocate memory` or `std::bad_alloc`.

**Fix.** Compare the two figures:

```bash
grep -E 'CommitLimit|Committed_AS' /proc/meminfo
```

If `Committed_AS` is near `CommitLimit`, reserve less or allow more:

- Run fewer things at once: a lower `-n` for `export` or `carto`, or under `init.sh` a lower `ABT_JOBS` or fewer `--projections` (each projection runs its own `ABT_JOBS` workers).
- Add swap, which raises the limit by its size.
- Raise the ratio: `sudo sysctl vm.overcommit_ratio=90` for now, and `VM_OVERCOMMIT_RATIO=90 ./setup_ubuntu.sh` to keep it (that rerun restarts Postgres, so not during a build). See [Configuration](../install/configuration.md).

Then rerun the stage that failed.

### `No space left on device` { #no-space-left }

**Log.** The error is in the failed task's log or `summary.json`. From Postgres it reads `could not extend file ... No space left on device`, and from the bundler's SQLite step `database or disk is full`.

**Fix.** Find the full filesystem with `df -h <working_dir>` and `df -h` on the Postgres data directory, then `du -sh <working_dir>/*` to see what's using it. With no stage running, these are safe to delete:

- **Unfinished output**: every `.partial/` directory (`flatgeobuf/.partial/`, `mbtiles/.partial/`, `bundled/.partial/`), `tmp/`, `bundled/_tmp/`, and `aux_downloads/*.part`. Keep a partial planet PBF and its `.aria2` file: `download` resumes from them.
- **`osm/imposm_cache/`**, once `import` has finished. Every import rebuilds it.
- **The `backup` schema** in the database. After an `import -f` over an existing import, imposm keeps the previous one there, about as large as the `osm` schema: `psql -h 127.0.0.1 -U rbt -d <database> -c 'DROP SCHEMA IF EXISTS backup CASCADE'`.
- **Overture shards**, once that projection's `building_polygon_<srs>.mbtiles` exists: `<overture dir>/parts/` and `parts_<srs>/`. `init.sh --overture-clean` removes each as it goes. Tiling that projection again means sharding it again.
- **`flatgeobuf/`**, once `mbtiles/` is complete, but only if you won't rerun `export` or use `init.sh --from export`, which both need the `.fgb` files and would export them again.

Then rerun the stage that failed. `download` and `export` skip what they finished. `bundler` builds beside the previous bundle and replaces it only at the end, so rebuilding over an existing bundle needs room for both; delete the old `bundled/joined.mbtiles` first if space is short.

## Geofabrik keys

### `Unknown OSM key '<key>'. Expected a GeoFabrik extract id (e.g. 'liechtenstein') or 'planet'.` { #unknown-osm-key }

**Cause.** The value given to `-k`/`--osm-key` isn't an `id` in Geofabrik's index.

**Fix.** The full list of valid keys is Geofabrik's live index at `https://download.geofabrik.de/index-v1.json`: each entry's `id` field is a valid key. `download` fetches the PBF named by that entry's `urls.pbf`, which includes the parent regions, e.g. `https://download.geofabrik.de/europe/norway-latest.osm.pbf` for `norway`. `planet` is a special-cased key handled by the multi-mirror `aria2c` path and doesn't appear in that index.
