---
paths:
  - "docs/**/*"
  - "/mkdocs.yml"
  - "/requirements-docs.txt"
  - "/CONTRIBUTING.md"
  - "abtv2-tools/abt/cli_funcs/**/*"
  - "abtv2-tools/abt/utils/fields.py"
  - "rbt-schema/export/**/*"
  - "rbt-schema/import/aux_data/**/*"
  - "rbt-schema/tile-metadata/**/*"
  - "rbt-schema/carto_sql/**/*"
---

# Docs gotchas

<!-- Loaded when a file matching `paths` is read or edited: the docs, and the code and schema
     files that generated pages are built from. CLAUDE.md's table lists it. -->

- **Generated pages: edit the source, not the page.** Then commit the regenerated page together
  with its source. The Docs workflow fails a PR that leaves one stale; `mkdocs build --strict`
  followed by `git diff --exit-code -- docs/` is the same check locally.

  | Generated page (under `docs/`) | Source |
  |---|---|
  | `reference/cli.md` | CLI help text in `abt/cli_funcs/*.py` and `abt/utils/fields.py` |
  | `schema/layers.md` | `export/*.json` |
  | `overview/data-sources.md` | `import/aux_data/*.json` and `tile-metadata/metadata.py` |
  | `schema/database.md` | the header comments in `carto_sql` |
  | the marked block in `schema/carto-sql.md` | `execution_plan.yml` |

- **Two pages include a block from a file outside `docs/`.** `docs/project/contributing.md`
  includes the commit rules from `CONTRIBUTING.md`, and `docs/schema/adding-a-layer.md` includes
  the offline schema check from `.claude/rules/schema.md`. Keep each block's `--8<--` markers:
  the build fails without them.
- **The CLI reference is rendered for a 48 vCPU host.** `gen_cli_reference.py` sets
  `PYTHON_CPU_COUNT=48`, so `[default: N]` in `docs/reference/cli.md` doesn't follow your CPU
  count. Python 3.12 and older ignore the variable: build with 3.15, or don't commit that churn.
- **The CLI reference is rendered by a pinned Typer.** `requirements-docs.txt` pins `typer` and
  `rich` to exact versions, because a release of either can change how `docs/reference/cli.md`
  reads and fail the stale-page check. Build the docs in an environment installed from that
  file, or don't commit that churn. To bump a pin, regenerate and commit the page in the same PR.
  The runtime requirement (`abtv2-tools/requirements-dev.txt`, `env.yaml`) stays unpinned.
- **The strict build needs `unpkg.com`.** The mermaid2 plugin checks its script URL there. In a
  network-restricted sandbox, `mkdocs build --strict` aborts on that single warning, and the
  failure isn't caused by your change.
- **The strict build checks links.** A link to a page or a heading that doesn't exist fails it
  (`validation: links: anchors` in `mkdocs.yml`). So does a new page that isn't committed yet:
  the revision-date plugin warns that it `has no git logs`. Build without `--strict` while you
  write a new page, commit it, then run the strict build.
- **A new page needs a `nav:` entry.** Each tab opens on its directory's `index.md`, which lists
  the tab's pages with a line each. Add the page to both.
- **A page that moves needs a redirect.** When you move or rename a page, add its old path to
  `redirect_maps` in `mkdocs.yml`, so the old address keeps working.
- **Some prose has drifted from the code.** Trust code and config over prose. Fix any prose you
  find stale in the files you touch. `docs/project/known-issues.md` lists the drift that's
  already known, under "Known doc drift". List there what you find and can't fix.
