"""
bundler.py

Runs the bundling step for a Bundler: joins all per-layer mbtiles into one
package with tile-join, or with abt-tilejoin when the Bundler names it, and
writes BTIS/descriptive metadata into the result.
"""

import os
from pathlib import Path
from typing import List
import sqlite3

from .bundler_model import Bundler
from ..utils.logger import get_logger
from ..utils.subprocess_tools import run_subprocess
from .mbtiles_metadata import (
    BTIS_SCHEMA_VERSION,
    BTIS_CHANGELOG_URL,
    TOOL_COMPUTED_METADATA_KEYS,
    OVERRIDE_ONLY_DROPPED_METADATA_KEYS,
    TIPPECANOE_BUILD_METADATA_KEYS,
    crs_area_of_use_bounds,
    resolve_crs_from_files,
    write_mbtiles_metadata,
    delete_mbtiles_metadata,
    strip_json_tilestats,
)


def _trim_mbtiles(src: Path, dst: Path, max_zoom: int) -> None:
    """Copies tiles with zoom_level <= max_zoom from src into a new dst mbtiles.

    Uses ATTACH + INSERT INTO ... SELECT so the transfer stays inside
    SQLite's C layer with no Python row iteration overhead. `src` is bound
    as a query parameter rather than interpolated into the ATTACH
    statement, so a source path containing a quote can't break it.
    """
    if dst.exists():
        dst.unlink()
    con = sqlite3.connect(dst)
    try:
        con.execute("PRAGMA synchronous = OFF")
        con.execute("PRAGMA journal_mode = MEMORY")
        con.execute("ATTACH DATABASE ? AS src", (str(src),))
        try:
            con.execute(
                "CREATE TABLE tiles "
                "(zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)"
            )
            con.execute(
                "INSERT INTO tiles "
                "SELECT zoom_level, tile_column, tile_row, tile_data "
                "FROM src.tiles WHERE zoom_level <= ?",
                (max_zoom,),
            )
            con.execute(
                "CREATE UNIQUE INDEX tiles_idx ON tiles (zoom_level, tile_column, tile_row)"
            )

            # Not every input has a metadata table -- a user-supplied
            # --additional-mbtiles file may not have one at all -- so check
            # before copying rather than assuming it's always present.
            has_metadata = con.execute(
                "SELECT count(*) FROM src.sqlite_master WHERE name = 'metadata' AND type = 'table'"
            ).fetchone()[0] == 1
            con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
            con.execute("CREATE UNIQUE INDEX metadata_name_idx ON metadata (name)")
            if has_metadata:
                con.execute(
                    "INSERT OR REPLACE INTO metadata (name, value) "
                    "SELECT name, value FROM src.metadata"
                )
            # OR REPLACE (backed by the unique index above) rather than an
            # UPDATE, which would silently no-op when the source has no
            # maxzoom row at all -- the trimmed copy's own maxzoom should
            # always reflect the cap just applied, regardless of source.
            con.execute(
                "INSERT OR REPLACE INTO metadata (name, value) VALUES ('maxzoom', ?)",
                (str(max_zoom),),
            )
            con.commit()
        finally:
            con.execute("DETACH DATABASE src")
    finally:
        con.close()


