"""
bundler_model.py

Defines the Bundler data model: which TileLayer mbtiles to join and how, plus
the command builders for the two programs that can do the join, `tile-join`
and `abt-tilejoin`. Actually running the join and writing output happens in
export/bundler.py.
"""

import datetime
import sqlite3
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from .tile_layer_model import TileLayer


# Page cache of each connection abt-tilejoin opens on an input, in KiB. It
# opens one for every input on every worker thread: about 62 x 48 on a planet
# host, in each of the three bundlers init.sh runs at once. At SQLite's
# default each can grow to about 8 MiB. On the 43-input test set at 16
# threads, 512 KiB took peak memory from 2,106 MiB to 912 MiB for 4% more
# time (7.11 s against 6.84 s; tilejoin-rs/bench/results/bench.tsv).
TILEJOIN_RS_READER_CACHE_KB = 512


class JoinTool(str, Enum):
    """The program the bundler joins the per-layer files with.

    TILE_JOIN is tippecanoe's `tile-join`, which decodes and re-encodes every
    feature. TILEJOIN_RS is `abt-tilejoin` (../../tilejoin-rs/), which
    concatenates the layers of each tile without decoding them. That is only
    correct while every input brings its own layer names, and abt-tilejoin
    stops if two inputs share one, where tile-join would merge their
    features.
    """
    TILE_JOIN = "tile-join"
    TILEJOIN_RS = "tilejoin-rs"

    @property
    def binary(self) -> str:
        """The executable, as it is looked up on PATH."""
        return {JoinTool.TILE_JOIN: "tile-join", JoinTool.TILEJOIN_RS: "abt-tilejoin"}[self]

    @property
    def task(self) -> str:
        """The task name the join is recorded under in summary.json, so that
        a duration there says which tool it belongs to."""
        return self.value.replace("-", "_")


