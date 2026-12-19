# Ubuntu Setup

This page provisions a fresh **Ubuntu 26.04** ("resolute") host with every dependency the pipeline needs. There are two paths:

- **Automated** ([`setup_ubuntu.sh`](#automated-setup-setup_ubuntush)) — an idempotent script that installs the newest release of each tool, plus kernel, storage and Postgres tuning sized to the host. Use it on a host dedicated to the pipeline.
- **Manual, step by step** ([Manual setup](#manual-setup)) — useful for understanding exactly what gets installed, or for a host that's already partially configured. [How `setup_ubuntu.sh` differs](#how-setup_ubuntush-differs) lists where the two paths end up different.

## Automated setup: `setup_ubuntu.sh`

[`setup_ubuntu.sh`](https://github.com/ReleasableBasemapTiles/abt/blob/main/setup_ubuntu.sh) is an idempotent bootstrap for a fresh Ubuntu 26.04 host that installs everything the [manual steps](#manual-setup) install, end to end:

- base build tooling, and `apt-get upgrade`;
- the newest PostgreSQL major and PostGIS from the PostgreSQL project's apt repository (PGDG), initialized directly via `initdb`/`pg_ctl` under a custom systemd unit rather than Debian's `postgresql-common` cluster tooling;
- the `postgis`/`hstore`/`dblink`/`pg_trgm` extensions plus a superuser role and database;
- `imposm3` and `tippecanoe` built from source (`master`/`main` by default), imposm with the newest Go from go.dev and tippecanoe against the newest SQLite from sqlite.org;
- the AWS CLI, duckdb and the `pmtiles` CLI, Rust, `abt-vundler` and `abt-tilejoin`, and a `micromamba`-managed Python env from `env.yaml`;
- the CA intermediates in `rbt-schema/import/aux_data/certs/`, added to the system trust store, for wget and curl on aux source hosts that leave them out;
- kernel, ulimit, huge-page, block-layer and ext4 tuning for high-throughput I/O, and Postgres settings sized from the host's cores and RAM (see [Performance & Sizing](../operate/performance.md));
- optionally, a clone of the monorepo.

Decide two things before you run it. For a planet build, build and mount the workspace array first: the script tunes an md RAID0 array it finds under `ABT_WORKSPACE_DIR` (`/rbt`), but it never creates or formats one. [NVMe RAID0 and ext4](../operate/performance.md#nvme-raid0-and-ext4) has the commands. And set any of the [environment variables](configuration.md#setup_ubuntush-environment-variables) you want other than their defaults, `PG_PASSWORD` among them.

```bash
git clone https://github.com/ReleasableBasemapTiles/abt.git ~/abt
cd ~/abt
./setup_ubuntu.sh
```

Open a new login shell afterwards. It picks up the raised open-file limit, micromamba's shell hook and the tool I/O settings.

The script is safe to re-run, and a re-run is an upgrade:

- **A stage skips work that is already done.** One that can ask for the newest release compares it with what is installed: it rebuilds `tippecanoe` only when `main` has moved, for example. `initdb` is skipped if `PG_VERSION` already exists at `PG_DATA_DIR`.
- **The AWS CLI and micromamba are downloaded again each time.** Each publishes only a "latest" download, with no version to compare.
- **`UPGRADE_TOOLS=false` turns the upgrade off.** Installed tools and apt packages stay at the versions they have.
- **An existing cluster keeps its PostgreSQL major.** Moving it to a newer one takes `PG_MAJOR` and `FORCE_REINIT_POSTGRES=true`, which start an empty cluster.
- **The cluster lives under the workspace.** A new one goes to `$ABT_WORKSPACE_DIR/pgdata/<major>`, on the same disks as the downloads.

!!! danger "A cluster outside the workspace is deleted"
    The script stops and deletes any Postgres cluster it finds outside `ABT_WORKSPACE_DIR`, then starts a new, empty one under it, unless `PG_DATA_DIR` names the old one on that run. That covers a cluster an older version of the script put in `/var/lib/postgresql/<major>/main`, and Ubuntu's packaged `main` cluster that the [manual steps](#manual-setup) create. `import` and `carto` then have to run again. Dump anything you need from it first. See [`PG_DATA_DIR`](configuration.md#postgresql-role-database).

!!! warning "A re-run restarts Postgres"
    Every run re-applies the tuning and restarts Postgres, and with `UPGRADE_TOOLS=true` it also upgrades the host's apt packages. Never run it while a build is using the database.

Output is mirrored to a timestamped log file under `$HOME` (override with `LOG_FILE`), which only its owner can read. The closing summary says when the host needs a reboot, for a new kernel or for huge pages the kernel couldn't reserve. The "next steps" show `PGPASSWORD` only when it's the default `rbt`; a `PG_PASSWORD` of your own is replaced by a placeholder, so it reaches neither the terminal nor the log.

Configuration is entirely via environment variables, all optional. See [Configuration](configuration.md#setup_ubuntush-environment-variables) for the full environment-variable reference, or read the "Configuration" block at the top of `setup_ubuntu.sh` itself for every variable with its inline reasoning.

### How `setup_ubuntu.sh` differs

The role, database and extensions, and Postgres authentication are the same on both paths. These are not:

| | [Manual setup](#manual-setup) | `setup_ubuntu.sh` |
|---|---|---|
| Postgres version | Ubuntu's PostgreSQL 18 and PostGIS 3.6 | The newest major in PGDG that has a PostGIS build (`PG_APT_SOURCE`, `PG_MAJOR`): PostgreSQL 19 and PostGIS 3.7 at the time of writing. `PG_MAJOR=18` keeps 18 |
| Postgres cluster | Ubuntu's packaged cluster and `postgresql` service, tuned in `postgresql.conf` | Its own `initdb` cluster in `PG_DATA_DIR`, run by a `postgresql-rbt` unit (`PG_SERVICE_NAME`), tuned with `ALTER SYSTEM`. Restart it with `sudo systemctl restart postgresql-rbt` |
| Postgres data directory | `/var/lib/postgresql/18/main` | `$ABT_WORKSPACE_DIR/pgdata/<major>` (`/rbt/pgdata/19`), with the downloads and extracts. A cluster anywhere else is deleted |
| Postgres sizing | You pick one of the two blocks in step 2 | `PG_TIER=auto` computes it from the host's cores and RAM, with `work_mem`, huge pages and asynchronous I/O settings the blocks don't have |
| imposm | The v0.14.2 release binary | Built from source, `master` by default (`IMPOSM_REF`), with the newest Go release (`GO_VERSION`) |
| tippecanoe | The 2.79.0 tag, built from source against Ubuntu's SQLite | `main` by default (`TIPPECANOE_REF`), built from source against the newest SQLite, itself built with a larger page cache (`SQLITE_FROM_SOURCE`) |
| Checkout | `~/abt` | The checkout the script sits in, else a clone at `$ABT_WORKSPACE_DIR/rbt` (`/rbt/rbt`) |
| Python env | Miniforge, under `$HOME` | micromamba, under `/opt/micromamba` (`MAMBA_ROOT_PREFIX`); activate it with `micromamba activate abtv2` |
| Rust | rustup's default, under `$HOME` | Under `/opt/rust` (`RUSTUP_HOME`, `CARGO_HOME`) |
| Kernel and ulimit tuning | Not covered | `sysctl` settings, among them `vm.overcommit_memory=2`, and raised `nofile`/`nproc` limits (`KERNEL_TUNE`) |
| Storage tuning | Not covered | Read-ahead, the I/O scheduler and the ext4 stripe geometry for an md RAID0 array under the workspace (`STORAGE_TUNE`). See [NVMe RAID0 and ext4](../operate/performance.md#nvme-raid0-and-ext4) |
| Tool I/O settings | Not covered | `/etc/profile.d/99-abt-io-tuning.sh` for GDAL, SQLite and imposm (`TOOL_ENV_TUNE`), which login shells and `init.sh` source. See [Tool I/O settings](../operate/performance.md#tool-io-settings) |
| Re-runs | Not applicable | Upgrade every tool to its newest release (`UPGRADE_TOOLS`) |
| AWS CLI and duckdb | Optional (step 8) | Installed by default (`INSTALL_AWSCLI`, `INSTALL_DUCKDB`) |
| pmtiles CLI | Optional (step 9) | Release 1.31.2 installed by default and checked against a pinned SHA-256 (`INSTALL_PMTILES`, `PMTILES_VERSION`) |

### Postgres authentication

`initdb` gives a fresh cluster the same authentication as a stock Ubuntu cluster: `peer` on the local socket (`PG_AUTH_LOCAL`) and `scram-sha-256` over TCP from `127.0.0.1` and `::1` (`PG_AUTH_HOST`). Postgres listens only on `localhost`. Under these rules:

- `init.sh` and the walkthroughs point every pipeline stage at `127.0.0.1` over TCP as `PG_USER`, so the password they pass (`PG_PASSWORD`, `rbt` by default) has to be the role's.
- `sudo -u postgres psql` works over the socket, and so do `carto`'s `dblink` sessions, which log in as `postgres`.
- `psql -U rbt` without `-h` fails with `Peer authentication failed`, because the socket admits a role only for the operating-system user of the same name. Use `psql -h 127.0.0.1 -U rbt`.

`PG_AUTH_LOCAL=trust PG_AUTH_HOST=trust` brings back the rules a bare `initdb` writes, which an older `setup_ubuntu.sh` used. They trust every local connection, so any local user or process can connect as any role without a password, `postgres` included, and a superuser session can run commands as the `postgres` operating-system user.

#### A cluster from an older `setup_ubuntu.sh`

`setup_ubuntu.sh` sets authentication only when it runs `initdb` on an empty `PG_DATA_DIR`, and it never edits an existing `pg_hba.conf`. A cluster it created before `PG_AUTH_LOCAL` and `PG_AUTH_HOST` existed therefore still trusts every local connection. To check a cluster, list the rules in its `pg_hba.conf` as Postgres parses them; each row whose `auth_method` is `trust` lets its connections in without a password:

```bash
sudo -u postgres psql -c "SELECT line_number, type, database, user_name, address, auth_method FROM pg_hba_file_rules"
```

`FORCE_REINIT_POSTGRES=true` would run `initdb` again with the new rules, but it deletes the cluster's data. To tighten the rules in place instead, first set the role's password to the one `init.sh` and your `PG*` exports pass, since `trust` never checked it:

```bash
sudo -u postgres psql -c "ALTER ROLE rbt PASSWORD 'rbt'"
```

Then edit `pg_hba.conf`, which is in `PG_DATA_DIR` (`sudo -u postgres psql -c 'SHOW hba_file'` prints its path). Change `trust` to `peer` on the `local` lines and to `scram-sha-256` on the `host` lines, so the rules read:

```text
local   all             all                                     peer
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
local   replication     all                                     peer
host    replication     all             127.0.0.1/32            scram-sha-256
host    replication     all             ::1/128                 scram-sha-256
```

Reload Postgres, check that no rule is left on `trust`, and check that the pipeline's connection still works:

```bash
sudo systemctl reload postgresql-rbt
sudo -u postgres psql -c "SELECT line_number, type, database, user_name, address, auth_method FROM pg_hba_file_rules"
PGPASSWORD=rbt psql -h 127.0.0.1 -U rbt -d rbt -c 'SELECT 1'
```

## Manual setup

These steps install by hand what `setup_ubuntu.sh` installs, from Ubuntu's own packages where it has them.

!!! note "Assumptions"
    Steps below assume a non-root user with `sudo`.

### 1. Base packages

```bash
sudo apt update
sudo apt install -y \
  build-essential git curl wget unzip aria2 \
  libsqlite3-dev zlib1g-dev sqlite3
```

- `libsqlite3-dev` and `zlib1g-dev` are needed to build tippecanoe from source (below).
- `build-essential` supplies `g++`/`make`.
- `sqlite3` is the CLI used later to inspect the final `.mbtiles` output.
- `aria2` provides `aria2c`, used by `download -k planet` for a multi-mirror, checksum-verified download of the planet file — required for a planet build (see [Planet walkthrough](../walkthroughs/planet.md)); skip it only if you'll exclusively build small extracts (e.g. `-k norway`, see [Norway walkthrough](../walkthroughs/norway.md)).

### 2. PostgreSQL and PostGIS

Ubuntu 26.04 ships PostgreSQL 18 and PostGIS 3.6 in its default repositories — no PGDG repo needed, both comfortably exceed the pipeline's stated minimums (PostgreSQL >=16 / PostGIS >=3.4):

```bash
sudo apt install -y postgresql postgresql-contrib postgresql-18-postgis-3
```

Verify:

```bash
psql --version
```

For a newer major than Ubuntu ships, add the PostgreSQL project's own apt repository (PGDG) first, and install that major by number. This is what `setup_ubuntu.sh` does by default:

```bash
sudo apt install -y postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y
sudo apt install -y postgresql-19 postgresql-19-postgis-3
```

#### Create a database and role

The `carto` scripts run `CREATE EXTENSION IF NOT EXISTS dblink` and then open password-less internal connections via `dblink_connect` to fan out a parallel polygon dissolve (see `rbt-schema/carto_sql/005a_water_polygon.sql`). `dblink` accepts a password-less connection string like this only from a Postgres **superuser**, whatever `pg_hba.conf` says, so the pipeline's role must be one. Those connections name no user either, so each logs in as `postgres` over the local socket, which the stock `local all postgres peer` line in `pg_hba.conf` allows; keep it. A `setup_ubuntu.sh` cluster lets `postgres` in through `peer` too (see [Postgres authentication](#postgres-authentication)). The names below are the ones `setup_ubuntu.sh` uses by default (`PG_USER`, `PG_PASSWORD` and `PG_DB` are all `rbt`), so the walkthroughs and `init.sh` work the same on either path:

```bash
sudo -u postgres psql <<'SQL'
CREATE ROLE rbt WITH LOGIN SUPERUSER PASSWORD 'rbt';
CREATE DATABASE rbt OWNER rbt;
\c rbt
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS hstore;
CREATE EXTENSION IF NOT EXISTS dblink;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
```

Building the smaller single-extract walkthrough instead? Give it its own database under the same role, so both can coexist on one Postgres instance. This works on a host `setup_ubuntu.sh` set up, too:

```bash
--8<-- "docs/_snippets/create-norway-db.sh"
```

See [Configuration](configuration.md#required-postgres-extensions) for why each of these four extensions is required. A fresh install's `pg_hba.conf` already lets the `rbt` role in with its password over TCP on `127.0.0.1`. If `psql -h 127.0.0.1 -U rbt` fails to connect later, see [Connecting to Postgres](../operate/troubleshooting.md#connecting-to-postgres).

#### Tune `postgresql.conf`

Find the file with:

```bash
sudo -u postgres psql -c 'SHOW config_file;'
```

For the **384 GB planet tier**:

```conf
shared_buffers = 96GB
effective_cache_size = 192GB
maintenance_work_mem = 8GB
max_worker_processes = 44
max_parallel_workers = 40
max_parallel_workers_per_gather = 8
max_parallel_maintenance_workers = 8
max_connections = 400
max_files_per_process = 4096
random_page_cost = 1.1
max_wal_size = 64GB
```

Restart Postgres after editing: `sudo systemctl restart postgresql`.

On a host of another size, use the formulas in [How `setup_ubuntu.sh` sizes Postgres](../operate/performance.md#how-setup_ubuntush-sizes-postgres), which also give `work_mem`, `autovacuum_work_mem` and `min_wal_size`.

For the smaller **8 vCPU / 32 GB single-extract tier** instead, these lighter values are comfortably sized:

```conf
shared_buffers = 8GB
effective_cache_size = 24GB
maintenance_work_mem = 2GB
max_worker_processes = 10
max_parallel_workers = 10
max_parallel_workers_per_gather = 4
max_parallel_maintenance_workers = 2
max_connections = 400
max_files_per_process = 4096
random_page_cost = 1.1
max_wal_size = 8GB
```

On either tier, add the bulk-load settings `setup_ubuntu.sh` also applies:

```conf
checkpoint_timeout = 30min
wal_compression = lz4
wal_buffers = 64MB
effective_io_concurrency = 200
maintenance_io_concurrency = 200
jit = off
# Leave these three out on a host that replicates or archives WAL:
wal_level = minimal
max_wal_senders = 0
synchronous_commit = off
```

See [Performance & Sizing](../operate/performance.md) for the reasoning behind these two tiers, the [bulk-load profile](../operate/performance.md#bulk-load-profile), [huge pages](../operate/performance.md#huge-pages), the [RAID0 and ext4 settings](../operate/performance.md#nvme-raid0-and-ext4), and how they interact with `carto`'s own per-session tuning.

### 3. imposm

The pipeline needs imposm 0.14 or later, which apt doesn't package. Install the official static binary (no Go toolchain needed):

```bash
cd /tmp
curl -LO https://github.com/omniscale/imposm3/releases/download/v0.14.2/imposm-0.14.2-linux-x86-64.tar.gz
tar xzf imposm-0.14.2-linux-x86-64.tar.gz
sudo install -m 755 imposm-0.14.2-linux-x86-64/imposm /usr/local/bin/imposm
imposm version
```

### 4. tippecanoe (build from source)

!!! warning "Do not `apt install tippecanoe`"
    Ubuntu 26.04's `tippecanoe` apt package is version 2.53.0 — below the pipeline's required >=2.76. Installing it will silently satisfy the package manager while leaving a version too old for some of the pipeline's export/bundler flags.

Build the current release from source instead:

```bash
cd /tmp
git clone --branch 2.79.0 --depth 1 https://github.com/felt/tippecanoe.git
cd tippecanoe
make -j"$(nproc)"
sudo make install
tippecanoe --version
command -v tile-join   # built and installed alongside tippecanoe; it has no --version flag
```

### 5. Clone the repo

`abtv2-tools/` and `rbt-schema/` are both subdirectories of this one repo, at the same fixed relative path to each other that the CLI expects, so a single clone is all `abt-tools.py` needs — `--schema-dir ../rbt-schema` resolves correctly from inside `abtv2-tools/` without any extra setup:

```bash
git clone https://github.com/ReleasableBasemapTiles/abt.git ~/abt
cd ~/abt
```

Some aux source hosts send their certificate without the intermediate that signed it. `www.acq.osd.mil` is one. wget and curl then fail with "unable to get local issuer certificate". `download` trusts the intermediates in `rbt-schema/import/aux_data/certs/` on its own (see [Auxiliary Data](../schema/aux-data.md)). To make the host's other tools trust them too, as `setup_ubuntu.sh` does:

```bash
for pem in ~/abt/rbt-schema/import/aux_data/certs/*.pem; do
  sudo openssl x509 -in "$pem" -out "/usr/local/share/ca-certificates/$(basename "${pem%.pem}").crt"
done
sudo update-ca-certificates
```

The repository is public, so the HTTPS URL needs no credentials. To clone over SSH instead, to push from the host for example, use `git@github.com:ReleasableBasemapTiles/abt.git`. With a deploy key rather than an account-wide SSH key, add a `Host` alias to `~/.ssh/config`:

```text
Host abt
    HostName ssh.github.com
    Port 443
    User git
    IdentityFile ~/.ssh/id_ed25519_abt
    IdentitiesOnly yes
```

...then clone using the alias as the hostname instead of `github.com`:

```bash
git clone git@abt:ReleasableBasemapTiles/abt.git ~/abt
```

`setup_ubuntu.sh` clones only when it isn't run from a checkout, and its `ABT_REPO` defaults to this alias-based URL. Set `ABT_REPO` to the HTTPS URL on a host with no such alias (see [Configuration](configuration.md#setup_ubuntush-environment-variables)).

### 6. GDAL / Python environment

GDAL/`ogr2ogr` >=3.9.2 is required. The pipeline only runs GDAL's command-line tools (`ogr2ogr`, `ogrinfo`), never its Python bindings, and Ubuntu 26.04's GDAL 3.12.2 would do for those on their own. `abtv2-tools/env.yaml` still installs its own GDAL, pinned together with `proj>=9.8`, which the non-3857 projections need so that `ogr2ogr` and `pyproj` agree with PostGIS (see [Overture Buildings](../pipeline/overture.md#proj-version-agreement)), and the Python packages `abt-tools.py` imports. Use conda/Miniforge for it:

```bash
cd /tmp
curl -L -O https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
bash Miniforge3-Linux-x86_64.sh -b -p "$HOME/miniforge3"
source "$HOME/miniforge3/etc/profile.d/conda.sh"
conda init bash
exec bash   # reload shell so `conda` is on PATH
```

Then, from your `abtv2-tools` checkout (step 5):

```bash
cd ~/abt/abtv2-tools
conda env create -f env.yaml
conda activate abtv2
ogr2ogr --version
```

See [Configuration](configuration.md) for the alternative `requirements-dev.txt` (pip) path, which exists for tests/CI rather than as a runtime alternative to this conda env.

### 7. Rust, `abt-vundler` and `abt-tilejoin`

The [`vundler`](../pipeline/vundler.md) stage runs `abt-vundler`, a Rust binary built from this repo's `abtv2-tools/vundler-rs/`, from `PATH`. `bundler --join-tool tilejoin-rs` runs [`abt-tilejoin`](../reference/tilejoin-rs.md), built from `abtv2-tools/tilejoin-rs/`, the same way. Skip `abt-vundler` if you'll never convert a bundle to an Esri Compact Cache, and `abt-tilejoin` if you'll only join with `tile-join`, the default.

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable
source "$HOME/.cargo/env"
cd ~/abt/abtv2-tools/vundler-rs
cargo build --release
sudo install -m 755 target/release/abt-vundler /usr/local/bin/abt-vundler
abt-vundler --version
cd ~/abt/abtv2-tools/tilejoin-rs
cargo build --release --locked
sudo install -m 755 target/release/abt-tilejoin /usr/local/bin/abt-tilejoin
abt-tilejoin --version
```

`rusqlite` compiles its own bundled SQLite, so `build-essential` from step 1 is the only native dependency.

Build `abt-tilejoin` from inside its own directory, as above, and not with `--manifest-path`. cargo reads the SQLite build flags in the crate's `.cargo/config.toml` from the directory it runs in, and a binary built without them joins several times slower at many threads. [tilejoin-rs](../reference/tilejoin-rs.md#building) has the detail.

### 8. AWS CLI and duckdb (optional)

Only [`init.sh`](../walkthroughs/init-sh.md) needs these: the AWS CLI on every run, to download the [contours](../walkthroughs/init-sh.md#contours), unless `--contours` names local files, and both for `--overture`. `abt-tools.py` needs neither: [`publish`](../pipeline/publish.md) reaches S3 through boto3. On an arm64 host, use `awscli-exe-linux-aarch64.zip` and `duckdb-cli-linux-arm64.tar.gz`. duckdb 2.0 renamed its archive; a 1.x release has `duckdb_cli-linux-<arch>.zip` instead:

```bash
cd /tmp
curl -sSL https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o awscliv2.zip
unzip -q awscliv2.zip && sudo ./aws/install
aws --version
curl -fsSL https://github.com/duckdb/duckdb/releases/latest/download/duckdb-cli-linux-amd64.tar.gz -o duckdb-cli.tar.gz
tar -xzf duckdb-cli.tar.gz && sudo install -m 755 duckdb /usr/local/bin/duckdb
duckdb --version
```

### 9. pmtiles CLI (optional)

The [`pmtiles`](../pipeline/pmtiles.md) stage runs the `pmtiles` CLI from `PATH`, and [`init.sh`](../walkthroughs/init-sh.md) won't start without it when 3857 or 4087 is listed. Skip this step if you'll never build a PMTiles archive. On an arm64 host, use `go-pmtiles_1.31.2_Linux_arm64.tar.gz`:

```bash
cd /tmp
curl -fsSL https://github.com/protomaps/go-pmtiles/releases/download/v1.31.2/go-pmtiles_1.31.2_Linux_x86_64.tar.gz -o pmtiles.tar.gz
tar -xzf pmtiles.tar.gz pmtiles && sudo install -m 755 pmtiles /usr/local/bin/pmtiles
pmtiles version
```

### 10. Verify everything

```bash
echo "python:      $(python --version)"
echo "psql:        $(psql --version)"
echo "postgis:     $(psql -d rbt -U rbt -h 127.0.0.1 -tAc 'SELECT postgis_version();')"
echo "gdal/ogr2ogr: $(ogr2ogr --version)"
echo "imposm:      $(imposm version)"
echo "tippecanoe:  $(tippecanoe --version)"
echo "tile-join:   $(command -v tile-join)"
echo "aria2c:      $(aria2c --version | head -n 1)"
echo "sqlite3:     $(sqlite3 --version)"
# The optional tools of steps 7 to 9, if you installed them:
echo "abt-vundler: $(abt-vundler --version)"
echo "abt-tilejoin: $(abt-tilejoin --version)"
echo "aws:         $(aws --version)"
echo "duckdb:      $(duckdb --version)"
echo "pmtiles:     $(pmtiles version)"
```

You'll be prompted for the `rbt` role's password by the `psql` line above unless you export `PGPASSWORD` first.

## Where to go next

- [Configuration](configuration.md) — the full `setup_ubuntu.sh` environment-variable reference, `--schema-dir` validation, and Postgres connection options.
- [Performance & Sizing](../operate/performance.md) — the hardware tiers, how Postgres, the kernel and the RAID0 array are tuned, and how `carto` scales itself.
- [Norway walkthrough](../walkthroughs/norway.md) and [Planet walkthrough](../walkthroughs/planet.md) — running the pipeline end to end, stage by stage, once a host is provisioned.
- [init.sh Orchestrator](../walkthroughs/init-sh.md) — the production build: every stage, three projections and the release, in one script.
- [Troubleshooting](../operate/troubleshooting.md#setup_ubuntush) — `setup_ubuntu.sh` failures, and the pipeline's.
