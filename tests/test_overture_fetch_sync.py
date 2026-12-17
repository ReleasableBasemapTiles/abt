"""rbt-schema/scripts/overture/fetch.sh must download with the concurrency it
was given.

`aws s3 sync` makes 10 requests at once unless told otherwise, whatever the
host. fetch.sh's `jobs` argument sized only the sharding that follows, so on
a 48-core build host the download of every buildings parquet file ran at the
AWS CLI's laptop default while the cores it was about to use sat idle.

Runs the real fetch.sh and lock.sh, copied beside a stand-in shard.sh, with a
stand-in aws on PATH. flock is replaced only where the host has none (macOS).
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

OVERTURE = Path(__file__).resolve().parents[1] / "rbt-schema" / "scripts" / "overture"

# `s3 ls` lists one release. `s3 sync` records the config file it was run
# with, what that file says and the profile it was asked for, and leaves one
# parquet file to shard.
STUB_AWS = """#!/usr/bin/env bash
case "$2" in
  ls) echo "                           PRE 2026-11-19.0/" ;;
  sync)
    echo "${AWS_CONFIG_FILE-}" > "$STUB_OUT/config.path"
    echo "${AWS_PROFILE-<unset>} ${AWS_DEFAULT_PROFILE-<unset>}" > "$STUB_OUT/profile.seen"
    cat "${AWS_CONFIG_FILE:-/dev/null}" > "$STUB_OUT/config.seen"
    for last; do :; done
    mkdir -p "$last"
    : > "$last/part-0.parquet"
    ;;
esac
"""

STUB_SHARD = """#!/usr/bin/env bash
echo "$1 $2" >> "$STUB_OUT/shards"
"""

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run_fetch(tmp_path: Path, *args: str, **env_overrides: str) -> subprocess.CompletedProcess:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("fetch.sh", "lock.sh"):
        shutil.copy(OVERTURE / name, scripts / name)
    (scripts / "shard.sh").write_text(STUB_SHARD)
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stubs = {"aws": STUB_AWS}
    if shutil.which("flock") is None:
        stubs["flock"] = "#!/bin/sh\nexit 0\n"
    for name, body in stubs.items():
        (stub_dir / name).write_text(body)
        (stub_dir / name).chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()

    env = dict(os.environ, PATH=f"{stub_dir}{os.pathsep}{os.environ['PATH']}", STUB_OUT=str(out))
    for name in ("AWS_CONFIG_FILE", "OVERTURE_RELEASE", "SRS_LIST"):
        env.pop(name, None)
    env.update(env_overrides)
    return subprocess.run(
        ["bash", str(scripts / "fetch.sh"), str(tmp_path / "data"), *args],
        env=env, capture_output=True, text=True, timeout=60,
    )


def test_the_download_makes_as_many_requests_at_once_as_there_are_workers(tmp_path):
    result = _run_fetch(tmp_path, "48")

    assert result.returncode == 0, result.stderr
    seen = (tmp_path / "out" / "config.seen").read_text()
    assert "max_concurrent_requests = 48" in seen
    # The parquet it downloaded is still sharded.
    assert (tmp_path / "out" / "shards").read_text().split() == [
        str(tmp_path / "data" / "parts"), str(tmp_path / "data" / "overture-buildings" / "part-0.parquet"),
    ]


def test_the_default_worker_count_sizes_the_download_too(tmp_path):
    result = _run_fetch(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "max_concurrent_requests = 128" in (tmp_path / "out" / "config.seen").read_text()


def test_the_operators_own_aws_config_is_not_written_to(tmp_path):
    mine = tmp_path / "my-aws-config"
    mine.write_text("[default]\nregion = eu-west-1\n")

    result = _run_fetch(tmp_path, "48", AWS_CONFIG_FILE=str(mine))

    assert result.returncode == 0, result.stderr
    assert mine.read_text() == "[default]\nregion = eu-west-1\n"
    used = Path((tmp_path / "out" / "config.path").read_text().strip())
    assert used != mine
    # The throwaway file doesn't outlive the run.
    assert not used.exists()


def test_a_named_aws_profile_does_not_reach_the_download(tmp_path):
    """The throwaway config holds only [default]. A profile named in
    AWS_PROFILE lives in the operator's own ~/.aws/config, so the CLI can't
    find it there and stops with "The config profile (build) could not be
    found" before it makes a request. The download is unsigned and needs no
    profile."""
    result = _run_fetch(tmp_path, "48", AWS_PROFILE="build", AWS_DEFAULT_PROFILE="build")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "out" / "profile.seen").read_text().split() == ["<unset>", "<unset>"]


def test_zero_workers_leaves_the_download_at_the_clis_own_default(tmp_path):
    """xargs takes 0 workers to mean as many as it can run. The CLI has no
    such value: `max_concurrent_requests = 0` fails the sync."""
    result = _run_fetch(tmp_path, "0")

    assert result.returncode == 0, result.stderr
    assert "max_concurrent_requests = 10\n" in (tmp_path / "out" / "config.seen").read_text()


def test_the_land_cover_download_drops_a_named_aws_profile_too(tmp_path):
    """land_cover_extract.sh downloads through the same kind of throwaway
    config. The stand-in python fails, which ends the script right after the
    download this test is about."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    (stub_dir / "aws").write_text(STUB_AWS)
    (stub_dir / "aws").chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    env = dict(os.environ, PATH=f"{stub_dir}{os.pathsep}{os.environ['PATH']}", STUB_OUT=str(out),
               PYTHON="false", AWS_PROFILE="build", AWS_DEFAULT_PROFILE="build")
    env.pop("AWS_CONFIG_FILE", None)

    subprocess.run(
        ["bash", str(OVERTURE / "land_cover_extract.sh"), str(tmp_path / "data"), "4"],
        env=env, capture_output=True, text=True, timeout=60,
    )

    assert (out / "profile.seen").read_text().split() == ["<unset>", "<unset>"]
    assert "max_concurrent_requests = 4" in (out / "config.seen").read_text()
