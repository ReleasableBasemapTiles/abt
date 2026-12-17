#!/bin/bash
# The Luxembourg layers carry strings, floats and doubles but (it turned out)
# no negative, very large or boolean numbers. This tiny synthetic set adds
# them, plus feature ids, so the tile-join vs spike comparison covers every
# MVT value type tippecanoe can write: string, float, double, int/uint/sint,
# bool. Three single-layer inputs over the same tiles, z0-z6.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
D=data/types
mkdir -p $D/mbtiles $D/out $D/tmp
$PY - "$D" <<'EOF'
import json, random, sys
d = sys.argv[1]
rng = random.Random(1)
def feats(kind, n):
    out = []
    for i in range(n):
        x, y = rng.uniform(5, 13), rng.uniform(44, 50)
        if kind == "pt":
            geom = {"type": "Point", "coordinates": [x, y]}
        elif kind == "ln":
            geom = {"type": "LineString", "coordinates": [[x, y], [x + rng.uniform(-.5, .5), y + rng.uniform(-.5, .5)], [x + .3, y - .2]]}
        else:
            w, h = rng.uniform(.05, .4), rng.uniform(.05, .4)
            geom = {"type": "Polygon", "coordinates": [[[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]]}
        props = {
            "neg": -rng.randint(1, 10**6), "small": rng.randint(0, 100), "big": rng.randint(2**40, 2**62),
            "negbig": -rng.randint(2**33, 2**60), "flag": rng.random() < .5, "f": round(rng.uniform(-1000, 1000), 2),
            "d": rng.uniform(-1e12, 1e12), "half": rng.randint(-50, 50) + 0.5, "s": rng.choice(["a", "b", "ünïcödé", ""]),
            "maybe": rng.choice([None, 3, "three", 3.5, True]),
        }
        out.append({"type": "Feature", "id": i + 1, "properties": props, "geometry": geom})
    return out
for kind in ("pt", "ln", "pg"):
    with open(f"{d}/{kind}.geojsonl", "w") as f:
        for ft in feats(kind, 4000):
            f.write(json.dumps(ft) + "\n")
EOF
for k in pt ln pg; do
  tippecanoe -q -Z0 -z6 --force --temporary-directory $D/tmp -l "types_$k" --no-feature-limit --no-tile-size-limit --drop-rate=1 -o $D/mbtiles/$k.mbtiles $D/$k.geojsonl
done
tile-join -q -pk -n test --force --output $D/out/tj.mbtiles $D/mbtiles/*.mbtiles
bin/spike-zlibrs join -o $D/out/spike.mbtiles $D/mbtiles/*.mbtiles > /dev/null
bin/spike-zlibrs compare $D/out/tj.mbtiles $D/out/spike.mbtiles
$PY scripts/04_verify.py $D/out/tj.mbtiles $D/out/spike.mbtiles 1000 50
