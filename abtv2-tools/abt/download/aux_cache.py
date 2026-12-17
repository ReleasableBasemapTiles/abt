"""
aux_cache.py

Dated snapshots of the auxiliary downloads, kept in S3:

    <cache>/
    └── <data version>/        one snapshot per run that updates the cache
        └── <file>             each remote source's file, as it was downloaded

The aux sources are other people's servers, and a planet build stops at its
first step when one of them is down (NGA GeoNames was out for days). A run
that updates the cache saves what it downloaded, and a run whose source is
down takes that file from the newest snapshot that holds it and carries on.

An object's S3 user metadata says where its bytes are from: `source-url`,
`fetched-at` (when they left that URL, UTC) and, for a copy a run took from
the cache and put in its own snapshot, `carried-from` (the snapshot whose
run fetched them). Every snapshot then holds every source, stale or not.

Nothing here deletes from the cache. Old snapshots are reported (see
AuxCache.surplus), as publish reports old releases.
"""

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..publish import Destination, REQUESTER_PAYS, UPLOAD_CONFIG, version_key
from .downloader import partial_path

# Snapshots to keep in mind. Older ones are reported, never deleted.
SNAPSHOTS_TO_KEEP = 3


def source_path(file_path: Path) -> Path:
    """The hidden file beside a download that says where it came from."""
    return file_path.with_name(f".{file_path.name}.source.json")


def write_source(file_path: Path, record: Dict[str, Any]) -> None:
    """Records where `file_path` came from. `download` skips a file that is
    already in place, so a later run can't tell from the file alone when it
    was fetched, or that it is a cached copy standing in for a source that
    was down."""
    target = source_path(file_path)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(json.dumps(record, indent=2))
    os.replace(partial, target)


def read_source(file_path: Path) -> Optional[Dict[str, Any]]:
    """What write_source recorded for `file_path`, or None if there is no
    record or it can't be read: a download from before records were kept."""
    try:
        record = json.loads(source_path(file_path).read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


class AuxCacheMiss(Exception):
    """No snapshot in the cache holds the file."""


@dataclass(frozen=True)
class CachedCopy:
    """A file AuxCache.fetch brought back.

    Attributes:
        snapshot: The snapshot it was read from.
        fetched_at: When its bytes left their source, as the object's
            metadata has it, or None if the metadata doesn't say.
        origin_snapshot: The snapshot whose run fetched those bytes. The
            same as `snapshot` unless that run found the source down too and
            carried an older copy forward.
    """
    snapshot: str
    fetched_at: Optional[str]
    origin_snapshot: str


class AuxCache:
    """The snapshots under one S3 location, with every request marked
    Requester Pays as the release bucket needs.

    `make_client` is called once, the first time S3 is needed, so a run that
    never needs the cache never asks for AWS credentials. Safe to share
    between the download workers.
    """

    def __init__(self, destination: Destination, make_client: Callable[[], Any]):
        self.destination = destination
        self._make_client = make_client
        self._lock = threading.Lock()
        self._client: Any = None
        self._snapshots: Optional[Dict[str, Dict[str, int]]] = None
        # File name -> size, for what store() sent in this run.
        self.uploaded: Dict[str, int] = {}

    def url(self, version: str = "", filename: str = "") -> str:
        """The s3:// URL of the cache, of one snapshot (with a trailing
        slash) or of one file in a snapshot."""
        return self.destination.url(f"{version}/{filename}" if version else "")

    def _key(self, version: str, filename: str) -> str:
        return self.destination.key(f"{version}/{filename}")

    def _load(self) -> Dict[str, Dict[str, int]]:
        """The client and the listing, made on first use. Call with the lock held."""
        if self._snapshots is None:
            if self._client is None:
                self._client = self._make_client()
            prefix = self.destination.prefix
            found: Dict[str, Dict[str, int]] = {}
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.destination.bucket, Prefix=prefix, **REQUESTER_PAYS):
                for entry in page.get("Contents", []):
                    version, _, filename = entry["Key"][len(prefix):].partition("/")
                    if not filename or "/" in filename:
                        continue
                    try:
                        version_key(version)
                    except ValueError:
                        continue
                    found.setdefault(version, {})[filename] = entry["Size"]
            self._snapshots = found
        return self._snapshots

    def snapshots(self) -> Dict[str, Dict[str, int]]:
        """Every snapshot, as version -> file name -> size. The bucket is
        listed once, and store() keeps the answer up to date after that.
        Anything that isn't a file directly inside a folder named like a data
        version is not part of a snapshot and is left out."""
        with self._lock:
            return {version: dict(files) for version, files in self._load().items()}

    def newest_with(self, filename: str) -> Optional[str]:
        """The newest snapshot that holds `filename`, or None if none does.
        Not simply the newest snapshot: one from a run that failed part-way,
        or from before a source was added, doesn't hold everything."""
        holding = [version for version, files in self.snapshots().items() if filename in files]
        return max(holding, key=version_key) if holding else None

    def fetch(self, filename: str, file_path: Path) -> CachedCopy:
        """Downloads `filename` from the newest snapshot that holds it to
        `file_path`, through `<name>.part` as a download from the source
        goes, so a file at `file_path` is always a whole file.

        Raises:
            AuxCacheMiss: If no snapshot holds the file.
        """
        version = self.newest_with(filename)
        if version is None:
            raise AuxCacheMiss(f"no snapshot in {self.url()} holds {filename}")
        key = self._key(version, filename)
        metadata = self._client.head_object(
            Bucket=self.destination.bucket, Key=key, **REQUESTER_PAYS).get("Metadata", {})
        part = partial_path(file_path)
        self._client.download_file(
            Bucket=self.destination.bucket, Key=key, Filename=str(part), ExtraArgs=dict(REQUESTER_PAYS))
        os.replace(part, file_path)
        return CachedCopy(
            snapshot=version,
            fetched_at=metadata.get("fetched-at"),
            origin_snapshot=metadata.get("carried-from", version),
        )

    def store(self, path: Path, version: str, filename: str, metadata: Dict[str, str]) -> bool:
        """Uploads `path` into `version`'s snapshot as `filename`, with
        `metadata` as its S3 user metadata. Returns False, having sent
        nothing, when the snapshot already holds a file of that name and
        size: a rerun finds its downloads in place and uploads none again."""
        size = path.stat().st_size
        with self._lock:
            held = self._load().get(version, {}).get(filename)
            client = self._client
        if held == size:
            return False
        client.upload_file(
            Filename=str(path),
            Bucket=self.destination.bucket,
            Key=self._key(version, filename),
            ExtraArgs={**REQUESTER_PAYS, "Metadata": metadata},
            Config=UPLOAD_CONFIG,
        )
        with self._lock:
            self._snapshots.setdefault(version, {})[filename] = size
            self.uploaded[filename] = size
        return True

    def surplus(self, keep: int = SNAPSHOTS_TO_KEEP) -> List[str]:
        """The snapshots older than the newest `keep`, oldest first."""
        versions = sorted(self.snapshots(), key=version_key)
        return versions[:max(len(versions) - keep, 0)]
