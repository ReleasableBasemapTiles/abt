#!/usr/bin/env python3
"""Decode a sample of tiles from two mbtiles and compare them feature by feature.

usage: 04_verify.py <reference.mbtiles (tile-join)> <candidate.mbtiles (spike)> [per-zoom sample] [n largest]

Independent of the Rust spike: this is its own pure-Python MVT decoder (no
protobuf library, no tippecanoe). For every sampled tile it checks, per layer:
the layer name set, version and extent, the feature count, and that the
features are equal as multisets, where a feature is (geometry type, id,
attributes, geometry decoded to absolute integer coordinates).

Two strictness levels are reported:
  strict: attribute values compared with their MVT value type (string, float,
          double, int, uint, sint, bool)
  loose:  numbers compared by value only (so float 2.0 == uint 2)
A tile that passes loose but not strict means a tool re-encoded a number in a
different protobuf type without changing its value.
"""
import collections
import gzip
import random
import sqlite3
import struct
import sys
from multiprocessing import Pool


def varint(buf, pos):
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def fields(buf):
    """Yield (field number, wire type, value) for one protobuf message."""
    pos, end = 0, len(buf)
    while pos < end:
        tag, pos = varint(buf, pos)
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            val, pos = varint(buf, pos)
        elif wire == 1:
            val, pos = buf[pos:pos + 8], pos + 8
        elif wire == 2:
            n, pos = varint(buf, pos)
            val, pos = buf[pos:pos + n], pos + n
        elif wire == 5:
            val, pos = buf[pos:pos + 4], pos + 4
        else:
            raise ValueError(f"wire type {wire}")
        yield field, wire, val
    if pos != end:
        raise ValueError("message overrun")


def packed(buf):
    out, pos = [], 0
    while pos < len(buf):
        v, pos = varint(buf, pos)
        out.append(v)
    return out


def zigzag(n):
    return (n >> 1) ^ -(n & 1)


def decode_value(buf):
    """-> (mvt value type name, python value)"""
    for field, _wire, val in fields(buf):
        if field == 1:
            return ("string", bytes(val))
        if field == 2:
            return ("float", struct.unpack("<f", val)[0])
        if field == 3:
            return ("double", struct.unpack("<d", val)[0])
        if field == 4:
            return ("int", val - (1 << 64) if val >= (1 << 63) else val)
        if field == 5:
            return ("uint", val)
        if field == 6:
            return ("sint", zigzag(val))
        if field == 7:
            return ("bool", bool(val))
    return ("empty", None)


def decode_geometry(cmds):
    """MVT command stream -> tuple of (op, x, y) with absolute coordinates."""
    out, x, y, i = [], 0, 0, 0
    while i < len(cmds):
        op, count = cmds[i] & 7, cmds[i] >> 3
        i += 1
        if op == 7:
            out.extend([(7, 0, 0)] * count)
            continue
        for _ in range(count):
            x += zigzag(cmds[i])
            y += zigzag(cmds[i + 1])
            i += 2
            out.append((op, x, y))
    return tuple(out)


def decode_tile(blob):
    """-> {layer name: {"version", "extent", "strict": Counter, "loose": Counter, "n": int}}"""
    raw = gzip.decompress(blob) if blob[:2] == b"\x1f\x8b" else blob
    layers = {}
    for field, _wire, layer in fields(memoryview(raw)):
        if field != 3:
            raise ValueError(f"unexpected top-level field {field}")
        name, version, extent, keys, values, feats = None, 1, 4096, [], [], []
        for f, _w, v in fields(layer):
            if f == 1:
                name = bytes(v).decode()
            elif f == 2:
                feats.append(v)
            elif f == 3:
                keys.append(bytes(v).decode())
            elif f == 4:
                values.append(decode_value(v))
            elif f == 5:
                extent = v
            elif f == 15:
                version = v
        strict, loose = collections.Counter(), collections.Counter()
        for feat in feats:
            fid, tags, gtype, geom = None, [], 0, ()
            for f, _w, v in fields(feat):
                if f == 1:
                    fid = v
                elif f == 2:
                    tags = packed(v)
                elif f == 3:
                    gtype = v
                elif f == 4:
                    geom = decode_geometry(packed(v))
            attrs = [(keys[tags[i]], values[tags[i + 1]]) for i in range(0, len(tags), 2)]
            strict[(gtype, fid, tuple(sorted(attrs, key=repr)), geom)] += 1
            # loose: a number is its value, whatever protobuf type carried it
            la = tuple(sorted(((k, v if t in ("string", "bool", "empty") else float(v)) for k, (t, v) in attrs), key=repr))
            loose[(gtype, fid, la, geom)] += 1
        if name in layers:
            raise ValueError(f"layer {name!r} appears twice")
        layers[name] = {"version": version, "extent": extent, "strict": strict, "loose": loose, "n": len(feats),
                        "value_types": collections.Counter(t for t, _ in values)}
    return layers


