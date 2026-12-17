"""Tests for abt.cli_funcs.download: each aux source is one task that
downloads and then extracts it (prep_aux, AuxDownloadTask), and under -d all
the OSM download runs alongside the aux downloads; and the S3 cache of the
aux downloads, which a run uploads to only with --update-aux-cache and takes
a file from only when that file's own source fails.
Downloads, extractions, OSM prep and S3 are replaced, so nothing touches the
network."""

import json
import os
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import NoCredentialsError
from typer.testing import CliRunner

from abt.cli_funcs import download as download_module
from abt.cli_funcs.download import init_downloader, prep_aux
from abt.download.downloader import Downloader, Extractor
from abt.schema import DataSchema, ProcessingDirectorySchema
from abt.utils.fields import CliDataType
from publish_fakes import BUCKET, FakeS3

AUX_CONFIGS = {
    "lsib": {"folder_name": "lsib", "url": "https://example.com/d/LSIB.zip", "type": "shp", "zipped": True},
    "dams": {"folder_name": "dams", "url": "https://example.com/d/dams.gpkg", "type": "gpkg", "zipped": False},
    "regions": {"folder_name": "regions", "local_path": "static_data/regions.zip", "type": "shp", "zipped": True},
    "points": {"folder_name": "points", "local_path": "static_data/points.gpkg", "type": "gpkg", "zipped": False},
}


def make_schema_dir(tmp_path, aux_configs=AUX_CONFIGS):
    schema_dir = tmp_path / "schema"
    for sub in ("import/osm", "import/aux_data", "export", "carto_sql"):
        (schema_dir / sub).mkdir(parents=True)
    for name, config in aux_configs.items():
        (schema_dir / "import" / "aux_data" / f"{name}.json").write_text(json.dumps(config))
    return schema_dir


@pytest.fixture
def steps(monkeypatch):
    """Replaces Downloader.download and Extractor.extract with a recorder of
    (step, file) pairs. Downloading a file whose name starts with "bad" fails."""
    ran = []

    def download(self):
        ran.append(("download", self.filename))
        if self.filename.startswith("bad"):
            raise RuntimeError("HTTP 404")

    def extract(self):
        ran.append(("extract", self.filename.name))

    monkeypatch.setattr(Downloader, "download", download)
    monkeypatch.setattr(Extractor, "extract", extract)
    return ran


def summary_tasks(reporter, tmp_path):
    summary = reporter.write_summary(tmp_path / "summary.json")
    return {stage["stage"]: {task["task"]: task for task in stage["tasks"]} for stage in summary["stages"]}


def test_prep_aux_builds_one_task_per_source_with_anything_to_do(tmp_path):
    schema = DataSchema(base_schema_dir=make_schema_dir(tmp_path))
    dirs = ProcessingDirectorySchema.init_working_directories(working_dir=tmp_path / "work")
    tasks = {task.name: task for task in prep_aux(schema, dirs)}
    # points.gpkg is local and unzipped: nothing to fetch or unpack.
    assert set(tasks) == {"LSIB.zip", "dams.gpkg", "regions.zip"}
    assert tasks["LSIB.zip"].downloader is not None and tasks["LSIB.zip"].extractor is not None
    assert tasks["dams.gpkg"].extractor is None
    assert tasks["regions.zip"].downloader is None
    assert tasks["regions.zip"].extractor.filename == tmp_path / "schema" / "static_data" / "regions.zip"


def test_each_zip_is_extracted_as_soon_as_it_downloads(tmp_path, steps):
    reporter = init_downloader(
        working_dir=tmp_path / "work", schema_dir=make_schema_dir(tmp_path),
        data_type=CliDataType.AUX, num_workers=1, osm_key="planet",
    )
    assert sorted(steps) == sorted([
        ("download", "LSIB.zip"), ("extract", "LSIB.zip"), ("download", "dams.gpkg"), ("extract", "regions.zip"),
    ])
    lsib_download = steps.index(("download", "LSIB.zip"))
    assert steps[lsib_download + 1] == ("extract", "LSIB.zip")
    tasks = summary_tasks(reporter, tmp_path)
    assert set(tasks["download"]) == {"LSIB.zip", "dams.gpkg"}
    assert set(tasks["aux_extraction"]) == {"LSIB.zip", "regions.zip"}
    assert all("duration_s" in task for stage in tasks.values() for task in stage.values())


