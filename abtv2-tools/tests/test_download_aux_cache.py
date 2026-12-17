"""Tests for abt.download.aux_cache: the dated snapshots of the aux
downloads kept in S3, and the record beside each download of where it came
from. S3 is a stand-in (publish_fakes.FakeS3), so no test reaches a bucket."""

import json

import pytest

from abt.download.aux_cache import AuxCache, AuxCacheMiss, CachedCopy, read_source, source_path, write_source
from abt.publish import Destination
from publish_fakes import BUCKET, FakeS3

CACHE_URL = f"s3://{BUCKET}/aux-cache"
REQUESTER_PAYS = {"RequestPayer": "requester"}


def make_cache(objects=None):
    """A cache over a bucket holding `objects`, and the client behind it."""
    client = FakeS3(objects)
    return AuxCache(Destination.parse(CACHE_URL), lambda: client), client


def download(tmp_path, name="lsib.zip", body=b"lsib bytes"):
    path = tmp_path / name
    path.write_bytes(body)
    return path


# --- the client ---------------------------------------------------------------

def test_no_client_is_made_until_the_cache_is_used():
    # A run whose sources all answer never touches S3, so it needs no
    # credentials: making the client is what asks for them.
    made = []
    cache = AuxCache(Destination.parse(CACHE_URL), lambda: made.append(1) or FakeS3())
    assert made == []
    cache.snapshots()
    cache.snapshots()
    assert made == [1]


# --- snapshots ----------------------------------------------------------------

def test_snapshots_lists_each_versions_files_with_their_sizes():
    cache, _ = make_cache({
        "aux-cache/2026-11-16.0/lsib.zip": b"12345",
        "aux-cache/2026-11-16.0/dams.gpkg": b"123",
        "aux-cache/2026-12-16.0/lsib.zip": b"1234567",
    })
    assert cache.snapshots() == {
        "2026-11-16.0": {"lsib.zip": 5, "dams.gpkg": 3},
        "2026-12-16.0": {"lsib.zip": 7},
    }


def test_snapshots_ignores_whatever_is_not_a_file_in_a_dated_snapshot():
    cache, _ = make_cache({
        "aux-cache/README.txt": b"x",                       # no snapshot
        "aux-cache/scratch/lsib.zip": b"x",                 # not a data version
        "aux-cache/2026-11-16.0/": b"",                     # the console's "folder" key
        "aux-cache/2026-11-16.0/nested/lsib.zip": b"x",     # not directly in the snapshot
        "aux-cache/2026-11-16.0/lsib.zip": b"x",
        "releases/2026-11-16.0/3857/RBT.mbtiles": b"x",     # outside the cache
    })
    assert cache.snapshots() == {"2026-11-16.0": {"lsib.zip": 1}}


def test_the_bucket_is_listed_once_however_often_it_is_asked():
    cache, client = make_cache({"aux-cache/2026-11-16.0/lsib.zip": b"x"})
    cache.snapshots()
    cache.snapshots()
    assert [name for name, _ in client.calls] == ["list_objects_v2"]


# --- store --------------------------------------------------------------------

def test_store_uploads_the_file_into_the_versions_snapshot_with_its_metadata(tmp_path):
    cache, client = make_cache()
    metadata = {"source-url": "https://example.com/lsib.zip", "fetched-at": "2026-12-16T03:00:00Z"}
    assert cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", metadata) is True
    key = "aux-cache/2026-12-16.0/lsib.zip"
    assert client.objects[key] == b"lsib bytes"
    assert client.metadata[key] == metadata
    assert client.mutations == [("upload", key)]


def test_store_skips_a_file_the_snapshot_already_holds_at_that_size(tmp_path):
    # A rerun finds its downloads in place and has nothing new to send.
    cache, client = make_cache({"aux-cache/2026-12-16.0/lsib.zip": b"lsib bytes"})
    assert cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", {}) is False
    assert client.mutations == []


def test_store_replaces_a_file_whose_size_has_changed(tmp_path):
    cache, client = make_cache({"aux-cache/2026-12-16.0/lsib.zip": b"shorter"})
    assert cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", {}) is True
    assert client.objects["aux-cache/2026-12-16.0/lsib.zip"] == b"lsib bytes"


def test_a_stored_file_is_in_the_snapshots_without_listing_again(tmp_path):
    cache, client = make_cache()
    cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", {})
    assert cache.snapshots() == {"2026-12-16.0": {"lsib.zip": 10}}
    assert [name for name, _ in client.calls].count("list_objects_v2") == 1


def test_store_counts_what_it_uploaded_and_not_what_it_skipped(tmp_path):
    cache, _ = make_cache({"aux-cache/2026-12-16.0/dams.gpkg": b"dams"})
    cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", {})
    cache.store(download(tmp_path, "dams.gpkg", b"dams"), "2026-12-16.0", "dams.gpkg", {})
    assert cache.uploaded == {"lsib.zip": 10}


def test_every_request_is_marked_requester_pays(tmp_path):
    # The release bucket answers 403 to anyone but its owner without it.
    cache, client = make_cache()
    cache.store(download(tmp_path), "2026-12-16.0", "lsib.zip", {})
    calls = dict(client.calls)
    assert calls["list_objects_v2"]["RequestPayer"] == "requester"
    assert calls["upload_file"]["ExtraArgs"]["RequestPayer"] == "requester"


# --- fetch --------------------------------------------------------------------

