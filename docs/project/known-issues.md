# Known Issues

Every finding from the four code reviews that is still open, with its status. Each numbered item was checked against the code on 2026-12-17.

The review pages are records of what was found on their dates, and they aren't updated as items close. This page is. **When you close an item, change its row here in the same pull request.** When you find a new one and can't fix it, add a row.

| Prefix | Review |
|---|---|
| R | [First review](code-review-findings.md) |
| a plain number | [September 2026](code-review-2026-09.md#recommended-not-implemented), its "Recommended, not implemented" list |
| L, O, P1 to P10 | [November 2026](code-review-2026-11.md): reliability, onboarding, performance |
| P11 to P35 | [December 2026](code-review-2026-12.md): performance |

## Don't fix in passing

These wait on a decision, or change what a tile holds. Raise them; don't change them as part of other work.

| ID | Issue | What it waits on |
|---|---|---|
| R5 | Every `PGConfig` query method except `table_sizes` leaks a connection per call: psycopg2's `with conn:` commits but doesn't close. | A decision on connection handling |
| R7 | `additional_flags` and `load_options` strings are split on spaces, not with `shlex.split`. | A decision: quoting would change how existing configs parse |
| R8 | `layer_id` and attribute names go into SQL identifiers unescaped. The config is static, so the risk is low. | A decision on a format rule for names |
| R9 | Loggers don't create their log directory; every caller has to. | A decision |
| R10 | Loggers are cached for the whole process by stage and name, so a later call with another directory keeps writing to the first. | A decision |
| L6 | `imposm -deployproduction` keeps the previous import in the `backup` schema, and nothing removes it. | Whether the previous import is a rollback path worth a second copy of the OSM tables |
| L13 | The tile metadata's licence list omits NGA GeoNames, USGS, the LSIB and DISDI/MIRTA. | Each source's terms, confirmed by someone who can speak for them |
| — | `init.sh` bundles the contours into every build, and nothing names the elevation data they were made from: not the `attribution` or `license` in `tile-metadata/metadata.py`, and so not the bundle's metadata or the [data sources](../overview/data-sources.md) page. | The contours' source dataset and its terms, from whoever builds the tilesets |
| P30 | PostgreSQL 18's default data checksums add WAL that `wal_level=minimal` otherwise avoids. | Whether a build cluster needs corruption detection |
| P32 | `PG_CRASH_UNSAFE` defaults to `false`. | Whether a power cut may cost a re-import |
| — | [SQL that changes the output](code-review-2026-09.md#sql-that-changes-the-output): all of September's list. It names `003`, `006`, `014`, `018`, `020`, `021`, `022`, `024`, `026` and `027`, the area units in `005a` and `009`, the scopes to confirm in `010` and `019`, and the `lanes` column in `import/osm/highway_linestring.yml`. | A product decision on each |
| — | `inland_water_intermittent_polygon` filters on `z_level` and doesn't export it, so the layer is empty below z8. See [December](code-review-2026-12.md#report-only). | Whether z5 to z7 should show intermittent water |
| — | `ABT_REPO` in `setup_ubuntu.sh` defaults to an SSH alias, which a host without that alias can't clone from. | Whether any host still depends on the deploy-key alias |
| — | The project's name: the README expands ABT as "Releasable/Army Basemap Tiles", and the bundler's fallback tileset name is "Army Basemap Tiles". | One name |

R1 to R3 stand by design and aren't open: an orphaned `map` row gives an empty bundle file in Rust, bundle filenames grow past `R####C####` at zoom 17, and a missing `metadata` table is an error.

## Reliability

From [November](code-review-2026-11.md#reliability), where each has its location and a recommendation.

| ID | Issue | Status |
|---|---|---|
| L2 | `export` skips a layer whose `.fgb` or `.mbtiles` exists, whatever `carto` run or config produced it. | Open |
| L5 | `summary.json` is written once, at the end, so a killed run leaves no record of what finished. | Partly done: the write is atomic |
| L7 | Sequential `carto`, the default below 12 vCPUs, sets no `abt.*` settings, so `005a` and `009` each start 16 dissolve workers, and it never creates the plan's extensions. | Open |
| L8 | `setup_ubuntu.sh` installs imposm, tippecanoe, DuckDB, micromamba and the AWS CLI at their newest version. | Partly done: refs can be commits and what was built is recorded. The newest-release default is deliberate |
| L9 | Nothing checks tool versions, extensions, the connection or free disk before a build starts. | Open |
| L14 | Every `setup_ubuntu.sh` run restarts Postgres. | Open |
| L15 | Ctrl-C lets queued tasks start, and SIGTERM orphans imposm and tippecanoe. | Open |
| L16 | Actions are pinned by tag, and nothing lints Python or runs clippy or rustfmt. | Partly done: every job has a time limit |
| L17 | Config keys are read with `.get()`, so a misspelled key silently takes its default. | Open |
| L18 | Geofabrik extracts aren't checked against their `.md5`, aux URLs carry no checksum, and the land cover extract downloads from a personal Hugging Face account. | Open |

More limits without a number are in [November's "Noticed while fixing"](code-review-2026-11.md#noticed-while-fixing) and [September's "Latent problems and limitations"](code-review-2026-09.md#latent-problems-and-limitations). They weren't each rechecked for this page. The ones most likely to matter:

- `init.sh --from` takes only `download` or `export`, so a build can't restart between them.
- The `init.sh` lock is on the run directory, not the database.
- The `dblink` connection strings name no user, and work because the role is a superuser and the local socket admits `postgres`.
- `shellcheck` has findings in the Overture scripts, so CI doesn't lint them.
- `vundler` writes no `summary.json`.

## Performance

No planet build has been timed, so every gain in the reviews is an estimate. Read the `duration_s` values in a build's `summary.json` files before you act on any of these.

### Where the hours probably are

| ID | Issue | Status |
|---|---|---|
| 1 | The building import takes every OSM building, and only `017` and `023` read a sliver of it. September has a [trimmed mapping](code-review-2026-09.md#a-trimmed-building-mapping). | Open |
| 3 | `init.sh` exports every layer from PostGIS three times, once per projection. | Open |
| 5, P1 | Every tippecanoe uses all cores, and `init.sh` runs up to 36 at once. | Open |
| 6 | The largest layers are one `ogr2ogr` and one tippecanoe run each. | Open |
| P20 | `carto`'s CPU budget slows only the scripts that read it, and leaves the two longest at 8 of 16 shards. | Open |
| P2 | `init.sh` passes `ABT_JOBS` (12) to every stage, which overrides the CLI's host-scaled defaults. | Open |

### `carto` and SQL

| ID | Issue | Status |
|---|---|---|
| 7 | `005a`'s ocean and intermittent-water work, and `009`'s second phase, run serially inside their scripts. | Open |
| 8 | Smaller SQL costs: `005b`'s classification lookups, `012`'s quadratic `EXISTS`, `003`'s extra scan. | Partly done: `003`'s unused `geom_len` is gone (P14) |
| 9, P23 | 192 indexes on export views and at least 16 on intermediate tables that almost nothing reads. | Open |
| P3, P24 | Each dissolve worker scans the whole source to find its shard, and a fan-out ends when its slowest shard does. | Open |
| P4 | Only five scripts set `work_mem`. | Partly done: `setup_ubuntu.sh` sets a server-wide value |
| P7 | Nothing runs `ANALYZE` after an import, and few scripts analyze the tables they go on to join. | Open |
| P9 | The largest layers sit on disk two or three times until export finishes. | Open |
| P21 | `009`'s passthrough is one serial insert per level. | Open |
| P22 | `default_toast_compression` is `pglz`. | Open |
| P25 to P29 | Per-script costs in `017`, `026`, `035`, `022`, `027`, `024`, `009a`, `005a` and `005b`. | Open |
| P35 | `carto` records a time per script and nothing finer. | Open |

### Host, orchestration and download

| ID | Issue | Status |
|---|---|---|
| 2 | Eight imposm tables and four aux tables are imported and never read. September's list of ten and five predates `034_barrier.sql` and a DISDI change. | Open |
| 4 | `init.sh` waits for every projection's export before bundling any. | Open |
| 10 | imposm reads and writes in one invocation, and Overture is sharded once per projection. | Open |
| P6 | Worker defaults use `os.cpu_count()`, which ignores cgroup limits, and `carto` never checks `max_connections`. | Open |
| P8 | Every Overture shard worker installs DuckDB's spatial extension, and tiling waits for all sharding. | Partly done: `setup_ubuntu.sh` installs the extension once |
| P10 | `aria2c` has no retry or slow-mirror flags. | Partly done: allocation and the cursor page size are set |
| P31 | The Overture job runs at the same priority as the import. | Open |
| P33 | SQLite's cache is sized for one `tile-join`, and `init.sh` runs three. | Open |
| P34 | `publish --execute` moves one file at a time. | Open |
| — | `abt-vundler` builds without LTO. Small, since it is I/O-bound. | Open |

The [Rust Assessment](rust-assessment.md) covers one more candidate, a Rust replacement for `tile-join`, and the measurement that would justify building it. Its prototype is in the tree as `abt-tilejoin`, and `bundler --join-tool tilejoin-rs` runs it so that the measurement can be made on a real build. It is experimental and `tile-join` stays the default: [tilejoin-rs](../reference/tilejoin-rs.md#limits) lists what it leaves out and what hasn't been measured.

## Onboarding

From [November](code-review-2026-11.md#onboarding).

| ID | Issue | Status |
|---|---|---|
| O2 | `init.sh` always builds the planet at zoom 13, so it can't build an extract. | Open |
| O6 | There's no style, viewer command or screenshot. | Open |
| O7 | No `[project]` table or entry point, so the CLI runs only as `python abt-tools.py` from one directory. | Open |
| O8 | Adding a layer touches five to nine files, with no template. | Partly done: [Adding a Layer](../schema/adding-a-layer.md) is one checked procedure. No scaffold or `validate-schema` command yet |
| O9 | `carto` has no `--only` or `--from`. | Open |
| O10 | No page gives a stage's time, disk or RAM. | Open: needs one timed build |
| O11 | No `--dry-run` that prints what a stage would run. | Open |
| O12 | No container path for small extracts. | Open |
| O13 | 58 of 62 layer descriptions and 216 of 251 attribute descriptions are empty. | Open |
| O14 | Public names carry typos (`cli_impoter`, `init_carto_runer`), and there are two `prep_aux` functions. | Open |
| — | Nine `.cursor/plans/` files are tracked though `.gitignore` excludes the directory. | Open |

## Known doc drift

None known as of 2026-12-17.

If you find prose that disagrees with the code and can't fix it in the same change, list it here with the page and the date. Trust code and config over prose.