def export_bundled(bundle: Bundler) -> None:
    """Runs the join and writes BTIS/descriptive metadata into the joined output.

    The comments below say tile-join, the default. They hold for abt-tilejoin
    too except where one says otherwise: it deletes an existing output
    instead of refusing to write over it, and it writes fewer metadata rows
    (no center, description, attribution or tilestats, and only `generator`
    of the build-provenance rows), so some of the steps after the join find
    nothing to remove.
    """

    # Determine up front whether every input agrees on a projection (or all
    # default to Web Mercator) -- used below to decide whether the joined
    # output needs the projection-override metadata block (crs, bounds/
    # center recomputed for that CRS) instead of tile-join's own.
    crs = resolve_crs_from_files(bundle.tile_list)

    # Build under .partial/ and move the result into place last. tile-join
    # runs for hours on a planet bundle and the metadata edits below follow
    # it, so writing to the final path meant deleting the last good bundle
    # up front and, on any failure, leaving a partial or half-labelled file
    # where vundler and the upload look for a finished one. A partial left
    # by an interrupted run goes first: tile-join won't write over an
    # existing output.
    partial = bundle.bundled_mbtiles_partial
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.unlink(missing_ok=True)

    # When max_zoom is set (e.g. for an RBT Small package), pre-trim every
    # input to a zoom-capped copy using SQLite (fast indexed read), then
    # tile-join the small trimmed files instead of the full-resolution
    # originals. This avoids tile-join scanning the full dataset just to
    # filter by zoom. Trimmed copies are named with a positional prefix,
    # not just src.name -- tile_list can combine per-layer files from
    # different directories with additional_mbtiles, so two inputs could
    # otherwise share a basename and overwrite each other in _tmp.
    tile_files = bundle.tile_list
    trimmed_files: List[Path] = []
    try:
        if bundle.max_zoom is not None:
            logger = get_logger("trim", bundle.bundled_dir, "bundler")
            tmp_dir = bundle.bundled_mbtiles_tmp
            for i, src in enumerate(tile_files):
                dst = tmp_dir / f"{i:03d}_{src.name}"
                trimmed_files.append(dst)
                logger.info(f"Trimming {src.name} to z{bundle.max_zoom} ({i + 1}/{len(tile_files)})")
                _trim_mbtiles(src, dst, bundle.max_zoom)
            tile_files = trimmed_files

        run_subprocess(
            cmd=bundle.build_join_cmd(tile_files, output=partial),
            layer="joined",
            process_stage="bundler",
            log_dir=bundle.bundled_dir,
            tool_name=bundle.join_tool.binary,
        )
    finally:
        for f in trimmed_files:
            f.unlink(missing_ok=True)

    # tile-join always writes its own build-provenance rows (generator,
    # generator_options -- its full command line, one path per input layer,
    # which can run into the megabytes -- and strategies) into the joined
    # output. None of it is useful in a shipped package, so it's stripped
    # unconditionally here rather than left for a manual cleanup pass.
    delete_mbtiles_metadata(partial, list(TIPPECANOE_BUILD_METADATA_KEYS))
    strip_json_tilestats(partial)

    if crs is not None:
        # tile-join's own computed bounds/center (and
        # antimeridian_adjusted_bounds) are only meaningful for real Web
        # Mercator output -- see crs_area_of_use_bounds. Under
        # --projection-override, tile-join's math is provably wrong, so
        # replace bounds/center with the target CRS's actual area of use
        # and drop the non-spec-required antimeridian field entirely. With
        # no override, tile-join's own bounds/center are legitimate (real
        # Web Mercator math on real Web Mercator data) and are left alone.
        epsg_code = int(crs.split(":")[1])
        bounds, center = crs_area_of_use_bounds(epsg_code)
        write_mbtiles_metadata(partial, {
            "bounds": ",".join(str(v) for v in bounds),
            "center": ",".join(str(v) for v in center),
            "crs": crs,
            "btp_schema_version": BTIS_SCHEMA_VERSION,
            "changelog_url": BTIS_CHANGELOG_URL,
        })
        delete_mbtiles_metadata(partial, list(OVERRIDE_ONLY_DROPPED_METADATA_KEYS))
    elif bundle.metadata and "center" in bundle.metadata:
        # No projection override, so tile-join's own bounds are legitimate
        # Web Mercator math and are left alone. Its computed *center*,
        # though, is just wherever the densest tile content happened to
        # land (e.g. a random z13 tile) -- not a meaningful default view for
        # a released package. When the schema declares one, it wins.
        # abt-tilejoin's bounds are the union of the inputs' own `bounds`
        # rows, which tippecanoe takes from the features, where tile-join's
        # are snapped out to tile edges; it writes no center, so the
        # schema's is the only one such a bundle gets.
        declared_center = ",".join(str(v) for v in bundle.metadata["center"])
        write_mbtiles_metadata(partial, {"center": declared_center})

    # tile-join has flags for only a few `metadata` rows (-n name,
    # -N description, -A attribution), not tags, license and the rest, so
    # they're all written directly. bounds/center/format are excluded here
    # since they're either handled above (bounds/center) or left to
    # tile-join itself (format).
    if bundle.metadata:
        descriptive_metadata = {
            k: v for k, v in bundle.metadata.items()
            if k not in TOOL_COMPUTED_METADATA_KEYS
        }
        write_mbtiles_metadata(partial, descriptive_metadata)

    # A run killed while it wrote the final path in place, as this function
    # did before it staged, leaves <name>-journal there, and SQLite replays a
    # journal into whichever database it next finds beside it: the finished
    # bundle, once it is renamed. Whatever that journal belonged to is being
    # replaced, so it goes first.
    final = bundle.bundled_mbtiles_path
    final.with_name(final.name + "-journal").unlink(missing_ok=True)
    os.replace(partial, final)
