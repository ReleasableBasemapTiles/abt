#!/bin/bash
# Exploration, as run on the 16-core machine: how the inputs are opened
# (--locking ro, ro-txn, immutable) and whether they are memory-mapped.
# Rows go to data/full/explore.tsv.
cd "$(dirname "$0")/.." || exit 1
BIN=target/release/concat-join-spike
for v in "ro 0" "ro-txn 0" "immutable 0" "immutable 8192"; do
  set -- $v
  scripts/run_spike.sh data/full/explore.tsv "t16-pt-$1-mmap$2" $BIN full scratch --passthrough --threads 16 --locking "$1" --mmap-mb "$2"
done
