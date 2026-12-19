"""init.sh bundles the contours into every build.

The contours are standalone tilesets, one per projection, built outside this
repository. They used to reach a build only when the operator passed
`--contours <dir>` and had put the files there by hand: a run without the
flag built, converted and published a release with no contours, and nothing
said so.

Now every run downloads <root>/contours_<srs>.mbtiles for each listed
projection, where <root> is $ABT_CONTOURS_S3, and gives each [5/7] bundler
its file. The root is one folder that holds every projection's file side by
side, as a `--contours` directory does, so one address configures them all.
It has no default, because the real one is a private bucket and this
repository is public. `--contours <dir>` still names local files,
and then nothing is downloaded. With neither, the run stops before it starts
any work: there is no build without contours.

The download comes before the first stage, so a root that can't be read, an
object that isn't there, or a file tagged as the wrong projection stops the
run in its first minutes and not at the bundler, a day or more in.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it,
and `aws` with one that leaves an mbtiles where `s3 cp` was asked for one.
"""

import shutil
import sqlite3
from pathlib import Path
from typing import List

import pytest

from init_harness import (
    CONTOURS_ROOT, aws_calls, contours_downloads, contours_tagged, run_init, stage_calls, stages_run,
)

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

RELEASE = ("--no-upload", "--projections", "3857 3395 4087")
ONLY_3857 = ("--no-upload", "--projections", "3857")
# 3395 ships no PMTiles archive, so a run of it alone needs no pmtiles and
# can be given a PATH with nothing on it but the stand-ins and the system.
ONLY_3395 = ("--no-upload", "--projections", "3395")


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "rbt" / "run-planet"


def _contours(tmp_path: Path, srs: str) -> Path:
    """Where a run keeps the contours it downloaded for `srs`."""
    return _run_dir(tmp_path) / "contours" / f"contours_{srs}.mbtiles"


def _additional(call) -> List[str]:
    """Each -q/--additional-mbtiles path one bundler was given."""
    args = call["args"]
    return [args[i + 1] for i, arg in enumerate(args) if arg == "-q"]


