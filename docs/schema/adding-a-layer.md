# Adding a Layer

A layer is an `export.<layer_id>` materialized view that a `carto_sql` script builds, plus an
`export/*.json` file that says how to tile it. Adding one touches several files under
`rbt-schema/` and one under `docs/_hooks/`. The steps below list them in order, and
[Verify](#verify) says how to check the result. Paths are relative to `rbt-schema/` unless they
start with `docs/` or `tests/`.

## Adding a layer

1. **Load the source data.**
    - From OSM: add `import/osm/<table>.yml`, an imposm mapping (see
      [OSM Mappings](osm-mappings.md)). It loads as `osm.osm_<table>`.
    - From another dataset: add `import/aux_data/<name>.json` (see
      [Auxiliary Data](aux-data.md)). Each of its `aux_load` entries loads as
      `aux_data.<aux_layer_name>`.
2. **Load every tag key the SQL reads.** imposm drops each tag that no mapping loads while it
   reads the PBF, so a `tags -> 'key'` lookup in `carto_sql`, or a mapping filter on a key no
   mapping loads, reads NULL with no error. List such a key under `tags: include:` in
   `import/imposm_base.yml` (see
   [Which tags imposm keeps](osm-mappings.md#which-tags-imposm-keeps-importimposm_baseyml)).
3. **Write the transform.** Add a numbered `carto_sql/NNN_<name>.sql` that reads the source
   tables and creates `export.<layer_id>` as a materialized view with a `gist` index on
   `geometry`.
    - Start it with the header comment described under [Script headers](#script-headers).
    - Make it re-runnable, because `carto` rebuilds everything on every run. Each block follows
      `BEGIN; DROP … IF EXISTS … CASCADE; CREATE MATERIALIZED VIEW export.…; CREATE INDEX … USING
      gist (geometry); COMMIT;`.
    - If it reads `abt.dissolve_shards`, compute the shard column with
      `COALESCE(current_setting('abt.dissolve_shards', true)::int, 16)`, never a literal `% 16`.
4. **Give the script a theme.** Add its name (`NNN_<name>`, without `.sql`) to one of the themes
   in `THEMES` in `docs/_hooks/gen_db_schema.py`. The [Database Schema](database.md) page is
   grouped by it.
5. **Add the script to the execution plan,** `carto_sql/execution_plan.yml` (see
   [Carto SQL](carto-sql.md#execution_planyml)).
    - Give it a group of its own, unless it reads a table or function that another script
      creates. Then put it after that script, in the same group.
    - List a new custom schema under `custom_schemas`, and a new extension under `extensions`.
6. **Describe the tiling.** Add `export/<layer_id>.json` whose `layer_id` names the view (see
   the [field reference](#field-reference)).
7. **Credit a new source.** If the layer brings in a dataset the tileset didn't use before, add
   its licence to `license` and its credit to `attribution` in `tile-metadata/metadata.py` (see
   [Tile Metadata](tile-metadata.md)).
8. **[Verify](#verify),** and commit the pages the docs build regenerates.

## Verify

Run these four checks in order. The first three need no Postgres.

### 1. Run the root tests

```bash
pytest tests        # from the repository root
```

It fails if an `export/*.json` `layer_id` has no `export.<layer_id>` view, if
`execution_plan.yml` doesn't list every script exactly once, if a group script creates a schema
or extension the plan doesn't list, if a script reads a table or function that a script outside
its group creates, if a `-- Sources:` header doesn't match the tables the SQL reads, if a script
shards by a literal count, or if a tag key that the SQL or a mapping filter reads isn't loaded. CI runs it on every pull request that touches
`rbt-schema/` (see [Testing](../project/testing.md)).

### 2. Run the offline schema check

It repeats the plan and `layer_id` checks and adds the header and `THEMES` check, without a docs
build. Run it from `abtv2-tools/`:

--8<-- ".claude/rules/schema.md:schema-check"

### 3. Build the docs and commit the regenerated pages

```bash
mkdocs build --strict        # from the repository root
git status -- docs/
```

The build regenerates [Database Schema](database.md), the [Layer Registry](layers.md), the
execution graph in [Carto SQL](carto-sql.md#execution-graph) and, for a new aux source or
licence, [Data Sources & Licensing](../overview/data-sources.md). Commit what changed together
with the files that caused it: the Docs workflow fails a pull request that leaves a generated
page stale. [Running the suites locally](../project/testing.md#running-the-suites-locally) has
the environment the build needs.

### 4. Build a small extract

The [Norway walkthrough](../walkthroughs/norway.md) is a complete, copy-pasteable `download`,
`import`, `carto`, `export` sequence on a small extract. Two things to know while iterating:

- A change to an imposm mapping or to `imposm_base.yml` takes effect only after a fresh import:
  `abt-tools.py import -d osm -f`.
- `abt-tools.py debug_aux_import` loads one `import/aux_data/*.json` file on its own (see
  [Import](../pipeline/import.md)).

## Changing or disabling a layer

**Changing only how a layer tiles** (zoom range, attributes, filter): edit its `export/*.json`
file only. No `carto_sql` or database change is needed, since
[Export](../pipeline/export.md) reads straight from the `export.<layer_id>` view that is already
built. The docs build regenerates the [Layer Registry](layers.md); commit it.

**Disabling a layer:** rename its `carto_sql/*.sql` and/or its `export/*.json` to add a trailing
`.skip`, as below.

## The `.skip` convention

Appending `.skip` to a `carto_sql/*.sql` or `export/*.json` filename takes it out of the
`*.sql` and `*.json` globs in `DataSchema` (`abtv2-tools/abt/schema.py`) without deleting the
file. That disables a layer and keeps its SQL and config for reference, or to enable again.

A skipped script counts as deleted everywhere else, so also remove it from:

- `carto_sql/execution_plan.yml`: its group, and its entry under `weights` if it has one. A
  weight for a script that is in no group fails the plan check.
- `THEMES` in `docs/_hooks/gen_db_schema.py` (see [Script headers](#script-headers)).

!!! note "Where it is used today"
    `carto_sql/031_building.sql.skip` and `export/building_polygon.json.skip`
    disable the OSM-derived `building_polygon` layer in favor of the
    [Overture Buildings](../pipeline/overture.md) pipeline.

## Script headers

The docs build parses each `carto_sql` script's header comment to generate
the [Database Schema](database.md) page (`docs/_hooks/gen_db_schema.py`). A
script that builds a layer opens with a header like this one, trimmed from
`carto_sql/005a_water_polygon.sql`:

```sql
-- =============================================================================
-- LAYER: Water — Polygons
-- Schema:        export
-- Intermediates: water.water_surface
--                water.valid_ocean
-- Sources:       osm.osm_water_polygon
--                aux_data.osm_ocean
-- =============================================================================
```

- `-- LAYER:` names the layer. The build finds the header by this line.
- `-- Schema:` names the schema the layer's views land in, normally `export`.
- `-- Intermediates:` lists the intermediate tables the script builds along
  the way, such as `water.water_surface`. Leave the line out if there are
  none.
- `-- Sources:` lists the `osm.*` and `aux_data.*` tables the script reads.
  `pytest tests` fails when the list and the tables the SQL reads differ, so
  update it when the script's sources change.

A field continues onto the following `--` lines, one table per line. The
header ends at the closing `-- ===` line.

Each layer script also needs an entry in `THEMES` in the same hook, which
groups the page by theme. A script that builds no layer of its own, like
the sequential prefix and suffix scripts `000_update_aux_geom`,
`001_set_schema`, and `099_update_geometry`, has no `-- LAYER:` line.
List it in `NON_LAYER_SCRIPTS` in the hook instead of `THEMES`.

!!! warning "`mkdocs build --strict` enforces this"
    The docs build fails if a script has neither a `-- LAYER:` header nor a
    `NON_LAYER_SCRIPTS` entry, if a layer script is missing from `THEMES` or
    listed there twice, or if `THEMES` names a script that no longer exists,
    including one you've disabled with `.skip`.

## `export/*.json` field reference { #field-reference }

Each `export/*.json` config feeds `TileLayer`
(`abtv2-tools/abt/export/tile_layer_model.py`), which builds the `ogr2ogr`
and `tippecanoe` commands for that layer. The [Layer Registry](layers.md) lists the values
every layer has today.

| Field | Required | Meaning |
|---|---|---|
| `layer_id` | yes | The `export.<layer_id>` view to read, and the layer's name in the tiles. The field is what counts, not the filename: `adm0_labels.json` has `layer_id` `adm0_label`. |
| `geometry_type` | yes | `polygon`, `linestring` or `point`. |
| `description` | no | Free text. The pipeline doesn't read it. |
| `attributes` | no | The view's columns to carry into the tiles, each `{"name", "type", "description"}`. `name` must be a column of the view. `type` is `string` (the default), `int`, `float` or `bool`. They become tippecanoe's `-y` and `-T` flags. With no attributes the layer is tiled with `-X`, geometry only. |
| `source_attribution` | no | Free text. The pipeline doesn't read it. |
| `tippecanoe_options.minimum_zoom` | no (default 0) | An integer from 0 to 24: tippecanoe's `-Z`. |
| `tippecanoe_options.maximum_zoom` | no (default: the value of `export -z`) | An integer from 1 to 24: tippecanoe's `-z`. `export -z/--max-zoom` caps it for every layer. |
| `tippecanoe_options.additional_flags` | no | More tippecanoe flags, as one string. |
| `tippecanoe_options.filter` | no | A tippecanoe feature filter, passed as `-j`. |
| `ogr_export_options.additional_flags` | no | More `ogr2ogr` flags, as one string. |

Both `additional_flags` strings are split on single spaces, so a flag's value can't contain a
space and quoting doesn't work. The view's geometry column must be named `geometry`: `export`
selects the attributes and `geometry`, and leaves out rows whose geometry is NULL or empty.

A trimmed example, loosely based on `export/water_polygon.json`:

```json
{
    "layer_id": "water_polygon",
    "description": "",
    "geometry_type": "polygon",
    "attributes": [
        {"name": "subclass", "type": "string", "description": ""},
        {"name": "z_level",  "type": "int",    "description": ""}
    ],
    "source_attribution": "",
    "tippecanoe_options": {
        "minimum_zoom": 0,
        "maximum_zoom": 13,
        "additional_flags": "--simplify-only-low-zooms --hilbert",
        "filter": {
            "*": ["all", [">=", "$zoom", 0], ["==", "z_level", 1]]
        }
    },
    "ogr_export_options": {
        "additional_flags": "-lco SPATIAL_INDEX=NO -nlt PROMOTE_TO_MULTI"
    }
}
```

`layer_id` must match the `export.<layer_id>` materialized view
`carto_sql` built for it. `pytest tests` fails when it doesn't; see
[More views than are tiled](carto-sql.md#more-views-than-are-tiled).

## See also

- [Schema Reference Overview](index.md)
- [OSM Mappings](osm-mappings.md) and [Auxiliary Data](aux-data.md) — the two ways a layer's source data can enter Postgres
- [Carto SQL](carto-sql.md) — the transform step every layer passes through
- [Testing](../project/testing.md) — what the offline checks and CI cover
- [Norway walkthrough](../walkthroughs/norway.md) — the recommended way to validate a change