class Bundler(BaseModel):
    """A model to join multiple MBTiles files into a single package.

    Attributes:
        bundled_dir: The directory where the final bundled MBTiles file will be saved.
        log_dir: This run's directory for the join tool's log. Not bundled_dir, where
            every run wrote the same file name and so replaced the last run's log.
        package_name: The filename for the final output (e.g., "joined.mbtiles").
        tile_layers: A list of TileLayer objects to be included in the bundle.
        additional_mbtiles: Paths to externally-produced mbtiles files to fold into the
            bundle alongside the tile_layers (e.g. contours). Zero, one, or many. A path
            that doesn't exist is skipped with a NOTE (see tile_list).
        metadata: Descriptive metadata (name, description, attribution, tags, license,
            etc., typically loaded from the schema repo's tile-metadata/metadata.py) to
            write into the joined mbtiles. `tile-join` has flags for only a few of these
            (-n name, -N description, -A attribution), so all of them are written directly
            into the metadata table after the join completes; the name also goes to -n. Keys
            tile-join computes itself from actual tile content (bounds, center, format)
            are left out of that write -- see mbtiles_metadata.TOOL_COMPUTED_METADATA_KEYS;
            bundler.py handles bounds and center itself.
        max_zoom: Optional zoom cap for the bundled output (e.g. for an RBT
            Small package). When set, bundler.py pre-trims every input to
            this zoom level before tile-join runs. None means no cap.
        join_tool: The program that does the join. See JoinTool.
    """
    bundled_dir: Path
    log_dir: Path
    package_name: str = "joined.mbtiles"
    tile_layers: List[TileLayer]
    additional_mbtiles: List[Path] = []
    metadata: Optional[Dict[str, Any]] = None
    max_zoom: Optional[int] = None
    join_tool: JoinTool = JoinTool.TILE_JOIN

    @staticmethod
    def _has_tiles(path: Path) -> bool:
        """
        Returns True if an MBTiles file has a `tiles` table AND it's actually
        populated. export only moves a finished tileset into place (see
        exporter.py), but tippecanoe creates and initializes its output before
        it reads any input, so a stub that an older export left at the final
        path, or an empty -q input, can have a tiles table with no rows.
        Checking table existence alone isn't enough to exclude those.
        """
        try:
            con = sqlite3.connect(path)
            # sqlite3.Connection's own context-manager protocol only
            # commits/rolls back a transaction on exit -- it does not
            # close the connection, so this uses an explicit finally
            # instead (matching mbtiles_metadata.py's consistent pattern).
            try:
                cur = con.cursor()
                cur.execute("SELECT count(*) FROM sqlite_master WHERE name='tiles' AND type IN ('table', 'view')")
                if cur.fetchone()[0] != 1:
                    return False
                cur.execute("SELECT 1 FROM tiles LIMIT 1")
                return cur.fetchone() is not None
            finally:
                con.close()
        except Exception:
            return False

    @cached_property
    def tile_list(self) -> List[Path]:
        """Generates a list of all MBTiles file paths to be joined.

        Excludes files with no tiles -- no tiles table, or an empty one (see
        _has_tiles) -- which would cause tile-join to fail.

        Looks for either a `.mbtiles` or `.btis` file per layer -- the Bundler
        doesn't know whether `export` was run with --projection-override, so
        it discovers the actual extension on disk rather than assuming
        `.mbtiles`. See mbtiles_metadata.resolve_crs_from_files (used by
        bundler.py), which reads the truth back out of whichever
        file it finds.

        A layer with neither file on disk, and an additional_mbtiles path
        that doesn't exist, are skipped too. export moves a layer's file into
        place only once tippecanoe succeeds, and tippecanoe fails a layer with
        no features (see mbtiles_metadata.is_complete_tileset), so a missing
        layer file means that layer's export failed, found no features, or
        never ran. Each kind of skip prints its own NOTE line -- otherwise
        that layer would just go missing from the bundle -- and since this is
        a cached_property, each NOTE prints once per Bundler even though
        bundler.py reads tile_list more than once.
        """
        additional = [p for p in self.additional_mbtiles if p.exists()]
        missing_additional = [str(p) for p in self.additional_mbtiles if not p.exists()]
        layer_files = []
        missing_layers = []
        for t in self.tile_layers:
            for extension in ("mbtiles", "btis"):
                candidate = t.mbtiles_dir / f"{t.layer_id}.{extension}"
                if candidate.exists():
                    layer_files.append(candidate)
                    break
            else:  # no break: neither extension exists for this layer
                missing_layers.append(t.layer_id)
        if missing_layers:
            print(
                f"NOTE: skipping {len(missing_layers)} layer mbtiles not found on disk "
                f"(no .mbtiles or .btis): {', '.join(missing_layers)}"
            )
        if missing_additional:
            print(
                f"NOTE: skipping {len(missing_additional)} additional mbtiles not found on disk: "
                f"{', '.join(missing_additional)}"
            )
        candidates = layer_files + additional
        has_tiles = {p: self._has_tiles(p) for p in candidates}
        valid = [p for p in candidates if has_tiles[p]]
        skipped = [p.name for p in candidates if not has_tiles[p]]
        if skipped:
            print(f"NOTE: skipping {len(skipped)} empty mbtiles (no tiles): {', '.join(skipped)}")
        return valid

    @property
    def bundled_mbtiles_path(self) -> Path:
        """Returns the full path to the final bundled MBTiles file."""
        return self.bundled_dir / self.package_name

    @property
    def bundled_mbtiles_partial(self) -> Path:
        """Where bundler.py builds the bundle: tile-join writes here and the
        metadata is rewritten here, and only the finished file is moved to
        bundled_mbtiles_path. In bundled_dir so the move is a rename on one
        filesystem; in a subdirectory so a half-built file can never be
        mistaken for a bundle (see exporter.py, which stages the same way)."""
        return self.bundled_dir / ".partial" / self.package_name

    @property
    def bundled_mbtiles_tmp(self) -> Path:
        """Returns the full path to the temporary bundled MBTiles file."""
        tmp_dir = self.bundled_dir / "_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        return tmp_dir

    def build_tile_join_cmd(self, files: List[Path], output: Optional[Path] = None) -> List[str]:
        """Constructs a 'tile-join' command joining exactly the given files
        into `output` (bundled_mbtiles_path when not given).

        Split out from `tile_join_cmd` so bundler.py can join a set of
        zoom-trimmed temporary copies (see `max_zoom`) instead of the
        original `tile_list` inputs, and write to bundled_mbtiles_partial
        instead of the final path, without duplicating the name logic.
        """
        return [
            "tile-join",
            "-pk",  # Don't skip tiles larger than 500K.
            "-n", self._tileset_name(),
            "--output", str(output if output is not None else self.bundled_mbtiles_path),
            *[str(p) for p in files],
        ]

    def build_tilejoin_rs_cmd(self, files: List[Path], output: Optional[Path] = None) -> List[str]:
        """Constructs the 'abt-tilejoin join' command that joins the same
        files into the same output as build_tile_join_cmd.

        No -pk: abt-tilejoin drops no tile for its size. --output is spelled
        out, as in the tile-join command, so one lookup finds the output
        path in either.
        """
        return [
            "abt-tilejoin", "join",
            "-n", self._tileset_name(),
            "--reader-cache-kb", str(TILEJOIN_RS_READER_CACHE_KB),
            "--output", str(output if output is not None else self.bundled_mbtiles_path),
            *[str(p) for p in files],
        ]

    def build_join_cmd(self, files: List[Path], output: Optional[Path] = None) -> List[str]:
        """The join command for `join_tool`: what bundler.py runs."""
        if self.join_tool is JoinTool.TILEJOIN_RS:
            return self.build_tilejoin_rs_cmd(files, output)
        return self.build_tile_join_cmd(files, output)

    def _tileset_name(self) -> str:
        """The `name` row either tool is given: the schema's, or a dated default."""
        default_name = f"Army Basemap Tiles (Build: {datetime.datetime.now().strftime('%Y-%m-%d')})"
        return self.metadata.get("name", default_name) if self.metadata else default_name

    @property
    def tile_join_cmd(self) -> List[str]:
        """Constructs the full 'tile-join' command using all tile inputs."""
        return self.build_tile_join_cmd(self.tile_list)