def test_a_failed_download_is_not_extracted(tmp_path, steps):
    schema_dir = make_schema_dir(tmp_path, {
        "bad": {"folder_name": "bad", "url": "https://example.com/d/bad.zip", "type": "shp", "zipped": True},
    })
    reporter = init_downloader(
        working_dir=tmp_path / "work", schema_dir=schema_dir, data_type=CliDataType.AUX, num_workers=1,
        osm_key="planet",
    )
    assert steps == [("download", "bad.zip")]
    assert reporter.overall_status == "FAILED"
    tasks = summary_tasks(reporter, tmp_path)
    assert tasks["download"]["bad.zip"]["error"] == "HTTP 404"
    assert tasks["aux_extraction"]["bad.zip"]["error"] == "not attempted (download failed)"


def fake_osm(download):
    """Stands in for prep_osm: an extract whose download runs `download`."""
    return lambda **kwargs: SimpleNamespace(
        osm_data=SimpleNamespace(filename="norway-latest.osm.pbf"),
        init_download=lambda: SimpleNamespace(download=download),
    )


def test_all_downloads_osm_alongside_the_aux_sources(tmp_path, monkeypatch):
    aux_started = threading.Event()
    osm_saw_aux_start = []
    # Run one after the other, the OSM download would wait out the timeout.
    monkeypatch.setattr(download_module, "prep_osm", fake_osm(lambda: osm_saw_aux_start.append(aux_started.wait(10))))
    monkeypatch.setattr(Downloader, "download", lambda self: aux_started.set())
    monkeypatch.setattr(Extractor, "extract", lambda self: None)
    reporter = init_downloader(
        working_dir=tmp_path / "work", schema_dir=make_schema_dir(tmp_path),
        data_type=CliDataType.ALL, num_workers=2, osm_key="norway",
    )
    assert osm_saw_aux_start == [True]
    assert reporter.overall_status == "SUCCESS"
    assert "norway-latest.osm.pbf" in summary_tasks(reporter, tmp_path)["download"]


def test_a_failed_osm_download_is_recorded_and_the_aux_downloads_still_run(tmp_path, monkeypatch, steps):
    def fail():
        raise RuntimeError("Geofabrik unreachable")

    monkeypatch.setattr(download_module, "prep_osm", fake_osm(fail))
    reporter = init_downloader(
        working_dir=tmp_path / "work", schema_dir=make_schema_dir(tmp_path),
        data_type=CliDataType.ALL, num_workers=2, osm_key="norway",
    )
    assert ("download", "LSIB.zip") in steps
    assert reporter.overall_status == "PARTIAL_FAILURE"
    assert summary_tasks(reporter, tmp_path)["download"]["norway-latest.osm.pbf"]["error"] == "Geofabrik unreachable"


# --- the S3 cache: --aux-cache and --update-aux-cache --------------------------

CACHE = f"s3://{BUCKET}/aux-cache"
VERSION = "2026-12-16.0"
SNAPSHOT = f"aux-cache/{VERSION}/"


class Origin:
    """What the stand-in sources do. `down` names the files whose origin
    fails, `corrupt` the zips that won't extract; `ran` is every step run."""

    def __init__(self):
        self.down = set()
        self.corrupt = set()
        self.ran = []


@pytest.fixture
def origin(monkeypatch):
    """Replaces Downloader.download with one that leaves the file behind, as
    a real download does, and skips one already there; and Extractor.extract
    with one that only fails for the zips named corrupt."""
    state = Origin()

    def download(self):
        state.ran.append(("download", self.filename))
        if self.filename in state.down:
            raise RuntimeError("HTTP 503")
        path = self.output_dir / self.filename
        if not path.exists():
            path.write_bytes(f"fresh {self.filename}".encode())

    def extract(self):
        state.ran.append(("extract", self.filename.name))
        if self.filename.name in state.corrupt:
            raise RuntimeError("File is not a zip file")

    monkeypatch.setattr(Downloader, "download", download)
    monkeypatch.setattr(Extractor, "extract", extract)
    return state


@pytest.fixture
def s3(monkeypatch):
    """The bucket the cache is in. `made` counts the clients asked for: each
    one is a look for AWS credentials."""
    client = FakeS3()
    client.made = []
    monkeypatch.setattr(download_module, "make_s3_client", lambda: client.made.append(1) or client)
    return client


