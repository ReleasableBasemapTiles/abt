#!/bin/bash
# Sample the spike's user stacks for a few seconds mid-run.
# macOS only: /usr/bin/sample. This is what showed the workers waiting on
# SQLite's shared page cache mutex.
cd "$(dirname "$0")/.." || exit 1
BIN=target/release/concat-join-spike
$BIN join --passthrough --threads 16 "$@" -o data/full/out/scratch.mbtiles data/full/mbtiles/*.mbtiles > data/full/out/profile_run.json &
pid=$!
sleep 8
/usr/bin/sample $pid 6 -file data/full/out/sample.txt 2>&1 | tail -2
wait $pid
