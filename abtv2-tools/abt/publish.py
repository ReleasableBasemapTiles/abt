"""
publish.py

Publishes a finished build to the RBT release layout in S3:

    <destination>/
    ├── latest/                    newest release only
    │   ├── manifest.json          written last
    │   ├── 3857/RBT.mbtiles, RBT.pmtiles, TERRAIN.mbtiles, TERRAIN.pmtiles
    │   ├── 3395/RBT.btis,    TERRAIN.btis
    │   └── 4087/RBT.mbtiles, RBT.pmtiles, TERRAIN.mbtiles, TERRAIN.pmtiles
    └── releases/<data version>/   previous releases, same layout

A release is the three projections together, so all three are published or
none. The manifest is what says latest/ is complete: it leaves latest/ before
anything else moves and is written back last, so a reader never finds a
manifest describing files that are being replaced, and an interrupted publish
leaves latest/ without one.

TERRAIN is not built by this pipeline and is never uploaded from here. It is
carried forward: the TERRAIN objects in latest/ stay where they are and are
copied into the outgoing release. New terrain is put in latest/ by hand.

The same bucket also holds aux-cache/<data version>/, which download keeps
(see download/aux_cache.py). It is not part of the release layout, and
nothing here reads or writes it.

This module checks and plans; nothing in it writes to the bucket except
execute_plan.
"""

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from boto3.s3.transfer import TransferConfig
from pyproj import CRS

from .export.mbtiles_metadata import read_mbtiles_crs
from .utils.fields import check_data_version

# The release bucket is Requester Pays: S3 answers a request without this
# with 403, unless the caller is the bucket's owner. Sent on every call, since
# it is harmless for the owner and required for everyone else.
REQUESTER_PAYS = {"RequestPayer": "requester"}

# What each projection ships, in upload order. 3395 is the one projection
# delivered as .btis; 3857 and 4087 also get a PMTiles archive.
RELEASE_FILES: Dict[int, Tuple[str, ...]] = {
    3857: ("RBT.mbtiles", "RBT.pmtiles"),
    3395: ("RBT.btis",),
    4087: ("RBT.mbtiles", "RBT.pmtiles"),
}
# What a complete release also holds, supplied outside this pipeline. Only
# used to warn about a file that isn't there to carry forward.
TERRAIN_FILES: Dict[int, Tuple[str, ...]] = {
    3857: ("TERRAIN.mbtiles", "TERRAIN.pmtiles"),
    3395: ("TERRAIN.btis",),
    4087: ("TERRAIN.mbtiles", "TERRAIN.pmtiles"),
}

LATEST = "latest/"
RELEASES = "releases/"
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
# Past releases to keep. Older ones are reported, never deleted.
KEEP_PAST_RELEASES = 3

_PMTILES_MAGIC = b"PMTiles"
_HASH_CHUNK = 8 * 1024 * 1024

# A planet bundle is on the order of 100 GB. 64 MiB parts keep it well under
# S3's 10,000-part limit without s3transfer having to raise the part size
# itself, at about 640 MiB in flight.
UPLOAD_CONFIG = TransferConfig(multipart_chunksize=64 * 1024 * 1024, max_concurrency=10)
# A copy moves no bytes through this host, only one request per part, so the
# parts can be large: 1 GiB is 300 requests for a 300 GB TERRAIN file.
COPY_CONFIG = TransferConfig(multipart_chunksize=1024 * 1024 * 1024, max_concurrency=10)


class PublishError(Exception):
    """A reason not to publish: a check on the build or the bucket failed."""


