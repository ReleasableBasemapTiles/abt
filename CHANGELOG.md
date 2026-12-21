# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Add a pmtiles stage that converts a bundle to a PMTiles archive
- Add a publish stage for the S3 release layout
- [**breaking**] Convert bundles to PMTiles and publish only with --publish
- Snapshot aux downloads to S3 with --update-aux-cache
- Take an aux source from the S3 cache when its host is down
- Read the aux cache on every run and update it with --publish
- Install the newest release of each tool and upgrade on a re-run
- Install the newest PostgreSQL and PostGIS from PGDG
- Size Postgres and the kernel from the host's cores and RAM
- Tune an NVMe RAID0 workspace, ext4 and the tools' I/O settings
- Record how long the join and a publish take
- Refuse inputs that declare the same layer before joining
- Warn when SQLite was built with its shared page cache
- Add --join-tool to join with abt-tilejoin instead of tile-join
- Add --join-tool to choose between tile-join and tilejoin-rs
- Use the whole open-file limit on Linux and stop early when a join needs more
- Find the styles version when ABT_STYLES_VERSION is unset
- Install duckdb's spatial extension before the PROJ check
- [**breaking**] Keep the Postgres cluster under ABT_WORKSPACE_DIR
- [**breaking**] Download the contours from ABT_CONTOURS_S3 and bundle them into every build
- Read every projection's contours from the one ABT_CONTOURS_S3 folder

### Changed

- Install the pmtiles CLI
- Describe the pmtiles and publish stages and the release layout
- Describe the aux_data S3 cache
- Have aria2c reserve the planet file with fallocate
- Move the conda env and CI to Python 3.15
- Let the planner inline lifecycle_type
- Compute each land-cover and water expression once
- Run 005b beside 005a instead of after it
- Stop computing two columns that nothing reads
- List the tables each carto script really reads
- Tile only the Overture projections a rerun is missing
- Download the buildings parquet with the host's concurrency
- Key the cargo cache on the compiler version
- Correct comments on the clone URL, the AWS CLI and carto's settings
- Ask for a merge commit instead of a squash
- Make adding a layer one checked procedure
- Give each error its own heading and anchor
- Document the land cover extract and fetch.sh's arguments
- Describe carto's phases once and link to them
- Lead Ubuntu Setup with setup_ubuntu.sh and what a re-run does
- Say how to tell that each step worked
- List every test file and what fails each CI workflow
- Open each tab on an index page and group the operating pages
- Say that an older tool I/O settings file overrides an exported value
- Say that an explicit -p string is still test-connected
- Keep one list of the findings that are still open
- Record the December 2026 review
- Assess a Rust rewrite and measure a tile-join replacement
- Keep the tile-join replacement prototype and its benchmark scripts
- Link the Rust assessment to the prototype's source
- Move the tile-join replacement prototype to abtv2-tools/tilejoin-rs
- Cover abt-tilejoin's join and compare commands
- Compress with zlib-rs by default
- Build abt-tilejoin on the host alongside abt-vundler
- Check that a build made in the crate directory drops SQLite's shared page cache
- Build and test abt-tilejoin on every change to it
- Document abt-tilejoin and the --join-tool flag
- Move the Operate pages into docs/operate/
- Update the agent docs and move area rules into path-scoped rule files
- Have agents commit, push and open a PR when a task changes files
- List the contours' missing source and licence as a known issue

### Fixed

- Name the PG* variables a command is missing
- Apply the host's tool I/O settings to a build started outside a login shell
- Download the Overture data when AWS_PROFILE names a profile
- Open inputs whose path contains #, ? or %
- Read the inputs' metadata before joining and describe only the tiles written
- Verify www.acq.osd.mil against its IdenTrust intermediate
- Name each layer's import log <layer>_import.log

### Security

- Correct log paths, rerun behaviour and counts that had drifted

## [2.2.2] - 2026-12-15

