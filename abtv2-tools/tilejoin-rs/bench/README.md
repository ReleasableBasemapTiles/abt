# tilejoin-rs benchmark and comparison harness

The scripts that built a test set for `abt-tilejoin` and measured it against `tile-join`, and
the tables they wrote. `abt-tilejoin` merges single-layer vector `.mbtiles` the way the
bundler's `tile-join` step does; its crate is one directory up. These scripts back the numbers
in the
[Rust Assessment](https://ReleasableBasemapTiles.github.io/abt/project/rust-assessment/#the-prototype),
which has the method, the results and their limits. The
[tilejoin-rs reference page](https://ReleasableBasemapTiles.github.io/abt/reference/tilejoin-rs/)
describes the tool as it is now, and how the bundler runs it.

This is a measurement harness, not a test suite. CI doesn't run it, so a script can stop working
without anyone noticing. The crate's own tests are in `../tests/cli.rs` and at the end of
`../src/main.rs`, and `cargo test` runs them.

`abt-tilejoin` leaves out work `tile-join` does. The assessment lists that work under
["`abt-bundle` in place of `tile-join`"](https://ReleasableBasemapTiles.github.io/abt/project/rust-assessment/#1-abt-bundle-in-place-of-tile-join).

## How it merges

A vector tile is a protobuf message whose only top-level field is a repeated `Layer`.
Concatenating two serialized messages merges their repeated fields. So when every input brings
its own layer names, a merged tile is the inputs' tiles gunzipped, joined end to end, and
gzipped once. No feature is decoded. `join` stops if two inputs share a layer name, because
`tile-join` would merge those features and concatenation would not. It checks the layers the
inputs declare in their metadata before it reads a tile, and then every merged tile, for an
input that declares nothing. The first check was added after the numbers were recorded.

## What's here

| Path | What it is |
|---|---|
| `../src/main.rs` | The program: `join`, and `compare`, which checks two `.mbtiles` tile by tile |
| `../Cargo.toml`, `../Cargo.lock` | One feature per gzip backend: `zlib-rs` (the default since the numbers were recorded; it was `miniz`), `miniz`, `zlib-sys` |
| `../.cargo/config.toml` | The SQLite build flags that made the join 3.7 times faster at 16 threads |
| `scripts/` | The test set, the checks and the benchmark, in the order of their numbers |
| `results/` | The tables the scripts wrote on the day, which the assessment quotes |

Everything a script writes goes under `bin/` or `data/` here, or under `target*/` in the crate
directory, and the crate's `.gitignore` leaves all of them out.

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

Run these from this directory (`abtv2-tools/tilejoin-rs/bench/`). Each step reads what the one
before it wrote.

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

## What changed since the numbers were recorded

The scripts first ran from a scratch directory, then from `prototypes/concat-join/` in the abt
repository, and now from here. The moves changed these things and no logic:

- Tool paths that named one machine are now `PATH` lookups that a variable can override, and
  the core count comes from `getconf` in place of macOS's `sysctl`.
- The program was called `concat-join-spike`. It is now `abt-tilejoin`, and the binaries in
  `bin/` keep their `spike-` names so that the labels in `results/` still match.
- The crate is one directory up from the scripts, and `build_spike.sh` runs cargo there.
- `build_spike.sh` names the gzip backend of every binary it builds, and also builds the
  stock-SQLite binary. `11_vundler_ab.sh` builds its two `abt-vundler` binaries and takes the
  set's name. Both sets of binaries were built by hand before.
- `00_download_and_convert.sh` creates `data/` if it's missing.
- Every script stops if it can't change to this directory.

The program has changed too, as the notes above say where they apply: `zlib-rs` is the default
gzip backend, and `join` checks the layers its inputs declare before it reads a tile. It also
raises its open-file limit to the hard limit on Linux, where it stopped at 10,240, and stops
before it reads a tile when a connection to every input on every thread would not fit. It
reads the inputs' metadata before the first tile, where it read it after the last. The
metadata it writes takes its zoom range from the tiles and nothing from an input that has no
tiles. An input whose path contains `#`, `?` or `%` now opens.

After the last move, both build scripts and the numbered scripts `01` to `11` were run again
from here on the one-cell pilot set. Three things were not run again: the download in
`00_download_and_convert.sh`, the explore and profile scripts, and the benchmark on the full set.
