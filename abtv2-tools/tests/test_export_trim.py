"""Tests for abt.export.trim.trim_bundle, which cuts a finished bundle at a
zoom level for the RBT-LITE variants: which tiles it keeps, how it fits the
metadata to the cut, and that it never leaves a half-written file. Runs on
real SQLite files under tmp_path."""

import json
import sqlite3

import pytest

from abt.export.trim import trim_bundle

VECTOR_LAYERS = [
    {"id": "water_polygon", "minzoom": 0, "maxzoom": 13, "fields": {}},
    {"id": "contour_line", "minzoom": 8, "maxzoom": 13, "fields": {}},
    {"id": "building_polygon", "minzoom": 11, "maxzoom": 14, "fields": {}},
]


def _bundle(path, zooms=range(0, 14), vector_layers=VECTOR_LAYERS, tilestats=True):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    con.executemany("INSERT INTO tiles VALUES (?, 0, 0, ?)", [(z, b"tile%d" % z) for z in zooms])
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    document = {"vector_layers": vector_layers}
    if tilestats:
        document["tilestats"] = {"layerCount": len(vector_layers)}
    con.executemany("INSERT INTO metadata VALUES (?, ?)", [
        ("maxzoom", "13"), ("minzoom", "0"), ("crs", "EPSG:3857"),
        ("data_version", "2026-12-16.0"), ("json", json.dumps(document)),
    ])
    con.commit()
    con.close()
    return path


def _read(path):
    con = sqlite3.connect(path)
    try:
        zooms = [z for (z,) in con.execute("SELECT zoom_level FROM tiles ORDER BY zoom_level")]
        metadata = dict(con.execute("SELECT name, value FROM metadata"))
    finally:
        con.close()
    return zooms, metadata


def test_keeps_the_tiles_up_to_the_cap_and_the_metadata(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    dst = tmp_path / "variants" / "RBT-LITE-Z10" / "RBT.mbtiles"

    trim_bundle(src, dst, 10)

    zooms, metadata = _read(dst)
    assert zooms == list(range(0, 11))
    assert metadata["maxzoom"] == "10"
    assert (metadata["minzoom"], metadata["crs"], metadata["data_version"]) == ("0", "EPSG:3857", "2026-12-16.0")


def test_fits_vector_layers_to_the_cut(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    dst = tmp_path / "lite.mbtiles"

    trim_bundle(src, dst, 10)

    document = json.loads(_read(dst)[1]["json"])
    assert [(l["id"], l["minzoom"], l["maxzoom"]) for l in document["vector_layers"]] == [
        ("water_polygon", 0, 10), ("contour_line", 8, 10)]
    assert "tilestats" not in document


def test_a_layer_starting_at_the_cap_is_kept(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    dst = tmp_path / "lite.mbtiles"

    trim_bundle(src, dst, 11)

    document = json.loads(_read(dst)[1]["json"])
    assert ("building_polygon", 11, 11) in [(l["id"], l["minzoom"], l["maxzoom"]) for l in document["vector_layers"]]


def test_a_bundle_without_a_json_row_is_cut_all_the_same(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    con = sqlite3.connect(src)
    con.execute("DELETE FROM metadata WHERE name = 'json'")
    con.commit()
    con.close()
    dst = tmp_path / "lite.mbtiles"

    trim_bundle(src, dst, 9)

    zooms, metadata = _read(dst)
    assert zooms == list(range(0, 10)) and "json" not in metadata


def test_the_source_is_left_untouched(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    before = _read(src)

    trim_bundle(src, tmp_path / "lite.mbtiles", 9)

    assert _read(src) == before


def test_an_existing_output_is_replaced(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles")
    dst = tmp_path / "lite.mbtiles"
    trim_bundle(src, dst, 10)

    trim_bundle(src, dst, 9)

    assert _read(dst)[0] == list(range(0, 10))
    assert not (tmp_path / "lite.mbtiles.partial").exists()


def test_a_cut_below_every_tile_fails_and_leaves_no_file(tmp_path):
    src = _bundle(tmp_path / "joined.mbtiles", zooms=range(5, 14))
    dst = tmp_path / "lite.mbtiles"

    with pytest.raises(ValueError, match="no tiles at or below z4"):
        trim_bundle(src, dst, 4)

    assert not dst.exists()
    assert not (tmp_path / "lite.mbtiles.partial").exists()


def test_a_failed_cut_keeps_the_previous_output(tmp_path):
    good = _bundle(tmp_path / "joined.mbtiles")
    dst = tmp_path / "lite.mbtiles"
    trim_bundle(good, dst, 10)
    empty = _bundle(tmp_path / "late.mbtiles", zooms=range(12, 14))

    with pytest.raises(ValueError):
        trim_bundle(empty, dst, 10)

    assert _read(dst)[0] == list(range(0, 11))