@dataclass(frozen=True)
class Destination:
    """Where the release layout is rooted: a bucket and an optional key
    prefix, which is empty or ends with a slash."""
    bucket: str
    prefix: str = ""

    @classmethod
    def parse(cls, url: str) -> "Destination":
        """Parses s3://bucket or s3://bucket/some/prefix."""
        if not url.startswith("s3://"):
            raise PublishError(f"destination must look like s3://bucket or s3://bucket/prefix (got {url!r})")
        bucket, _, prefix = url[len("s3://"):].partition("/")
        if not bucket:
            raise PublishError(f"destination must look like s3://bucket or s3://bucket/prefix (got {url!r})")
        prefix = prefix.strip("/")
        return cls(bucket=bucket, prefix=f"{prefix}/" if prefix else "")

    def key(self, relative: str) -> str:
        return f"{self.prefix}{relative}"

    def url(self, relative: str = "") -> str:
        return f"s3://{self.bucket}/{self.prefix}{relative}"


@dataclass(frozen=True)
class LocalFile:
    """One file of the build and the name it is published under."""
    srs: int
    name: str
    path: Path
    size: int

    @property
    def relative(self) -> str:
        """Its key below latest/, e.g. 3857/RBT.mbtiles."""
        return f"{self.srs}/{self.name}"


def format_bytes(size: int) -> str:
    """A size as e.g. '512 B', '3.4 MB' or '102.4 GB'."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def version_key(version: str) -> Tuple[str, int]:
    """Orders data versions: by date, then by build counter as a number, so
    2026-12-16.10 follows 2026-12-16.9. Raises ValueError for anything that
    isn't a data version."""
    date, _, counter = check_data_version(version).rpartition(".")
    return date, int(counter)


def _same_version(a: Any, b: str) -> bool:
    """Whether two data versions are one release. By key, not by text:
    2026-12-16.00 is 2026-12-16.0 again."""
    try:
        return version_key(a) == version_key(b)
    except (ValueError, TypeError):
        return False


def _is_terrain(relative: str) -> bool:
    return relative.rsplit("/", 1)[-1].startswith("TERRAIN.")


# --- the local build -----------------------------------------------------------

def working_dir_for(working_dir: Path, srs: int) -> Path:
    """A projection's working directory, by init.sh's convention: 3857 has
    `working_dir` itself and every other projection `<working_dir>-<srs>`."""
    if srs == 3857:
        return working_dir
    return working_dir.with_name(f"{working_dir.name}-{srs}")


def _bundle_path(bundled_dir: Path) -> Path:
    # Same lookup as cli_funcs.vundler.resolve_input: joined.btis only
    # matters for a bundle built before the bundler always named it .mbtiles.
    for name in ("joined.mbtiles", "joined.btis"):
        if (bundled_dir / name).is_file():
            return bundled_dir / name
    return bundled_dir / "joined.mbtiles"


def collect_local_files(working_dir: Path) -> List[LocalFile]:
    """Finds every file of the release under `working_dir` (3857's) and its
    sibling directories. Raises PublishError naming all the missing ones, so
    one run reports the whole picture."""
    files: List[LocalFile] = []
    missing: List[Path] = []
    for srs, names in RELEASE_FILES.items():
        bundled_dir = working_dir_for(working_dir, srs) / "bundled"
        for name in names:
            path = bundled_dir / "joined.pmtiles" if name.endswith(".pmtiles") else _bundle_path(bundled_dir)
            if path.is_file():
                files.append(LocalFile(srs=srs, name=name, path=path, size=path.stat().st_size))
            else:
                missing.append(path)
    if missing:
        listed = "\n".join(f"  {path}" for path in missing)
        raise PublishError(
            f"a release needs all of {', '.join(str(srs) for srs in RELEASE_FILES)}, and these files are missing "
            f"(run the bundler, and the pmtiles stage for 3857 and 4087):\n{listed}"
        )
    return files


def _read_bundle_version(path: Path) -> Optional[str]:
    con = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM metadata WHERE name = 'version'").fetchone()
        return row[0] if row else None
    except sqlite3.Error as e:
        raise PublishError(f"{path} is not a readable bundle: {e}")
    finally:
        con.close()


