#!/bin/bash
# SIDE CHECK, not part of the tile-join comparison: does the shared SQLite
# page cache that rusqlite's bundled build turns on (found while profiling the
# spike) also slow the repo's abt-vundler? Same source, two builds:
#   bin/abt-vundler-stock          cargo build --release, as setup_ubuntu.sh does
#   bin/abt-vundler-nosharedcache  same, with LIBSQLITE3_FLAGS="-USQLITE_ENABLE_MEMORY_MANAGEMENT -DSQLITE_DEFAULT_MEMSTATUS=0"
# usage: 11_vundler_ab.sh [set-name]
# Input: tile-join's joined output of the set, which 05_correctness.sh writes
# (for the full test set: 172,365 tiles, 2.7 GB).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
PY=${PYTHON:-python3}
CARGO=${CARGO:-cargo}
S=${1:-full}
O=data/$S/out
T=$O/vundler_ab.tsv
NCPU=$(getconf _NPROCESSORS_ONLN)

# cargo reads .cargo/config.toml from the directory it is run in or one above
# it, not from the manifest's, so the crate's LIBSQLITE3_FLAGS, one directory
# up from here, would reach both builds. Each build sets the variable itself:
# empty for the stock one.
VUNDLER=../../vundler-rs/Cargo.toml
mkdir -p bin
build() {  # build <target dir> <binary name> <LIBSQLITE3_FLAGS>
  LIBSQLITE3_FLAGS="$3" "$CARGO" build --release --locked --manifest-path "$VUNDLER" --target-dir "$1" || exit 1
  cp "$1/release/abt-vundler" "bin/$2" || exit 1
}
build vundler-target-stock abt-vundler-stock ""
build vundler-target-tuned abt-vundler-nosharedcache "-USQLITE_ENABLE_MEMORY_MANAGEMENT -DSQLITE_DEFAULT_MEMSTATUS=0"

for run in 1 2 3; do
  for t in "$NCPU" 4; do
    for v in stock nosharedcache; do
      $PY scripts/timeit.py $T "abt-vundler-$v|t=$t|run$run" -- bin/abt-vundler-$v -i $O/joined_tj.mbtiles -o $O/vundler_$v -z 14 -n $t
    done
  done
done
$PY scripts/timeit.py $T "abt-vundler-stock|t=1|run1" -- bin/abt-vundler-stock -i $O/joined_tj.mbtiles -o $O/vundler_stock -z 14 -n 1
$PY scripts/timeit.py $T "abt-vundler-nosharedcache|t=1|run1" -- bin/abt-vundler-nosharedcache -i $O/joined_tj.mbtiles -o $O/vundler_nosharedcache -z 14 -n 1
echo "bundle files: stock $(find $O/vundler_stock -name '*.bundle' | wc -l), nosharedcache $(find $O/vundler_nosharedcache -name '*.bundle' | wc -l)"
diff -rq $O/vundler_stock $O/vundler_nosharedcache && echo "outputs of the two builds are byte-identical"