def run_aux(tmp_path, aux_configs=AUX_CONFIGS, **cache_settings):
    """One `download -d aux`. A second call in a test is a rerun over the
    same working directory and the schema the first call wrote."""
    schema_dir = tmp_path / "schema"
    if not schema_dir.exists():
        make_schema_dir(tmp_path, aux_configs)
    return init_downloader(
        working_dir=tmp_path / "work", schema_dir=schema_dir,
        data_type=CliDataType.AUX, num_workers=1, osm_key="planet", **cache_settings,
    )


def test_update_aux_cache_uploads_each_remote_download_to_the_versions_snapshot(tmp_path, origin, s3):
    reporter = run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    # regions.zip and points.gpkg are local: they are in the schema, not fetched.
    assert s3.objects == {
        SNAPSHOT + "LSIB.zip": b"fresh LSIB.zip",
        SNAPSHOT + "dams.gpkg": b"fresh dams.gpkg",
    }
    assert reporter.overall_status == "SUCCESS"
    uploads = summary_tasks(reporter, tmp_path)["aux_cache"]
    assert set(uploads) == {"LSIB.zip", "dams.gpkg"}
    assert uploads["LSIB.zip"]["message"] == f"uploaded to {CACHE}/{VERSION}/LSIB.zip (14 B)"


