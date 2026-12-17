# vundler-rs benchmark and golden-comparison harness

Times `abt-vundler` and compares two of its output trees tile by tile. Use
it to time a change to `bundle.rs`/`db.rs`/`main.rs`, or to compare outputs
on a real bundle.

It was written to check the Rust port against the original pure-Python
`abt/vundler.py`. That check now lives in `../tests/test_golden.py`, which
runs on every change and compares the binary against a frozen copy of the
pre-port Python in `../tests/reference/`. See
[What this harness no longer checks](#what-this-harness-no-longer-checks),
and the [vundler-rs reference](https://ReleasableBasemapTiles.github.io/abt/reference/vundler-rs/)
for the binary itself.

## Setup

`run_python.py` needs `pydantic` (the only third-party import in
`abt/vundler_model.py`'s chain) on whichever interpreter runs it. An
isolated venv keeps this out of any project/conda environment:

```bash
python3 -m venv /tmp/vundler_bench_venv
/tmp/vundler_bench_venv/bin/pip install pydantic
```

## Files

- `oracle.py` -- independent reader for the Esri Compact Cache V2 bundle
  format, built from the documented byte layout rather than from the
  writer's own code. `compare_trees()` walks every `(zoom, row, col)` tile
  plus `metadata.json` and reports any mismatch. Bundle files are not
  expected to be byte-identical between writers that write tiles in a
  different order (offsets shift), so comparison is semantic (per-tile
  payload equality), not a raw diff.
- `make_fixtures.py` -- generates small synthetic `.mbtiles` fixtures into
  `fixtures/` (gitignored) covering edge cases real-world files may not
  always exercise: zooms narrower than one 128x128 bundle, the exact
  128/256-tile bundle-boundary zooms, sparse coverage, no metadata row, and
  zero tiles. Uses the same `map`/`images`/`tiles`-view schema
  tippecanoe/tile-join actually produce (confirmed locally, not assumed --
  see `run tippecanoe -o x.mbtiles ... && sqlite3 x.mbtiles .schema`).
- `run_python.py` -- calls `abt.vundler.convert()`, which starts the
  `abt-vundler` it finds on `PATH`, and reports wall time and peak child
  RSS (`RUSAGE_CHILDREN`, because the work happens in that child process).
- `run_rust.py` -- runs the compiled `abt-vundler` binary as a subprocess,
  same metrics. `--binary` names another build; the default is
  `../target/release/abt-vundler`.
- `compare.py` -- CLI wrapper around `oracle.compare_trees`.

## Usage

```bash
# One-time: generate fixtures
/tmp/vundler_bench_venv/bin/python3 make_fixtures.py

# Build the release binary, and put it on PATH for run_python.py
cargo build --release --manifest-path ../Cargo.toml
export PATH="$PWD/../target/release:$PATH"

# Time the binary through abt.vundler.convert(), then directly
/tmp/vundler_bench_venv/bin/python3 run_python.py \
    --mbtiles-path fixtures/boundary_zoom7_8.mbtiles \
    --output-dir /tmp/via_python_out --max-zoom 13
/tmp/vundler_bench_venv/bin/python3 run_rust.py \
    --mbtiles-path fixtures/boundary_zoom7_8.mbtiles \
    --output-dir /tmp/direct_out --max-zoom 13

# Compare the two output trees
/tmp/vundler_bench_venv/bin/python3 compare.py /tmp/via_python_out /tmp/direct_out \
    --a-label via-python --b-label direct
```

To compare the binary before and after a change, run `run_rust.py` once for
each build (`--binary`), into two output directories, and give those to
`compare.py`.

For a real-world benchmark, point `--mbtiles-path` at an actual
`bundled/joined.mbtiles` (or `.btis`) from a completed `abt bundler` run
instead of a `fixtures/*.mbtiles`.

## What this harness no longer checks

`abt/vundler.py` shells out to `abt-vundler` (see its module docstring), so
`run_python.py` exercises no independent logic: it calls the same binary
through one more layer of subprocess and logging. The two runs above
therefore differ only in that overhead, and their outputs should always
compare equal.

Whether the Rust port still matches the pre-port Python is checked by
`../tests/test_golden.py`, against the frozen reference in
`../tests/reference/vundler_reference.py`. Never edit that reference to
match new output.
