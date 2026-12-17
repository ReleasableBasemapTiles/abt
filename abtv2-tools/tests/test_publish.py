"""Tests for abt.publish: the release layout and file names, the checks made
on the local build and on the bucket before anything is written, the order a
release is rotated and uploaded in, and the manifest. S3 is an in-memory
stand-in (publish_fakes.FakeS3), so no test reaches a bucket."""

import json
import os

import pytest

from abt import publish
from abt.publish import (
    Destination,
    PublishError,
    ReleaseBucket,
    build_manifest,
    build_plan,
    check_local_files,
    check_remote_state,
    collect_local_files,
    describe_plan,
    execute_plan,
    read_remote_state,
    sha256_of,
)
from publish_fakes import (
    BUCKET,
    RBT_KEYS,
    TERRAIN_KEYS,
    FakeS3,
    make_build,
    make_bundle,
    make_pmtiles,
    published_release,
)

NEW = "2026-12-16.0"
OLD = "2026-10-08.0"


def bucket_over(client, prefix=""):
    return ReleaseBucket(client, Destination(bucket=BUCKET, prefix=prefix))


def publish_build(client, working_dir, hashes=None):
    """Plans and executes a publish of the build under `working_dir`."""
    bucket = bucket_over(client)
    files = collect_local_files(working_dir)
    version = check_local_files(files)
    state = read_remote_state(bucket)
    check_remote_state(state, version)
    plan = build_plan(state, files, version)
    return plan, execute_plan(bucket, plan, state, schema_version="2.2.1", styles_version="1.4.0", hashes=hashes or {})


# --- destination ------------------------------------------------------------

def test_a_bucket_url_parses_to_the_bucket_root():
    destination = Destination.parse("s3://releasable-basemap-tiles")
    assert (destination.bucket, destination.prefix) == ("releasable-basemap-tiles", "")
    assert destination.key("latest/manifest.json") == "latest/manifest.json"


@pytest.mark.parametrize("url", ["s3://bucket/RBT/data", "s3://bucket/RBT/data/"])
def test_a_prefix_is_kept_with_one_trailing_slash(url):
    destination = Destination.parse(url)
    assert (destination.bucket, destination.prefix) == ("bucket", "RBT/data/")
    assert destination.key("latest/manifest.json") == "RBT/data/latest/manifest.json"
    assert destination.url("latest/") == "s3://bucket/RBT/data/latest/"


@pytest.mark.parametrize("url", ["", "bucket", "s3://", "s3:///prefix", "https://bucket.s3.amazonaws.com/x"])
def test_anything_but_an_s3_url_is_rejected(url):
    with pytest.raises(PublishError, match="s3://"):
        Destination.parse(url)


# --- the local build ----------------------------------------------------------

def test_each_projection_publishes_its_bundle_and_only_3857_and_4087_a_pmtiles(tmp_path):
    run = make_build(tmp_path)

    files = collect_local_files(run)

    assert [f.relative for f in files] == RBT_KEYS
    by_key = {f.relative: f.path for f in files}
    assert by_key["3857/RBT.mbtiles"] == run / "bundled" / "joined.mbtiles"
    assert by_key["3857/RBT.pmtiles"] == run / "bundled" / "joined.pmtiles"
    # 3395 is the one projection shipped as .btis, and has no archive.
    assert by_key["3395/RBT.btis"] == tmp_path / "run-planet-3395" / "bundled" / "joined.mbtiles"
    assert by_key["4087/RBT.pmtiles"] == tmp_path / "run-planet-4087" / "bundled" / "joined.pmtiles"
    assert all(f.size == f.path.stat().st_size for f in files)


def test_every_missing_file_is_named_at_once(tmp_path):
    run = make_build(tmp_path)
    (run / "bundled" / "joined.pmtiles").unlink()
    (tmp_path / "run-planet-3395" / "bundled" / "joined.mbtiles").unlink()

    with pytest.raises(PublishError) as error:
        collect_local_files(run)

    assert "run-planet/bundled/joined.pmtiles" in str(error.value)
    assert "run-planet-3395/bundled" in str(error.value)


