#!/usr/bin/env python3
"""Replicate each base layer over an NX x NY grid of cells and write an
"ocean" rectangle under all of it.

usage: 02_replicate.py <set-name> <NX> <NY>

The base layers are in EPSG:3857. A cell (cx, cy) is the same data moved
cx*PITCH_X east and cy*PITCH_Y south *in Web Mercator*, so every copy has the
shape (and so the tile sizes) of the original. The move is done by ogr2ogr
alone: the source is declared to be in a Mercator CRS whose false origin is
the negated offset, then transformed to EPSG:4326 for tippecanoe.

Writes data/<set-name>/cells/<layer>/<cx>_<cy>.fgb and
data/<set-name>/cells/ocean_polygon/ocean.geojson.
"""
import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from layers import CELL, LAYERS, OGR2OGR, PITCH_X, PITCH_Y, SPIKE

set_name, nx, ny = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
data = Path(SPIKE) / "data"
cells = data / set_name / "cells"

R = 6378137.0


def merc_to_lonlat(x, y):
    return (math.degrees(x / R), math.degrees(2 * math.atan(math.exp(y / R)) - math.pi / 2))


def one(job):
    name, cx, cy = job
    out = cells / name / f"{cx}_{cy}.fgb"
    out.unlink(missing_ok=True)
    srs = (f"+proj=merc +a={R} +b={R} +lat_ts=0 +lon_0=0 +x_0={-cx * PITCH_X} +y_0={cy * PITCH_Y} "
           "+k=1 +units=m +nadgrids=@null +wktext +no_defs")
    r = subprocess.run([OGR2OGR, "-f", "FlatGeobuf", str(out), str(data / "base" / f"{name}.fgb"),
                        "-s_srs", srs, "-t_srs", "EPSG:4326", "-lco", "SPATIAL_INDEX=NO", "-nln", name],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{name} {cx},{cy}: {r.stderr[:400]}")
    return out.stat().st_size


jobs = []
for name, *_ in LAYERS:
    (cells / name).mkdir(parents=True, exist_ok=True)
    jobs += [(name, cx, cy) for cx in range(nx) for cy in range(ny)]
with ThreadPoolExecutor(14) as ex:
    total = sum(ex.map(one, jobs))
print(f"{len(jobs)} cell files, {total / 1e9:.2f} GB")

# Ocean: one rectangle under the whole grid plus a 20 km (Mercator) margin.
# Every tile inside it gets this layer; tiles that fall between the copies of
# the country hold nothing else, like the open-ocean tiles of a planet build.
m = 20000.0
x0, x1 = CELL[0] - m, CELL[2] + (nx - 1) * PITCH_X + m
y1, y0 = CELL[3] + m, CELL[1] - (ny - 1) * PITCH_Y - m
ring = [merc_to_lonlat(x, y) for x, y in [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
(cells / "ocean_polygon").mkdir(parents=True, exist_ok=True)
(cells / "ocean_polygon" / "ocean.geojson").write_text(json.dumps({
    "type": "Feature", "properties": {"subclass": "ocean"},
    "geometry": {"type": "Polygon", "coordinates": [ring]}}) + "\n")
print("ocean ring (lon/lat):", ring)