def check_local_files(files: List[LocalFile], data_version: Optional[str] = None) -> str:
    """Checks the build is one release and returns its data version.

    Every bundle must carry the same `version` row (and `data_version`, when
    given), and the `crs` row its projection calls for: none for 3857,
    EPSG:<srs> for the others. Each PMTiles archive must be one, and no older
    than the bundle next to it. Raises PublishError listing every problem.
    """
    problems: List[str] = []
    versions: Dict[Path, Optional[str]] = {}
    bundles: Dict[int, LocalFile] = {}
    for file in files:
        if file.name.endswith(".pmtiles"):
            continue
        bundles[file.srs] = file
        versions[file.path] = _read_bundle_version(file.path)
        expected_crs = None if file.srs == 3857 else f"EPSG:{file.srs}"
        found_crs = read_mbtiles_crs(file.path)
        if found_crs != expected_crs:
            problems.append(
                f"{file.path}: crs is {found_crs or 'not set'}, but {file.relative} needs "
                f"{expected_crs or 'no crs row (Web Mercator)'}"
            )

    for path, version in versions.items():
        if version is None:
            problems.append(f"{path}: has no version row; rebuild it with the bundler")
    distinct = {version for version in versions.values() if version is not None}
    if len(distinct) > 1:
        details = ", ".join(f"{path}={version}" for path, version in versions.items())
        problems.append(f"the bundles carry different data versions: {details}")
    elif data_version is not None and distinct and distinct != {data_version}:
        problems.append(f"the bundles carry data version {next(iter(distinct))}, not {data_version}")

    for file in files:
        if not file.name.endswith(".pmtiles"):
            continue
        with file.path.open("rb") as handle:
            if handle.read(len(_PMTILES_MAGIC)) != _PMTILES_MAGIC:
                problems.append(f"{file.path}: not a PMTiles archive")
        bundle = bundles.get(file.srs)
        # The bundler ran again and the pmtiles stage didn't: the archive
        # would ship the previous build's tiles under the new version.
        if bundle is not None and file.path.stat().st_mtime < bundle.path.stat().st_mtime:
            problems.append(f"{file.path}: older than {bundle.path}; run the pmtiles stage again")

    if problems:
        raise PublishError("the build is not ready to publish:\n" + "\n".join(f"  {p}" for p in problems))
    version = next(iter(distinct))
    try:
        return check_data_version(version)
    except ValueError as e:
        raise PublishError(f"the bundles' version is not a data version: {e}")


