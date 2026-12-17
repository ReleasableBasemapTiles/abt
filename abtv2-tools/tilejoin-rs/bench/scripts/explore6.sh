#!/bin/bash
# Exploration, as run on the 16-core machine: the page cache of each input
# connection (--reader-cache-kb), which is where the memory goes.
cd "$(dirname "$0")/.." || exit 1
T=data/full/explore.tsv
scripts/run_spike.sh $T "v3-zlibrs-t16-pt-cache-default" bin/spike-zlibrs  full scratch --passthrough --threads 16
scripts/run_spike.sh $T "v3-zlibrs-t16-pt-cache-512k"    bin/spike-zlibrs  full scratch --passthrough --threads 16 --reader-cache-kb 512
scripts/run_spike.sh $T "v3-zlibrs-t16-pt-cache-128k"    bin/spike-zlibrs  full scratch --passthrough --threads 16 --reader-cache-kb 128
scripts/run_spike.sh $T "v3-zlibrs-t1-pt-cache-512k"     bin/spike-zlibrs  full scratch --passthrough --threads 1 --reader-cache-kb 512
