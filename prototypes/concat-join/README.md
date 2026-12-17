# concat-join-spike: the `tile-join` replacement prototype

A throwaway Rust program that merges single-layer vector `.mbtiles` the way the bundler's
`tile-join` step does, and the scripts that built its test set and measured it against
`tile-join`. It exists to back the numbers in the
[Rust Assessment](https://ReleasableBasemapTiles.github.io/abt/project/rust-assessment/#the-prototype),
which has the method, the results and their limits.

It is not part of the pipeline:

- Nothing in `abtv2-tools/` calls it, and `init.sh` doesn't build it.
- CI doesn't build or test it, so it can stop compiling without anyone noticing.
- It leaves out work a real tool must do. The assessment lists that work under
  ["`abt-bundle` in place of `tile-join`"](https://ReleasableBasemapTiles.github.io/abt/project/rust-assessment/#1-abt-bundle-in-place-of-tile-join).

## How it merges

A vector tile is a protobuf message whose only top-level field is a repeated `Layer`.
Concatenating two serialized messages merges their repeated fields. So when every input brings
its own layer names, a merged tile is the inputs' tiles gunzipped, joined end to end, and
gzipped once. No feature is decoded. `join` checks every merged tile for a layer name that two
inputs share and stops if it finds one, because `tile-join` would merge those features and
concatenation would not.

## What's here

| Path | What it is |
|---|---|
| `src/main.rs` | The program: `join`, and `compare`, which checks two `.mbtiles` tile by tile |
| `Cargo.toml`, `Cargo.lock` | One feature per gzip backend: `miniz` (default), `zlib-rs`, `zlib-sys` |
| `.cargo/config.toml` | The SQLite build flags that made the join 3.7 times faster at 16 threads |
| `scripts/` | The test set, the checks and the benchmark, in the order of their numbers |
| `results/` | The tables the scripts wrote on the day, which the assessment quotes |

Everything a script writes goes under `bin/`, `target*/` or `data/`, and `.gitignore` leaves all
of them out.

## What it needs

- A Rust toolchain. The crate is edition 2024, and the numbers used 1.100.0.
- `tippecanoe`, `tile-join` and `tippecanoe-decode` on `PATH`. The numbers used 2.79.0.
- GDAL's `ogr2ogr` and `ogrinfo`, built with the OSM driver. The numbers used 3.13.3.
- Python 3 with only the standard library. The numbers used 3.14.
- `curl`, and network access to `download.geofabrik.de` for one 48 MB file.
- About 35 GB of free disk for the full test set if you delete nothing between steps. You can
  delete `data/full/cells/` (7 GB) once `03_tile.py` has run, and the six
  `data/full/out/check_*.mbtiles` files (16 GB) once `05_correctness.sh` has printed its results.

A tool that isn't on `PATH` can be named in a variable: `CARGO`, `PYTHON`, `OGR2OGR` (the scripts
look for `ogrinfo` beside it) and `TIPPECANOE`.

## Reproduce the numbers

Run these from this directory. Each step reads what the one before it wrote.

```bash
scripts/build_spike.sh                    # four binaries into bin/
scripts/00_download_and_convert.sh        # Luxembourg, then data/base.gpkg
python3 scripts/01_extract.py             # 42 layers into data/base/
scripts/build_dataset.sh full 7 6 14      # a 7 by 6 grid, tiled to zoom 14
scripts/05_correctness.sh full            # every tile, then a decoded sample
python3 scripts/06_crosscheck.py data/full/out/joined_tj.mbtiles data/full/out/check_miniz_nopt.mbtiles 40
scripts/09_value_types.sh                 # value types Luxembourg lacks
scripts/07_bench.sh full                  # the benchmark: about an hour
python3 scripts/08_summarize.py data/full/out/bench.tsv
```

For a quick trial, `scripts/build_dataset.sh pilot 1 1 14` builds one cell in under a minute, and
`05_correctness.sh pilot` and `07_bench.sh pilot` then run on it.

The extract is Geofabrik's latest file, so a later download holds different data from the one
the numbers came from (17 December 2026). Expect the tile and feature counts to differ a little.

## The scripts

| Script | What it does |
|---|---|
| `build_spike.sh` | Builds `bin/spike-miniz`, `spike-zlibrs` and `spike-zlibsys`, and `spike-zlibrs-stock-sqlite` with rusqlite's own SQLite flags |
| `00_download_and_convert.sh` | Downloads the extract and converts it once to a GeoPackage in EPSG:3857 |
| `layers.py` | The 42 layer definitions, the tippecanoe flags for each geometry kind, and the grid |
| `01_extract.py` | Cuts the GeoPackage into one FlatGeobuf for each layer |
| `02_replicate.py` | Copies each layer over the grid and writes the ocean polygon under it |
| `03_tile.py` | Tiles each layer into its own `.mbtiles` with the export stage's fixed flags |
| `build_dataset.sh` | Runs `02` and `03` for a named set |
| `timeit.py` | Runs one command and records wall time, CPU time and peak memory |
| `run_spike.sh` | Times one `join` and prints where its time went |
| `04_verify.py` | Decodes a sample of tiles with its own decoder and compares them feature by feature |
| `05_correctness.sh` | Joins with `tile-join` and six prototype configurations, then runs `compare` and `04` |
| `06_crosscheck.py` | Compares a sample through `tippecanoe-decode` |
| `07_bench.sh` | The benchmark matrix, one run at a time. The `BrokenPipeError` lines it prints are noise from its `head -1` |
| `08_summarize.py` | Turns `bench.tsv` into the tables in `results/bench_summary.txt` |
| `09_value_types.sh` | A small synthetic set with negative, very large and boolean values |
| `10_attr_types.py` | Reports an attribute's value types over every tile of one input |
| `11_vundler_ab.sh` | A side check: builds `abt-vundler` with and without the SQLite flags and times both |
| `explore1.sh` to `explore6.sh`, `profile1.sh` | The tuning runs, kept as they were run. They assume the full set and 16 threads, and `profile1.sh` needs macOS |

## The recorded results

`results/` holds what the scripts wrote for the full test set on an Apple M4 Max laptop. The
assessment's tables come from these files.

| File | Where it came from |
|---|---|
| `inputs_summary.txt` | The 43 tiled inputs: zooms, tiles and bytes. No script here writes it |
| `correctness.tsv`, `correctness.log` | `05_correctness.sh full` |
| `bench.tsv`, `bench_summary.txt` | `07_bench.sh full` and `08_summarize.py` |
| `explore.tsv` | `explore1.sh` to `explore6.sh`, with the failed first attempts left in |
| `vundler_ab.tsv` | `11_vundler_ab.sh` |

## What changed when it moved into the repo

The scripts ran from a scratch directory. Moving them here changed these things and no logic:

- Tool paths that named one machine are now `PATH` lookups that a variable can override, and
  the core count comes from `getconf` in place of macOS's `sysctl`.
- The crate sits at this directory's top level. It was one directory down.
- `build_spike.sh` also builds the stock-SQLite binary, and `11_vundler_ab.sh` builds its two
  `abt-vundler` binaries and takes the set's name. Both sets of binaries were built by hand before.
- `00_download_and_convert.sh` creates `data/` if it's missing.
- Every script stops if it can't change to this directory.

After the move, both build scripts and every numbered script were run again from here on the
one-cell pilot set, and all of them passed. Three things were not run again: the download in
`00_download_and_convert.sh`, the explore and profile scripts, and the benchmark on the full set.
