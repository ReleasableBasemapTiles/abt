"""init.sh --join-tool picks the program each [5/7] bundler joins with.

The default is tippecanoe's tile-join. `--join-tool tilejoin-rs` makes every
projection's bundler run abt-tilejoin (abtv2-tools/tilejoin-rs/) instead. The
bundler is a day or more into a planet run, so a value init.sh doesn't know,
or an abt-tilejoin that isn't installed, has to stop the run before the first
stage and not at [5/7].

A run that joins with tile-join gives the bundler no --join-tool at all. That
keeps the default run's bundler command what it was before the flag existed,
so it still works with an abt-tools.py ($ABT_TOOLS) that predates the flag.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it.
"""

import shutil

import pytest

from init_harness import run_init, stage_calls, stages_run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

RELEASE = ("--no-upload", "--projections", "3857 3395 4087")
# 3395 ships no PMTiles archive, so a run of it alone needs no pmtiles and
# can be given a PATH with nothing on it but the stand-ins and the system.
ONLY_3395 = ("--no-upload", "--projections", "3395")


def _join_tools(tmp_path):
    """--join-tool as each bundler was given it: None for a bundler that
    wasn't given the flag, which then joins with its default, tile-join."""
    tools = []
    for call in stage_calls(tmp_path, "bundler"):
        args = call["args"]
        tools.append(args[args.index("--join-tool") + 1] if "--join-tool" in args else None)
    return tools


def test_a_plain_run_leaves_the_join_tool_to_the_bundler(tmp_path):
    result = run_init(tmp_path, RELEASE)

    assert result.returncode == 0, result.stderr
    assert _join_tools(tmp_path) == [None] * 3


def test_asking_for_tile_join_changes_nothing_the_bundler_is_given(tmp_path):
    plain = run_init(tmp_path / "plain", ONLY_3395)
    asked = run_init(tmp_path / "asked", (*ONLY_3395, "--join-tool", "tile-join"))

    assert asked.returncode == 0, asked.stderr
    assert _join_tools(tmp_path / "asked") == [None]

    def bundler_args(run):
        # The working directory is under each run's own tmp_path.
        return [a.replace(str(tmp_path / run), "") for a in stage_calls(tmp_path / run, "bundler")[0]["args"]]

    assert bundler_args("asked") == bundler_args("plain")


def test_the_flag_reaches_every_projections_bundler(tmp_path):
    result = run_init(tmp_path, (*RELEASE, "--join-tool", "tilejoin-rs"), with_tilejoin=True)

    assert result.returncode == 0, result.stderr
    assert _join_tools(tmp_path) == ["tilejoin-rs"] * 3


def test_the_run_says_which_tool_joins(tmp_path):
    plain = run_init(tmp_path / "plain", ONLY_3395)
    chosen = run_init(tmp_path / "chosen", (*ONLY_3395, "--join-tool", "tilejoin-rs"), with_tilejoin=True)

    assert "[5/7] bundler (3395, in parallel, joining with tile-join)" in plain.stdout
    assert "[5/7] bundler (3395, in parallel, joining with tilejoin-rs)" in chosen.stdout


def test_a_join_tool_init_does_not_know_stops_the_run_before_any_stage(tmp_path):
    result = run_init(tmp_path, (*RELEASE, "--join-tool", "tippecanoe"))

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "--join-tool must be 'tile-join' (default) or 'tilejoin-rs', got 'tippecanoe'" in result.stderr


def test_the_flag_without_a_value_is_refused(tmp_path):
    result = run_init(tmp_path, (*RELEASE, "--join-tool"))

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "--join-tool needs a value" in result.stderr


def test_tilejoin_rs_stops_the_run_before_any_stage_when_abt_tilejoin_is_missing(tmp_path):
    # with_pmtiles=False cuts PATH down to the system directories, so an
    # abt-tilejoin installed on this host can't stand in.
    result = run_init(tmp_path, (*ONLY_3395, "--join-tool", "tilejoin-rs"), with_pmtiles=False)

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "abt-tilejoin is required for --join-tool tilejoin-rs" in result.stderr


def test_a_tile_join_run_needs_no_abt_tilejoin(tmp_path):
    result = run_init(tmp_path, ONLY_3395, with_pmtiles=False)

    assert result.returncode == 0, result.stderr
    assert _join_tools(tmp_path) == [None]


def test_help_names_the_flag_and_changes_nothing(tmp_path):
    result = run_init(tmp_path, ("--help",))

    assert result.returncode == 0
    assert "--join-tool tile-join|tilejoin-rs" in result.stdout
    assert stages_run(tmp_path) == []
    assert not (tmp_path / "rbt").exists()
