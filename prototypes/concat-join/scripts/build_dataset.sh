#!/bin/bash
# usage: build_dataset.sh <set-name> <NX> <NY> <maxzoom>
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
$PY scripts/02_replicate.py "$1" "$2" "$3"
$PY scripts/03_tile.py "$1" "$4" 3
