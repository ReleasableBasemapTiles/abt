"""init.sh converts the 3857 and 4087 bundles to PMTiles, then publishes.

The last two steps of a run: [6/7] runs `abt-tools.py pmtiles` on the
projections that ship a PMTiles archive, and [7/7] runs `abt-tools.py
publish`. A plain run only plans the publish: nothing is written to S3
unless --publish is passed, because a publish moves the release every
consumer reads out of latest/. A release is 3857, 3395 and 4087 together,
so any other projection list builds and stops short of publishing.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it.
"""

import re
import shutil

import pytest

from init_harness import run_init, stage_calls, stage_env_lines, stages_run, styles_lookups

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

RELEASE = ("--projections", "3857 3395 4087")


def _workspace(tmp_path, srs=3857):
    run_dir = tmp_path / "rbt" / "run-planet"
    return run_dir if srs == 3857 else run_dir.with_name(f"{run_dir.name}-{srs}")


def _working_dirs(calls):
    return sorted(call["args"][call["args"].index("-w") + 1] for call in calls)


# --- [6/7] pmtiles ---

def test_pmtiles_runs_for_3857_and_4087_and_not_for_3395(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    assert _working_dirs(stage_calls(tmp_path, "pmtiles")) == sorted(
        str(_workspace(tmp_path, srs)) for srs in (3857, 4087))


def test_pmtiles_starts_only_after_every_bundler_has_finished(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    stages = stages_run(tmp_path)
    assert stages.count("bundler") == 3
    last_bundler = len(stages) - 1 - stages[::-1].index("bundler")
    assert stages.index("pmtiles") > last_bundler
    assert stages.index("publish") > len(stages) - 1 - stages[::-1].index("pmtiles")


def test_a_3395_only_run_converts_nothing_and_needs_no_pmtiles(tmp_path):
    result = run_init(tmp_path, ("--projections", "3395"), with_pmtiles=False)

    assert result.returncode == 0, result.stderr
    assert "pmtiles" not in stages_run(tmp_path)
    assert "[6/7] pmtiles skipped" in result.stdout


def test_a_run_that_needs_pmtiles_stops_before_any_stage_when_it_is_missing(tmp_path):
    result = run_init(tmp_path, RELEASE, with_pmtiles=False)

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "pmtiles is required" in result.stderr


def test_a_failed_conversion_fails_the_run_before_publish(tmp_path):
    result = run_init(tmp_path, RELEASE, STUB_FAIL="pmtiles")

    assert result.returncode != 0
    assert "publish" not in stages_run(tmp_path)


# --- [7/7] publish ---

def test_a_plain_run_plans_the_publish_and_writes_nothing(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    (call,) = stage_calls(tmp_path, "publish")
    assert "--execute" not in call["args"]
    assert "--preflight" not in call["args"]
    assert call["args"][:2] == ["-w", str(_workspace(tmp_path))]
    assert "dry run" in result.stdout


def test_a_plain_run_asks_for_no_aws_variables(tmp_path):
    # init_harness strips every AWS_* variable; the run used to stop here
    # asking for AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and AWS_SESSION_TOKEN.
    # A plain run does need credentials now, to download the contours, but
    # they are the AWS CLI's to find (environment, profile, instance role)
    # and are proved by that download: init.sh still checks no variable.
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    assert "AWS_" not in result.stderr


def test_publish_goes_to_the_release_bucket_unless_told_otherwise(tmp_path):
    run_init(tmp_path, RELEASE)
    (call,) = stage_calls(tmp_path, "publish")
    assert call["args"][call["args"].index("--destination") + 1] == "s3://releasable-basemap-tiles"

    other = tmp_path / "other"
    other.mkdir()
    run_init(other, RELEASE, ABT_S3_BUCKET_PREFIX="s3://scratch/prefix")
    (call,) = stage_calls(other, "publish")
    assert call["args"][call["args"].index("--destination") + 1] == "s3://scratch/prefix"


def test_a_dry_run_that_finds_a_problem_does_not_fail_the_finished_build(tmp_path):
    result = run_init(tmp_path, RELEASE, STUB_FAIL="publish")

    assert result.returncode == 0, result.stderr
    assert "can't be published as it stands" in result.stderr
    assert result.stdout.rstrip().endswith("done.")


def test_publish_flag_checks_the_bucket_before_any_stage_and_writes_at_the_end(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE))

    assert result.returncode == 0, result.stderr
    stages = stages_run(tmp_path)
    assert stages[0] == "publish" and stages[-1] == "publish"
    assert stages.count("publish") == 2
    preflight, execute = stage_calls(tmp_path, "publish")
    assert "--preflight" in preflight["args"] and "--execute" not in preflight["args"]
    assert "--execute" in execute["args"] and "--preflight" not in execute["args"]


def test_publish_flag_stops_before_any_work_when_the_bucket_check_fails(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE), STUB_FAIL="publish:--preflight")

    assert result.returncode != 0
    assert stages_run(tmp_path) == ["publish"]
    assert not (_workspace(tmp_path) / ".init.lock").exists()


def test_publish_flag_fails_the_run_when_the_publish_itself_fails(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE), STUB_FAIL="publish:--execute")

    assert result.returncode != 0
    assert "done." not in result.stdout


@pytest.mark.parametrize("projections", ["3857", "3857 4087", "3857 3395 4087 9999", "3857 3857 3395 4087"])
def test_publish_flag_refuses_a_projection_list_that_is_not_a_release(tmp_path, projections):
    result = run_init(tmp_path, ("--publish", "--projections", projections))

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "3857 3395 4087" in result.stderr


