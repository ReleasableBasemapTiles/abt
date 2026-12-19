---
paths:
  - "abtv2-tools/abt/**/*"
  - "abtv2-tools/abt-tools.py"
  - "abtv2-tools/tests/**/*"
  - "tests/**/*"
---

# Python conventions (`abtv2-tools/abt/` and both test suites)

<!-- Loaded when a file matching `paths` is read or edited. CLAUDE.md's table lists it. -->

"How `abtv2-tools` is put together" in `CONTEXT.md` has the module map, and "Concurrency" has the
worker defaults. Paths here are relative to `abtv2-tools/` unless they start with `docs/`.

- **Every stage has the same shape.**
  - `abt/cli_funcs/<stage>.py` holds the Typer command. Its `init_*()` function does the work.
  - The `cli_*` wrapper exits with code 1 if `init_*()` raises, or if the run summary isn't
    `SUCCESS`.
  - Below that, an engine module runs the external tools through
    `utils/subprocess_tools.run_subprocess`. That function streams tool output to a per-task log
    and raises `CalledProcessError` on failure, with passwords redacted from both
    (`redact_secrets`).
  - A new sub-app must also be registered with `app.add_typer(...)` in `abt-tools.py`.
- **Put `\f` before a command docstring's `Args:`.** `--help` and `docs/reference/cli.md` stop
  there.
- **Reuse the shared flags.** Use the `typer.Option` fields in `abt/utils/fields.py` instead of
  defining flags again. `-n` means `--num-workers` in every command except `carto`, where it
  means `--carto-concurrency`.
- **A change to a command's help text regenerates `docs/reference/cli.md`.** Commit the page with
  the change: `.claude/rules/docs.md` says how to build it so that it matches CI's.
- **Paths and run records have fixed sources.**
  - Get paths from `ProcessingDirectorySchema.init_working_directories()`. It gives each
    invocation its own `logs/<run_id>/` directory.
  - Fan out work with `ParallelExecutor`. It's a thread pool; the heavy work runs in subprocesses.
  - Record task outcomes in a `RunReporter`, which writes `logs/<run_id>/summary.json`.
  - Run a task's dependent steps through `run_stages`. It records each step as its own stage, and
    records every step after a failure as `FAILED`, `not attempted (<stage> failed)`.
- **Config uses Pydantic v2 models.** CLI parameters use `Annotated[...]`.
- **Comments explain why.** Docstrings and comments give the failure, measurement, or constraint
  behind the code; match that density. The repo has no formatter or linter config, so match the
  surrounding style.
- **Tests stop at the mockable boundary.** They never touch a live Postgres, the network, or S3;
  mock with `monkeypatch` and use real files under `tmp_path`.
  - Pin a known bug with `xfail` rather than asserting the wrong behavior.
  - `abt-tools.py` can't be imported by name, so tests load it with
    `importlib.util.spec_from_file_location`.