def test_the_data_version_is_the_one_every_bundle_carries(tmp_path):
    files = collect_local_files(make_build(tmp_path, version=NEW))
    assert check_local_files(files) == NEW
    assert check_local_files(files, data_version=NEW) == NEW


def test_bundles_stamped_with_different_versions_are_refused(tmp_path):
    run = make_build(tmp_path, version=NEW)
    make_bundle(tmp_path / "other" / "joined.mbtiles", "2026-12-17.0", crs="EPSG:4087").replace(
        tmp_path / "run-planet-4087" / "bundled" / "joined.mbtiles")
    make_pmtiles(tmp_path / "run-planet-4087" / "bundled" / "joined.pmtiles")

    with pytest.raises(PublishError, match="2026-12-17.0"):
        check_local_files(collect_local_files(run))


def test_a_data_version_the_bundles_do_not_carry_is_refused(tmp_path):
    files = collect_local_files(make_build(tmp_path, version=NEW))
    with pytest.raises(PublishError, match="2026-12-17.0"):
        check_local_files(files, data_version="2026-12-17.0")


def test_a_bundle_with_no_version_is_refused(tmp_path):
    run = make_build(tmp_path)
    make_bundle(tmp_path / "other" / "joined.mbtiles", version=None).replace(run / "bundled" / "joined.mbtiles")
    make_pmtiles(run / "bundled" / "joined.pmtiles")

    with pytest.raises(PublishError, match="version"):
        check_local_files(collect_local_files(run))


@pytest.mark.parametrize("directory, crs", [("run-planet", "EPSG:3395"), ("run-planet-4087", None),
                                             ("run-planet-3395", "EPSG:4087")])
def test_a_bundle_in_the_wrong_projection_is_refused(tmp_path, directory, crs):
    run = make_build(tmp_path)
    bundled = tmp_path / directory / "bundled"
    make_bundle(tmp_path / "other" / "joined.mbtiles", NEW, crs=crs).replace(bundled / "joined.mbtiles")
    if (bundled / "joined.pmtiles").exists():
        make_pmtiles(bundled / "joined.pmtiles")

    with pytest.raises(PublishError, match="crs"):
        check_local_files(collect_local_files(run))


def test_an_archive_older_than_its_bundle_is_refused(tmp_path):
    # The bundler ran again and the pmtiles stage didn't: the archive would
    # ship the previous build's tiles under the new version.
    run = make_build(tmp_path)
    bundle = run / "bundled" / "joined.mbtiles"
    older = bundle.stat().st_mtime - 60
    os.utime(run / "bundled" / "joined.pmtiles", (older, older))

    with pytest.raises(PublishError, match="older than"):
        check_local_files(collect_local_files(run))


def test_a_file_that_is_not_a_pmtiles_archive_is_refused(tmp_path):
    run = make_build(tmp_path)
    archive = run / "bundled" / "joined.pmtiles"
    stamp = archive.stat().st_mtime
    archive.write_bytes(b"SQLite format 3\x00")
    os.utime(archive, (stamp, stamp))

    with pytest.raises(PublishError, match="not a PMTiles archive"):
        check_local_files(collect_local_files(run))


# --- the bucket before publishing ---------------------------------------------

def state_of(objects):
    return read_remote_state(bucket_over(FakeS3(objects)))


def test_an_empty_bucket_is_a_first_release():
    assert check_remote_state(state_of({}), NEW) is None


def test_hand_placed_terrain_with_no_manifest_is_a_first_release():
    objects = {f"latest/{key}": b"terrain" for key in TERRAIN_KEYS}
    assert check_remote_state(state_of(objects), NEW) is None


def test_the_release_in_latest_is_the_previous_one():
    assert check_remote_state(state_of(published_release(OLD)), NEW) == OLD


def test_latest_with_tiles_but_no_manifest_is_refused():
    # What an interrupted publish leaves behind.
    objects = published_release(OLD)
    del objects["latest/manifest.json"]

    with pytest.raises(PublishError, match="no manifest"):
        check_remote_state(state_of(objects), NEW)


def test_a_version_already_in_latest_is_refused():
    with pytest.raises(PublishError, match="already"):
        check_remote_state(state_of(published_release(NEW)), NEW)


