#!/bin/bash
# Correctness of the spike against tile-join on a set (default: full).
#  1. every tile: same keys, same layer names, same feature count per layer (Rust `compare`)
#  2. a sample of tiles decoded feature by feature by an independent Python decoder
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
PY=${PYTHON:-python3}
S=${1:-full}
O=data/$S/out
mkdir -p $O
T=$O/correctness.tsv
unset TIPPECANOE_MAX_THREADS
$PY scripts/timeit.py $T tile-join --size $O/joined_tj.mbtiles -- tile-join -pk -n test --force --output $O/joined_tj.mbtiles data/$S/mbtiles/*.mbtiles
scripts/run_spike.sh $T miniz-recompress-all   bin/spike-miniz   $S check_miniz_nopt
scripts/run_spike.sh $T miniz-passthrough      bin/spike-miniz   $S check_miniz_pt       --passthrough
scripts/run_spike.sh $T zlibrs-passthrough     bin/spike-zlibrs  $S check_zlibrs_pt      --passthrough
scripts/run_spike.sh $T zlibsys-recompress-all bin/spike-zlibsys $S check_zlibsys_nopt
scripts/run_spike.sh $T libdeflate-passthrough bin/spike-miniz   $S check_libdeflate_pt  --passthrough --codec libdeflate
scripts/run_spike.sh $T libdeflate-recompress-all bin/spike-miniz $S check_libdeflate_nopt --codec libdeflate
for f in check_miniz_nopt check_miniz_pt check_zlibrs_pt check_zlibsys_nopt check_libdeflate_pt check_libdeflate_nopt; do
  echo "== compare (all tiles) tile-join vs $f"
  bin/spike-zlibrs compare $O/joined_tj.mbtiles $O/$f.mbtiles
done
for f in check_miniz_nopt check_libdeflate_pt; do
  echo "== decoded sample, tile-join vs $f"
  $PY scripts/04_verify.py $O/joined_tj.mbtiles $O/$f.mbtiles ${2:-30} ${3:-60}
done
