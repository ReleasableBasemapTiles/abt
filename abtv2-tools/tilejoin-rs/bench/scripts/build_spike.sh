#!/bin/bash
# Builds abt-tilejoin into bench/bin/: one binary for each flate2 backend, and
# one more against the SQLite build that rusqlite ships.
# cargo runs in the crate directory, one up from bench/, because it reads
# .cargo/config.toml from the directory it is run in and not from the
# manifest's: that file is where the first three get LIBSQLITE3_FLAGS.
# Each build names its backend, so the binaries don't change with the crate's
# default feature.
set -euo pipefail
cd "$(dirname "$0")/../.."
CARGO=${CARGO:-cargo}
mkdir -p bench/bin
"$CARGO" build --release --locked --no-default-features --features miniz    && cp target/release/abt-tilejoin bench/bin/spike-miniz
"$CARGO" build --release --locked --no-default-features --features zlib-rs  && cp target/release/abt-tilejoin bench/bin/spike-zlibrs
"$CARGO" build --release --locked --no-default-features --features zlib-sys && cp target/release/abt-tilejoin bench/bin/spike-zlibsys
# The comparison build for section E of 07_bench.sh. A variable that is
# already set wins over the [env] table in .cargo/config.toml, so an empty one
# gives rusqlite's own SQLite flags. It has its own target directory so that
# it doesn't replace the libsqlite3-sys build the three above share.
LIBSQLITE3_FLAGS="" "$CARGO" build --release --locked --no-default-features --features zlib-rs --target-dir target-stock-sqlite \
  && cp target-stock-sqlite/release/abt-tilejoin bench/bin/spike-zlibrs-stock-sqlite
