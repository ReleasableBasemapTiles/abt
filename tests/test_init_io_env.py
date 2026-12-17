"""init.sh must give its stages the host's tool I/O settings however it was
started.

setup_ubuntu.sh writes those settings (ogr2ogr's fetch size, GDAL's and
SQLite's temp directory, imposm's cache config) to a file in /etc/profile.d,
which only a login shell sources. A build started from cron, a systemd unit
or `ssh host 'bash init.sh'` is not one: it ran with 500-row fetches and its
temp files on the root disk, and nothing said so. init.sh sources the file
itself and prints the values in effect.

Runs the real script through init_harness, with the file setup_ubuntu.sh's
own io_tuning_env prints.
"""

import shutil
from pathlib import Path

import pytest

from init_harness import IO_SETTINGS, run_init, stage_env
from setup_functions import call

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

RECORD = " ".join(IO_SETTINGS)


def _settings_file(tmp_path: Path) -> Path:
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    settings = tmp_path / "99-abt-io-tuning.sh"
    settings.write_text(call("io_tuning_env", tmp_dir, "", "false") + "\n")
    return settings


def test_every_stage_gets_the_settings_without_a_login_shell(tmp_path):
    settings = _settings_file(tmp_path)

    result = run_init(tmp_path, ABT_IO_ENV_FILE=str(settings), STUB_RECORD_ENV=RECORD)

    assert result.returncode == 0, result.stderr
    for stage in ("import", "export", "bundler"):
        seen = stage_env(tmp_path, stage)
        assert seen["OGR_PG_CURSOR_PAGE"] == "10000", stage
        assert seen["OGR_SQLITE_SYNCHRONOUS"] == "OFF", stage
        assert seen["CPL_TMPDIR"] == str(tmp_path / "tmp"), stage
        assert seen["SQLITE_TMPDIR"] == str(tmp_path / "tmp"), stage


def test_the_run_says_which_settings_are_in_effect(tmp_path):
    settings = _settings_file(tmp_path)

    result = run_init(tmp_path, ABT_IO_ENV_FILE=str(settings))

    assert result.returncode == 0, result.stderr
    line = next(line for line in result.stdout.splitlines() if "OGR_PG_CURSOR_PAGE" in line)
    assert str(settings) in line
    assert "OGR_PG_CURSOR_PAGE=10000" in line
    assert f"CPL_TMPDIR={tmp_path / 'tmp'}" in line
    assert "IMPOSM_CACHE_CONFIG=(unset)" in line


def test_a_value_the_caller_exported_wins_over_the_file(tmp_path):
    settings = _settings_file(tmp_path)

    result = run_init(
        tmp_path, ABT_IO_ENV_FILE=str(settings), STUB_RECORD_ENV=RECORD, OGR_PG_CURSOR_PAGE="50000",
    )

    assert result.returncode == 0, result.stderr
    seen = stage_env(tmp_path, "export")
    assert seen["OGR_PG_CURSOR_PAGE"] == "50000"
    assert seen["OGR_SQLITE_CACHE"] == "1024"
    assert "OGR_PG_CURSOR_PAGE=50000" in result.stdout


def test_a_host_without_the_file_builds_with_the_tools_defaults_and_says_so(tmp_path):
    missing = tmp_path / "not-written.sh"

    result = run_init(tmp_path, ABT_IO_ENV_FILE=str(missing), STUB_RECORD_ENV=RECORD)

    assert result.returncode == 0, result.stderr
    assert stage_env(tmp_path, "export")["OGR_PG_CURSOR_PAGE"] == "(unset)"
    line = next(line for line in result.stdout.splitlines() if "OGR_PG_CURSOR_PAGE" in line)
    assert str(missing) in line
    assert "OGR_PG_CURSOR_PAGE=(unset)" in line


def test_an_empty_ABT_IO_ENV_FILE_sources_nothing(tmp_path):
    result = run_init(tmp_path, ABT_IO_ENV_FILE="", STUB_RECORD_ENV=RECORD)

    assert result.returncode == 0, result.stderr
    assert stage_env(tmp_path, "export")["OGR_PG_CURSOR_PAGE"] == "(unset)"


def test_a_settings_file_that_reads_an_unset_variable_does_not_stop_the_build(tmp_path):
    # /etc/profile sources the file without `set -u`, so a line added by hand
    # that works in every login shell must not abort init.sh, which has it on.
    settings = tmp_path / "io.sh"
    settings.write_text('export CPL_TMPDIR="$NOT_SET_ANYWHERE/tmp"\nexport OGR_PG_CURSOR_PAGE=7\n')

    result = run_init(tmp_path, ABT_IO_ENV_FILE=str(settings), STUB_RECORD_ENV=RECORD)

    assert result.returncode == 0, result.stderr
    assert stage_env(tmp_path, "export")["OGR_PG_CURSOR_PAGE"] == "7"


def test_help_names_the_variable(tmp_path):
    result = run_init(tmp_path, args=("--help",))

    assert result.returncode == 0
    assert "ABT_IO_ENV_FILE" in result.stdout
