#!/bin/bash
# Exploration, as run on the 16-core machine: the gzip backends side by side
# once the SQLite build flags in .cargo/config.toml were in.
cd "$(dirname "$0")/.." || exit 1
T=data/full/explore.tsv
scripts/run_spike.sh $T "tuned-miniz-t16-pt"        bin/spike-miniz   full scratch --passthrough --threads 16
scripts/run_spike.sh $T "tuned-miniz-t16-pt-mmap"   bin/spike-miniz   full scratch --passthrough --threads 16 --mmap-mb 8192
scripts/run_spike.sh $T "tuned-zlibrs-t16-pt"       bin/spike-zlibrs  full scratch --passthrough --threads 16
scripts/run_spike.sh $T "tuned-zlibsys-t16-pt"      bin/spike-zlibsys full scratch --passthrough --threads 16
scripts/run_spike.sh $T "tuned-libdeflate-t16-pt"   bin/spike-miniz   full scratch --passthrough --threads 16 --codec libdeflate
