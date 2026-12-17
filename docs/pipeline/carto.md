# Carto

`carto` transforms the raw `osm.*`/`aux_data.*` tables [`import`](import.md) loaded
into the `export.*` materialized views that [`export`](export.md) tiles. It does
this by running every SQL script in `--schema-dir`'s `carto_sql/*.sql`, either
sequentially in filename order or — when `carto_sql/execution_plan.yml` is
present and `-n` is above 1 — grouped and partially parallelized (see
[Phases](#phases)). A rerun redoes every script, so every script must be safe to
re-run; [What reruns skip](../overview/working-directory.md#what-reruns-skip)
compares the stages.

```bash
python abt-tools.py carto -w <working_dir> -s <schema_dir> [-p pg_config] [-n carto_concurrency]
```

## Flags

| Flag | Required | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | yes | — | Root directory for logs/run output. |
| `-s`, `--schema-dir` | yes | — | Schema/config directory; `carto_sql/*.sql` (and optionally `carto_sql/execution_plan.yml`) live under here. |
| `-p`, `--pg-config` | no | `env` | PostgreSQL connection — `env` or `<host>,<port>,<user>,<password>,<dbname>`. |
| `-n`, `--carto-concurrency` | no | scaled to host CPU count (`1`, i.e. fully sequential, on the documented 8 vCPU tier) | Caps how many independent `carto_sql/execution_plan.yml` groups run concurrently against Postgres. `1` forces the historical, fully-sequential behavior regardless of `execution_plan.yml`. |

## Phases

When `carto_sql/execution_plan.yml` is present and `-n` is above 1, `carto` runs
the scripts in four phases:

1. **Setup** — `carto` creates every custom schema and extension the plan lists,
   once, so concurrent groups never race to create one first.
2. **Prefix** — the plan's prefix scripts (`000_update_aux_geom.sql`,
   `001_set_schema.sql`) run one after another. They normalize every
   `aux_data.*` geometry and recreate the `export` schema.
3. **Groups** — independent groups of scripts run concurrently, up to
   `-n`/`--carto-concurrency` at a time, started in `execution_plan.yml` order
   (longest first). A group's scripts run one after another, each on a Postgres
   connection of its own. Each group is sized by its `weights:` share of the
   host: see
   [Carto concurrency and its GUCs](../install/performance.md#carto-concurrency-and-its-gucs).
4. **Suffix** — the plan's suffix (`099_update_geometry.sql`) runs last and
   normalizes every `export.*` table. It runs only if every group succeeded.

Without the plan, or with `-n` at 1 (passed explicitly, or the default below 12
vCPUs), `carto` runs every script one after another in filename order instead.
In that mode it never checks the plan against the files.

## Notable behavior & edge cases

- **Scripts are written to be re-run.** There's no partial/incremental `carto`:
  each block's own `DROP ... IF EXISTS ... CASCADE` is what makes a full re-run
  safe.
- **A script failing inside a concurrent group only aborts that group** — other
  independent groups still run to completion. The prefix and suffix, by
  contrast, abort the *whole* run if they fail. See
  [Troubleshooting](../reference/troubleshooting.md#carto-stage) for the exact
  failure/error behavior and recovery steps.
- **Every script is timed.** The run's `summary.json` has a `carto_scripts`
  stage with each script's `duration_s` (a script that failed included), and
  `carto` prints the 10 slowest when it finishes. Use them to re-check
  `execution_plan.yml`'s longest-first order and its `weights:`.
- This page covers the CLI command itself; for how scripts are grouped, numbered,
  and validated against `execution_plan.yml`, see [Carto SQL](../schema/carto-sql.md).
  For sizing `-n`/`--carto-concurrency` against available cores/RAM, see
  [Performance & Sizing](../install/performance.md).

## See also

- [Carto SQL](../schema/carto-sql.md) — the SQL-script-level mechanics:
  `execution_plan.yml` format, script numbering, and the `.skip` convention.
- [Performance & Sizing](../install/performance.md) — sizing `-n/--carto-concurrency`
  and the per-group Postgres GUCs it scales down.
- [Troubleshooting: `carto` stage](../reference/troubleshooting.md#carto-stage) —
  what happens when one `carto` script/group fails, and how to recover.
- [Working Directory](../overview/working-directory.md#logs) — where this run's
  logs and `summary.json` are.
- [Norway walkthrough](../walkthroughs/norway.md) and
  [Planet walkthrough](../walkthroughs/planet.md) — `carto` in context as part of
  a full run.
- [Import](import.md) — the previous stage; [Export](export.md) — the next one.
