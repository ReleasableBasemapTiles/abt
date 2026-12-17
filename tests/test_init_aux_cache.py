"""init.sh gives [1/7] download the S3 cache of the aux sources.

Every run may read the cache: a source whose own host is down is taken from
the newest snapshot of it, so a planet build doesn't stop at its first step.
Only a --publish run writes to it, because that is the one kind of run that
writes to S3 at all.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it.
"""

import shutil

import pytest

from init_harness import run_init, stage_calls, stages_run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

RELEASE = ("--projections", "3857 3395 4087")


def _download_args(tmp_path):
    (call,) = stage_calls(tmp_path, "download")
    return call["args"]


def _aux_cache(args):
    return args[args.index("--aux-cache") + 1]


def test_download_reads_the_cache_beside_the_release_layout(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    args = _download_args(tmp_path)
    assert _aux_cache(args) == "s3://releasable-basemap-tiles/aux-cache"
    assert "--update-aux-cache" not in args


def test_the_cache_moves_with_the_release_layout(tmp_path):
    result = run_init(tmp_path, RELEASE, ABT_S3_BUCKET_PREFIX="s3://scratch/prefix/")

    assert result.returncode == 0, result.stderr
    assert _aux_cache(_download_args(tmp_path)) == "s3://scratch/prefix/aux-cache"


def test_abt_aux_cache_puts_the_cache_somewhere_else(tmp_path):
    result = run_init(tmp_path, RELEASE, ABT_AUX_CACHE="s3://private-bucket/aux")

    assert result.returncode == 0, result.stderr
    assert _aux_cache(_download_args(tmp_path)) == "s3://private-bucket/aux"


def test_only_a_publishing_run_updates_the_cache(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE))

    assert result.returncode == 0, result.stderr
    args = _download_args(tmp_path)
    assert _aux_cache(args) == "s3://releasable-basemap-tiles/aux-cache"
    assert "--update-aux-cache" in args


def test_the_snapshot_a_publishing_run_writes_is_named_for_its_release(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE), ABT_DATA_VERSION="2026-10-08.3")

    assert result.returncode == 0, result.stderr
    (download,) = stage_calls(tmp_path, "download")
    assert download["data_version"] == "2026-10-08.3"
    assert {call["data_version"] for call in stage_calls(tmp_path, "publish")} == {"2026-10-08.3"}


def test_a_run_that_skips_publish_still_reads_the_cache(tmp_path):
    result = run_init(tmp_path, ("--no-upload", *RELEASE))

    assert result.returncode == 0, result.stderr
    args = _download_args(tmp_path)
    assert "--aux-cache" in args
    assert "--update-aux-cache" not in args


@pytest.mark.parametrize("flags", [(), ("--publish",)])
def test_an_empty_abt_aux_cache_turns_the_cache_off(tmp_path, flags):
    result = run_init(tmp_path, (*flags, *RELEASE), ABT_AUX_CACHE="")

    assert result.returncode == 0, result.stderr
    args = _download_args(tmp_path)
    assert "--aux-cache" not in args
    assert "--update-aux-cache" not in args


def test_help_describes_the_cache_and_changes_nothing(tmp_path):
    result = run_init(tmp_path, ("--help",))

    assert result.returncode == 0
    assert stages_run(tmp_path) == []
    for expected in ("ABT_AUX_CACHE", "aux-cache"):
        assert expected in result.stdout
