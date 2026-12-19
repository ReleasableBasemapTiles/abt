# Carto SQL

`carto_sql/` holds the numbered SQL scripts, `000_update_aux_geom.sql` to
`099_update_geometry.sql`, that read `osm.*`/`aux_data.*` and build every
`export.*` table — always as a
`CREATE MATERIALIZED VIEW` (zero plain `CREATE VIEW` objects under `export`;
every layer's data is materialized at [Carto](../pipeline/carto.md) time, not
read live at export time). Every script's own header comment (`LAYER`/
`Sources`/`Intermediates`, see [Script headers](adding-a-layer.md#script-headers))
is parsed to build the [Database Schema](database.md) page — a by-theme,
source-to-view trace through every `export.*` view. The
[execution graph](#execution-graph) at the end of this page lists every script.

To add or change a script, follow [Adding a Layer](adding-a-layer.md).

Each script follows the same shape: a header comment naming the
layer/schema/sources, then one or more

```sql
BEGIN;
DROP ... CASCADE;
CREATE MATERIALIZED VIEW ...;
CREATE INDEX ...;
COMMIT;
```

blocks. Numeric filename prefixes control ordering; gaps are fine (no `002`
or `016`, `031` only exists as `.skip`'d — see
[Adding a Layer](adding-a-layer.md)).

!!! warning "Scripts must be safe to re-run"
    `carto` always redoes the full stage from scratch — the
    `DROP ... IF EXISTS ... CASCADE` at the top of every block is what makes
    that safe.

## Prefix and suffix

`000_update_aux_geom.sql`/`001_set_schema.sql` (prefix) and
`099_update_geometry.sql` (suffix) always run first/last, sequentially. The
prefix normalizes every `aux_data.*` table's geometry column (renames to
`geometry`, reprojects 3857→4326, indexes), creates the helper functions
that more than one script calls, and (re)creates the `export` schema; the
suffix does the same normalization pass over `export.*` once every layer has
been built. A function that two scripts share belongs in the prefix: defined
in one layer script, it would tie the other script to that script's group.

Example (`001_set_schema.sql`, abridged):

```sql
BEGIN;
CREATE OR REPLACE FUNCTION public.ZRes(z integer)
RETURNS float
LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE
AS $func$
SELECT (40075016.6855785 / (256 * 2^z));
$func$;
COMMIT;
```

## `execution_plan.yml`

Declares which of the remaining scripts can run concurrently against
Postgres. `abt-tools.py carto` uses it only when `-n/--carto-concurrency` is
above 1. Without the file, or at `-n 1` (the default below 12 vCPUs), it runs
every script in strict filename order.

Under `groups`, each inner list is one group. Different groups run
concurrently; the scripts inside a group run one after another. Nearly every
script is a group of its own, because it reads only `osm.*` and `aux_data.*`
and writes its own tables. The one ordered group is `007_builtup_area.sql`
then `009a_land_cover_small.sql`: `009a` clips its land cover by
`landuse.builtuparea_overture`, which `007` creates. Groups start in the
order listed, so the list puts the longest-running scripts first. The
[execution graph](#execution-graph) below is generated from the file and
shows every group as it is today.

It also lists every custom schema (`water`, `transportation`, `landuse`,
`landcover`, `infrastructure`, `aeroway`, `dam`, `poi`) and extension
(`dblink`, `pg_trgm`) these scripts create or use, so they're created once
up front instead of racing across concurrent sessions the first time.

An optional `weights:` map gives a script a larger share of the host when
groups run concurrently (default 1; a group's weight is its heaviest
script's). The share sets the `abt.dissolve_shards` and
`abt.parallel_workers_per_gather` GUCs that group's connections get — see
[Performance & Sizing](../operate/performance.md#carto-concurrency-and-its-gucs):

```yaml
weights:
  009_land_cover.sql: 2
  005a_water_polygon.sql: 2
```

Update the file whenever `carto_sql` changes. The comments at the end of the
file give the rules in full; in short:

- A new script that reads only `osm.*`/`aux_data.*` and writes its own
  tables gets a group of its own.
- A new script that reads or writes a table or function another script
  creates goes in that script's group, after it. Sharing only a schema name
  doesn't count.
- A new custom schema goes in `custom_schemas`, and a new extension in
  `extensions`.
- A deleted, renamed or `.skip`'d script comes out of its group, and out of
  `weights` if it has an entry there.

When `carto` runs the groups, it first checks `execution_plan.yml` against
the `*.sql` files present. A script on disk but missing from the plan, a
plan entry with no matching file, a duplicate, or a weight for a script
that isn't in any group fails the run before any script starts, rather than
silently building an incomplete tileset. At `-n 1`, `carto` runs every
script in filename order and never compares the plan with the files.
`pytest tests`, from the repo root, runs the same check on the real schema
(see [Testing](../project/testing.md)), so a drifted plan fails CI whichever
mode a build would use.

## More views than are tiled

**`carto_sql` can produce more `export.*` views than are actually tiled.**
`025_sports.sql` builds `export.golf_course` and `export.sports_ground`, but
neither has a matching `export/*.json`. Every file in `export/` does have a
matching `CREATE MATERIALIZED VIEW export.<layer_id>` somewhere in
`carto_sql`, but the reverse isn't guaranteed. The
[Database Schema](database.md) overview counts both.

!!! note "The binding is by name, and checked in one direction"
    An `export/*.json` file's `layer_id` field names the `export.<layer_id>`
    view it tiles. `pytest tests` (see [Testing](../project/testing.md)),
    which CI runs, fails if a `layer_id` has no view. The reverse isn't
    checked: a view with no config is built and simply never tiled. See the
    [Layer Registry](layers.md) and [Export](../pipeline/export.md).

## `carto_sql/static_data/`

A second, unrelated "static data" concept from the top-level
[`static_data/`](aux-data.md#static_data-bundled-local-data-files):
standalone SQL that seeds a table directly via plain `INSERT` statements,
bypassing download/extract/`ogr2ogr` entirely. Because `carto`'s script
discovery globs `carto_sql/*.sql` non-recursively, nothing in this subfolder
ever runs automatically — it's a manual alternative for seeding
`aux_data.ne_physical_centerlines` with plain `psql`.

See [Performance & Sizing](../operate/performance.md) for the
concurrency/sizing angle and [Carto](../pipeline/carto.md) for the CLI
command itself.

## Execution graph

Generated from `carto_sql/execution_plan.yml` at doc-build time — always in sync with the actual file.

<!-- CARTO_DAG_START -->
```mermaid
flowchart TD
    setupSchemas["create schemas/extensions up front:<br/>water, transportation, landuse, landcover, infrastructure, aeroway, dam, poi, dblink, pg_trgm"]
    prefix01["000_update_aux_geom"]
    setupSchemas --> prefix01
    prefix02["001_set_schema"]
    prefix01 --> prefix02
    subgraph groupsBox ["32 groups -- concurrent, up to --carto-concurrency at a time"]
        group01["009_land_cover (weight 2)"]
        group02["005a_water_polygon (weight 2)"]
        group03["003_road"]
        group04["017_utility_point"]
        group05["023_military"]
        group06["007_builtup_area then 009a_land_cover_small"]
        group07["004_railway"]
        group08["032_poi"]
        group09["005b_water_line"]
        group10["006_geonames_hydrographic"]
        group11["008_glacier"]
        group12["010_park"]
        group13["011_lock"]
        group14["012_port"]
        group15["013_pipeline"]
        group16["014_energy"]
        group17["015_grain_storage"]
        group18["018_powerline"]
        group19["019_power_station"]
        group20["020_pumping_station"]
        group21["021_aeroway"]
        group22["022_dam"]
        group23["024_cemetery"]
        group24["025_sports"]
        group25["026_places"]
        group26["027_admin"]
        group27["028_ferry"]
        group28["029_physical_labels"]
        group29["030_pier"]
        group30["033_culvert"]
        group31["034_barrier"]
        group32["035_bathymetry"]
    end
    prefix02 --> groupsBox
    suffix01["099_update_geometry"]
    groupsBox --> suffix01
```

32 groups (from `execution_plan.yml`) run concurrently, up to `-n/--carto-concurrency` at a time, between a 2-script sequential prefix and a 1-script sequential suffix. A group that lists more than one script runs them in order ("then" in the diagram). Custom schemas/extensions are created once up front, before the prefix runs: `water`, `transportation`, `landuse`, `landcover`, `infrastructure`, `aeroway`, `dam`, `poi`, `dblink`, `pg_trgm`.
<!-- CARTO_DAG_END -->

## See also

- [Schema Reference Overview](index.md)
- [OSM Mappings](osm-mappings.md) and [Auxiliary Data](aux-data.md) — the upstream sources these scripts read
- [Adding a Layer](adding-a-layer.md) — the `.skip` convention and the full new-layer workflow