def test_an_upload_says_where_and_when_the_file_was_fetched(tmp_path, origin, s3):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    metadata = s3.metadata[SNAPSHOT + "LSIB.zip"]
    assert metadata["source-url"] == "https://example.com/d/LSIB.zip"
    fetched = datetime.strptime(metadata["fetched-at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert before <= fetched <= datetime.now(timezone.utc)
    assert set(metadata) == {"source-url", "fetched-at"}


def test_a_zip_that_does_not_extract_is_not_uploaded(tmp_path, origin, s3):
    # Extraction is the first proof that what the source sent is the file:
    # a 200 with an error page for a body must not become the saved copy.
    origin.corrupt = {"LSIB.zip"}
    reporter = run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert set(s3.objects) == {SNAPSHOT + "dams.gpkg"}
    uploads = summary_tasks(reporter, tmp_path)["aux_cache"]
    assert uploads["LSIB.zip"]["error"] == "not attempted (aux_extraction failed)"
    assert uploads["dams.gpkg"]["status"] == "SUCCESS"


def test_an_aux_cache_alone_uploads_nothing_and_needs_no_credentials(tmp_path, origin, s3):
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert s3.mutations == []
    assert s3.made == []
    assert "aux_cache" not in summary_tasks(reporter, tmp_path)


def test_without_an_aux_cache_a_run_is_what_it_was_before_there_was_one(tmp_path, origin, s3):
    reporter = run_aux(tmp_path)
    assert s3.made == []
    assert set(summary_tasks(reporter, tmp_path)) == {"download", "aux_extraction"}
    assert sorted(p.name for p in (tmp_path / "work" / "aux_downloads").iterdir() if p.is_file()) == [
        "LSIB.zip", "dams.gpkg",
    ]


def test_a_source_whose_config_opts_out_is_not_uploaded(tmp_path, origin, s3):
    configs = {**AUX_CONFIGS, "dams": {**AUX_CONFIGS["dams"], "cache": False}}
    reporter = run_aux(tmp_path, configs, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert set(s3.objects) == {SNAPSHOT + "LSIB.zip"}
    assert set(summary_tasks(reporter, tmp_path)["aux_cache"]) == {"LSIB.zip"}


def test_a_rerun_uploads_nothing_new(tmp_path, origin, s3):
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    first = list(s3.mutations)
    metadata = dict(s3.metadata[SNAPSHOT + "LSIB.zip"])
    reporter = run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert s3.mutations == first
    assert s3.metadata[SNAPSHOT + "LSIB.zip"] == metadata
    assert summary_tasks(reporter, tmp_path)["aux_cache"]["LSIB.zip"]["message"] == (
        f"{CACHE}/{VERSION}/LSIB.zip already holds it"
    )


def test_a_later_versions_snapshot_gets_the_file_with_the_time_it_was_first_fetched(tmp_path, origin, s3):
    # A build that failed after its downloads is rerun the next day under a
    # new version: the files are still on disk, and are no fresher for it.
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version="2026-12-17.0")
    assert s3.objects["aux-cache/2026-12-17.0/LSIB.zip"] == b"fresh LSIB.zip"
    assert s3.metadata["aux-cache/2026-12-17.0/LSIB.zip"] == s3.metadata[SNAPSHOT + "LSIB.zip"]


def test_a_download_from_before_the_cache_is_uploaded_with_its_file_time(tmp_path, origin, s3):
    run_aux(tmp_path)
    lsib = tmp_path / "work" / "aux_downloads" / "LSIB.zip"
    os.utime(lsib, (1_800_000_000, 1_800_000_000))
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert s3.metadata[SNAPSHOT + "LSIB.zip"]["fetched-at"] == "2027-01-15T08:00:00Z"


def test_the_snapshot_is_named_for_todays_utc_date_when_no_version_is_given(tmp_path, origin, s3):
    before = datetime.now(timezone.utc)
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True)
    days = {f"{moment:%Y-%m-%d}.0" for moment in (before, datetime.now(timezone.utc))}
    assert {key.split("/")[1] for key in s3.objects} <= days


def test_a_failed_upload_fails_the_run(tmp_path, origin, s3, monkeypatch):
    # A cache that quietly stops being refreshed is found out only on the
    # day it is needed.
    def refuse(**kwargs):
        raise RuntimeError("AccessDenied")

    monkeypatch.setattr(s3, "upload_file", refuse)
    reporter = run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert reporter.overall_status == "PARTIAL_FAILURE"
    assert summary_tasks(reporter, tmp_path)["aux_cache"]["LSIB.zip"]["error"] == "AccessDenied"


def test_update_aux_cache_without_an_aux_cache_is_refused_before_anything_runs(tmp_path, origin, s3):
    with pytest.raises(ValueError, match="--update-aux-cache needs --aux-cache"):
        run_aux(tmp_path, update_aux_cache=True)
    assert origin.ran == []


def test_an_aux_cache_that_is_not_an_s3_url_is_refused_before_anything_runs(tmp_path, origin, s3):
    with pytest.raises(ValueError, match="--aux-cache must look like s3://bucket/prefix"):
        run_aux(tmp_path, aux_cache="/mnt/aux-cache")
    assert origin.ran == []


def test_the_run_ends_by_saying_what_it_uploaded_and_which_snapshots_are_old(tmp_path, origin, s3, capsys):
    for old in ("2026-08-16.0", "2026-09-16.0", "2026-10-16.0", "2026-11-16.0"):
        s3.objects[f"aux-cache/{old}/LSIB.zip"] = b"old"
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    out = capsys.readouterr().out
    assert f"Aux cache: uploaded 2 files (29 B) to {CACHE}/{VERSION}/" in out
    # Five snapshots now, and the newest three are kept in mind.
    assert "2026-08-16.0, 2026-09-16.0" in out
    assert "2026-10-16.0" not in out.split("uploaded 2 files")[1]
    assert not any(operation == "delete" for operation, _ in s3.mutations)


# --- the S3 cache: a source that is down ---------------------------------------

NOVEMBER = "2026-11-16.0"


def cached(s3, version, name, body, **metadata):
    """Puts `name` in `version`'s snapshot, as an earlier run would have."""
    key = f"aux-cache/{version}/{name}"
    s3.objects[key] = body
    s3.metadata[key] = {field.replace("_", "-"): value for field, value in metadata.items()}


def aux_download(tmp_path, name):
    return tmp_path / "work" / "aux_downloads" / name


def test_a_source_that_is_down_is_taken_from_the_newest_snapshot_that_holds_it(tmp_path, origin, s3):
    cached(s3, "2026-10-16.0", "LSIB.zip", b"october LSIB")
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB", fetched_at="2026-11-16T03:00:00Z")
    origin.down = {"LSIB.zip"}
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert aux_download(tmp_path, "LSIB.zip").read_bytes() == b"november LSIB"
    # The build carries on: the file is extracted like any other download.
    assert ("extract", "LSIB.zip") in origin.ran
    assert reporter.overall_status == "SUCCESS"
    task = summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]
    assert task["status"] == "SUCCESS"
    assert task["message"] == (
        f"taken from the S3 cache: snapshot {NOVEMBER}, fetched from its source 2026-11-16T03:00:00Z "
        "(source failed: HTTP 503)"
    )
    assert s3.mutations == []


