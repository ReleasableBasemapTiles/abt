"""
trim.py

Cuts a finished bundle at a zoom level: the RBT-LITE variants are the 3857
bundle with every tile above the cap left out. Cutting the joined file is a
single indexed SQLite copy, where running the bundler again with --max-zoom
trims every layer and re-joins them all.
"""

import json
import sqlite3
from pathlib import Path

from .bundler import _trim_mbtiles


def _fit_vector_layers(mbtiles_path: Path, max_zoom: int) -> None:
    """Makes the `json` row's vector_layers describe the cut file.

    A layer that starts above the cap (Overture buildings start at z11) has
    no tiles left, so it is removed, and every other layer's maxzoom is
    lowered to the cap. tilestats, if a bundle still has them, would
    describe the full file, so they go too.
    """
    con = sqlite3.connect(mbtiles_path)
    try:
        row = con.execute("SELECT value FROM metadata WHERE name = 'json'").fetchone()
        if row is None:
            return
        document = json.loads(row[0])
        layers = []
        for layer in document.get("vector_layers", []):
            if int(layer.get("minzoom", 0)) > max_zoom:
                continue
            if "maxzoom" in layer:
                layer["maxzoom"] = min(int(layer["maxzoom"]), max_zoom)
            layers.append(layer)
        if "vector_layers" in document:
            document["vector_layers"] = layers
        document.pop("tilestats", None)
        con.execute(
            "UPDATE metadata SET value = ? WHERE name = 'json'",
            (json.dumps(document, separators=(",", ":")),),
        )
        con.commit()
    finally:
        con.close()


def trim_bundle(src: Path, dst: Path, max_zoom: int) -> None:
    """Writes `dst`: `src`'s tiles up to `max_zoom`, its metadata, and
    maxzoom and vector_layers fitted to the cut.

    Built as <dst>.partial and renamed into place last, so an interrupted run
    leaves no file at `dst` that looks finished.

    Raises:
        ValueError: If `src` has no tiles at or below `max_zoom`.
    """
    if max_zoom < 0:
        raise ValueError(f"max zoom must be 0 or more, got {max_zoom}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    partial = dst.with_name(dst.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        _trim_mbtiles(src, partial, max_zoom)
        con = sqlite3.connect(partial)
        try:
            kept = con.execute("SELECT count(*) FROM tiles").fetchone()[0]
        finally:
            con.close()
        if kept == 0:
            raise ValueError(f"{src} has no tiles at or below z{max_zoom}")
        _fit_vector_layers(partial, max_zoom)
        partial.replace(dst)
    finally:
        partial.unlink(missing_ok=True)
