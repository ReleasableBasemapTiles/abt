#!/bin/bash
# Exploration, as run on the 16-core machine: --chunk 1 against 4, for the
# slowest and the fastest gzip backend.
cd "$(dirname "$0")/.." || exit 1
T=data/full/explore.tsv
scripts/run_spike.sh $T "tuned-miniz-t16-pt-chunk1"        bin/spike-miniz   full scratch --passthrough --threads 16 --chunk 1
scripts/run_spike.sh $T "tuned-miniz-t16-pt-chunk4"        bin/spike-miniz   full scratch --passthrough --threads 16 --chunk 4
scripts/run_spike.sh $T "tuned-libdeflate-t16-pt-chunk1"   bin/spike-miniz   full scratch --passthrough --threads 16 --codec libdeflate --chunk 1
scripts/run_spike.sh $T "tuned-libdeflate-t16-pt-chunk4"   bin/spike-miniz   full scratch --passthrough --threads 16 --codec libdeflate --chunk 4