### Changed

- Start the changelog workflow when a release is published
- Drop dead lifecycle subclasses from the road tile filter
- Generalize bathymetry for z0-z4

### Fixed

- Correct the "Rocky Mountains" spelling in physical_labels
- Import MIRTA areas from the FY25 DISDI release

## [2.2.1] - 2026-11-19

### Changed

- Skip the real DuckDB check when its spatial extension is missing
- Give every workflow job a timeout
- Fail a pull request that leaves a generated page stale
- Make the README quick start run through to a finished tileset
- Cover the failures a first build runs into
- Correct stale statements and keep the commit rules in one place
- Add the November 2026 review of onboarding, reliability and performance
- Pin Typer and rich for the docs build so a release can't change the CLI page

### Fixed

- Write summary.json under a temporary name and rename it into place
- Keep the previous bundle until the new one is complete
- Move a buildings tileset into place only once it is finished
- Refuse to start while another init.sh run holds the run directory
- Keep the Postgres password out of the setup log and quote it in SQL
- Keep the help for --additional-mbtiles the same across Typer versions

## [2.2.0] - 2026-11-09

### Added

- Drop Natural Earth urban areas from the pipeline
- Stamp the data version into the bundle metadata
- Add barrier_point and barrier_line layers
- Show cables and rail from z8/z7 and airport labels from z7
- One lifecycle scheme for road, rail, power and runway lines
- Label cities and towns with BGN conventional names
- Mark secondary national capitals with capital=1 and capital_role
- Add generalized Overture urban areas to builtup_polygon at z4-z6
- Add Overture small-scale land cover layer
- Add bathymetry_polygon depth bands from Natural Earth
- Tile small-scale land cover to z9 for a fade into OSM land cover
- Build the hosted Overture land cover extract with a standalone script
- Clip small-scale land cover by generalized built-up areas
- Add every land cover class to landcover_polygon from z7

### Changed

- Add aria2 to the conda environment
- Check the tag keys lifecycle_type() reads

### Fixed

- Place Natural Earth sea and lake labels in open water
- Check ogr2ogr's PROJ, not DuckDB's, before non-3857 builds
- Refuse a pyproj older than PROJ 9.8 as the PROJ check's reference
- Leave changelog_url empty instead of TBD
- Drop USGS names with unknown location from Null Island
- Disable GDAL's PG layer metadata to stop a parallel aux import race
- Stop empty name:en from suppressing point island labels
- Show large intermittent lakes from z5
- Label the White Sea basin and delay coastal lagoon labels
- Label Lake Powell and Lake Mead mid-lake
- Align multi-capital countries with the agreed capitals list
- Keep natural=shingle in landcover_polygon
- Qualify the hstore operator in lifecycle functions for postgres 17
- Stop bathymetry depth bands overlapping along contours
- Leave proposed and planned lines out of the road, rail, powerline and runway tiles

## [2.1.0] - 2026-09-29

### Added

- Record task durations and per-script carto timings
- Run init.sh from any checkout, add --no-upload and --help

### Changed

