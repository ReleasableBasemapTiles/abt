"""init.sh --overture must not redo the projections it has already tiled.

The Overture job shards every building for each projection and then tiles
each one, hours apiece on the planet. A run that stops after one projection
is tiled (a full disk, a killed session) used to start all of them again on
the rerun, because the job was skipped only when every projection's tileset
was there: tile.sh runs tippecanoe with --force, and with --overture-clean
the finished projection's shards are gone too, so it was sharded again as
well.

Runs the real script through init_harness, with stand-ins for fetch.sh and
tile.sh that record what they were asked for.
"""

import shutil
from pathlib import Path
from typing import List

import pytest

from init_harness import run_init, stage_calls

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

STUB_FETCH = """#!/usr/bin/env bash
echo "fetch ${SRS_LIST-}" >> "$OVERTURE_STUB_LOG"
"""

# Leaves the tileset where the real tile.sh does once it has finished.
STUB_TILE = """#!/usr/bin/env bash
echo "tile $2" >> "$OVERTURE_STUB_LOG"
: > "$1/building_polygon_$2.mbtiles"
"""


def _run(tmp_path: Path, tiled: List[str]):
    """Runs `init.sh --overture "3857 4087"` on a host where the projections
    in `tiled` already have their buildings tileset. Returns the result and
    what fetch.sh and tile.sh were asked for, in order."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    # init_harness puts its own aws on PATH, which every run downloads the
    # contours with; --overture only looks for one.
    for tool in ("duckdb", "ogr2ogr"):
        (stub_dir / tool).write_text("#!/usr/bin/env bash\nexit 0\n")
        (stub_dir / tool).chmod(0o755)
    scripts = tmp_path / "schema" / "scripts" / "overture"
    scripts.mkdir(parents=True)
    (scripts / "fetch.sh").write_text(STUB_FETCH)
    (scripts / "tile.sh").write_text(STUB_TILE)
    overture_dir = tmp_path / "rbt" / "overture"
    overture_dir.mkdir(parents=True)
    for srs in tiled:
        (overture_dir / f"building_polygon_{srs}.mbtiles").write_text("tiled by an earlier run")
    log = tmp_path / "overture.calls"

    result = run_init(
        tmp_path, args=("--no-upload", "--overture", "3857 4087"), OVERTURE_STUB_LOG=str(log),
    )

    return result, log.read_text().splitlines() if log.exists() else []


def _bundled_buildings(tmp_path: Path) -> List[str]:
    """The buildings tileset each bundler was given with -q."""
    return sorted(
        Path(arg).name
        for call in stage_calls(tmp_path, "bundler")
        for arg in call["args"]
        if "building_polygon_" in arg
    )


def test_a_first_run_fetches_and_tiles_every_projection(tmp_path):
    result, calls = _run(tmp_path, tiled=[])

    assert result.returncode == 0, result.stderr
    assert calls == ["fetch 3857 4087", "tile 3857", "tile 4087"]
    assert _bundled_buildings(tmp_path) == ["building_polygon_3857.mbtiles", "building_polygon_4087.mbtiles"]


def test_a_rerun_fetches_and_tiles_only_the_projection_that_is_missing(tmp_path):
    result, calls = _run(tmp_path, tiled=["3857"])

    assert result.returncode == 0, result.stderr
    assert calls == ["fetch 4087", "tile 4087"]
    assert (tmp_path / "rbt" / "overture" / "building_polygon_3857.mbtiles").read_text() == "tiled by an earlier run"
    # The projection tiled earlier is still bundled.
    assert _bundled_buildings(tmp_path) == ["building_polygon_3857.mbtiles", "building_polygon_4087.mbtiles"]
    assert "3857" in result.stdout.split("[overture]", 1)[1].splitlines()[0]


def test_a_rerun_with_every_projection_tiled_starts_nothing(tmp_path):
    result, calls = _run(tmp_path, tiled=["3857", "4087"])

    assert result.returncode == 0, result.stderr
    assert calls == []
    assert _bundled_buildings(tmp_path) == ["building_polygon_3857.mbtiles", "building_polygon_4087.mbtiles"]
