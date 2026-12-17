#!/usr/bin/env python3
"""Cut base.gpkg (the Luxembourg PBF converted once by ogr2ogr's OSM driver,
in EPSG:3857) into one FlatGeobuf per single-purpose layer under data/base/."""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from layers import CELL, LAYERS, OGR2OGR, SPIKE

data = Path(SPIKE) / "data"
out_dir = data / "base"
out_dir.mkdir(exist_ok=True)


def extract(layer):
    name, src, attrs, where, kind, _minz = layer
    out = out_dir / f"{name}.fgb"
    out.unlink(missing_ok=True)
    cmd = [
        OGR2OGR, "-f", "FlatGeobuf", str(out), str(data / "base.gpkg"),
        "-sql", f"SELECT geom, {attrs} FROM {src} WHERE {where}",
        "-nln", name, "-lco", "SPATIAL_INDEX=NO",
        "-clipsrc", *[str(v) for v in CELL],
    ]
    # Clipping to the cell box can turn a polygon into a GeometryCollection
    # (polygon + a degenerate line where it only touches the box). Explode
    # everything to single parts and let -skipfailures drop the parts of the
    # wrong dimension, so each file holds one plain geometry type.
    if kind.startswith("polygon"):
        cmd += ["-explodecollections", "-nlt", "POLYGON", "-skipfailures"]
    elif kind == "line":
        cmd += ["-explodecollections", "-nlt", "LINESTRING", "-skipfailures"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return name, f"FAILED: {r.stderr.strip()[:400]}"
    nerr = r.stderr.count("ERROR")
    info = subprocess.run([OGR2OGR.replace("ogr2ogr", "ogrinfo"), "-so", "-al", str(out)],
                          capture_output=True, text=True).stdout
    count = next(l.split(": ")[1] for l in info.splitlines() if l.startswith("Feature Count"))
    fields = [l.split(" (")[0].replace(": ", ":") for l in info.splitlines()
              if ": " in l and l.split(": ")[1].split(" ")[0] in ("String", "Integer", "Integer64", "Real")]
    return name, (f"{count:>7s} features {out.stat().st_size:>9d} bytes  {' '.join(fields)}"
                  + (f" [{nerr} parts of the wrong geometry type skipped]" if nerr else ""))


with ThreadPoolExecutor(8) as ex:
    for name, msg in ex.map(extract, LAYERS):
        print(f"{name:22s} {msg}")
