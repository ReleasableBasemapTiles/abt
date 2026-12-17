#!/usr/bin/env python3
"""Cross-check with tools that are not ours: decode the same tiles from both
outputs with `tippecanoe-decode -c` and compare the GeoJSON it prints, layer
by layer, as multisets of features.

usage: 06_crosscheck.py <tile-join.mbtiles> <spike.mbtiles> [n tiles]
"""
import collections, json, random, sqlite3, subprocess, sys

ref, cand = sys.argv[1], sys.argv[2]
n = int(sys.argv[3]) if len(sys.argv) > 3 else 24
con = sqlite3.connect(f"file:{ref}?mode=ro", uri=True)
rng = random.Random(7)
keys = []
for z, in con.execute("SELECT DISTINCT zoom_level FROM map ORDER BY 1").fetchall():
    rows = con.execute("SELECT zoom_level, tile_column, tile_row FROM map WHERE zoom_level=? ORDER BY tile_column, tile_row", (z,)).fetchall()
    keys += rng.sample(rows, min(2, len(rows)))
# and the largest tiles overall
keys += con.execute("SELECT m.zoom_level, m.tile_column, m.tile_row FROM map m JOIN images i ON i.tile_id=m.tile_id AND i.zoom_level=m.zoom_level "
                    "ORDER BY length(i.tile_data) DESC LIMIT 4").fetchall()
keys = sorted(set(keys))[:n]


def decode(path, z, x, tms_y):
    y = (1 << z) - 1 - tms_y
    r = subprocess.run(["tippecanoe-decode", "-c", path, str(z), str(x), str(y)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"tippecanoe-decode failed on {path} {z}/{x}/{y}: {r.stderr[:300]}")
    # -c prints one GeoJSON Feature per line, its layer under "tippecanoe".
    layers = collections.defaultdict(collections.Counter)
    for line in r.stdout.splitlines():
        line = line.strip().rstrip(",")
        if not line:
            continue
        f = json.loads(line)
        layers[f["tippecanoe"]["layer"]][json.dumps(f, sort_keys=True)] += 1
    return dict(layers)


bad = feats = 0
for z, x, y in keys:
    a, b = decode(ref, z, x, y), decode(cand, z, x, y)
    feats += sum(sum(c.values()) for c in a.values())
    if a != b:
        bad += 1
        print(f"DIFF {z}/{x}/{y}: layers {sorted(set(a) ^ set(b))}; "
              + "; ".join(f"{k}: {sum((a[k]-b[k]).values())}/{sum((b[k]-a[k]).values())}" for k in set(a) & set(b) if a[k] != b[k]))
print(f"tippecanoe-decode cross-check: {len(keys) - bad} of {len(keys)} tiles identical ({feats} features), {bad} differ")
sys.exit(1 if bad else 0)