def test_newest_with_is_the_newest_snapshot_that_holds_the_file():
    cache, _ = make_cache({
        "aux-cache/2026-11-16.9/lsib.zip": b"x",
        "aux-cache/2026-11-16.10/lsib.zip": b"x",
        "aux-cache/2026-12-16.0/dams.gpkg": b"x",       # newer, but lsib.zip isn't in it
    })
    # By date, then by build counter as a number: .10 is newer than .9.
    assert cache.newest_with("lsib.zip") == "2026-11-16.10"
    assert cache.newest_with("dams.gpkg") == "2026-12-16.0"
    assert cache.newest_with("roads.zip") is None


def test_fetch_brings_the_file_from_the_newest_snapshot_that_holds_it(tmp_path):
    cache, client = make_cache({
        "aux-cache/2026-10-16.0/lsib.zip": b"october",
        "aux-cache/2026-11-16.0/lsib.zip": b"november",
        "aux-cache/2026-12-16.0/dams.gpkg": b"dams",
    })
    client.metadata["aux-cache/2026-11-16.0/lsib.zip"] = {
        "source-url": "https://example.com/lsib.zip", "fetched-at": "2026-11-16T03:00:00Z",
    }
    path = tmp_path / "lsib.zip"
    copy = cache.fetch("lsib.zip", path)
    assert path.read_bytes() == b"november"
    assert copy == CachedCopy(snapshot="2026-11-16.0", fetched_at="2026-11-16T03:00:00Z", origin_snapshot="2026-11-16.0")
    assert [p.name for p in tmp_path.iterdir()] == ["lsib.zip"]


def test_a_copy_carried_from_an_earlier_snapshot_says_which(tmp_path):
    # November's run found the source down too and carried October's copy
    # forward: the bytes are October's however many snapshots repeat them.
    cache, client = make_cache({"aux-cache/2026-11-16.0/lsib.zip": b"october"})
    client.metadata["aux-cache/2026-11-16.0/lsib.zip"] = {
        "fetched-at": "2026-10-16T03:00:00Z", "carried-from": "2026-10-16.0",
    }
    copy = cache.fetch("lsib.zip", tmp_path / "lsib.zip")
    assert copy == CachedCopy(snapshot="2026-11-16.0", fetched_at="2026-10-16T03:00:00Z", origin_snapshot="2026-10-16.0")


def test_a_copy_with_no_metadata_has_no_fetch_time(tmp_path):
    # Put there by hand, say.
    cache, _ = make_cache({"aux-cache/2026-11-16.0/lsib.zip": b"x"})
    copy = cache.fetch("lsib.zip", tmp_path / "lsib.zip")
    assert copy == CachedCopy(snapshot="2026-11-16.0", fetched_at=None, origin_snapshot="2026-11-16.0")


def test_fetch_of_a_file_no_snapshot_holds_is_a_miss_and_writes_nothing(tmp_path):
    cache, _ = make_cache({"aux-cache/2026-11-16.0/dams.gpkg": b"x"})
    with pytest.raises(AuxCacheMiss, match=f"no snapshot in {CACHE_URL}/ holds lsib.zip"):
        cache.fetch("lsib.zip", tmp_path / "lsib.zip")
    assert list(tmp_path.iterdir()) == []


def test_an_interrupted_fetch_never_reaches_the_final_path(tmp_path):
    # As with a download: a file at its final path is always a whole file.
    cache, client = make_cache({"aux-cache/2026-11-16.0/lsib.zip": b"november"})

    def cut_short(Bucket, Key, Filename, ExtraArgs=None, Config=None):
        with open(Filename, "wb") as f:
            f.write(b"nov")
        raise ConnectionError("connection reset")

    client.download_file = cut_short
    with pytest.raises(ConnectionError):
        cache.fetch("lsib.zip", tmp_path / "lsib.zip")
    assert not (tmp_path / "lsib.zip").exists()


def test_a_fetch_is_marked_requester_pays(tmp_path):
    cache, client = make_cache({"aux-cache/2026-11-16.0/lsib.zip": b"x"})
    cache.fetch("lsib.zip", tmp_path / "lsib.zip")
    calls = dict(client.calls)
    assert calls["head_object"]["RequestPayer"] == "requester"
    assert calls["download_file"]["ExtraArgs"] == REQUESTER_PAYS


# --- surplus ------------------------------------------------------------------

def test_surplus_names_the_snapshots_older_than_the_newest_few():
    cache, _ = make_cache({
        f"aux-cache/{version}/lsib.zip": b"x"
        for version in ("2026-12-16.9", "2026-08-16.0", "2026-12-16.10", "2026-10-16.0", "2026-11-16.0")
    })
    # By date, then by build counter as a number: .10 is newer than .9.
    assert cache.surplus(keep=3) == ["2026-08-16.0", "2026-10-16.0"]
    assert cache.surplus(keep=5) == []


# --- the record beside a download ---------------------------------------------

def test_a_downloads_source_is_recorded_in_a_hidden_file_beside_it(tmp_path):
    path = download(tmp_path)
    record = {"source": "origin", "url": "https://example.com/lsib.zip", "fetched_at": "2026-12-16T03:00:00Z"}
    write_source(path, record)
    assert source_path(path) == tmp_path / ".lsib.zip.source.json"
    assert json.loads(source_path(path).read_text()) == record
    assert read_source(path) == record
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lsib.zip.source.json", "lsib.zip"]


@pytest.mark.parametrize("content", [None, "", "{not json", "[1, 2]"])
def test_a_missing_or_unreadable_record_reads_as_none(tmp_path, content):
    # A file downloaded before records existed, or a record cut short, is a
    # download of unknown origin, not an error.
    path = download(tmp_path)
    if content is not None:
        source_path(path).write_text(content)
    assert read_source(path) is None