def _local_contours(directory: Path, srs: str) -> Path:
    """A contours file as an operator would have put it in `directory`."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"contours_{srs}.mbtiles"
    con = sqlite3.connect(path)
    with con:
        con.execute("CREATE TABLE metadata (name text, value text)")
    con.close()
    return path


def test_a_run_downloads_the_contours_of_each_projection_it_builds(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    assert [source for source, _ in contours_downloads(tmp_path)] == [
        f"{CONTOURS_ROOT}/contours_{srs}.mbtiles" for srs in ("3395", "3857", "4087")
    ]


def test_one_folder_address_configures_every_projection(tmp_path):
    # The operator names the folder, trailing slash and all, and nothing
    # else: each projection's object is worked out from it, and the run says
    # which three it settled on before it downloads them.
    result = run_init(tmp_path, RELEASE, ABT_CONTOURS_S3="s3://contours.test/contours/")

    assert result.returncode == 0, result.stderr
    sources = [f"s3://contours.test/contours/contours_{srs}.mbtiles" for srs in ("3395", "3857", "4087")]
    assert [source for source, _ in contours_downloads(tmp_path)] == sources
    for source in sources:
        assert source in result.stdout


def test_the_folder_has_no_directory_per_projection(tmp_path):
    # The first layout read <root>/<srs>/contours_<srs>.mbtiles. One folder
    # is the whole address now, and no download asks for the old place.
    run_init(tmp_path, RELEASE)

    for source, _ in contours_downloads(tmp_path):
        assert source.rsplit("/", 1)[0] == CONTOURS_ROOT


def test_a_run_of_one_projection_downloads_only_its_contours(tmp_path):
    result = run_init(tmp_path, ONLY_3857)

    assert result.returncode == 0, result.stderr
    assert [source for source, _ in contours_downloads(tmp_path)] == [f"{CONTOURS_ROOT}/contours_3857.mbtiles"]


def test_every_bundler_is_given_the_contours_of_its_projection(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    given = {}
    for call in stage_calls(tmp_path, "bundler"):
        workspace = call["args"][call["args"].index("-w") + 1]
        given[workspace] = _additional(call)
    assert given == {
        str(_run_dir(tmp_path)): [str(_contours(tmp_path, "3857"))],
        f"{_run_dir(tmp_path)}-3395": [str(_contours(tmp_path, "3395"))],
        f"{_run_dir(tmp_path)}-4087": [str(_contours(tmp_path, "4087"))],
    }
    # Each is there for the bundler to read, and nothing is left half-way.
    for srs in ("3857", "3395", "4087"):
        assert _contours(tmp_path, srs).is_file()
    assert list((_run_dir(tmp_path) / "contours" / ".partial").iterdir()) == []


def test_the_download_is_staged_and_only_a_checked_file_takes_the_name_the_bundler_reads(tmp_path):
    # As export and tile.sh stage theirs: a run killed mid-download leaves
    # nothing at the name a later step takes for a finished file.
    run_init(tmp_path, ONLY_3857)

    ((_, destination),) = contours_downloads(tmp_path)
    assert destination == str(_run_dir(tmp_path) / "contours" / ".partial" / "contours_3857.mbtiles")


def test_a_trailing_slash_on_the_root_is_dropped(tmp_path):
    result = run_init(tmp_path, ONLY_3857, ABT_CONTOURS_S3="s3://contours.test/tiles//")

    assert result.returncode == 0, result.stderr
    assert [source for source, _ in contours_downloads(tmp_path)] == [
        "s3://contours.test/tiles/contours_3857.mbtiles"
    ]


def test_a_rerun_downloads_the_contours_again(tmp_path):
    # No reuse of a copy an earlier run left: it may be older than the
    # object in the bucket, and nothing here could tell.
    earlier = _contours(tmp_path, "3857")
    earlier.parent.mkdir(parents=True)
    earlier.write_text("left by an earlier run")

    result = run_init(tmp_path, ONLY_3857)

    assert result.returncode == 0, result.stderr
    assert len(contours_downloads(tmp_path)) == 1
    assert earlier.read_bytes().startswith(b"SQLite format 3")


def test_a_run_given_no_contours_stops_before_it_starts_any_work(tmp_path):
    result = run_init(tmp_path, RELEASE, ABT_CONTOURS_S3="")

    assert result.returncode != 0
    # The message has to name both ways to give them.
    assert "ABT_CONTOURS_S3" in result.stderr
    assert "--contours" in result.stderr
    assert stages_run(tmp_path) == []
    assert aws_calls(tmp_path) == []
    assert not (tmp_path / "rbt").exists()


@pytest.mark.parametrize("root", ["/rbt/contours", "https://contours.test", "contours.test", "s3://"])
def test_a_root_that_is_not_an_s3_url_is_refused(tmp_path, root):
    result = run_init(tmp_path, ONLY_3857, ABT_CONTOURS_S3=root)

    assert result.returncode != 0
    assert "s3://" in result.stderr
    assert stages_run(tmp_path) == []
    assert aws_calls(tmp_path) == []


def test_a_download_that_fails_stops_the_run_before_any_stage(tmp_path):
    # An object that isn't in the bucket, or credentials that can't read it.
    result = run_init(tmp_path, RELEASE, STUB_AWS_FAIL="contours_4087")

    assert result.returncode != 0
    assert "FAILED: 4087" in result.stderr
    assert CONTOURS_ROOT in result.stderr
    assert stages_run(tmp_path) == []
    # Not even the projections that did download are left looking finished.
    assert list((_run_dir(tmp_path) / "contours").glob("*.mbtiles")) == []


def test_a_download_that_is_not_an_mbtiles_stops_the_run_before_any_stage(tmp_path):
    result = run_init(tmp_path, ONLY_3857, STUB_CONTOURS_BROKEN="1")

    assert result.returncode != 0
    assert f"{CONTOURS_ROOT}/contours_3857.mbtiles" in result.stderr
    assert stages_run(tmp_path) == []
    assert not _contours(tmp_path, "3857").exists()


def test_a_3857_download_that_names_a_crs_stops_the_run_before_any_stage(tmp_path):
    # 3857 inputs carry no crs row; one that does was built for another
    # projection and uploaded under the wrong name.
    result = run_init(tmp_path, ONLY_3857, STUB_CONTOURS_CRS="EPSG:4087")

    assert result.returncode != 0
    assert "EPSG:4087" in result.stderr
    assert f"{CONTOURS_ROOT}/contours_3857.mbtiles" in result.stderr
    assert stages_run(tmp_path) == []
    assert not _contours(tmp_path, "3857").exists()


def test_a_download_tagged_as_another_projection_stops_the_run_before_any_stage(tmp_path):
    result = run_init(tmp_path, ONLY_3395, STUB_CONTOURS_CRS="EPSG:4087")

    assert result.returncode != 0
    assert "EPSG:4087" in result.stderr and "EPSG:3395" in result.stderr
    assert stages_run(tmp_path) == []
    assert not _contours(tmp_path, "3395").exists()


def test_a_reprojected_download_with_no_crs_is_tagged_before_it_is_bundled(tmp_path):
    result = run_init(tmp_path, ONLY_3395)

    assert result.returncode == 0, result.stderr
    ((_, downloaded),) = contours_downloads(tmp_path)
    assert contours_tagged(tmp_path) == [f"3395 {downloaded}"]


def test_a_download_already_tagged_as_its_projection_is_left_as_it_is(tmp_path):
    result = run_init(tmp_path, ONLY_3395, STUB_CONTOURS_CRS="EPSG:3395")

    assert result.returncode == 0, result.stderr
    assert contours_tagged(tmp_path) == []
    assert _contours(tmp_path, "3395").is_file()


def test_a_host_without_the_aws_cli_is_told_before_any_stage(tmp_path):
    # with_pmtiles=False cuts PATH down to the system directories, so an
    # aws installed on this host can't stand in for the missing one.
    result = run_init(tmp_path, ONLY_3395, with_pmtiles=False, with_aws=False)

    assert result.returncode != 0
    assert "aws" in result.stderr
    assert stages_run(tmp_path) == []
    assert not (tmp_path / "rbt").exists()


def test_contours_flag_bundles_local_files_and_downloads_nothing(tmp_path):
    mine = tmp_path / "my-contours"
    local = _local_contours(mine, "3857")

    result = run_init(tmp_path, (*ONLY_3857, "--contours", str(mine)))

    assert result.returncode == 0, result.stderr
    assert aws_calls(tmp_path) == []
    (call,) = stage_calls(tmp_path, "bundler")
    assert _additional(call) == [str(local)]
    assert not (_run_dir(tmp_path) / "contours").exists()


def test_contours_flag_needs_neither_a_root_nor_the_aws_cli(tmp_path):
    mine = tmp_path / "my-contours"
    _local_contours(mine, "3395")

    result = run_init(
        tmp_path, (*ONLY_3395, "--contours", str(mine)), with_pmtiles=False, with_aws=False, ABT_CONTOURS_S3="",
    )

    assert result.returncode == 0, result.stderr
    assert "bundler" in stages_run(tmp_path)


def test_a_local_contours_file_that_is_missing_stops_the_run_before_any_stage(tmp_path):
    mine = tmp_path / "my-contours"
    _local_contours(mine, "3857")

    result = run_init(tmp_path, (*RELEASE, "--contours", str(mine)))

    assert result.returncode != 0
    assert str(mine / "contours_3395.mbtiles") in result.stderr
    assert stages_run(tmp_path) == []
    assert aws_calls(tmp_path) == []


def test_help_names_the_root_and_gives_it_no_default(tmp_path):
    result = run_init(tmp_path, ("--help",))

    assert result.returncode == 0, result.stderr
    assert "ABT_CONTOURS_S3" in result.stdout
    # The bucket is private and this repository is public: the only s3://
    # address init.sh knows by itself is the release bucket's.
    assert [word for word in result.stdout.split() if "s3://" in word] == ["[s3://releasable-basemap-tiles]"]
