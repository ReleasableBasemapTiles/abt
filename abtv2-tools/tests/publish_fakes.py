"""Stand-ins shared by the publish and aux-cache tests: an in-memory S3 client
that records every call it is given, and builders for a finished build's
working directories. Nothing here reaches the network or a real bucket."""

import io
import os
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

BUCKET = "test-release-bucket"
PMTILES_HEADER = b"PMTiles\x03"


class FakeS3:
    """The part of a boto3 S3 client that publishing uses, over a dict of
    key -> bytes. `calls` holds (operation, keyword arguments) for every
    request, in order; `mutations` just the ones that change the bucket, as
    (operation, key)."""

    def __init__(self, objects: Optional[Dict[str, bytes]] = None):
        self.objects: Dict[str, bytes] = dict(objects or {})
        # Key -> the user metadata it was uploaded with, for the keys that have any.
        self.metadata: Dict[str, Dict[str, str]] = {}
        self.calls: List[Tuple[str, dict]] = []
        self.mutations: List[Tuple[str, str]] = []

    # --- reads ---------------------------------------------------------------
    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, **kwargs):
        self.calls.append(("list_objects_v2", kwargs))
        assert kwargs["Bucket"] == BUCKET
        contents = [
            {"Key": key, "Size": len(body)}
            for key, body in sorted(self.objects.items())
            if key.startswith(kwargs.get("Prefix", ""))
        ]
        # Always two pages, so a reader that stops at the first is caught.
        middle = len(contents) // 2
        return [{"Contents": page} if page else {} for page in (contents[:middle], contents[middle:])]

    def _existing(self, operation, key):
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": key}}, operation)
        return self.objects[key]

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        return {"Body": io.BytesIO(self._existing("GetObject", kwargs["Key"]))}

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        body = self._existing("HeadObject", kwargs["Key"])
        return {"ContentLength": len(body), "Metadata": dict(self.metadata.get(kwargs["Key"], {}))}

    def download_file(self, Bucket, Key, Filename, ExtraArgs=None, Config=None):
        self.calls.append(("download_file", {"Bucket": Bucket, "Key": Key, "Filename": Filename, "ExtraArgs": ExtraArgs}))
        Path(Filename).write_bytes(self._existing("GetObject", Key))

    # --- writes --------------------------------------------------------------
    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs))
        self.mutations.append(("put", kwargs["Key"]))
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))
        self.mutations.append(("delete", kwargs["Key"]))
        del self.objects[kwargs["Key"]]

    def copy(self, CopySource, Bucket, Key, ExtraArgs=None, Config=None):
        self.calls.append(("copy", {"CopySource": CopySource, "Bucket": Bucket, "Key": Key, "ExtraArgs": ExtraArgs}))
        self.mutations.append(("copy", Key))
        self.objects[Key] = self._existing("CopyObject", CopySource["Key"])

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None, Config=None):
        self.calls.append(("upload_file", {"Filename": Filename, "Bucket": Bucket, "Key": Key, "ExtraArgs": ExtraArgs}))
        self.mutations.append(("upload", Key))
        self.objects[Key] = Path(Filename).read_bytes()
        self.metadata[Key] = dict((ExtraArgs or {}).get("Metadata", {}))


def make_bundle(path: Path, version: Optional[str] = "2026-12-16.0", crs: Optional[str] = None) -> Path:
    """A one-tile bundle carrying the given `version` and `crs` rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    con.execute("INSERT INTO tiles VALUES (0, 0, 0, x'00')")
    for name, value in (("version", version), ("crs", crs)):
        if value is not None:
            con.execute("INSERT INTO metadata VALUES (?, ?)", (name, value))
    con.commit()
    con.close()
    return path


def make_pmtiles(path: Path, body: bytes = b"") -> Path:
    """A file that starts like a PMTiles archive, dated after the bundle
    beside it (an archive older than its bundle is refused as stale)."""
    path.write_bytes(PMTILES_HEADER + body)
    bundle = path.with_name("joined.mbtiles")
    if bundle.exists():
        newer = bundle.stat().st_mtime + 10
        os.utime(path, (newer, newer))
    return path


def make_build(root: Path, version: str = "2026-12-16.0") -> Path:
    """The three working directories init.sh leaves behind, each with its
    bundle, and an archive for 3857 and 4087. Returns 3857's."""
    run = root / "run-planet"
    make_bundle(run / "bundled" / "joined.mbtiles", version)
    make_pmtiles(run / "bundled" / "joined.pmtiles", b"3857")
    make_bundle(root / "run-planet-3395" / "bundled" / "joined.mbtiles", version, crs="EPSG:3395")
    make_bundle(root / "run-planet-4087" / "bundled" / "joined.mbtiles", version, crs="EPSG:4087")
    make_pmtiles(root / "run-planet-4087" / "bundled" / "joined.pmtiles", b"4087")
    return run


RBT_KEYS = ["3857/RBT.mbtiles", "3857/RBT.pmtiles", "3395/RBT.btis", "4087/RBT.mbtiles", "4087/RBT.pmtiles"]
TERRAIN_KEYS = ["3857/TERRAIN.mbtiles", "3857/TERRAIN.pmtiles", "3395/TERRAIN.btis",
                "4087/TERRAIN.mbtiles", "4087/TERRAIN.pmtiles"]


def published_release(version: str, prefix: str = "latest/", manifest: Optional[bytes] = None) -> Dict[str, bytes]:
    """The objects of a complete release under `prefix`, each with a body
    that says which release and file it is."""
    objects = {f"{prefix}{key}": f"{version} {key}".encode() for key in RBT_KEYS + TERRAIN_KEYS}
    objects[f"{prefix}manifest.json"] = manifest or f'{{"manifestVersion": 1, "version": "{version}"}}'.encode()
    return objects
