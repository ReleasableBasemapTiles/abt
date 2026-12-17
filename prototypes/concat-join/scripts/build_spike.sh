#!/bin/bash
# Builds the prototype into bin/: one binary for each flate2 backend, and one
# more against the SQLite build that rusqlite ships.
# The first three get LIBSQLITE3_FLAGS from .cargo/config.toml.
set -euo pipefail
cd "$(dirname "$0")/.."
CARGO=${CARGO:-cargo}
mkdir -p bin
"$CARGO" build --release --locked                                           && cp target/release/concat-join-spike bin/spike-miniz
"$CARGO" build --release --locked --no-default-features --features zlib-rs  && cp target/release/concat-join-spike bin/spike-zlibrs
"$CARGO" build --release --locked --no-default-features --features zlib-sys && cp target/release/concat-join-spike bin/spike-zlibsys
# The comparison build for section E of 07_bench.sh. A variable that is
# already set wins over the [env] table in .cargo/config.toml, so an empty one
# gives rusqlite's own SQLite flags. It has its own target directory so that
# it doesn't replace the libsqlite3-sys build the three above share.
LIBSQLITE3_FLAGS="" "$CARGO" build --release --locked --no-default-features --features zlib-rs --target-dir target-stock-sqlite \
  && cp target-stock-sqlite/release/concat-join-spike bin/spike-zlibrs-stock-sqlite
