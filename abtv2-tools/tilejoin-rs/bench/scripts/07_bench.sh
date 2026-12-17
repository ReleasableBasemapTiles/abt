#!/bin/bash
# The benchmark matrix. Everything runs one after another, never two at once.
# usage: 07_bench.sh [set-name]      results -> data/<set>/out/bench.tsv (+ .log)
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
PY=${PYTHON:-python3}
S=${1:-full}
O=data/$S/out
T=$O/bench.tsv
mkdir -p $O
NCPU=$(getconf _NPROCESSORS_ONLN)

tj() {  # tj <label> <threads|unset>
  if [ "$2" = unset ]; then unset TIPPECANOE_MAX_THREADS; else export TIPPECANOE_MAX_THREADS=$2; fi
  $PY scripts/timeit.py $T "$1" --size $O/bench_tj.mbtiles -- tile-join -pk -n test --force --output $O/bench_tj.mbtiles data/$S/mbtiles/*.mbtiles
  unset TIPPECANOE_MAX_THREADS
}
sp() {  # sp <label> <binary> [join options]
  local label=$1 bin=$2; shift 2
  scripts/run_spike.sh $T "$label" "$bin" $S bench_spike "$@" | head -1
}

echo "== A. tile-join, 3 rounds"
for run in 1 2 3; do
  tj "tile-join|t=1|run$run" 1
  tj "tile-join|t=4|run$run" 4
  tj "tile-join|t=unset($NCPU)|run$run" unset
done

echo "== B. spike, flate2 backends and libdeflate, gzip level 6, 3 rounds"
for run in 1 2 3; do
  for t in 1 4 $NCPU; do
    sp "spike flate2/miniz_oxide|passthrough|t=$t|run$run"    bin/spike-miniz  --threads $t --passthrough
    sp "spike flate2/miniz_oxide|recompress-all|t=$t|run$run" bin/spike-miniz  --threads $t
    sp "spike flate2/zlib-rs|passthrough|t=$t|run$run"        bin/spike-zlibrs --threads $t --passthrough
    sp "spike flate2/zlib-rs|recompress-all|t=$t|run$run"     bin/spike-zlibrs --threads $t
    sp "spike libdeflate|passthrough|t=$t|run$run"            bin/spike-miniz  --threads $t --passthrough --codec libdeflate
    sp "spike libdeflate|recompress-all|t=$t|run$run"         bin/spike-miniz  --threads $t --codec libdeflate
  done
done

echo "== C. spike with the system libz (the library tile-join links), passthrough, 1 run"
for t in 1 4 $NCPU; do
  sp "spike flate2/system-libz|passthrough|t=$t|run1" bin/spike-zlibsys --threads $t --passthrough
done

echo "== D. floor: no gunzip, no gzip (multi-member gzip output, NOT a usable tileset)"
for t in 1 4 $NCPU; do
  sp "floor read+write only|gzip-members|t=$t|run1" bin/spike-zlibrs --threads $t --mode gzip-members
done

echo "== E. one-off variants at all cores (and 4 threads for the SQLite build)"
sp "variant stock rusqlite SQLite build|zlib-rs passthrough|t=$NCPU|run1" bin/spike-zlibrs-stock-sqlite --threads $NCPU --passthrough
sp "variant stock rusqlite SQLite build|zlib-rs passthrough|t=4|run1"     bin/spike-zlibrs-stock-sqlite --threads 4 --passthrough
sp "variant stock rusqlite SQLite build|zlib-rs passthrough|t=1|run1"     bin/spike-zlibrs-stock-sqlite --threads 1 --passthrough
sp "variant mode=ro (lock per query)|zlib-rs passthrough|t=$NCPU|run1"    bin/spike-zlibrs --threads $NCPU --passthrough --locking ro
sp "variant reader cache 512 KiB|zlib-rs passthrough|t=$NCPU|run1"        bin/spike-zlibrs --threads $NCPU --passthrough --reader-cache-kb 512
sp "variant mmap inputs|zlib-rs passthrough|t=$NCPU|run1"                 bin/spike-zlibrs --threads $NCPU --passthrough --mmap-mb 8192
sp "variant no layer-name check|zlib-rs passthrough|t=$NCPU|run1"         bin/spike-zlibrs --threads $NCPU --passthrough --no-check
sp "variant gzip level 1|zlib-rs passthrough|t=$NCPU|run1"                bin/spike-zlibrs --threads $NCPU --passthrough --level 1
sp "variant gzip level 9|zlib-rs passthrough|t=$NCPU|run1"                bin/spike-zlibrs --threads $NCPU --passthrough --level 9
sp "variant gzip level 1|libdeflate passthrough|t=$NCPU|run1"             bin/spike-miniz  --threads $NCPU --passthrough --codec libdeflate --level 1
sp "variant gzip level 9|libdeflate passthrough|t=$NCPU|run1"             bin/spike-miniz  --threads $NCPU --passthrough --codec libdeflate --level 9
sp "variant gzip level 12|libdeflate passthrough|t=$NCPU|run1"            bin/spike-miniz  --threads $NCPU --passthrough --codec libdeflate --level 12
echo "== done"
