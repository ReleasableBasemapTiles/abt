#!/bin/bash
# usage: run_spike.sh <results.tsv> <label> <binary> <set-name> <output-name> [join options...]
# Times one spike join of data/<set>/mbtiles/*.mbtiles into
# data/<set>/out/<output-name>.mbtiles (replaced if it exists, as tile-join
# --force does) and prints the spike's own phase report.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
PY=${PYTHON:-python3}
tsv=$1; label=$2; bin=$3; set_name=$4; out=data/$set_name/out/$5.mbtiles; shift 5
mkdir -p "data/$set_name/out"
$PY scripts/timeit.py "$tsv" "$label" --size "$out" -- "$bin" join "$@" -o "$out" data/"$set_name"/mbtiles/*.mbtiles
tail -1 "$tsv.log" | $PY -c "
import json,sys
d=json.loads(sys.stdin.readline())
print('   wall', {k:round(v,2) for k,v in d['wall_s'].items()})
print('   thread-seconds', d['worker_thread_seconds_summed'])
"
