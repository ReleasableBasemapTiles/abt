# tilejoin-rs

`abt-tilejoin` is a Rust binary at `abtv2-tools/tilejoin-rs/` that joins per-layer `.mbtiles` files into one, the job `tile-join` does for the [Bundler stage](../pipeline/bundler.md). The bundler runs it when it's given `--join-tool tilejoin-rs`. Without that flag the bundler runs `tile-join`, as it always has.

!!! warning "Experimental"
    No planet build has used `abt-tilejoin`. It has been measured on a laptop test set and checked against `tile-join` there. Its memory and open-file needs grow with the planet (see [Limits](#limits)), and `pmtiles convert` hasn't been run on a bundle it wrote. The flag exists so that a real build can compare the two.

## Why it's faster

`tile-join` can filter layers, drop features and join attributes from a CSV file, so it decodes every feature of every tile and encodes it again. The bundler uses none of that. Each input holds one layer, and no two inputs share a layer name.

A vector tile is a protobuf message whose only top-level field is a repeated `Layer`. Concatenating two serialized messages gives a message with both lists. So for inputs like the bundler's, `abt-tilejoin` gunzips each input's copy of a tile, joins the bytes end to end, and gzips the result once. No feature is decoded.

On a 43-layer test set (172,365 merged tiles, an Apple M4 Max laptop) the join took 6.8 s against `tile-join`'s 72 s on 16 threads, and 64 s against 399 s on one. The [Rust Assessment](../project/rust-assessment.md#the-prototype) has the method, the full tables and what the test set doesn't show.

## Using it

Pass the flag to the bundler, or to `init.sh`, which passes it to each of its three bundlers:

```bash
python abt-tools.py bundler -w <working_dir> -s <schema_dir> --join-tool tilejoin-rs
./init.sh --join-tool tilejoin-rs
```

`abt-tilejoin` must be on `PATH`. [`setup_ubuntu.sh`](../install/ubuntu.md) builds and installs it unless `INSTALL_TILEJOIN=false`; [step 7 of the manual setup](../install/ubuntu.md#7-rust-abt-vundler-and-abt-tilejoin) has the commands. `init.sh` checks for it before the run starts.

To compare the two tools on one build, run the bundler once with each, and give one run a name of its own: both write `bundled/joined.mbtiles` otherwise, and the second replaces the first.

```bash
python abt-tools.py bundler -w <working_dir> -s <schema_dir>
python abt-tools.py bundler -w <working_dir> -s <schema_dir> --join-tool tilejoin-rs -o joined_rs.mbtiles
abt-tilejoin compare <working_dir>/bundled/joined.mbtiles <working_dir>/bundled/joined_rs.mbtiles
```

Read the `bundle` stage of each run's [`summary.json`](../operate/working-directory.md#summaryjson). Its one task is named `tile_join` or `tilejoin_rs`, so `duration_s` says which tool it timed. `compare` checks the two bundles against each other, tile by tile.

## What differs from `tile-join`

The bundler rewrites most of the metadata after the join, whichever tool ran, so only some of these differences reach a bundle.

| | `tile-join` | `abt-tilejoin` | In the bundle |
|---|---|---|---|
| Two inputs with the same layer name | Merges their features into one layer | Stops, naming the layer and both files | A bundle whose inputs share a layer name can't be built with `tilejoin-rs`. No two do today. |
| Tile storage | A `map` table, an `images` table and a `tiles` view, so identical tiles are stored once | A plain `tiles` table with a unique index | The file is larger where many tiles are identical, such as open ocean. `abt-vundler` reads both layouts. |
| Tile bytes | Every feature decoded and encoded again | The inputs' bytes, joined | The same layers and features, in bytes that differ |
| `bounds` | The tiles' extent, snapped out to tile edges | The union of the `bounds` of the inputs that have tiles, which tippecanoe takes from the features. No row if none of them has one. | A 3857 bundle keeps the tool's value, which differed by up to 0.03° on the test set. Other projections get `bounds` from the CRS either way. |
| `center` | Writes one | Writes none | From `tile-metadata/metadata.py` either way |
| `vector_layers` field types | Worked out from the tiles it decoded | Copied from the inputs | On the test set 13 field types in 9 layers read `Mixed` where `tile-join` wrote `String`. The exporter declares its types with `-T` and the test set didn't, so real layers are untested. |
| Tile statistics, `generator_options`, `strategies` | Writes them | Writes only `generator` | The bundler removes all of these either way |
| Input checks | Decodes every tile, so a corrupt one fails the join | Checks each tile's gzip checksum and its outer framing, down to the layer names | A corrupt feature inside a layer isn't noticed |

The shared-layer check runs twice. Before it reads a tile, `join` compares the layers each input declares in its metadata (`vector_layers` in the `json` row), and stops if two inputs declare the same one, even where they share no tile. Then it checks every merged tile, which catches an input that declares nothing.

`join` reads two rows of each input's metadata, `bounds` and `json`, and reads them before any tile. An input whose `json` row isn't JSON stops the join there, by name. A `bounds` row that isn't four numbers is left out with a warning.

The metadata it writes describes the tiles it wrote, not the builds the inputs came from. The zoom range is that of the tiles. An input with no tiles adds no layer and no bounds, and each layer's zoom range in `vector_layers` is narrowed to the zooms its input has tiles at. That matters under the bundler's `-z`, which hands over copies cut at the cap with their metadata as it was: on the test set cut at zoom 8, both tools' bundles listed the same 11 of the 43 layers, with the same zoom ranges.

## CLI

```bash
abt-tilejoin join -n <name> --output <out.mbtiles> [options] <input.mbtiles>...
abt-tilejoin compare <a.mbtiles> <b.mbtiles> [--threads <N>]
abt-tilejoin --version
```

### `join`

The bundler runs `abt-tilejoin join -n <name> --reader-cache-kb 512 --output <partial> <inputs>`.

| Flag | Default | Notes |
|---|---|---|
| `<input>...` | required | The `.mbtiles` to join, 128 at most. Inputs may use either tile layout, and their tiles may be gzipped or not. |
| `-o`, `--output <PATH>` | required | The joined file. An existing file is deleted first. |
| `-n`, `--name <NAME>` | `test` | The `name` metadata row. |
| `--threads <N>` | every core | Worker threads. One more thread writes the output. |
| `--reader-cache-kb <KiB>` | `0`, SQLite's own default | Page cache of each input connection. There is one connection for each input on each thread. On the test set at 16 threads, `512` took peak memory from 2,106 MiB to 912 MiB for 4% more time, which is why the bundler passes it. |
| `--level <N>` | `6` | gzip level. tippecanoe and `tile-join` use 6. |
| `--passthrough` | off | Copies a tile that only one input has without recompressing or checking it. The bundler doesn't pass it: an uncompressed input's tiles would then stay uncompressed beside gzipped ones. |
| `--no-check` | off | Skips both shared-layer checks. For timing only: two inputs with one layer name then produce a tile with that layer twice. |

`--codec`, `--mode`, `--locking`, `--mmap-mb` and `--chunk` chose between implementations while the tool was tuned. Leave them at their defaults; `--mode gzip-members` writes tiles most clients can't read.

`join` prints one line of JSON when it finishes: what it was run with, how many tiles it read, merged and wrote, and where the time went. The bundler's log, `logs/<run_id>/bundler/joined_bundler.log`, keeps it.

### `compare`

Reads two `.mbtiles` and compares every tile: which tiles each has, the layer names in each tile, and each layer's feature count, version and extent. It prints the totals and up to ten differing tiles, ends with `COMPARE OK` or `COMPARE FOUND DIFFERENCES`, and exits 2 on a difference. It doesn't compare geometry or attributes. The [benchmark harness](#testing-and-verification) has scripts that decode a sample of tiles for that.

## Limits

None of these has been measured on a planet.

- **Memory grows with the number of tiles.** `join` lists every tile of every input before it merges anything: 24 bytes for each tile of each input while it lists them, then 32 bytes for each tile of the output until it ends. `init.sh` runs three bundlers at once, so three joins hold this together.
- **One open file for each input on each thread.** 62 inputs on 48 threads is 2,976. `join` raises its own soft open-file limit to the hard limit (to 10,240 on macOS, which allows no more). If that's still too few, it stops before it reads a tile and names the `--threads` value that fits. A host set up by `setup_ubuntu.sh` allows 1,048,576.
- **Page cache for each of those connections.** At `--reader-cache-kb 512`, 2,976 connections can hold 1.5 GB, and three bundlers three times that.
- **Every core, in each bundler.** The bundler passes no `--threads`, so three bundlers start three times as many worker threads as the host has cores. `tile-join` does the same.
- **128 inputs at most.**

## Building

```bash
cd abtv2-tools/tilejoin-rs
cargo build --release --locked
sudo install -m 755 target/release/abt-tilejoin /usr/local/bin/abt-tilejoin
```

Run cargo from inside the crate's directory, not with `--manifest-path` from somewhere else. `.cargo/config.toml` there sets `LIBSQLITE3_FLAGS`, the flags the bundled SQLite is compiled with, and cargo reads that file from the directory it runs in. The SQLite that `rusqlite` bundles otherwise shares one page cache between every connection in the process, behind one lock: a 16-thread join took 25.1 s that way and 6.8 s without. A binary built without the flags still joins correctly, and warns on every `join` that it is the slow build. An exported `LIBSQLITE3_FLAGS` wins over the file, so unset it first.

The gzip code is a Cargo feature, and one must be chosen: `zlib-rs` (the default, pure Rust), `miniz` (pure Rust, slower) or `zlib-sys` (the system libz, which `tile-join` links).

## Crate layout

`abt-tilejoin` (`Cargo.toml`, edition 2024) depends on `anyhow`, `clap` (derive), `flate2`, `libc`, `libdeflater`, `rayon`, `rusqlite` (bundled SQLite) and `serde_json`.

| Path | Contents |
|---|---|
| `src/main.rs` | The whole program: `join`, `compare`, and the protobuf framing they share |
| `.cargo/config.toml` | The SQLite compile flags |
| `tests/cli.rs` | Integration tests against the compiled binary |
| `bench/` | The scripts that built the test set and timed the tool against `tile-join`, and the tables they wrote |

How `join` works, in the order `src/main.rs` does it:

1. **Read the inputs' metadata.** The `bounds` and `json` rows of each, and the first shared-layer check on what they declare.
2. **List.** Read every input's tile keys, from `map` where there is one so that no tile data is touched, and sort them into one list of tiles with the inputs that hold each.
3. **Merge.** Worker threads take tiles from the list four at a time. Each keeps one read-only connection to every input, opened with `immutable=1` so that SQLite takes no file lock for each query.
4. **Write.** One thread owns the output database and inserts what the workers send it, with no journal. It builds the unique index after the last tile.
5. **Metadata.** The zoom range is that of the tiles written. `bounds` is the union of the inputs', and `vector_layers` is every input's list in one. Both leave out an input with no tiles.

## Testing and verification

The Tests workflow runs `cargo test --locked` in the crate's directory on every change that touches `abtv2-tools/` (see [Testing](../project/testing.md)). Run it there yourself before a PR:

```bash
cd abtv2-tools/tilejoin-rs
cargo test
```

- **`tests/cli.rs`** builds small `.mbtiles` by hand and runs the binary on them. It covers a merged tile holding both inputs' layers, a tile only one input has, uncompressed inputs, both input layouts, the metadata rows, inputs whose own metadata is missing, empty or unusable, an input with no tiles, a path SQLite would read as a URI, both shared-layer refusals, the open-file check, and `compare` passing and failing. One test fails if a build made in the crate's directory still has SQLite's shared page cache.
- **The unit tests at the end of `src/main.rs`** cover the protobuf framing, the tile-key packing, the metadata parsing, and the messages `join` stops with.
- **`bench/`** is a measurement harness, not a test suite, and CI doesn't run it. It builds a test set from a Geofabrik extract, joins it with `tile-join` and with `abt-tilejoin`, compares every tile and decodes a sample feature by feature, and times both. Its [README](https://github.com/ReleasableBasemapTiles/abt/blob/main/abtv2-tools/tilejoin-rs/bench/README.md) has the setup and the commands.

There is no frozen oracle yet, as [vundler-rs](vundler-rs.md#testing-and-verification) has in its Python reference: nothing in CI compares `abt-tilejoin`'s output with `tile-join`'s.

## See also

- [Bundler](../pipeline/bundler.md) — the stage that runs `abt-tilejoin`.
- [Rust Assessment](../project/rust-assessment.md) — the measurements, and what a finished replacement for `tile-join` still needs.
- [`init.sh`](../walkthroughs/init-sh.md) — `--join-tool` on a full build.
