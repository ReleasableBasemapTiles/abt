"""
pmtiles.py

Converts a bundled .mbtiles into a single-file PMTiles archive by running
the pmtiles CLI (protomaps/go-pmtiles): `pmtiles convert`. The archive holds
the same tiles under the same z/x/y addresses -- convert doesn't reproject
or re-encode them -- so a bundle built with --projection-override gives an
archive that is non-standard in the same way the bundle is, with its `crs`
row carried into the archive's JSON metadata.
"""

import os
import re
from pathlib import Path
from typing import Set

from .export.mbtiles_metadata import is_complete_tileset
from .utils.subprocess_tools import run_subprocess

# What go-pmtiles names its temp file: os.CreateTemp(tmpdir, "pmtiles"),
# i.e. the prefix followed by a random number.
_TEMP_FILE = re.compile(r"pmtiles\d+")


def _temp_files(directory: Path) -> Set[Path]:
    return {p for p in directory.iterdir() if p.is_file() and _TEMP_FILE.fullmatch(p.name)}


def convert(mbtiles_path: Path, output_path: Path, log_dir: Path) -> None:
    """Converts `mbtiles_path` to a PMTiles archive at `output_path`.

    --tmpdir is the directory the archive is written to. convert first
    writes every tile to a temp file about the size of the finished archive,
    and by default that goes to the system temp directory -- on a build
    host, a root volume far smaller than a planet bundle. The output
    directory is the one place known to have room for the archive, so the
    temp file goes there too; the conversion needs about twice the archive's
    size free in it. pmtiles only accepts a --tmpdir that already exists,
    hence the mkdir.

    Built under .partial/ and moved into place last, like the bundle itself:
    convert writes its output only at the end, as one long copy out of the
    temp file, so a kill during that copy would otherwise leave a truncated
    archive where the publish step looks for a finished one. An archive from
    an earlier run stays in place until the new one is complete.

    Raises:
        ValueError: If `mbtiles_path` is missing or holds no tiles.
        subprocess.CalledProcessError: If pmtiles exits non-zero.
    """
    if not is_complete_tileset(mbtiles_path):
        raise ValueError(f"{mbtiles_path} is missing or holds no tiles, so there is nothing to convert; run the bundler first")

    output_dir = output_path.parent
    partial = output_dir / ".partial" / output_path.name
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.unlink(missing_ok=True)

    already_there = _temp_files(output_dir)
    try:
        run_subprocess(
            cmd=["pmtiles", "convert", "--tmpdir", str(output_dir), str(mbtiles_path), str(partial)],
            layer=output_path.stem,
            process_stage="pmtiles",
            log_dir=log_dir,
            tool_name="pmtiles",
        )
    except BaseException:
        # pmtiles removes its temp file only on a clean return: on an error
        # it exits straight away, and a killed run can't tidy up at all.
        # Left alone, each failed attempt would strand an archive-sized file
        # on the build volume. Only files that appeared during this run are
        # removed, so a conversion running beside this one keeps its own.
        for leftover in _temp_files(output_dir) - already_there:
            leftover.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        raise
    os.replace(partial, output_path)