def sha256_of(path: Path) -> str:
    """The file's SHA-256, as hex, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


# --- the bucket ------------------------------------------------------------------

class ReleaseBucket:
    """The S3 calls publishing makes, with keys given relative to the
    destination and every request marked Requester Pays."""

    def __init__(self, client: Any, destination: Destination):
        self.client = client
        self.destination = destination

    def list(self, relative_prefix: str) -> Dict[str, int]:
        """Every object under `relative_prefix`, as its key below that
        prefix -> size. Skips the zero-byte "folder" keys the S3 console
        creates."""
        prefix = self.destination.key(relative_prefix)
        found: Dict[str, int] = {}
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.destination.bucket, Prefix=prefix, **REQUESTER_PAYS):
            for entry in page.get("Contents", []):
                if not entry["Key"].endswith("/"):
                    found[entry["Key"][len(prefix):]] = entry["Size"]
        return found

    def read(self, relative: str) -> bytes:
        response = self.client.get_object(
            Bucket=self.destination.bucket, Key=self.destination.key(relative), **REQUESTER_PAYS)
        return response["Body"].read()

    def size(self, relative: str) -> int:
        response = self.client.head_object(
            Bucket=self.destination.bucket, Key=self.destination.key(relative), **REQUESTER_PAYS)
        return response["ContentLength"]

    def copy(self, source: str, target: str) -> None:
        """A server-side copy. boto3 does it in parts above its threshold,
        which S3 requires above 5 GB."""
        self.client.copy(
            CopySource={"Bucket": self.destination.bucket, "Key": self.destination.key(source)},
            Bucket=self.destination.bucket,
            Key=self.destination.key(target),
            ExtraArgs=dict(REQUESTER_PAYS),
            Config=COPY_CONFIG,
        )

    def upload(self, path: Path, relative: str) -> None:
        self.client.upload_file(
            Filename=str(path),
            Bucket=self.destination.bucket,
            Key=self.destination.key(relative),
            ExtraArgs=dict(REQUESTER_PAYS),
            Config=UPLOAD_CONFIG,
        )

    def write(self, relative: str, body: bytes, content_type: str) -> None:
        self.client.put_object(
            Bucket=self.destination.bucket, Key=self.destination.key(relative),
            Body=body, ContentType=content_type, **REQUESTER_PAYS)

    def delete(self, relative: str) -> None:
        self.client.delete_object(
            Bucket=self.destination.bucket, Key=self.destination.key(relative), **REQUESTER_PAYS)


@dataclass
class RemoteState:
    """What the bucket holds before a publish."""
    # Key below latest/ -> size, manifest.json included.
    latest: Dict[str, int]
    # latest/manifest.json, parsed; None if there isn't one.
    manifest: Optional[Any]
    # Key below releases/ (<version>/<srs>/<name>) -> size.
    releases: Dict[str, int]

    @property
    def release_names(self) -> List[str]:
        return sorted({key.split("/", 1)[0] for key in self.releases if "/" in key})


def read_remote_state(bucket: ReleaseBucket) -> RemoteState:
    """Lists latest/ and releases/ and reads latest/manifest.json. Read-only."""
    latest = bucket.list(LATEST)
    manifest = None
    if MANIFEST_NAME in latest:
        try:
            manifest = json.loads(bucket.read(LATEST + MANIFEST_NAME))
        except ValueError as e:
            raise PublishError(f"{bucket.destination.url(LATEST + MANIFEST_NAME)} is not valid JSON ({e})")
    return RemoteState(latest=latest, manifest=manifest, releases=bucket.list(RELEASES))


def check_remote_state(state: RemoteState, version: str) -> Optional[str]:
    """Checks the bucket can take `version` and returns the version now in
    latest/, which is the one to rotate out, or None for a first release.

    Raises PublishError if latest/ holds tiles without a manifest (an
    interrupted publish, or files put there by hand), if `version` is
    already published or older than the one in latest/, or if rotating would
    merge latest/ into a release that already exists.
    """
    tiles = sorted(key for key in state.latest if key != MANIFEST_NAME and not _is_terrain(key))
    # Whether the object is there, not what it parsed to: a manifest.json
    # holding `null` is still a release someone has to look at, and must not
    # pass for a bucket before its first one.
    if MANIFEST_NAME not in state.latest:
        if tiles:
            raise PublishError(
                f"latest/ holds {len(tiles)} file(s) but no manifest.json (for example {tiles[0]}). That is what "
                "an interrupted publish leaves behind, so it isn't safe to rotate or overwrite. Finish or undo "
                "that publish by hand first: either restore latest/ from the release it was moved to, or delete "
                "the stray files. latest/ may hold TERRAIN files alone."
            )
        previous = None
    else:
        previous = state.manifest.get("version") if isinstance(state.manifest, dict) else None
        try:
            version_key(previous)
        except (ValueError, TypeError):
            raise PublishError(
                f"latest/manifest.json has no usable version (found {previous!r}), so the release in latest/ "
                "can't be named or moved to releases/"
            )
        if _same_version(previous, version):
            raise PublishError(f"data version {version} is already the release in latest/ (as {previous})")

    for name in state.release_names:
        if _same_version(name, version):
            raise PublishError(f"data version {version} was already published: releases/{name}/ exists")
    if previous is not None:
        if version_key(previous) > version_key(version):
            raise PublishError(
                f"latest/ holds {previous}, which is newer than {version}; publishing would put an older "
                "release in latest/"
            )
        if previous in state.release_names:
            raise PublishError(
                f"releases/{previous}/ already exists, so moving latest/ ({previous}) there would merge two "
                "copies of that release"
            )
    return previous


# --- the plan --------------------------------------------------------------------

@dataclass(frozen=True)
class Move:
    """One object of the outgoing release: copied from latest/ to
    releases/<previous>/, and then deleted from latest/ unless it stays."""
    source: str
    target: str
    size: int
    delete_source: bool


@dataclass
class Plan:
    version: str
    previous_version: Optional[str]
    # In order; the manifest first.
    moves: List[Move]
    uploads: List[LocalFile]
    # TERRAIN that stays in latest/: key below latest/ -> size.
    terrain: Dict[str, int]
    missing_terrain: List[str]
    # Past releases beyond KEEP_PAST_RELEASES, oldest first. Never deleted here.
    surplus_releases: List[str] = field(default_factory=list)


def build_plan(state: RemoteState, files: List[LocalFile], version: str) -> Plan:
    """Works out what publishing `version` would do. Call check_remote_state
    first; this assumes the bucket passed it."""
    previous = state.manifest.get("version") if isinstance(state.manifest, dict) else None
    moves: List[Move] = []
    if previous is not None:
        ordered = [MANIFEST_NAME] + sorted(key for key in state.latest if key != MANIFEST_NAME)
        moves = [
            Move(
                source=f"{LATEST}{key}",
                target=f"{RELEASES}{previous}/{key}",
                size=state.latest[key],
                # TERRAIN is the next release's too: one copy out, nothing
                # copied back.
                delete_source=not _is_terrain(key),
            )
            for key in ordered
        ]
    terrain = {key: size for key, size in state.latest.items() if _is_terrain(key)}
    expected_terrain = [f"{srs}/{name}" for srs, names in TERRAIN_FILES.items() for name in names]

    past = set(state.release_names)
    if previous is not None:
        past.add(previous)
    recognised = []
    for name in past:
        try:
            recognised.append((version_key(name), name))
        except ValueError:
            pass  # not a release directory this tool made; left out of the count
    newest_first = [name for _, name in sorted(recognised, reverse=True)]

    return Plan(
        version=version,
        previous_version=previous,
        moves=moves,
        uploads=list(files),
        terrain=terrain,
        missing_terrain=[key for key in expected_terrain if key not in terrain],
        surplus_releases=sorted(newest_first[KEEP_PAST_RELEASES:], key=version_key),
    )


def describe_plan(plan: Plan, destination: Destination) -> List[str]:
    """The plan as lines of text, for the dry run and ahead of a real one."""
    lines = [f"Release {plan.version} -> {destination.url()}"]
    if plan.previous_version is None:
        lines.append("  No release in latest/ yet: nothing to move to releases/.")
    else:
        lines.append(f"  latest/ holds {plan.previous_version}, which moves to {RELEASES}{plan.previous_version}/:")
        for move in plan.moves:
            verb = "move" if move.delete_source else "copy"
            kept = "" if move.delete_source else ", stays in latest/"
            lines.append(f"    {verb}  {move.source} -> {move.target} ({format_bytes(move.size)}{kept})")
    lines.append("  Upload:")
    for file in plan.uploads:
        lines.append(f"    {file.path} -> {LATEST}{file.relative} ({format_bytes(file.size)})")
    lines.append(f"  Then write {LATEST}{MANIFEST_NAME}.")
    if plan.missing_terrain:
        lines.append(
            "  WARNING: latest/ has no " + ", ".join(plan.missing_terrain) + " to carry forward. TERRAIN is not "
            "uploaded from here: put it in latest/ by hand. This release's manifest will not list it."
        )
    if plan.surplus_releases:
        lines.append(
            f"  More than {KEEP_PAST_RELEASES} past releases: " + ", ".join(
                f"{RELEASES}{name}/" for name in plan.surplus_releases)
            + " can be deleted by hand. Nothing is deleted from releases/ here."
        )
    return lines


def _crs_name(srs: str) -> str:
    try:
        return CRS.from_epsg(int(srs)).name
    except Exception:
        return f"EPSG:{srs}"


def build_manifest(
    version: str,
    schema_version: str,
    styles_version: str,
    latest: Dict[str, int],
    hashes: Dict[str, str],
    previous_manifest: Optional[Any] = None,
) -> Dict[str, Any]:
    """The manifest for a release whose latest/ holds `latest` (key below
    latest/ -> size in the bucket).

    `hashes` are the SHA-256s computed for the files uploaded this time. A
    carried-forward TERRAIN file keeps the hash the previous manifest gave it
    if its size still matches what that manifest recorded -- a different
    size means it was replaced by hand since, and the old hash would be wrong.
    """
    previous_projections = {}
    if isinstance(previous_manifest, dict) and isinstance(previous_manifest.get("projections"), dict):
        previous_projections = previous_manifest["projections"]

    projections: Dict[str, Dict[str, Any]] = {}
    for key in sorted(latest):
        srs, _, name = key.partition("/")
        if not srs.isdigit() or not name or "/" in name:
            continue  # not a <srs>/<file> of the layout
        entry: Dict[str, Any] = {"bytes": latest[key]}
        if key in hashes:
            entry["sha256"] = hashes[key]
        elif _is_terrain(key):
            try:
                recorded = previous_projections[srs]["files"][name]
                if recorded["bytes"] == latest[key] and "sha256" in recorded:
                    entry["sha256"] = recorded["sha256"]
            except (KeyError, TypeError):
                pass
        projections.setdefault(srs, {"name": _crs_name(srs), "files": {}})["files"][name] = entry

    return {
        "manifestVersion": MANIFEST_VERSION,
        "version": version,
        "date": version.rpartition(".")[0],
        "schema": schema_version,
        "styles": styles_version,
        "projections": {srs: projections[srs] for srs in sorted(projections, key=int)},
    }


def _verify_size(bucket: ReleaseBucket, relative: str, expected: int, what: str) -> None:
    found = bucket.size(relative)
    if found != expected:
        raise PublishError(
            f"{bucket.destination.url(relative)} is {found} bytes after the {what}, expected {expected}. "
            "The publish stopped here."
        )


def execute_plan(
    bucket: ReleaseBucket,
    plan: Plan,
    state: RemoteState,
    schema_version: str,
    styles_version: str,
    hashes: Dict[str, str],
    log=print,
) -> Dict[str, Any]:
    """Carries out `plan` and returns the manifest it wrote.

    In order: the manifest moves to releases/<previous>/; every other object
    of the outgoing release is copied there and its size checked; only then
    are the old tiles deleted from latest/, so a failed copy leaves them in
    place; the new files are uploaded and their sizes checked; the manifest
    is written last. Raises PublishError on a size that doesn't match.
    """
    if plan.moves:
        manifest_move, *data_moves = plan.moves
        log(f"  copy    {manifest_move.source} -> {manifest_move.target}")
        bucket.copy(manifest_move.source, manifest_move.target)
        _verify_size(bucket, manifest_move.target, manifest_move.size, "copy")
        log(f"  delete  {manifest_move.source}")
        bucket.delete(manifest_move.source)
        for move in data_moves:
            log(f"  copy    {move.source} -> {move.target} ({format_bytes(move.size)})")
            bucket.copy(move.source, move.target)
            _verify_size(bucket, move.target, move.size, "copy")
        for move in data_moves:
            if move.delete_source:
                log(f"  delete  {move.source}")
                bucket.delete(move.source)

    for file in plan.uploads:
        target = f"{LATEST}{file.relative}"
        log(f"  upload  {file.path} -> {target} ({format_bytes(file.size)})")
        bucket.upload(file.path, target)
        _verify_size(bucket, target, file.size, "upload")

    # Sizes as the bucket reports them now, hand-placed TERRAIN included.
    latest = bucket.list(LATEST)
    latest.pop(MANIFEST_NAME, None)
    manifest = build_manifest(
        version=plan.version,
        schema_version=schema_version,
        styles_version=styles_version,
        latest=latest,
        hashes=hashes,
        previous_manifest=state.manifest,
    )
    log(f"  write   {LATEST}{MANIFEST_NAME}")
    bucket.write(
        LATEST + MANIFEST_NAME,
        (json.dumps(manifest, indent=2) + "\n").encode(),
        content_type="application/json",
    )
    return manifest