def test_publish_flag_takes_the_release_projections_in_any_order(tmp_path):
    result = run_init(tmp_path, ("--publish", "--projections", "4087 3857 3395"))

    assert result.returncode == 0, result.stderr
    assert "--execute" in stage_calls(tmp_path, "publish")[-1]["args"]


def test_publish_and_no_upload_together_are_refused(tmp_path):
    result = run_init(tmp_path, ("--publish", "--no-upload", *RELEASE))

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "--no-upload" in result.stderr


def test_no_upload_skips_publish_and_says_what_was_built(tmp_path):
    result = run_init(tmp_path, ("--no-upload", *RELEASE))

    assert result.returncode == 0, result.stderr
    assert "publish" not in stages_run(tmp_path)
    for srs in (3857, 3395, 4087):
        assert f"{_workspace(tmp_path, srs)}/bundled/joined.mbtiles" in result.stdout
    for srs in (3857, 4087):
        assert f"{_workspace(tmp_path, srs)}/bundled/joined.pmtiles" in result.stdout
    assert f"{_workspace(tmp_path, 3395)}/bundled/joined.pmtiles" not in result.stdout


def test_a_run_that_is_not_a_release_builds_and_stops_short_of_publish(tmp_path):
    result = run_init(tmp_path, ("--projections", "3857 4087"))

    assert result.returncode == 0, result.stderr
    assert "publish" not in stages_run(tmp_path)
    assert "[7/7] publish skipped" in result.stdout
    assert f"{_workspace(tmp_path, 4087)}/bundled/joined.pmtiles" in result.stdout


def test_a_run_directory_given_with_a_trailing_slash_is_the_one_publish_reads(tmp_path):
    # publish finds 3395 and 4087 beside the directory it is given, by
    # name. init.sh used to append "-<srs>" to the text, slash and all.
    run_dir = tmp_path / "volume" / "run"

    result = run_init(tmp_path, RELEASE, ABT_RUN_DIR=f"{run_dir}//")

    assert result.returncode == 0, result.stderr
    assert _working_dirs(stage_calls(tmp_path, "bundler")) == sorted(
        [str(run_dir), f"{run_dir}-3395", f"{run_dir}-4087"])
    (call,) = stage_calls(tmp_path, "publish")
    assert call["args"][:2] == ["-w", str(run_dir)]


# --- the styles version ---

def test_publish_flag_finds_the_styles_version_once_for_the_preflight_and_the_publish(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE),
                      STUB_STYLES_VERSION="2.0.2", STUB_RECORD_ENV="ABT_STYLES_VERSION")

    assert result.returncode == 0, result.stderr
    (lookup,) = styles_lookups(tmp_path)
    assert "--destination s3://releasable-basemap-tiles" in lookup
    assert stage_env_lines(tmp_path, "publish") == ["ABT_STYLES_VERSION=2.0.2"] * 2
    found = result.stdout.index("[preflight] styles version 2.0.2")
    assert found < result.stdout.index("[preflight] checking s3://releasable-basemap-tiles")


def test_a_styles_version_that_is_set_is_not_looked_up(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE),
                      ABT_STYLES_VERSION="1.4.0", STUB_RECORD_ENV="ABT_STYLES_VERSION")

    assert result.returncode == 0, result.stderr
    assert styles_lookups(tmp_path) == []
    assert stage_env_lines(tmp_path, "publish") == ["ABT_STYLES_VERSION=1.4.0"] * 2


def test_a_failed_styles_lookup_stops_the_run_before_any_stage(tmp_path):
    result = run_init(tmp_path, ("--publish", *RELEASE), STUB_STYLES_VERSION="")

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "no styles version" in result.stderr
    assert not (_workspace(tmp_path) / ".init.lock").exists()


def test_a_run_that_does_not_publish_never_looks_up_the_styles_version(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    assert styles_lookups(tmp_path) == []


# --- one data version for the whole run ---

def test_every_bundler_and_the_publish_get_the_same_data_version(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    versions = {call["data_version"]
                for stage in ("bundler", "publish") for call in stage_calls(tmp_path, stage)}
    assert len(versions) == 1
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.0", versions.pop())


def test_a_data_version_from_the_environment_is_the_one_used(tmp_path):
    result = run_init(tmp_path, RELEASE, ABT_DATA_VERSION="2026-10-08.3")

    assert result.returncode == 0, result.stderr
    assert {call["data_version"] for call in stage_calls(tmp_path, "bundler")} == {"2026-10-08.3"}
    assert stage_calls(tmp_path, "publish")[0]["data_version"] == "2026-10-08.3"


@pytest.mark.parametrize("version", ["2026-10-08", "v2026-10-08.0", "latest", "2026-10-08.0 "])
def test_a_malformed_data_version_stops_the_run_before_any_stage(tmp_path, version):
    result = run_init(tmp_path, RELEASE, ABT_DATA_VERSION=version)

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "ABT_DATA_VERSION" in result.stderr


# --- usage ---

def test_help_describes_the_publish_step_and_changes_nothing(tmp_path):
    result = run_init(tmp_path, ("--help",))

    assert result.returncode == 0
    assert stages_run(tmp_path) == []
    for expected in ("--publish", "--no-upload", "ABT_DATA_VERSION", "ABT_STYLES_VERSION",
                     "s3://releasable-basemap-tiles"):
        assert expected in result.stdout
