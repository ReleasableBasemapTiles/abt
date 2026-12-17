#!/usr/bin/env python3
"""Tile every layer of a set into its own single-layer mbtiles.

usage: 03_tile.py <set-name> <maxzoom> [jobs]

Fixed flags copy abt/export/tile_layer_model.py::tippecanoe_cmd_for
(--no-feature-limit --no-tile-size-limit --extra-detail=14, the value the
real z13 build gets, so max-zoom tiles have the same 16384 extent); the
per-kind flags are the commonest `additional_flags` in rbt-schema/export.
Writes data/<set-name>/mbtiles/<layer>.mbtiles and a tiling log.
"""
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from layers import FLAGS, LAYERS, SPIKE, TIPPECANOE

set_name, maxzoom = sys.argv[1], int(sys.argv[2])
jobs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
root = Path(SPIKE) / "data" / set_name
out_dir = root / "mbtiles"
tmp_dir = root / "tmp"
log_dir = root / "tile-logs"
for d in (out_dir, tmp_dir, log_dir):
    d.mkdir(parents=True, exist_ok=True)

layers = [(name, kind, minz) for name, _s, _a, _w, kind, minz in LAYERS]
layers.append(("ocean_polygon", "polygon", 0))


def tile(layer):
    name, kind, minz = layer
    inputs = sorted(str(p) for p in (root / "cells" / name).iterdir())
    out = out_dir / f"{name}.mbtiles"
    cmd = [TIPPECANOE, f"-Z{min(minz, maxzoom)}", f"-z{maxzoom}", "--output", str(out), "--force",
           "--temporary-directory", str(tmp_dir), "--progress-interval", "300",
           "--layer", name, "--no-feature-limit", "--no-tile-size-limit",
           "--extra-detail=14", *FLAGS[kind], *inputs]
    t = time.time()
    with open(log_dir / f"{name}.log", "w") as log:
        log.write(" ".join(cmd[:-len(inputs)]) + f" <{len(inputs)} inputs>\n")
        log.flush()
        r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
    return name, r.returncode, time.time() - t


# Biggest inputs first so the long ones overlap with the many short ones.
def weight(layer):
    return -sum(p.stat().st_size for p in (root / "cells" / layer[0]).iterdir())


t0 = time.time()
with ThreadPoolExecutor(jobs) as ex:
    for name, rc, secs in ex.map(tile, sorted(layers, key=weight)):
        print(f"{name:22s} rc={rc} {secs:7.1f}s", flush=True)
print(f"total {time.time() - t0:.1f}s")
