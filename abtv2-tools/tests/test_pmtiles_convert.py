"""Tests for abt.pmtiles.convert: the `pmtiles convert` command line (above
all that --tmpdir is the directory the archive is written to), staging under
.partial/, and what is left behind when the tool fails. run_subprocess is
replaced, so the pmtiles binary itself never runs here."""

import sqlite3
import subprocess
from pathlib import Path

import pytest

import abt.pmtiles as pmtiles_module
from abt.pmtiles import convert


def make_mbtiles(path: Path, tiles: int = 1) -> Path:
    """A minimal MBTiles file holding `tiles` tiles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    con.executemany("INSERT INTO tiles VALUES (0, 0, ?, x'00')", [(row,) for row in range(tiles)])
    con.commit()
    con.close()
    return path


@pytest.fixture
def paths(tmp_path):
    """(input bundle, output archive, log directory); only the bundle exists."""
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    return make_mbtiles(tmp_path / "run" / "bundled" / "joined.mbtiles"), tmp_path / "out" / "joined.pmtiles", log_dir


class FakePmtiles:
    """Stands in for run_subprocess. Records each call, and acts on the
    output path the way the real tool would: writes it, or fails after
    leaving a temp file in --tmpdir."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []
        self.tmpdir_existed = None

    def __call__(self, cmd, layer, process_stage, log_dir, tool_name):
        self.calls.append({"cmd": cmd, "layer": layer, "process_stage": process_stage,
                           "log_dir": log_dir, "tool_name": tool_name})
        tmpdir = Path(cmd[cmd.index("--tmpdir") + 1])
        self.tmpdir_existed = tmpdir.is_dir()
        if self.fail:
            (tmpdir / "pmtiles1234567890").write_bytes(b"half the tiles")
            raise subprocess.CalledProcessError(1, cmd)
        Path(cmd[-1]).write_bytes(b"PMTiles")


def run(monkeypatch, fake):
    monkeypatch.setattr(pmtiles_module, "run_subprocess", fake)
    return fake


def test_tmpdir_is_the_directory_the_archive_is_written_to(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    fake = run(monkeypatch, FakePmtiles())

    convert(mbtiles, output, log_dir)

    cmd = fake.calls[0]["cmd"]
    assert cmd[:2] == ["pmtiles", "convert"]
    assert cmd[cmd.index("--tmpdir") + 1] == str(output.parent)
    assert cmd[-2] == str(mbtiles)


def test_the_tmpdir_exists_before_the_tool_starts(paths, monkeypatch):
    # pmtiles rejects a --tmpdir that isn't an existing directory.
    mbtiles, output, log_dir = paths
    assert not output.parent.exists()
    fake = run(monkeypatch, FakePmtiles())

    convert(mbtiles, output, log_dir)

    assert fake.tmpdir_existed is True


def test_the_archive_is_built_under_partial_and_moved_into_place(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    fake = run(monkeypatch, FakePmtiles())

    convert(mbtiles, output, log_dir)

    assert fake.calls[0]["cmd"][-1] == str(output.parent / ".partial" / "joined.pmtiles")
    assert output.read_bytes() == b"PMTiles"
    assert not (output.parent / ".partial" / "joined.pmtiles").exists()


def test_a_partial_left_by_an_earlier_run_is_cleared_first(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    stale = output.parent / ".partial" / "joined.pmtiles"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"stale")
    seen = []

    def fake(cmd, **kwargs):
        seen.append(stale.exists())
        Path(cmd[-1]).write_bytes(b"PMTiles")

    monkeypatch.setattr(pmtiles_module, "run_subprocess", fake)

    convert(mbtiles, output, log_dir)

    assert seen == [False]
    assert output.read_bytes() == b"PMTiles"


def test_the_run_is_logged_as_the_pmtiles_stage(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    fake = run(monkeypatch, FakePmtiles())

    convert(mbtiles, output, log_dir)

    call = fake.calls[0]
    assert (call["layer"], call["process_stage"], call["tool_name"]) == ("joined", "pmtiles", "pmtiles")
    assert call["log_dir"] == log_dir


def test_a_failed_run_leaves_no_archive_and_no_temp_file(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    run(monkeypatch, FakePmtiles(fail=True))

    with pytest.raises(subprocess.CalledProcessError):
        convert(mbtiles, output, log_dir)

    assert not output.exists()
    # The temp file is about the size of the archive: pmtiles exits without
    # removing it, and --tmpdir is the build volume.
    assert not (output.parent / "pmtiles1234567890").exists()


def test_a_failed_run_keeps_the_archive_and_files_that_were_already_there(paths, monkeypatch):
    mbtiles, output, log_dir = paths
    output.parent.mkdir(parents=True)
    output.write_bytes(b"last good archive")
    others = [output.parent / "pmtiles42", output.parent / "pmtiles_notes.txt", output.parent / "other.pmtiles"]
    for other in others:
        other.write_bytes(b"not this run's")
    run(monkeypatch, FakePmtiles(fail=True))

    with pytest.raises(subprocess.CalledProcessError):
        convert(mbtiles, output, log_dir)

    assert output.read_bytes() == b"last good archive"
    assert all(other.exists() for other in others)


@pytest.mark.parametrize("make_input", [
    lambda path: path,                               # missing
    lambda path: make_mbtiles(path, tiles=0),        # a bundle with no tiles
    lambda path: path.write_bytes(b"") or path,      # an empty file
], ids=["missing", "no-tiles", "empty-file"])
def test_an_unfinished_bundle_is_refused_before_the_tool_runs(tmp_path, monkeypatch, make_input):
    fake = run(monkeypatch, FakePmtiles())
    (tmp_path / "in").mkdir()
    mbtiles = make_input(tmp_path / "in" / "joined.mbtiles")

    with pytest.raises(ValueError, match="joined.mbtiles"):
        convert(mbtiles, tmp_path / "out" / "joined.pmtiles", tmp_path)

    assert fake.calls == []
    assert not (tmp_path / "out").exists()