- Publish the MkDocs site to GitHub Pages
- Add CC0 license for the U.S. Government work
- Mirror abtv2-tools/ and rbt-schema/ to their standalone repos
- Add LICENSE and NOTICE to each mirrored directory
- Mark abt as the source of truth in the mirrored READMEs
- Document the upstream mirrors
- Check private mirrors from a clone that can read them
- Let publish overwrite a mirror main listed in the workflow
- Overwrite the abtv2-tools mirror commits ported in #2
- Point the abtv2-tools overwrite at e2ea95c
- Point the abtv2-tools overwrite at eeb8f4a
- Add CLAUDE.md and CONTEXT.md for coding agents
- Note NON_LAYER_SCRIPTS in the CLAUDE.md schema checklist
- Fix the stale python version and file counts
- Document carto script headers in the adding-a-layer walkthrough
- Correct the Bundler.metadata docstring
- Fix the stale sizing comment and README pointers in setup_ubuntu.sh
- Drop the unused sphinx packages and duplicate boto3 from env.yaml
- Render the CLI reference for a fixed 48 vCPU host
- Skip duplicate GiST builds, weight group budgets, start long poles first
- Compute each island's geodesic area once in 026
- Take each layer straight from FlatGeobuf to MBTiles, largest first
- Run OSM alongside the aux sources, extract each zip as it lands
- Tune Postgres for bulk loads and size it to the host's tier
- Skip the overture PROJ tests where rbt-schema isn't checked out
- Guard export layer names, shard counts and the carto plan against drift
- Run the Python, Rust and shell checks on pushes and pull requests
- Match the manual setup to setup_ubuntu.sh and fill in its gaps
- Correct vundler, carto order, work_mem, tile-join and export claims
- Update troubleshooting for TLS checks, reruns, bundler and abt-vundler
- Show how to run every test suite on macOS or Linux
- Add working-directory, glossary and prerequisites pages and a flag matrix
- Record the September 2026 review and track the earlier one's status
- Drop the packages nothing imports from env.yaml
- Bring CLAUDE.md and CONTEXT.md up to date with the September 2026 review
- Say carto checks the execution plan only when -n is above 1
- Drop the pg_hba.conf alternative to a superuser pipeline role
- Say setup_ubuntu.sh installs duckdb unless INSTALL_DUCKDB=false

### Fixed

- Correct the GitHub org name in clone URLs and User-Agents
- Scale 005a shard columns with abt.dissolve_shards
- Load the OSM tag keys that carto_sql and mapping filters read
- Verify TLS, write downloads and extractions atomically
- Stage FlatGeobuf and MBTiles outputs and move them into place
- Redact passwords, decode tool output leniently, quote conninfo for libpq
- Run FileGDB pre-conversion inside the import task, isolate prep failures
- Drop the no-op PRAGMA pass and the duplicate tile checks
- Correct help text and hide docstring Args from --help
- Import fieldmaps_adm2_polygons as polygons
- Print a note when a layer file or -q path is missing
- Detect an initialized data directory on non-root re-runs
- Make FORCE_REINIT_POSTGRES wipe the data directory on non-root runs
- Pass PG_PORT to the postgres superuser's psql and createdb calls
- Refuse a non-empty uninitialized data directory before stopping postgres

### Security

- Create new Postgres clusters with peer and scram-sha-256 auth instead of trust

## [2.0.0] - 2026-09-17

### Added

- Add Ubuntu setup script, bump env.yaml to Python 3.13, expand README
- Added standalone Overture buildings scripts
- Add NGA abbreviations, secondary capitals, and label refinements
- Added back missing ocean_polygon logic
- Added 'crs' metadata tag to overture building generation
- Add --max-zoom bundler flag for zoom-capped packages
- Add Overture buildings pipeline integration to init.sh
- Add MkDocs documentation site
- Add generated Database Schema page

### Changed