def compare(job):
    ref_path, cand_path, z, x, y = job
    blobs = []
    for path in (ref_path, cand_path):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        row = con.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?", (z, x, y)).fetchone()
        con.close()
        blobs.append(row[0] if row else None)
    if blobs[0] is None or blobs[1] is None:
        return (z, x, y), ["tile missing from " + ("reference" if blobs[0] is None else "candidate")], {}
    a, b = decode_tile(blobs[0]), decode_tile(blobs[1])
    problems = []
    if set(a) != set(b):
        problems.append(f"layer names differ: only in reference {sorted(set(a) - set(b))}, only in candidate {sorted(set(b) - set(a))}")
    strict_only = 0
    for name in sorted(set(a) & set(b)):
        la, lb = a[name], b[name]
        if (la["version"], la["extent"]) != (lb["version"], lb["extent"]):
            problems.append(f"{name}: version/extent {la['version']}/{la['extent']} vs {lb['version']}/{lb['extent']}")
        if la["n"] != lb["n"]:
            problems.append(f"{name}: feature count {la['n']} vs {lb['n']}")
        if la["loose"] != lb["loose"]:
            only_a = sum((la["loose"] - lb["loose"]).values())
            only_b = sum((lb["loose"] - la["loose"]).values())
            example = next(iter((la["loose"] - lb["loose"]).elements()), None)
            problems.append(f"{name}: features differ by value: {only_a} only in reference, {only_b} only in candidate; e.g. {str(example)[:300]}")
        elif la["strict"] != lb["strict"]:
            strict_only += 1
            ex_a = next(iter((la["strict"] - lb["strict"]).elements()))
            problems.append(f"{name}: STRICT-ONLY difference (same values, different protobuf value type); "
                            f"value types ref {dict(la['value_types'])} cand {dict(lb['value_types'])}; e.g. ref attrs {str(ex_a[2])[:300]}")
    info = {"layers": len(a), "features": sum(l["n"] for l in a.values()), "ref_bytes": len(blobs[0]), "cand_bytes": len(blobs[1]),
            "identical_bytes": blobs[0] == blobs[1],
            "value_types": sum((l["value_types"] for l in a.values()), collections.Counter())}
    return (z, x, y), problems, info


def main():
    ref, cand = sys.argv[1], sys.argv[2]
    per_zoom = int(sys.argv[3]) if len(sys.argv) > 3 else 30
    n_largest = int(sys.argv[4]) if len(sys.argv) > 4 else 40
    con = sqlite3.connect(f"file:{ref}?mode=ro", uri=True)
    rng = random.Random(20261217)
    sample = set()
    by_zoom = collections.defaultdict(list)
    for z, x, y in con.execute("SELECT zoom_level, tile_column, tile_row FROM map"):
        by_zoom[z].append((z, x, y))
    for z, keys in sorted(by_zoom.items()):
        keys.sort()
        sample.update(rng.sample(keys, min(per_zoom, len(keys))))
    n_random = len(sample)
    # the largest tiles of the reference, by stored size
    largest = con.execute("SELECT m.zoom_level, m.tile_column, m.tile_row FROM map m JOIN images i "
                          "ON i.tile_id = m.tile_id AND i.zoom_level = m.zoom_level "
                          "ORDER BY length(i.tile_data) DESC LIMIT ?", (n_largest,)).fetchall()
    sample.update(tuple(r) for r in largest)
    # plus tiles that are large for their zoom, so big tiles of every zoom are in
    for z in sorted(by_zoom):
        rows = con.execute("SELECT m.zoom_level, m.tile_column, m.tile_row FROM map m JOIN images i "
                           "ON i.tile_id = m.tile_id AND i.zoom_level = m.zoom_level WHERE m.zoom_level = ? "
                           "ORDER BY length(i.tile_data) DESC LIMIT 5", (z,)).fetchall()
        sample.update(tuple(r) for r in rows)
    con.close()
    jobs = [(ref, cand, z, x, y) for z, x, y in sorted(sample)]
    print(f"sample: {len(jobs)} tiles ({n_random} random, up to {per_zoom} per zoom over zooms {min(by_zoom)}-{max(by_zoom)}; "
          f"the {n_largest} largest overall; the 5 largest of each zoom)")
    bad = 0
    tot = collections.Counter()
    types = collections.Counter()
    per_zoom_n = collections.Counter()
    multi = 0
    with Pool(12) as pool:
        for key, problems, info in pool.imap_unordered(compare, jobs, chunksize=4):
            per_zoom_n[key[0]] += 1
            if info:
                tot["features"] += info["features"]
                tot["layers"] += info["layers"]
                tot["ref_bytes"] += info["ref_bytes"]
                tot["cand_bytes"] += info["cand_bytes"]
                tot["identical_bytes"] += info["identical_bytes"]
                tot["max_ref_bytes"] = max(tot["max_ref_bytes"], info["ref_bytes"])
                multi += info["layers"] > 1
                types.update(info["value_types"])
            if problems:
                bad += 1
                if bad <= 15:
                    print(f"DIFF {key[0]}/{key[1]}/{key[2]} (tms row):")
                    for p in problems[:6]:
                        print("   ", p)
    print(f"tiles per zoom in sample: {dict(sorted(per_zoom_n.items()))}")
    print(f"decoded {len(jobs)} tiles: {tot['layers']} layers, {tot['features']} features; {multi} tiles with more than one layer; "
          f"largest sampled tile {tot['max_ref_bytes']} bytes gzipped; {tot['identical_bytes']} byte-identical blobs")
    print(f"attribute value types seen in the reference (distinct values per layer-tile): {dict(types)}")
    print(f"sampled bytes: reference {tot['ref_bytes']}, candidate {tot['cand_bytes']}")
    print(f"RESULT: {len(jobs) - bad} of {len(jobs)} sampled tiles identical in decoded content; {bad} differ")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
