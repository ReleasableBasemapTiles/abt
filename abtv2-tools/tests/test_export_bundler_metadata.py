"""Tests for the metadata export_bundled writes into the joined file: the BTIS
rows on a reprojected bundle (changelog_url empty, not a placeholder), their
absence on plain Web Mercator output, and the schema's descriptive metadata.
tile-join is replaced by a copy of one input to the command's --output.
The last tests cover the same steps on the file abt-tilejoin writes, which has
fewer metadata rows than tile-join's and a plain `tiles` table."""

import shutil
import sqlite3
from pathlib import Path

import abt.export.bundler as bundler_module
from abt.export.bundler import export_bundled
from abt.export.bundler_model import Bundler


def _make_input(path: Path, crs=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    con.execute("INSERT INTO tiles VALUES (0, 0, 0, x'00')")
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    con.execute("CREATE UNIQUE INDEX name ON metadata (name)")
    if crs is not None:
        con.execute("INSERT INTO metadata (name, value) VALUES ('crs', ?)", (crs,))
    con.commit()
    con.close()


def _bundle_with_fake_tile_join(tmp_path: Path, monkeypatch, crs=None) -> Bundler:
    src = tmp_path / "in" / "a.mbtiles"
    _make_input(src, crs)
    bundle = Bundler(
        bundled_dir=tmp_path / "bundled",
        log_dir=tmp_path,
        tile_layers=[],
        additional_mbtiles=[src],
        metadata={"name": "Test", "version": "2026-10-08.0"},
    )
    bundle.bundled_dir.mkdir(parents=True, exist_ok=True)
    # Like tile-join itself, the stand-in writes wherever --output points
    # (bundled/.partial/, not the final path: see test_export_bundler_staging).
    monkeypatch.setattr(
        bundler_module, "run_subprocess",
        lambda **kwargs: shutil.copy(src, kwargs["cmd"][kwargs["cmd"].index("--output") + 1]),
    )
    return bundle


def _read_metadata(path: Path) -> dict:
    con = sqlite3.connect(path)
    try:
        return dict(con.execute("SELECT name, value FROM metadata").fetchall())
    finally:
        con.close()


def test_reprojected_bundle_gets_btis_rows_with_an_empty_changelog_url(tmp_path, monkeypatch):
    bundle = _bundle_with_fake_tile_join(tmp_path, monkeypatch, crs="EPSG:3395")

    export_bundled(bundle)

    metadata = _read_metadata(bundle.bundled_mbtiles_path)
    assert metadata["crs"] == "EPSG:3395"
    assert metadata["btp_schema_version"] == "1.0.0"
    assert metadata["changelog_url"] == ""  # present, but not a placeholder like TBD


def test_web_mercator_bundle_has_no_btis_rows(tmp_path, monkeypatch):
    bundle = _bundle_with_fake_tile_join(tmp_path, monkeypatch)

    export_bundled(bundle)

    metadata = _read_metadata(bundle.bundled_mbtiles_path)
    assert "crs" not in metadata
    assert "btp_schema_version" not in metadata
    assert "changelog_url" not in metadata


def test_bundle_carries_the_version_it_was_given(tmp_path, monkeypatch):
    bundle = _bundle_with_fake_tile_join(tmp_path, monkeypatch)

    export_bundled(bundle)

    assert _read_metadata(bundle.bundled_mbtiles_path)["version"] == "2026-10-08.0"


# --- on abt-tilejoin's output ---------------------------------------------

def _bundle_with_fake_tilejoin_rs(tmp_path: Path, monkeypatch, crs=None, metadata=None):
    """A Bundler set to join with tilejoin-rs, with run_subprocess replaced by
    a stand-in that writes what abt-tilejoin writes: a plain `tiles` table
    with a unique index, and only these metadata rows, under a unique index.
    Returns the bundle and the list of calls run_subprocess received."""
    src = tmp_path / "in" / "a.mbtiles"
    _make_input(src, crs)
    bundle = Bundler(
        bundled_dir=tmp_path / "bundled",
        log_dir=tmp_path,
        tile_layers=[],
        additional_mbtiles=[src],
        metadata=metadata or {"name": "Test", "version": "2026-10-08.0"},
        join_tool="tilejoin-rs",
    )
    bundle.bundled_dir.mkdir(parents=True, exist_ok=True)
    calls = []

    def abt_tilejoin(**kwargs):
        calls.append(kwargs)
        cmd = kwargs["cmd"]
        con = sqlite3.connect(cmd[cmd.index("--output") + 1])
        con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
        con.execute("INSERT INTO tiles VALUES (0, 0, 0, x'00')")
        con.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
        con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
        con.execute("CREATE UNIQUE INDEX name ON metadata (name)")
        con.executemany("INSERT INTO metadata (name, value) VALUES (?, ?)", [
            ("name", cmd[cmd.index("-n") + 1]),
            ("format", "pbf"),
            ("type", "overlay"),
            ("version", "2"),
            ("minzoom", "0"),
            ("maxzoom", "0"),
            ("bounds", "5.700000,49.400000,6.600000,50.200000"),
            ("generator", "abt-tilejoin 0.1.0"),
            ("json", '{"vector_layers":[{"id":"a","fields":{}}]}'),
        ])
        con.commit()
        con.close()

    monkeypatch.setattr(bundler_module, "run_subprocess", abt_tilejoin)
    return bundle, calls


def test_tilejoin_rs_is_run_and_logged_under_its_own_name(tmp_path, monkeypatch):
    bundle, calls = _bundle_with_fake_tilejoin_rs(tmp_path, monkeypatch)

    export_bundled(bundle)

    (call,) = calls
    assert call["cmd"][:2] == ["abt-tilejoin", "join"]
    assert call["tool_name"] == "abt-tilejoin"
    # Built where tile-join's output is built, never at the final path.
    assert call["cmd"][call["cmd"].index("--output") + 1] == str(bundle.bundled_mbtiles_partial)


def test_a_tilejoin_rs_bundle_gets_the_schemas_metadata_and_loses_the_generator(tmp_path, monkeypatch):
    bundle, _ = _bundle_with_fake_tilejoin_rs(
        tmp_path, monkeypatch,
        metadata={"name": "Test", "version": "2026-10-08.0", "description": "d", "center": [6.1, 49.6, 10]},
    )

    export_bundled(bundle)

    metadata = _read_metadata(bundle.bundled_mbtiles_path)
    assert "generator" not in metadata
    assert (metadata["name"], metadata["version"], metadata["description"]) == ("Test", "2026-10-08.0", "d")
    # abt-tilejoin writes no center, so the schema's is the only one.
    assert metadata["center"] == "6.1,49.6,10"
    # Its bounds and format are kept, as tile-join's are.
    assert metadata["bounds"] == "5.700000,49.400000,6.600000,50.200000"
    assert metadata["format"] == "pbf"
    assert metadata["json"] == '{"vector_layers":[{"id":"a","fields":{}}]}'


def test_a_reprojected_tilejoin_rs_bundle_gets_the_btis_rows(tmp_path, monkeypatch):
    bundle, _ = _bundle_with_fake_tilejoin_rs(tmp_path, monkeypatch, crs="EPSG:3395")

    export_bundled(bundle)

    metadata = _read_metadata(bundle.bundled_mbtiles_path)
    assert metadata["crs"] == "EPSG:3395"
    assert metadata["btp_schema_version"] == "1.0.0"
    # The union of the inputs' bounds is replaced like tile-join's bounds are.
    assert metadata["bounds"] != "5.700000,49.400000,6.600000,50.200000"
    assert "center" in metadata