- Initial commit: workspace README and Ubuntu setup script
- Initial commit
- Metadata path fix
- Update env.yaml to replace libgdal-pg with libgdal in dependencies
- Adjusted aux_model to support wildcards in GDB imports
- Strip tippecanoe build metadata and honor declared bundle center
- Initial commit
- README todo
- SQL parallel optimizations
- Ocean self-intersecting polygon fix; Overture buildings tippecanoe flag adjustment
- Update road, wrailway, water, and utility layer defs. Adjusted SQL, JSON schemas, and imposm3 mappings
- Potential ocean_polygon artifacts fix; removed abandoned rail elements from export schema; added class_rank field for place conflict resolution
- Adjusted place_labels scheme to create more separation at ranks 10/11
- Rename transportation_station to transportation_station_polygon; drop abandoned railways
- Updated MIRTA download URL
- MIRTA layer name fix
- Set temp_buffers for landcover dissolve workers via dblink connstr
- Implemented z13 performance improvements (requires validation
- Admin and place name scheme adjustments
- Place and admin adjustements based on NGA feedback
- Metadata.py adjustments/cleanup
- Resolved overlapping admin0/1/2 boundary issue; correct adm0 short names
- Update docs and setup script for single-repo layout
- Document a 48 vCPU / 384GB sizing tier; add PG_MAX_CONNECTIONS
- Scale -n/--num-workers defaults to host CPU count
- Parallelize vundler's per-zoom-level mbtiles conversion
- Make dblink shard count / parallel workers configurable via GUCs
- Run independent carto_sql script groups concurrently
- Document concurrent carto/vundler execution and new failure semantics
- Enhance download functionality with aria2 integration and update setup configurations
- Update README and setup script for planet-scale processing and vundler integration
- Enhance init.sh for EPSG:3395 support and update processing steps
- Refactor init.sh and setup_ubuntu.sh for improved EPSG:3395 handling
- Enhance init.sh for S3 upload functionality and AWS credential checks
- Enhance init.sh for EPSG:4087 support and concurrent processing
- Update .gitignore files to include macOS-specific entries
- Complete test harnesses and review tasks for vundler integration
- Updated ne_physical_centerlines with new Appalachian Mts. and Rocky Mts. geometries
- Place_label ranking tweaks; rebuilt name / name_en logic to consolidate on single name field
- Syntax error correction
- Consolidate name/name_en to single English-first name field
- Syntax fix for grain_srf
- Roads, water: consolidate name/name_en to single English-first name field
- Reworked water_polygon handling to resolve simplification artifacts at small scales
- Lake America in-line label override
- Lake America in-line label override strengthening
- Overture building production alt-projections
- Consolidate name/name_en, water fixes, label overrides
- Overture building metadata update
- Made tag_crs.py standalone / removed abt module dependencies
- Building metadata
- .btis file  handling for non-3857 MBTiles
- Re-verify execution_plan.yml against upstream 3cca358
- Auto-detect monorepo root, add awscli/duckdb install stages
- Enhance setup_ubuntu.sh with auto-detection and installation options
- Bump target Python to 3.14
- Init.sh --from export flag; standardize tile output to .mbtiles
- Enhance abt-tools.py and mbtiles handling
- Overture tile.sh: raise open-file limit before invoking tippecanoe
- Cap mkdocs/mkdocs-material below their next major
- Pin to python3.13 to fix pyclipper install not available in python3.14
- Add git-cliff changelog and Conventional Commit linting

### Fixed

- Fix invalid # comment in 005a_water_polygon.sql
- Fixed admin label short name bug; Updated Overture building processing scripts and added README
- Fix status_cd type: number -> float in adm1/adm2 line exports
- Fix status_cd type to int across adm0/1/2 exports (bigint in Postgres)
- Downgrade adm0_line_supplements orphan check to WARNING
- Use current_setting('port') so connstr works on non-default ports
- Fix EPSG:4087 misalignment from DuckDB's outdated bundled PROJ

### Removed

- Removed abt_ prefix from metadata.py

[unreleased]: https://github.com/ReleasableBasemapTiles/abt/compare/v2.2.2..HEAD
[2.2.2]: https://github.com/ReleasableBasemapTiles/abt/compare/v2.2.1..v2.2.2
[2.2.1]: https://github.com/ReleasableBasemapTiles/abt/compare/v2.2.0..v2.2.1
[2.2.0]: https://github.com/ReleasableBasemapTiles/abt/compare/v2.1.0..v2.2.0
[2.1.0]: https://github.com/ReleasableBasemapTiles/abt/compare/v2.0.0..v2.1.0
[2.0.0]: https://github.com/ReleasableBasemapTiles/abt/releases/tag/v2.0.0

