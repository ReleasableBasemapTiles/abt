#!/usr/bin/env python3
"""Which MVT value type does an attribute really have, over ALL tiles of one
tippecanoe input? Used to explain why tippecanoe's own metadata calls some
fields "Mixed" while tile-join's recomputed metadata calls them "String".

usage: 10_attr_types.py <set-name> layer.attr [layer.attr ...]
"""
import collections
import importlib.util
import sqlite3
import sys
from multiprocessing import Pool
from pathlib import Path

here = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("verify", here / "04_verify.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


def scan(args):
    path, lid, attr, lo, hi = args
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    types = collections.Counter()
    for (blob,) in con.execute("select tile_data from images where rowid > ? and rowid <= ?", (lo, hi)):
        layer = verify.decode_tile(blob)[lid]
        for (_gtype, _fid, attrs, _geom), n in layer["strict"].items():
            for k, (t, _val) in attrs:
                if k == attr:
                    types[t] += n
    return types


if __name__ == "__main__":
    for spec_ in sys.argv[2:]:
        lid, attr = spec_.split(".")
        path = str(here.parent / "data" / sys.argv[1] / "mbtiles" / f"{lid}.mbtiles")
        n = sqlite3.connect(path).execute("select max(rowid) from images").fetchone()[0]
        step = n // 12 + 1
        with Pool(12) as p:
            tot = sum(p.map(scan, [(path, lid, attr, i, i + step) for i in range(0, n, step)]), collections.Counter())
        print(f"{lid}.{attr}: value types over all {n} tiles of the tippecanoe input (feature occurrences): {dict(tot)}")
