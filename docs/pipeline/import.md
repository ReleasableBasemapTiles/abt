# Import

`import` loads what [`download`](download.md) fetched into PostgreSQL: OSM PBF data
via `imposm3`, and/or auxiliary sources via `ogr2ogr`, driven respectively by
`--schema-dir`'s `import/osm/*.yml` [imposm mappings](../schema/osm-mappings.md) and
`import/aux_data/*.json` [aux configs](../schema/aux-data.md). Every run re-imports
everything `-d/--data-type` selects: see
[What reruns skip](../overview/working-directory.md#what-reruns-skip).

```bash
python abt-tools.py import -w <working_dir> -s <schema_dir> -d {osm,aux,all} [-n workers] [-p pg_config] [-k osm_key] [-f] [-c]
```

## Flags

| Flag | Required | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | yes | — | Root directory holding data downloaded by [`download`](download.md). |
| `-s`, `--schema-dir` | yes | — | Schema/config directory (see [Schema Reference](../schema/index.md)). |
| `-d`, `--data-type` | yes | — | `osm`, `aux`, or `all`. `osm` imports via `imposm3`; `aux` imports every `import/aux_data/*.json` source via `ogr2ogr` in parallel across `-n` workers; `all` imports both at once: OSM on a thread of its own, alongside the aux imports on all `-n` workers. |
| `-n`, `--num-workers` | no | scaled to host CPU count, minimum 4 | Parallel workers for the aux import step. No effect on the OSM import. |
| `-p`, `--pg-config` | no | `env` | PostgreSQL connection: `env` reads `PGHOST`/`PGPORT`/`PGUSER`/`PGPASSWORD`/`PGDATABASE`, or pass `<host>,<port>,<user>,<password>,<dbname>` directly. |
| `-k`, `--osm-key` | no | `planet` | Geofabrik extract key or `planet` — must match what [`download`](download.md) was run with. |
| `-f`, `--force` | no | off | Re-import OSM data even if the `osm` schema is already populated. |
| `-c`, `--clip-aux` | no | off | Clip aux data imports to the `-k` extract's bounding box. Ignored when `-k` is `planet` or omitted. |

## Notable behavior & edge cases

- **OSM import aborts if data already exists**, rather than silently overwriting
  it, because a full re-import can take 24+ hours. Pass `-f`/`--force` to proceed
  anyway.
- **`-c`/`--clip-aux` does both a `-spat` pre-filter and a real `-clipsrc` clip**,
  not just one — a bounding-box filter alone won't shrink a globally-dissolved
  aux layer (e.g. a single dissolved land/water polygon covering the whole
  planet), so a hard clip is needed too. This is meant for fast test builds
  against a small extract, and has no effect when `-k` is `planet` or omitted.
- **`-d all` imports OSM and aux data at the same time.** imposm only touches the
  `osm` schema (and the `import` and `backup` schemas it stages tables in), and
  the aux imports only `aux_data`, so the aux imports run while imposm does
  instead of after it. The `aux_data` schema is reset before either starts. To
  keep them apart, run `import -d osm` and then `import -d aux`.

!!! warning "`dblink`/superuser requirement carries forward from `import`'s `-p`"
    The same PostgreSQL role used here is later reused by [`carto`](carto.md),
    which needs it to be a superuser for `dblink`'s internal connections (no
    `pg_hba.conf` entry can stand in for that). See
    [Configuration](../install/configuration.md).

## Debugging a single aux file

```bash
python abt-tools.py debug_aux_import -w <working_dir> -s <schema_dir> -a <aux_file> [-p pg_config]
```

Imports one aux file in isolation — useful for testing a single
`import/aux_data/*.json` config without running the rest of `import`. `-a`/
`--aux-file` takes the config's base filename without the `.json` extension (it
resolves to `<schema_dir>/import/aux_data/<aux_file>.json`). It writes its log under
`logs/<run_id>/` but no `summary.json`. See
[Auxiliary Data](../schema/aux-data.md) for the config format this reads.

| Flag | Required | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | yes | — | Root directory for processed data. |
| `-s`, `--schema-dir` | yes | — | Schema/config directory. |
| `-a`, `--aux-file` | yes | — | Base filename (no `.json`) of one `import/aux_data/*.json` config to import. |
| `-p`, `--pg-config` | no | `env` | PostgreSQL connection — same semantics as `import`'s `-p` above. |

## See also

- [Norway walkthrough](../walkthroughs/norway.md) — full worked example including
  `-c/--clip-aux` on a small extract.
- [Planet walkthrough](../walkthroughs/planet.md) — full-planet import, `-f` and
  `24+ hour` considerations in context.
- [OSM Mappings](../schema/osm-mappings.md) — `import/osm/*.yml` format read by
  the OSM import.
- [Auxiliary Data](../schema/aux-data.md) — `import/aux_data/*.json` format read
  by the aux import and by `debug_aux_import`.
- [Configuration](../install/configuration.md) — PostgreSQL role/extension
  requirements behind `-p/--pg-config`.
- [Troubleshooting](../reference/troubleshooting.md#download-and-import) — the
  errors this stage gives; [Connecting to Postgres](../reference/troubleshooting.md#connecting-to-postgres)
  for a refused connection.
- [Download](download.md) — the previous stage; [Carto](carto.md) — the next one.
