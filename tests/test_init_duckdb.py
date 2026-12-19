"""init.sh installs DuckDB's spatial extension before its PROJ check.

check_proj_agreement.py asks DuckDB for its transform with `LOAD spatial`,
and the Overture pipeline's shard.sh workers need the extension too. DuckDB
keeps extensions per user and per DuckDB version, so a run as a user
setup_ubuntu.sh didn't install it for, or after a DuckDB upgrade, has none.
init.sh runs `INSTALL spatial` first, which does nothing when it's there,
whenever a run reprojects or fetches Overture. A failed install only warns:
the PROJ check only reports DuckDB, and shard.sh installs it itself.

Runs the real script through init_harness, whose stand-in duckdb records
its arguments.
"""

import shutil

import pytest

from init_harness import duckdb_calls, run_init, stages_run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

REPROJECTING = ("--no-upload", "--projections", "3857 4087")


def test_a_run_that_reprojects_installs_the_extension_before_the_proj_check(tmp_path):
    result = run_init(tmp_path, REPROJECTING)

    assert result.returncode == 0, result.stderr
    assert duckdb_calls(tmp_path) == ["-c INSTALL spatial;"]
    installing = result.stdout.index("installing duckdb's spatial extension")
    assert installing < result.stdout.index("checking PROJ agreement")


def test_a_3857_only_run_leaves_duckdb_alone(tmp_path):
    result = run_init(tmp_path, ("--no-upload", "--projections", "3857"))

    assert result.returncode == 0, result.stderr
    assert duckdb_calls(tmp_path) == []


def test_a_failed_install_warns_and_the_run_goes_on(tmp_path):
    result = run_init(tmp_path, REPROJECTING, STUB_DUCKDB_EXIT="1")

    assert result.returncode == 0, result.stderr
    assert "could not install duckdb's spatial extension" in result.stderr
    assert "bundler" in stages_run(tmp_path)


def test_a_host_without_duckdb_skips_the_install(tmp_path):
    # 3395 ships no PMTiles archive, so this run can have a PATH with
    # nothing on it but the system and the stand-ins, and no duckdb.
    result = run_init(tmp_path, ("--no-upload", "--projections", "3395"), with_pmtiles=False, with_duckdb=False)

    assert result.returncode == 0, result.stderr
    assert "installing duckdb" not in result.stdout
    assert "duckdb" not in result.stderr