def test_a_version_already_in_releases_is_refused():
    objects = {**published_release(OLD), **published_release(NEW, prefix=f"releases/{NEW}/")}
    with pytest.raises(PublishError, match=f"releases/{NEW}/"):
        check_remote_state(state_of(objects), NEW)


def test_a_version_written_another_way_is_still_the_one_in_latest():
    # 2026-12-16.00 isn't older than 2026-12-16.0 and isn't the same text,
    # so it used to pass, and rotate a release out under its own version.
    with pytest.raises(PublishError, match="already the release in latest/"):
        check_remote_state(state_of(published_release(NEW)), "2026-12-16.00")


def test_a_version_written_another_way_is_still_the_one_in_releases():
    objects = {**published_release(OLD), **published_release(NEW, prefix=f"releases/{NEW}/")}
    with pytest.raises(PublishError, match=f"releases/{NEW}/"):
        check_remote_state(state_of(objects), "2026-12-16.00")


def test_a_previous_release_already_in_releases_is_refused():
    # Rotating would merge latest/ into a release that is already there.
    objects = {**published_release(OLD), f"releases/{OLD}/3857/RBT.mbtiles": b"x"}
    with pytest.raises(PublishError, match=f"releases/{OLD}/"):
        check_remote_state(state_of(objects), NEW)


def test_a_version_older_than_latest_is_refused():
    with pytest.raises(PublishError, match="newer"):
        check_remote_state(state_of(published_release(NEW)), OLD)


def test_the_build_counter_orders_versions_numerically():
    assert check_remote_state(state_of(published_release("2026-12-16.9")), "2026-12-16.10") == "2026-12-16.9"


# `null` parses to None, which is also what "no manifest" reads as: it must be
# refused like the others, not taken for a bucket before its first release.
@pytest.mark.parametrize("manifest", [b"{}", b'{"version": "latest"}', b"not json", b"[]", b"null"])
def test_a_manifest_with_no_usable_version_is_refused(manifest):
    with pytest.raises(PublishError, match="manifest"):
        check_remote_state(state_of(published_release(OLD, manifest=manifest)), NEW)


def test_listing_skips_folder_placeholders_and_other_prefixes():
    client = FakeS3({"latest/": b"", "latest/3857/": b"", "latest/3857/RBT.mbtiles": b"abc", "elsewhere/x": b"1"})

    state = read_remote_state(bucket_over(client))

    assert state.latest == {"3857/RBT.mbtiles": 3}
    assert state.releases == {}


def test_a_destination_prefix_scopes_every_key():
    client = FakeS3({f"RBT/data/{key}": body for key, body in published_release(OLD).items()})

    state = read_remote_state(bucket_over(client, prefix="RBT/data/"))

    assert state.manifest["version"] == OLD
    assert "3857/RBT.mbtiles" in state.latest


# --- publishing -----------------------------------------------------------------

def test_a_first_release_uploads_the_five_files_and_writes_the_manifest_last(tmp_path):
    client = FakeS3()

    plan, manifest = publish_build(client, make_build(tmp_path))

    assert plan.previous_version is None and plan.moves == []
    assert client.mutations[:-1] == [("upload", f"latest/{key}") for key in RBT_KEYS]
    assert client.mutations[-1] == ("put", "latest/manifest.json")
    assert json.loads(client.objects["latest/manifest.json"]) == manifest
    assert client.objects["latest/3395/RBT.btis"] == (
        tmp_path / "run-planet-3395" / "bundled" / "joined.mbtiles").read_bytes()


def test_the_previous_release_moves_to_releases_manifest_first(tmp_path):
    client = FakeS3(published_release(OLD))

    plan, _ = publish_build(client, make_build(tmp_path))

    assert plan.previous_version == OLD
    # The manifest leaves latest/ before anything else changes, so latest/
    # never has a manifest describing files that are on the move.
    assert client.mutations[:2] == [("copy", f"releases/{OLD}/manifest.json"), ("delete", "latest/manifest.json")]
    assert client.mutations[-1] == ("put", "latest/manifest.json")
    for key in RBT_KEYS + TERRAIN_KEYS:
        assert client.objects[f"releases/{OLD}/{key}"] == f"{OLD} {key}".encode()
    assert json.loads(client.objects[f"releases/{OLD}/manifest.json"])["version"] == OLD
    assert json.loads(client.objects["latest/manifest.json"])["version"] == NEW
    assert client.objects["latest/3857/RBT.pmtiles"] == (tmp_path / "run-planet" / "bundled" / "joined.pmtiles").read_bytes()