def test_a_source_that_answers_is_never_looked_for_in_the_cache(tmp_path, origin, s3):
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB")
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert aux_download(tmp_path, "LSIB.zip").read_bytes() == b"fresh LSIB.zip"
    assert s3.made == []
    assert "message" not in summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]


def test_a_source_that_is_down_and_not_in_the_cache_fails_with_both_reasons(tmp_path, origin, s3):
    cached(s3, NOVEMBER, "dams.gpkg", b"november dams")
    origin.down = {"LSIB.zip"}
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert reporter.overall_status == "PARTIAL_FAILURE"
    tasks = summary_tasks(reporter, tmp_path)
    assert tasks["download"]["LSIB.zip"]["error"] == f"HTTP 503; and no snapshot in {CACHE}/ holds LSIB.zip"
    assert tasks["aux_extraction"]["LSIB.zip"]["error"] == "not attempted (download failed)"
    assert not aux_download(tmp_path, "LSIB.zip").exists()


def test_a_cache_that_cannot_be_read_fails_the_source_with_both_reasons(tmp_path, origin, monkeypatch):
    def no_credentials():
        raise NoCredentialsError()

    monkeypatch.setattr(download_module, "make_s3_client", no_credentials)
    origin.down = {"LSIB.zip"}
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]["error"] == (
        "HTTP 503; and the S3 cache could not be read: Unable to locate credentials"
    )


def test_without_an_aux_cache_a_source_that_is_down_fails_as_it_always_did(tmp_path, origin, s3):
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB")
    origin.down = {"LSIB.zip"}
    reporter = run_aux(tmp_path)
    assert summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]["error"] == "HTTP 503"
    assert s3.made == []


def test_a_source_whose_config_opts_out_is_never_taken_from_the_cache(tmp_path, origin, s3):
    cached(s3, NOVEMBER, "dams.gpkg", b"november dams")
    origin.down = {"dams.gpkg"}
    configs = {**AUX_CONFIGS, "dams": {**AUX_CONFIGS["dams"], "cache": False}}
    reporter = run_aux(tmp_path, configs, aux_cache=CACHE)
    assert summary_tasks(reporter, tmp_path)["download"]["dams.gpkg"]["error"] == "HTTP 503"
    assert s3.made == []


def test_the_run_ends_by_naming_what_came_from_the_cache(tmp_path, origin, s3, capsys):
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB", fetched_at="2026-11-16T03:00:00Z")
    origin.down = {"LSIB.zip"}
    run_aux(tmp_path, aux_cache=CACHE)
    lines = capsys.readouterr().out.splitlines()
    warning = lines.index("--- WARNING: 1 aux source is a cached copy, because its own host failed ---")
    assert lines[warning + 1] == (
        f"  LSIB.zip: taken from the S3 cache: snapshot {NOVEMBER}, fetched from its source "
        "2026-11-16T03:00:00Z (source failed: HTTP 503)"
    )
    assert "dams.gpkg" not in lines[warning + 1:warning + 3]


def test_a_run_with_nothing_from_the_cache_ends_without_the_warning(tmp_path, origin, s3, capsys):
    run_aux(tmp_path, aux_cache=CACHE)
    assert "WARNING" not in capsys.readouterr().out


def test_a_rerun_still_says_which_files_are_cached_copies(tmp_path, origin, s3, capsys):
    # The source is back, but download skips a file that is in place, so the
    # copy on disk is still last month's and the build should still say so.
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB")
    origin.down = {"LSIB.zip"}
    run_aux(tmp_path, aux_cache=CACHE)
    origin.down = set()
    capsys.readouterr()
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert aux_download(tmp_path, "LSIB.zip").read_bytes() == b"november LSIB"
    note = f"taken from the S3 cache: snapshot {NOVEMBER} (source failed: HTTP 503)"
    assert summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]["message"] == note
    assert f"  LSIB.zip: {note}" in capsys.readouterr().out.splitlines()


def test_a_file_fetched_again_from_its_source_is_no_longer_a_cached_copy(tmp_path, origin, s3, capsys):
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB")
    origin.down = {"LSIB.zip"}
    run_aux(tmp_path, aux_cache=CACHE)
    aux_download(tmp_path, "LSIB.zip").unlink()
    origin.down = set()
    capsys.readouterr()
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert aux_download(tmp_path, "LSIB.zip").read_bytes() == b"fresh LSIB.zip"
    assert "message" not in summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]
    assert "WARNING" not in capsys.readouterr().out


