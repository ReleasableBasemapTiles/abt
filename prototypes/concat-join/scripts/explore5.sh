#!/bin/bash
# Exploration, as run on the 16-core machine: the gzip backends again after
# with_max_len(1) went into the worker loop (src/main.rs).
cd "$(dirname "$0")/.." || exit 1
T=data/full/explore.tsv
scripts/run_spike.sh $T "v2-miniz-t16-pt"        bin/spike-miniz   full scratch --passthrough --threads 16
scripts/run_spike.sh $T "v2-zlibrs-t16-pt"       bin/spike-zlibrs  full scratch --passthrough --threads 16
scripts/run_spike.sh $T "v2-zlibsys-t16-pt"      bin/spike-zlibsys full scratch --passthrough --threads 16
scripts/run_spike.sh $T "v2-libdeflate-t16-pt"   bin/spike-miniz   full scratch --passthrough --threads 16 --codec libdeflate
scripts/run_spike.sh $T "v2-libdeflate-t16-pt-mmap"   bin/spike-miniz   full scratch --passthrough --threads 16 --codec libdeflate --mmap-mb 8192
