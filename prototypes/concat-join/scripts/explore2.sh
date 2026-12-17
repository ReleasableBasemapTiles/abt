#!/bin/bash
# Exploration, as run on the 16-core machine: tile keys handed to a worker at
# a time (--chunk 1 and 8), with and without memory-mapped inputs.
cd "$(dirname "$0")/.." || exit 1
BIN=target/release/concat-join-spike
for v in "1 0" "8 0" "1 8192"; do
  set -- $v
  scripts/run_spike.sh data/full/explore.tsv "t16-pt-immutable-chunk$1-mmap$2" $BIN full scratch --passthrough --threads 16 --chunk "$1" --mmap-mb "$2"
done
