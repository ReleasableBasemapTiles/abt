---
paths:
  - "rbt-schema/**/*"
  - "docs/_hooks/gen_db_schema.py"
---

# Changing `rbt-schema/`

<!-- Loaded when a file matching `paths` is read or edited. CLAUDE.md's table lists it. -->

The step-by-step procedure for adding, changing, or disabling a layer, and for verifying the
result, is `docs/schema/adding-a-layer.md`
(<https://ReleasableBasemapTiles.github.io/abt/schema/adding-a-layer/>). The rules below are what
it rests on. "The schema content model" in `CONTEXT.md` says what reads each file. Paths here are
relative to `rbt-schema/` unless they start with `docs/` or `abtv2-tools/`.

Schema files refer to each other only by name. `pytest tests`, from the repo root, checks most of
those references offline, and CI runs it on every PR that touches `rbt-schema/`. `mkdocs build
--strict` checks the headers and `THEMES`. Anything else surfaces only in a real run, so keep the
files consistent yourself:

- **Export configs name views.** The `layer_id` field in each `export/*.json` file must name an
  `export.<layer_id>` materialized view that some `carto_sql/*.sql` script creates. The field is
  what counts, not the filename: `adm0_labels.json` has `layer_id` `adm0_label`.
- **The execution plan lists every script.** Each `carto_sql/*.sql` must appear exactly once in
  `carto_sql/execution_plan.yml`. `pytest tests` checks this. `carto` checks it only when it runs
  groups (`-n` above 1); at `-n 1`, the default below 12 vCPUs, it runs every script in filename
  order and ignores the plan.
  - A new script normally gets a group of its own.
  - If it reads a table or function that another script creates, put it after that script in the
    same group.
  - A new custom schema goes in `custom_schemas`, and a new extension in `extensions`. A group
    script may create only the schemas and extensions the plan lists.
  - `weights` may name only scripts that are in a group. When you rename, remove, or `.skip` a
    script, update its weight too, or the plan check fails.
  - The comments in `execution_plan.yml` explain these rules in detail.
- **Layer scripts need a header and a theme.** Each script that builds a layer needs a header
  with `-- LAYER:`, `-- Schema:`, `-- Intermediates:`, and `-- Sources:` lines. It also needs an
  entry in `THEMES` in `docs/_hooks/gen_db_schema.py`. A script that builds no layer goes in
  `NON_LAYER_SCRIPTS` in the same file instead. If any of this is missing,
  `mkdocs build --strict` fails.
- **Scripts must be re-runnable.** `carto` rebuilds everything from scratch on every run. Each
  block follows this pattern: `BEGIN; DROP … IF EXISTS … CASCADE; CREATE MATERIALIZED VIEW
  export.…; CREATE INDEX … USING gist (geometry); COMMIT;`.
- **Load every tag key you read.** imposm drops each tag that no mapping loads while it reads the
  PBF, so a `tags -> 'key'` lookup in `carto_sql`, or a mapping filter on an unloaded key, reads
  NULL with no error. List such keys under `tags: include:` in `import/imposm_base.yml`, which
  must not define `tables`. A change takes effect only after a fresh import (`import -d osm -f`).
- **Never shard by a literal count.** A script that reads `abt.dissolve_shards` must compute its
  shard column with `COALESCE(current_setting('abt.dissolve_shards', true)::int, 16)`, not a
  literal `% 16`. Its fan-out loops stop at the setting, so a literal modulus silently drops every
  shard past it.
- **Disable a layer instead of deleting it.** Append `.skip` to the `.sql` or `.json` filename,
  then remove the script from `execution_plan.yml` (its group and any weight) and from `THEMES`.
- **Tiling-only changes stay in one file.** Changing zooms, attributes, or the tippecanoe filter
  only touches that layer's `export/*.json` file.
- **A schema change can regenerate a docs page.** `export/`, `import/aux_data/`, `tile-metadata/`
  and `carto_sql/` each feed one. Commit the regenerated page with the change:
  `.claude/rules/docs.md` has the table.

This offline check covers all three naming rules and doesn't need Postgres. Run it from
`abtv2-tools/`:

<!-- docs/schema/adding-a-layer.md includes the block between these two markers, so the check
     exists in one place. Keep the markers outside the code fence. The Docs workflow runs on a
     PR that edits this file for that reason. -->
<!-- --8<-- [start:schema-check] -->
```bash
python - <<'EOF'
import importlib.util, json, re
from pathlib import Path
from abt.carto_processing_model import CartoExecutionPlan, CartoProcessingModel
from abt.schema import DataSchema
from abt.utils.pg_config import PGConfig
s = DataSchema(base_schema_dir=Path("../rbt-schema"))
pg = PGConfig(host="-", port=0, user="-", password="-", database="-", log_path=Path("."))  # never connects
# 1. every carto_sql/*.sql is in execution_plan.yml exactly once (`pytest tests` checks this too)
CartoProcessingModel(sql_files=s.carto_sql_layers, pg_config=pg, log_dir=Path("."))._validate_plan_covers_all_files(
    CartoExecutionPlan.load(s.carto_execution_plan_path))
# 2. every export/*.json layer_id has a matching `CREATE MATERIALIZED VIEW export.<layer_id>`
views = {v.lower() for f in s.carto_sql_layers for v in re.findall(
    r"CREATE MATERIALIZED VIEW\s+(?:IF NOT EXISTS\s+)?export\.(\w+)", f.read_text(), re.I)}
bad = sorted(i for i in (json.loads(p.read_text())["layer_id"] for p in s.export_layers) if i not in views)
assert not bad, f"export/*.json layer_id with no export.<layer_id> view: {bad}"
# 3. -- LAYER: headers + THEMES coverage (what `mkdocs build --strict` enforces)
spec = importlib.util.spec_from_file_location("gen_db_schema", "../docs/_hooks/gen_db_schema.py")
hook = importlib.util.module_from_spec(spec); spec.loader.exec_module(hook); hook._generate_page()
print("schema OK")
EOF
```
<!-- --8<-- [end:schema-check] -->