def test_a_record_left_by_a_file_that_is_gone_names_no_cached_copy(tmp_path, origin, s3, capsys):
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB")
    origin.down = {"LSIB.zip"}
    run_aux(tmp_path, aux_cache=CACHE)
    aux_download(tmp_path, "LSIB.zip").unlink()
    del s3.objects[f"aux-cache/{NOVEMBER}/LSIB.zip"]
    capsys.readouterr()
    # A fresh process, as a rerun is: the bucket is listed again.
    reporter = run_aux(tmp_path, aux_cache=CACHE)
    assert summary_tasks(reporter, tmp_path)["download"]["LSIB.zip"]["status"] == "FAILED"
    assert "WARNING" not in capsys.readouterr().out


def test_a_cached_copy_goes_into_the_runs_snapshot_marked_as_carried(tmp_path, origin, s3):
    # Every snapshot holds every source, so a release's inputs are all in
    # one place; the metadata says these bytes are not this month's.
    cached(s3, NOVEMBER, "LSIB.zip", b"november LSIB", fetched_at="2026-11-16T03:00:00Z")
    origin.down = {"LSIB.zip"}
    reporter = run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert reporter.overall_status == "SUCCESS"
    assert s3.objects[SNAPSHOT + "LSIB.zip"] == b"november LSIB"
    assert s3.metadata[SNAPSHOT + "LSIB.zip"] == {
        "source-url": "https://example.com/d/LSIB.zip",
        "fetched-at": "2026-11-16T03:00:00Z",
        "carried-from": NOVEMBER,
    }
    assert "carried-from" not in s3.metadata[SNAPSHOT + "dams.gpkg"]


def test_a_copy_carried_twice_still_names_the_snapshot_it_was_fetched_in(tmp_path, origin, s3):
    cached(s3, NOVEMBER, "LSIB.zip", b"october LSIB", fetched_at="2026-10-16T03:00:00Z", carried_from="2026-10-16.0")
    origin.down = {"LSIB.zip"}
    run_aux(tmp_path, aux_cache=CACHE, update_aux_cache=True, data_version=VERSION)
    assert s3.metadata[SNAPSHOT + "LSIB.zip"]["carried-from"] == "2026-10-16.0"
    assert s3.metadata[SNAPSHOT + "LSIB.zip"]["fetched-at"] == "2026-10-16T03:00:00Z"


# --- the command's own flags ---------------------------------------------------

@pytest.fixture
def invoked(monkeypatch):
    """Runs `download` with init_downloader replaced by a recorder of the
    arguments it was given."""
    given = {}

    def record(**kwargs):
        given.update(kwargs)
        return SimpleNamespace(overall_status="SUCCESS")

    monkeypatch.setattr(download_module, "init_downloader", record)
    for name in ("ABT_AUX_CACHE", "ABT_DATA_VERSION"):
        monkeypatch.delenv(name, raising=False)

    def invoke(*args, env=None):
        result = CliRunner().invoke(download_module.app, ["-w", "work", "-s", "schema", "-d", "aux", *args], env=env)
        return result, given

    return invoke


def test_download_has_no_cache_unless_it_is_given_one(invoked):
    result, given = invoked()
    assert result.exit_code == 0, result.output
    assert (given["aux_cache"], given["update_aux_cache"], given["data_version"]) == (None, False, None)


def test_download_takes_the_cache_settings_from_its_flags(invoked):
    result, given = invoked("--aux-cache", CACHE, "--update-aux-cache", "--data-version", VERSION)
    assert result.exit_code == 0, result.output
    assert (given["aux_cache"], given["update_aux_cache"], given["data_version"]) == (CACHE, True, VERSION)


def test_download_takes_the_cache_and_the_version_from_the_environment(invoked):
    result, given = invoked(env={"ABT_AUX_CACHE": CACHE, "ABT_DATA_VERSION": VERSION})
    assert result.exit_code == 0, result.output
    # Where the cache is can come from the environment. Writing to it can't.
    assert (given["aux_cache"], given["update_aux_cache"], given["data_version"]) == (CACHE, False, VERSION)


def test_download_refuses_a_malformed_data_version(invoked):
    result, given = invoked("--data-version", "december")
    assert result.exit_code != 0
    assert given == {}