def test_every_copy_is_made_before_anything_but_the_manifest_is_deleted(tmp_path):
    client = FakeS3(published_release(OLD))

    publish_build(client, make_build(tmp_path))

    operations = [operation for operation, _ in client.mutations]
    last_copy = len(operations) - 1 - operations[::-1].index("copy")
    data_deletes = [i for i, (operation, key) in enumerate(client.mutations)
                    if operation == "delete" and key != "latest/manifest.json"]
    assert data_deletes and min(data_deletes) > last_copy
    assert max(data_deletes) < operations.index("upload")


def test_terrain_is_carried_forward_in_place(tmp_path):
    client = FakeS3(published_release(OLD))

    publish_build(client, make_build(tmp_path))

    touched_in_latest = {key for operation, key in client.mutations if key.startswith("latest/") and "TERRAIN" in key}
    assert touched_in_latest == set()  # never deleted, never re-uploaded
    for key in TERRAIN_KEYS:
        assert client.objects[f"latest/{key}"] == f"{OLD} {key}".encode()


def test_every_request_is_marked_requester_pays(tmp_path):
    client = FakeS3(published_release(OLD))

    publish_build(client, make_build(tmp_path))

    operations = {operation for operation, _ in client.calls}
    assert operations == {"list_objects_v2", "get_object", "head_object", "put_object", "delete_object",
                          "copy", "upload_file"}
    for operation, kwargs in client.calls:
        payer = kwargs["ExtraArgs"]["RequestPayer"] if "ExtraArgs" in kwargs else kwargs.get("RequestPayer")
        assert payer == "requester", operation


def test_an_upload_that_arrives_short_stops_the_publish_before_the_manifest(tmp_path):
    class TruncatingS3(FakeS3):
        def upload_file(self, Filename, Bucket, Key, ExtraArgs=None, Config=None):
            super().upload_file(Filename, Bucket, Key, ExtraArgs, Config)
            if Key.endswith("4087/RBT.mbtiles"):
                self.objects[Key] = self.objects[Key][:-1]

    client = TruncatingS3(published_release(OLD))

    with pytest.raises(PublishError, match="4087/RBT.mbtiles"):
        publish_build(client, make_build(tmp_path))

    assert "latest/manifest.json" not in client.objects


def test_a_copy_that_arrives_short_stops_the_publish_before_any_tiles_are_deleted(tmp_path):
    class TruncatingS3(FakeS3):
        def copy(self, CopySource, Bucket, Key, ExtraArgs=None, Config=None):
            super().copy(CopySource, Bucket, Key, ExtraArgs, Config)
            if Key.endswith("3395/TERRAIN.btis"):
                self.objects[Key] = b""

    client = TruncatingS3(published_release(OLD))

    with pytest.raises(PublishError, match="3395/TERRAIN.btis"):
        publish_build(client, make_build(tmp_path))

    assert [key for operation, key in client.mutations if operation == "delete"] == ["latest/manifest.json"]
    assert all(f"latest/{key}" in client.objects for key in RBT_KEYS + TERRAIN_KEYS)


def test_releases_beyond_the_newest_three_are_listed_and_left_alone(tmp_path):
    past = ["2026-03-01.0", "2026-05-01.0", "2026-07-01.1"]
    objects = published_release(OLD)
    for version in past:
        objects.update(published_release(version, prefix=f"releases/{version}/"))
    client = FakeS3(objects)

    plan, _ = publish_build(client, make_build(tmp_path))

    # OLD joins the three already there; the oldest is the one over the limit.
    assert plan.surplus_releases == ["2026-03-01.0"]
    assert "releases/2026-03-01.0/manifest.json" in client.objects
    assert any("2026-03-01.0" in line for line in describe_plan(plan, Destination(BUCKET)))


