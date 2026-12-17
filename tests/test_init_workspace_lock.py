"""init.sh must refuse to start while another run holds the same run directory.

Two runs sharing a run directory download to the same files and write the
same flatgeobuf/, mbtiles/ and bundled/, and no stage notices. init.sh takes
a flock on <run directory>/.init.lock before it starts any work, and a
second run must stop there, naming the first. The lock is in the run
directory ($ABT_RUN_DIR, by default $ABT_WORKSPACE_DIR/run-planet) because
that is where a run writes: the data root need not exist when ABT_RUN_DIR
points elsewhere.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it.
"""

import fcntl
import shutil
from pathlib import Path

import pytest

from init_harness import run_init as _run_init, stages_run as _stages_run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


# With --no-upload and 3857 alone (init_harness's default arguments): every
# stage but publish, pmtiles included since 3857 ships an archive.
ALL_STAGES = ["download", "import", "carto", "export", "bundler", "pmtiles"]


def _hold_lock(run_dir: Path):
    """Takes the lock a running init.sh would hold on `run_dir`, as PID 4242."""
    lock_file = run_dir / ".init.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text("4242\n")
    held = lock_file.open("r+")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return held


def test_a_second_run_on_the_same_run_directory_stops_before_any_stage(tmp_path):
    with _hold_lock(tmp_path / "rbt" / "run-planet"):
        result = _run_init(tmp_path)

    assert result.returncode != 0
    assert _stages_run(tmp_path) == []
    assert "4242" in result.stderr  # names the run that holds the lock


def test_runs_given_one_run_directory_collide_whatever_their_data_roots(tmp_path):
    shared_run_dir = tmp_path / "volume" / "run"
    with _hold_lock(shared_run_dir):
        result = _run_init(tmp_path, ABT_RUN_DIR=str(shared_run_dir),
                           ABT_WORKSPACE_DIR=str(tmp_path / "another-root"))

    assert result.returncode != 0
    assert _stages_run(tmp_path) == []
    assert "4242" in result.stderr


def test_a_run_with_its_own_run_directory_needs_nothing_at_the_data_root(tmp_path):
    # A host whose data lives on a volume and that never had /rbt: the data
    # root here can't even be created, because its parent is a file.
    (tmp_path / "not-a-directory").write_text("")
    data_root = tmp_path / "not-a-directory" / "rbt"

    result = _run_init(tmp_path, ABT_RUN_DIR=str(tmp_path / "volume" / "run"),
                       ABT_WORKSPACE_DIR=str(data_root))

    assert result.returncode == 0, result.stderr
    assert _stages_run(tmp_path) == ALL_STAGES


def test_a_run_records_its_pid_and_releases_the_lock_when_it_exits(tmp_path):
    result = _run_init(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _stages_run(tmp_path) == ALL_STAGES
    lock_file = tmp_path / "rbt" / "run-planet" / ".init.lock"
    assert lock_file.read_text().strip().isdigit()
    with lock_file.open("r+") as free:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if still held


def test_a_run_can_follow_one_that_has_finished(tmp_path):
    assert _run_init(tmp_path).returncode == 0

    result = _run_init(tmp_path)

    assert result.returncode == 0, result.stderr
