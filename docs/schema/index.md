# Schema Reference

`rbt-schema` is the schema/config half of the ABT monorepo. It contains **no
executable pipeline code of its own** (a couple of standalone shell scripts
under `scripts/overture/` aside) — every file described in this section is
read by the [`abtv2-tools`](../overview/architecture.md) CLI, `abt-tools.py`,
which is pointed at this directory via `--schema-dir`. This section documents
the file formats it contains and how to extend them. For the pipeline stages
that actually consume these files, see the
[Pipeline Overview](../overview/pipeline.md), which links to each stage's
page.

## Which file do I edit?

| To change | Edit | See |
|---|---|---|
| Which OSM features or columns load into Postgres | `import/osm/<table>.yml` | [OSM Mappings](osm-mappings.md) |
| Which OSM tag keys survive the import, for `tags -> 'key'` lookups and mapping filters | `import/imposm_base.yml` | [Which tags imposm keeps](osm-mappings.md#which-tags-imposm-keeps-importimposm_baseyml) |
| A non-OSM dataset: its URL, format, or the layers loaded from it | `import/aux_data/<name>.json` | [Auxiliary Data](aux-data.md) |
| What a layer contains: its features, attributes, or generalization | `carto_sql/NNN_<name>.sql` | [Carto SQL](carto-sql.md) |
| Which scripts run concurrently, or how much of the host one gets | `carto_sql/execution_plan.yml` | [Carto SQL](carto-sql.md#execution_planyml) |
| How a layer is tiled: zooms, attributes carried into the tiles, tippecanoe flags, filter | `export/<layer_id>.json` | [Field reference](adding-a-layer.md#field-reference) |
| The bundle's name, attribution, licence list, or default view | `tile-metadata/metadata.py` | [Tile Metadata](tile-metadata.md) |
| The Overture buildings pipeline | `scripts/overture/` | [Overture Buildings](../pipeline/overture.md) |

A new layer touches several of these at once: follow
[Adding a Layer](adding-a-layer.md), which lists them in order and ends with
how to verify the result. Several pages of this site are generated from these
files, so most edits also mean committing a regenerated page; the same page
says which.

## Layout

| Directory | Contents |
|---|---|
| `import/osm/` | imposm3 mapping YAML — one file per OSM-derived table |
| `import/imposm_base.yml` | Optional imposm top-level settings merged into the combined mapping (`tags: include:`) — see [OSM Mappings](osm-mappings.md#which-tags-imposm-keeps-importimposm_baseyml) |
| `import/aux_data/` | Non-OSM source configs (download URL/local file, format, layers to load) |
| `static_data/` | Raw data files checked into git, referenced by `import/aux_data/*.json` via `local_path` |
| `carto_sql/` | SQL transform scripts that turn `osm.*`/`aux_data.*` into `export.*` materialized views |
| `export/` | Per-layer tippecanoe/ogr2ogr export configs, one JSON file per tile layer |
| `tile-metadata/` | `metadata.py` — descriptive metadata written into the final bundled mbtiles |
| `scripts/overture/` | Standalone Overture buildings pipeline; bypasses `abt-tools.py`/Postgres entirely |

!!! note "Required vs. conventional directories"
    `import/`, `import/osm/`, `import/aux_data/`, `export/`, and `carto_sql/`
    are required — `DataSchema` (`abtv2-tools/abt/schema.py`) validates their
    existence before anything runs:

    ```python
    required_subdirectories = [
        self.base_schema_dir / "import",
        self.base_schema_dir / "import" / "osm",
        self.base_schema_dir / "import" / "aux_data",
        self.base_schema_dir / "export",
        self.base_schema_dir / "carto_sql"
    ]
    missing = [str(d) for d in required_subdirectories if not d.exists()]
    if missing:
        error_string = f"The following directories are missing: {', '.join(missing)}"
        raise ValueError(f"Data schema directories are invalid.\n{error_string}\n{DataSchemaErrorMessage}")
    ```

    `static_data/`, `tile-metadata/`, and `scripts/` are conventions this
    particular schema uses, not things the CLI enforces —
    `tile-metadata/metadata.py` is required in practice, though: the
    [Bundler stage](../pipeline/bundler.md) fails without it.

## Data flow

```mermaid
flowchart LR
    osmYml["import/osm/*.yml<br/>imposm mappings"] --> osmSchema[("osm.* tables")]
    auxJson["import/aux_data/*.json<br/>(+ static_data/ local files)"] --> auxSchema[("aux_data.* tables")]
    osmSchema --> cartoSql["carto_sql/*.sql<br/>(filename order, or execution_plan.yml's groups)"]
    auxSchema --> cartoSql
    cartoSql --> exportSchema[("export.* materialized views")]
    exportSchema --> exportJson["export/*.json<br/>tippecanoe + ogr2ogr options"]
    exportJson --> mbtiles["per-layer .mbtiles"]
    mbtiles --> bundle["bundled/joined.mbtiles"]
    metadataPy["tile-metadata/metadata.py"] -.->|written into| bundle
    overture["scripts/overture/*.sh<br/>(standalone, no Postgres)"] -.->|"bundler -q (or init.sh --overture)"| bundle
```

!!! warning "The dotted arrows aren't run by `abt-tools.py` automatically"
    - `tile-metadata/metadata.py` is loaded and written in by the
      [Bundler stage](../pipeline/bundler.md) itself — it isn't a pipeline
      stage of its own.
    - `scripts/overture/` isn't invoked by `abt-tools.py` at all. Its output
      gets folded into the bundle later via `bundler`'s
      `-q/--additional-mbtiles` flag, either by hand or automatically via
      [`init.sh --overture`](../walkthroughs/init-sh.md). See
      [Overture Buildings](../pipeline/overture.md) for details.

## See also

- [Database Schema](database.md) — every `export.*` materialized view traced back to its `osm.*`/`aux_data.*` sources and carto-owned intermediates, generated from `carto_sql/*.sql`'s own header comments
- [OSM Mappings](osm-mappings.md) — `import/osm/`
- [Auxiliary Data](aux-data.md) — `import/aux_data/` and top-level `static_data/`
- [Carto SQL](carto-sql.md) — `carto_sql/`
- [Layer Registry](layers.md) — `export/`
- [Tile Metadata](tile-metadata.md) — `tile-metadata/metadata.py`
- [Adding a Layer](adding-a-layer.md) — end-to-end workflow, plus the `.skip` convention