def test_the_plan_names_terrain_that_is_missing(tmp_path):
    objects = published_release(OLD)
    del objects["latest/4087/TERRAIN.pmtiles"]
    state = state_of(objects)
    files = collect_local_files(make_build(tmp_path))

    plan = build_plan(state, files, NEW)

    assert plan.missing_terrain == ["4087/TERRAIN.pmtiles"]
    lines = "\n".join(describe_plan(plan, Destination(BUCKET)))
    assert "4087/TERRAIN.pmtiles" in lines and "WARNING" in lines


def test_the_plan_lists_each_step_with_its_destination(tmp_path):
    state = state_of(published_release(OLD))
    plan = build_plan(state, collect_local_files(make_build(tmp_path)), NEW)

    lines = "\n".join(describe_plan(plan, Destination(BUCKET)))

    assert f"s3://{BUCKET}/" in lines
    assert f"releases/{OLD}/manifest.json" in lines
    assert "latest/4087/RBT.pmtiles" in lines
    assert str(tmp_path / "run-planet-3395" / "bundled" / "joined.mbtiles") in lines


# --- the manifest ---------------------------------------------------------------

def test_the_manifest_lists_every_file_in_latest_with_its_size_in_the_bucket(tmp_path):
    client = FakeS3(published_release(OLD))

    _, manifest = publish_build(client, make_build(tmp_path))

    assert {key: manifest[key] for key in ("manifestVersion", "version", "date", "schema", "styles")} == {
        "manifestVersion": 1, "version": NEW, "date": "2026-12-16", "schema": "2.2.1", "styles": "1.4.0"}
    assert list(manifest["projections"]) == ["3395", "3857", "4087"]
    assert manifest["projections"]["3857"]["name"] == "WGS 84 / Pseudo-Mercator"
    assert manifest["projections"]["4087"]["name"] == "WGS 84 / World Equidistant Cylindrical"
    assert list(manifest["projections"]["3857"]["files"]) == [
        "RBT.mbtiles", "RBT.pmtiles", "TERRAIN.mbtiles", "TERRAIN.pmtiles"]
    assert list(manifest["projections"]["3395"]["files"]) == ["RBT.btis", "TERRAIN.btis"]
    for srs, projection in manifest["projections"].items():
        for name, entry in projection["files"].items():
            assert entry == {"bytes": len(client.objects[f"latest/{srs}/{name}"])}


def test_sha256_is_recorded_only_for_the_files_it_was_computed_for(tmp_path):
    run = make_build(tmp_path)
    hashes = {f.relative: sha256_of(f.path) for f in collect_local_files(run)}

    _, manifest = publish_build(FakeS3(published_release(OLD)), run, hashes=hashes)

    files = manifest["projections"]["3857"]["files"]
    assert files["RBT.pmtiles"]["sha256"] == sha256_of(run / "bundled" / "joined.pmtiles")
    assert len(files["RBT.mbtiles"]["sha256"]) == 64
    assert "sha256" not in files["TERRAIN.mbtiles"]


def test_carried_terrain_keeps_the_hash_the_previous_manifest_gave_it():
    latest = {"3857/RBT.mbtiles": 10, "3857/TERRAIN.mbtiles": 20, "3857/TERRAIN.pmtiles": 30}
    previous = {"version": OLD, "projections": {"3857": {"files": {
        "RBT.mbtiles": {"bytes": 10, "sha256": "old-rbt"},
        "TERRAIN.mbtiles": {"bytes": 20, "sha256": "terrain-hash"},
        # Replaced by hand since that manifest was written: a different size.
        "TERRAIN.pmtiles": {"bytes": 31, "sha256": "stale-hash"},
    }}}}

    manifest = build_manifest(NEW, "2.2.1", "1.4.0", latest, hashes={}, previous_manifest=previous)

    files = manifest["projections"]["3857"]["files"]
    assert files["TERRAIN.mbtiles"] == {"bytes": 20, "sha256": "terrain-hash"}
    assert files["TERRAIN.pmtiles"] == {"bytes": 30}
    assert files["RBT.mbtiles"] == {"bytes": 10}  # a new file never inherits a hash


def test_sha256_of_reads_the_whole_file(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(publish, "_HASH_CHUNK", 4)  # several reads for a small file
    path = tmp_path / "file"
    path.write_bytes(b"0123456789")
    assert sha256_of(path) == hashlib.sha256(b"0123456789").hexdigest()
