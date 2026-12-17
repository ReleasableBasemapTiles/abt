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
# with and what that file says, and leaves one parquet file to shard.
STUB_AWS = """#!/usr/bin/env bash
case "$2" in
  ls) echo "                           PRE 2026-11-19.0/" ;;
  sync)
    echo "${AWS_CONFIG_FILE-}" > "$STUB_OUT/config.path"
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
