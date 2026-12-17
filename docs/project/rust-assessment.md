# Rust Assessment

The [December 2026 review](code-review-2026-12.md) asked whether converting the Python to Rust would make a build faster or easier to deploy, and, if not, how the codebase could use Rust. This page is the answer.

!!! note "This page is a record"
    It describes the code and one laptop measurement as they were on 2026-12-17. The decision it leaves open is listed in [Known Issues](known-issues.md#performance).

## Verdict

- **Don't convert the Python.** A build would be no faster, because the Python starts other programs and waits for them. A host would be no simpler to set up, because the conda environment that carries Python also carries GDAL and PROJ, and a Rust CLI would still need both.
- **Use Rust where the tiles are.** `abt-vundler` is already there. The next candidate is the bundler's `tile-join` step. A throwaway prototype merged a 43-layer test set about ten times faster than `tile-join` on a laptop's 16 cores, and six times faster on one, and produced the same tiles.
- **Don't build that yet.** Nobody knows how long the bundler takes in a planet build. `bundler` now records it (P19 in the review). Build the replacement only if the bundler is at least about 5% of a run.
- **For deployment, ship `abt-vundler` as a binary.** A host installs a Rust toolchain only to compile it.

## Would a rewrite make a build faster?

No. Every row and every tile is handled by a compiled program already:

| Work | Program | Language |
|---|---|---|
| Read the PBF, load PostGIS | imposm | Go |
| Load the auxiliary data, export each layer | `ogr2ogr` (GDAL) | C++ |
| Build the layers | PostgreSQL and PostGIS | C and C++ |
| Tile each layer, join the layers | tippecanoe, `tile-join` | C++ |
| Convert to PMTiles | `pmtiles` | Go |
| Convert to an Esri bundle | `abt-vundler` | Rust |

The Python in `abtv2-tools/abt/` builds each command line, starts the program, copies its output to a log and records the result. This is everything it does itself with data:

| Module | What Python does in-process | Data in a planet build | Time |
|---|---|---|---|
| `download/downloader.py` | Streams the auxiliary downloads over HTTP in 8 MB chunks. `aria2c` fetches the planet file. | 5 to 10 GB over 25 sources *(estimate)* | Minutes, limited by the network |
| `utils/zip_tools.py` | Extracts zip archives (zlib, in C) | The same files | Minutes at most |
| `publish.py`, `download/aux_cache.py` | Uploads to and copies within S3 (boto3) | Hundreds of GB, with `--publish` only | Tens of minutes, limited by the network |
| `export/bundler.py` | Trims each input to a maximum zoom with one SQLite statement | None in an `init.sh` build: only `bundler -z` does it | — |
| `export/mbtiles_metadata.py`, `export/bundler_model.py` | Edits SQLite `metadata` rows | Kilobytes | Seconds |
| `utils/subprocess_tools.py` | Reads, redacts and logs each line a tool prints | Progress lines | Negligible |
| Start-up | Imports, about a second for each of about 13 invocations | — | Seconds |

That is minutes of a build that runs for days, and most of those minutes are spent waiting on a network. A Rust CLI would wait on the same programs for the same time.

## Would a rewrite make a host easier to set up?

Barely. This is what `setup_ubuntu.sh` installs, and what a Rust CLI would change:

| Installed | How | With a Rust CLI |
|---|---|---|
| PostgreSQL 18 and PostGIS | apt | Still needed |
| imposm | Built from source (Go) | Still needed |
| tippecanoe and `tile-join` | Built from source (C++) | Still needed |
| AWS CLI, DuckDB, `pmtiles` | Release binaries | Still needed |
| Rust toolchain, to build `abt-vundler` | rustup | Still needed, to build two programs instead of one |
| GDAL, PROJ 9.8 or newer, `aria2c` | The `abtv2` conda environment | Still needed. Ubuntu 26.04 packages PROJ 9.7.1, and the non-3857 projections need 9.8, so `ogr2ogr` has to come from the environment |
| Python 3.15 and nine packages | The same conda environment | Gone from the build path |

The environment stays, so the step stays: only its package list gets shorter. Python stays on the host too, for `rbt-schema/scripts/overture/` (`check_proj_agreement.py` uses `pyproj` and `psycopg2`), and in the repository for the tests and the docs build.

Two things would make a host easier to set up, and neither is a rewrite:

- **Prebuilt `abt-vundler` binaries.** See [Where Rust fits](#3-prebuilt-abt-vundler-binaries).
- **A container image** that carries every tool at a pinned version. It replaces most of `setup_ubuntu.sh`'s install steps whatever language the CLI is in. It isn't proposed here; it's named so the Rust question isn't mistaken for it.

## What a rewrite would cost

- **About 7,200 lines of Python** in `abtv2-tools/abt/` and `abt-tools.py`, rewritten.
- **The 572 tests in `abtv2-tools/tests/`,** rewritten. They're the record of how each stage behaves on a failure, a rerun and a bad input, and most are a few months old.
- **The CLI reference.** `docs/reference/cli.md` is generated from the Typer commands.
- **`tile-metadata/metadata.py`.** The bundler imports it as Python. A Rust CLI needs the metadata in a data format, which changes the `rbt-schema` mirror for everyone who reads it.
- **Nine libraries replaced:** Typer, Pydantic, psycopg2, boto3, pyproj, requests, PyYAML, tqdm and BeautifulSoup. Each has a Rust counterpart; the `proj` crate links the same libproj, so PROJ stays installed either way.

It would buy a single binary for the CLI and static types. It would not buy time.

## Where Rust fits

On the data path, where a program touches every tile. `abt-vundler` replaced a Python converter there, and the golden tests in `abtv2-tools/vundler-rs/tests/` show how to port one stage safely: freeze the old implementation as the oracle and compare outputs.

### 1. `abt-bundle` in place of `tile-join`

The bundler runs `tile-join -pk -n <name>` over one `.mbtiles` per layer. `tile-join` can filter layers, drop features and join attributes from a CSV file, so it decodes every feature of every tile and encodes it again. The pipeline uses none of that. Each input holds one layer, and no two inputs share a layer name.

A vector tile is a protobuf message with one repeated field, its layers. Concatenating two serialized messages gives a message with both lists. So for inputs like these, a merge is: gunzip each input's tile, concatenate the bytes, gzip once. No feature is decoded.

A real `abt-bundle` needs what the prototype leaves out:

- **A rule for a shared layer name.** `tile-join` merges two inputs' features into one layer when they share a name in a tile. The prototype detects the case and stops. A real tool either decodes and merges those tiles or keeps refusing them; `bundler -q` is where a second file with an existing layer name could arrive. *Since:* it also compares the layers the inputs declare in their metadata, and stops before it reads a tile.
- **`tile-join`'s metadata.** It writes `bounds` snapped to tile edges and a `center`, and it works out each `vector_layers` field type from the tiles it decoded. The prototype copies the inputs' own metadata, which differed in both places: the bounds by up to 0.03°, and 13 field types in 9 layers that the inputs call `Mixed` and `tile-join` calls `String`. The real exporter declares its field types with `-T`, which the test set didn't, so whether real layer files differ is untested.
- **`tile-join`'s storage layout.** It stores identical tiles once (a `map` table, an `images` table and a `tiles` view). The prototype writes a plain `tiles` table, which `abt-vundler` also reads. On a planet with millions of identical ocean tiles the plain table would be larger.
- **Bounded memory.** The prototype holds an entry for every tile of every input before it starts. A planet needs a streaming merge over the inputs' sorted indexes.
- **Checks on the input.** `tile-join` decodes every tile, so a corrupt one fails the join. The prototype checks the gzip checksum and the outer framing of the tiles it merges, and nothing in a tile it copies.
- **A frozen oracle.** `tile-join`'s output on a fixture set, compared tile by tile, as `vundler-rs` does with its Python reference.

Three things cost the prototype most of its speed until they were fixed, and a real tool would meet each:

- **The SQLite that `rusqlite` bundles shares one page cache between all connections,** behind one lock. With a connection per thread and input, the 16-thread join took 25.1 s in place of 6.8 s. The fix is a build flag: `LIBSQLITE3_FLAGS="-USQLITE_ENABLE_MEMORY_MANAGEMENT -DSQLITE_DEFAULT_MEMSTATUS=0"`.
- **Opening an input with `?mode=ro` takes a file lock on every query:** 12.3 s in place of 6.8 s. `immutable=1` doesn't.
- **`rayon` splits a sorted work list into contiguous pieces,** so one thread got every large low-zoom tile: 28.1 s in place of 9.9 s (measured with `miniz_oxide`). `with_max_len(1)` fixes it.

It would live beside `vundler-rs` and share its `rusqlite` and `rayon` code.

### 2. One pass, every output

In an `init.sh` build the bundler writes `joined.mbtiles` for each of three projections, then `pmtiles convert` reads two of those files again from start to end to write `joined.pmtiles`. `vundler`, when someone runs it, reads a bundle a third time. A program that already holds each merged tile in memory can write all three formats in the same pass. This is worth designing only after `abt-bundle` exists and the `pmtiles` stage's `duration_s` says the second read matters.

### 3. Prebuilt `abt-vundler` binaries

`setup_ubuntu.sh` installs rustup and compiles `abt-vundler` on every new host. A release workflow that builds the binary for x86-64 and arm64 and attaches it to a GitHub release would let `setup_ubuntu.sh` download it, as it downloads `pmtiles` and DuckDB. A host would then need no Rust toolchain. This is the deployment gain Rust can give, and it needs no new Rust code.

### Smaller things

- **`abt-vundler` doesn't need the SQLite build flag above.** It was built both ways and timed on the test set's 2.7 GB joined file: 0.9 to 1.1 s either way at 16 threads in back-to-back runs, with byte-identical output. It runs a few large range queries for each bundle, not millions of point lookups.
- **`abt-vundler`'s release profile has no LTO.** At about a second for 2.7 GB there is little to gain. It's listed in [Known Issues](known-issues.md#host-orchestration-and-download).

## The prototype

A throwaway Rust program, about 760 lines, written to be measured against `tile-join` and not to be shipped. It uses `rusqlite` and `rayon`, as `vundler-rs` does.

Its source is in [`abtv2-tools/tilejoin-rs/`](https://github.com/ReleasableBasemapTiles/abt/tree/main/abtv2-tools/tilejoin-rs), where the binary is now called `abt-tilejoin`. The scripts that built the test set and ran the benchmark, and the tables they wrote, are in its `bench/` directory. When this was written nothing in the pipeline used it and CI didn't build it. *Since:* `bundler --join-tool tilejoin-rs` runs it on request, with `tile-join` still the default, and CI builds and tests it. [tilejoin-rs](../reference/tilejoin-rs.md) describes it as it is now; the numbers below are from the program as it was measured.

### Method

- **Machine:** an Apple M4 Max laptop: 16 cores (12 performance, 4 efficiency), 48 GB of memory, internal SSD. tippecanoe 2.79.0, Rust 1.100.0.
- **Data:** the Geofabrik extract of Luxembourg, read with `ogr2ogr` into 42 layers (roads by class, buildings, land cover, water, points of interest and so on) and copied over a 7 by 6 grid so there are more tiles, plus one polygon under all of it. The copies are offset by a distance that isn't a whole number of tiles, so no two cells give the same tile.
- **Inputs:** 43 single-layer `.mbtiles`, tiled by tippecanoe at zooms up to 14 with the export stage's fixed flags, but without the `-T` field types it declares. Together they hold 2,128,091 tiles in 3.4 GB, and merge into 172,365 tiles. Half the merged tiles come from one input, and the rest from 24 inputs on average. The largest merged tile in the sample checked was 2.1 MB gzipped.
- **Command:** `tile-join -pk -n test --force --output <out> <43 inputs>`, the bundler's own flags plus `--force`, against the prototype's `join`. Thread counts are set with `TIPPECANOE_MAX_THREADS` for `tile-join` and `--threads` for the prototype.
- **Runs:** three of each main configuration, one at a time and never two at once, in rotation. The tables give the median. The same-zlib row is a single run at each thread count.
- **gzip:** level 6 for every prototype run. Recompressing 400 sampled tiles from tippecanoe's and `tile-join`'s output at zlib level 6 reproduced all 400 byte for byte, so that is the level they use.

### Results

Wall-clock seconds to merge the 43 inputs, and how many times faster than `tile-join` at the same thread count:

| | 1 thread | 4 threads | 16 threads |
|---|---|---|---|
| `tile-join -pk` | 399 | 131 | 72 |
| Prototype, the system zlib that `tile-join` links | 102 (3.9×) | 28 (4.7×) | 9.6 (7.5×) |
| Prototype, `zlib-rs` (Rust) | 64 (6.3×) | 18 (7.3×) | 6.8 (10.5×) |
| Prototype, libdeflate (C) | 46 (8.6×) | 14 (9.5×) | 5.5 (13.0×) |

CPU seconds, user plus system:

| | 1 thread | 4 threads | 16 threads |
|---|---|---|---|
| `tile-join -pk` | 396 | 424 | 601 |
| Prototype, `zlib-rs` | 66 | 71 | 92 |
| Prototype, libdeflate | 49 | 54 | 71 |

Peak memory at 16 threads was 2.9 GB for `tile-join` and 2.1 GB for the prototype. The output files were the same size to within 0.6%.

What the numbers say:

- **The gap is the decode.** With the same zlib, on one thread, the prototype needs 102 s where `tile-join` needs 399 s. The prototype spent about 93 s of that in zlib. If `tile-join` spends the same there, about three quarters of its time goes to work the prototype doesn't do, which is mostly decoding and re-encoding features *(an estimate from those two figures, not a profile)*.
- **After that, gzip is the cost.** Compression is between two thirds and four fifths of the prototype's worker time, and decompression another 10% to 20%. That is why the gzip library moves the result more than anything else: `zlib-rs` compressed in half the time Apple's zlib took, and libdeflate in a little over a third.
- **It scales better.** From 1 to 16 threads `tile-join` gets 5.6 times faster and uses half as much CPU again. The prototype with `zlib-rs` gets 9.3 times faster.
- **The writer is the next limit.** One thread inserts into SQLite. With libdeflate at 16 threads the join takes 5.5 s, and reading and writing the tiles with no compression at all takes 4.8 s.
- **Copying a single-layer tile through untouched saved nothing here.** Half the test set's merged tiles come from one input, but they are 88-byte ocean tiles. It would matter where single-layer tiles are large.

### What was checked

- **Every tile.** The prototype's output and `tile-join`'s hold the same 172,365 tile keys. In every tile the layer names, versions and extents match, and every layer has the same number of features: 91,998,839 features in all.
- **A sample, feature by feature.** 308 tiles (random tiles from every zoom, the 60 largest overall and the five largest at each zoom) were decoded by a separate Python decoder: 5,036,048 features, with every geometry, id, attribute key, value and value type identical.
- **A cross-check with `tippecanoe-decode`** on 28 tiles, 980,861 features: identical.
- **Value types the Luxembourg data lacks.** A small synthetic set with negative, very large and boolean values: 18 of 18 tiles identical.
- **A shared layer name.** Joining one input twice is refused, with the layer and the tile named.

No difference was found in any tile. The differences are in the metadata and the storage layout, listed under [`abt-bundle` in place of `tile-join`](#1-abt-bundle-in-place-of-tile-join).

### What it doesn't tell you

- **A laptop's tiles aren't the planet's.** All 3.4 GB of input sat in the page cache. A planet build's inputs are far larger than that and three bundlers read them at once, so the storage may limit both programs and narrow the gap. Nothing here was measured with a cold cache.
- **The ratio may carry over; the rates don't.** `tile-join` wrote about 37 MB of output a second here. Treat the speedup as the result and the seconds as a laptop's.
- **The tile mix is a guess.** The real build has 62 layers and stops at zoom 13. This set has 43, goes to zoom 14, and is one dense small country repeated 42 times: half its tiles are 88-byte ocean tiles and the rest average about 30 kB with about 24 layers. Smaller tiles move cost from compression to per-tile overhead in both programs.
- **macOS, not Linux.** Apple's zlib was the slowest gzip library measured, and `tile-join` uses it here. On Ubuntu `tile-join` links a different zlib build, which could be faster, so the same-zlib row is the fairest comparison to carry over.
- **16 cores, four of them efficiency cores, not 48 or more.** The prototype has one writer thread, which will cap it. The step to a build host's core count wasn't measured.
- **The prototype does less,** as listed above. Of what it leaves out, only the input checks and storing identical tiles once are per-tile work, so the timing shouldn't move much, but that is an inference.

## When to build it

Build `abt-bundle` if both are true:

1. **The bundler is at least about 5% of a planet build.** After the next build, read `duration_s` for `bundler` in each projection's `logs/<run_id>/summary.json`, and compare it with the build's total. The three bundlers run at the same time, so count the longest once.
2. **The speedup holds on that host.** Run the prototype's comparison there, on real per-layer files, before writing the production version. *Since:* `init.sh --join-tool tilejoin-rs` does that for a whole build, and the `bundle` task in each `summary.json` is named for the tool it timed. Below a factor of two it isn't worth owning a second tile-merging implementation.

If the bundler is an hour of a three-day build, the answer is no however fast the replacement is. If it's most of a day, it's the cheapest hours left in the pipeline.

The September review estimated this replacement at 1.5 to 2 times faster. The measurement here is well above that, for the reason given under [`abt-bundle` in place of `tile-join`](#1-abt-bundle-in-place-of-tile-join): the estimate assumed `tile-join` only decompresses, combines and recompresses.
