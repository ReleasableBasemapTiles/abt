"""init.sh --lite cuts the finished 3857 bundle into the RBT-LITE variants.

At [6/7], beside the PMTiles conversions, it runs `abt-tools.py trim` once
per variant: RBT-LITE-Z10 at z10 and RBT-LITE-Z9 at z9, each into
bundled/variants/<variant>/RBT.mbtiles in the 3857 workspace. It's opt-in,
and a run that doesn't list 3857 stops before any stage, since there would
be nothing to cut.

Runs the real script through init_harness, which replaces $PYTHON with a
stand-in that records each stage it is asked to run instead of running it.
"""

import shutil

import pytest

from init_harness import run_init, stage_calls, stages_run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _workspace(tmp_path):
    return tmp_path / "rbt" / "run-planet"


def _cuts(tmp_path):
    cuts = []
    for call in stage_calls(tmp_path, "trim"):
        args = call["args"]
        cuts.append((args[args.index("-w") + 1], args[args.index("-z") + 1], args[args.index("-o") + 1]))
    return sorted(cuts)


def test_without_lite_nothing_is_cut(tmp_path):
    result = run_init(tmp_path, ("--no-upload", "--projections", "3857"))

    assert result.returncode == 0, result.stderr
    assert "trim" not in stages_run(tmp_path)
    assert "RBT-LITE" not in result.stdout


def test_lite_cuts_both_variants_from_the_3857_bundle(tmp_path):
    result = run_init(tmp_path, ("--no-upload", "--projections", "3857", "--lite"))

    assert result.returncode == 0, result.stderr
    workspace = _workspace(tmp_path)
    assert _cuts(tmp_path) == sorted([
        (str(workspace), "10", str(workspace / "bundled" / "variants" / "RBT-LITE-Z10" / "RBT.mbtiles")),
        (str(workspace), "9", str(workspace / "bundled" / "variants" / "RBT-LITE-Z9" / "RBT.mbtiles")),
    ])
    assert "[6/7] lite variants (3857: RBT-LITE-Z10 RBT-LITE-Z9, in parallel)" in result.stdout
    assert "RBT-LITE-Z10: " + str(workspace / "bundled" / "variants" / "RBT-LITE-Z10" / "RBT.mbtiles") in result.stdout


def test_the_cuts_start_only_after_every_bundler_has_finished(tmp_path):
    result = run_init(tmp_path, ("--no-upload", "--projections", "3857 4087", "--lite"))

    assert result.returncode == 0, result.stderr
    stages = stages_run(tmp_path)
    last_bundler = len(stages) - 1 - stages[::-1].index("bundler")
    assert stages.index("trim") > last_bundler


def test_lite_without_3857_stops_before_any_stage(tmp_path):
    result = run_init(tmp_path, ("--no-upload", "--projections", "4087", "--lite"))

    assert result.returncode != 0
    assert stages_run(tmp_path) == []
    assert "--lite cuts the 3857 bundle" in result.stderr


def test_a_failed_cut_fails_the_run_before_publish(tmp_path):
    result = run_init(tmp_path, ("--projections", "3857 3395 4087", "--lite"), STUB_FAIL="trim")

    assert result.returncode != 0
    assert "publish" not in stages_run(tmp_path)


def test_a_release_run_still_publishes_with_lite(tmp_path):
    result = run_init(tmp_path, ("--projections", "3857 3395 4087", "--lite"))

    assert result.returncode == 0, result.stderr
    assert stages_run(tmp_path)[-1] == "publish"
    assert "RBT-LITE variants (not published):" in result.stdout
