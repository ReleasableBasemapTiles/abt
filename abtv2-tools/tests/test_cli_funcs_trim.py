"""Tests for the trim command: which bundle it cuts by default, the run
summary it writes, and its exit code. The cut itself (trim_bundle) is
replaced; tests/test_export_trim.py covers it."""

import json

import pytest
from typer.testing import CliRunner

from abt.cli_funcs import trim as trim_cli
from abt.cli_funcs.trim import init_trim


@pytest.fixture
def working_dir(tmp_path):
    bundled = tmp_path / "run" / "bundled"
    bundled.mkdir(parents=True)
    (bundled / "joined.mbtiles").write_bytes(b"")
    return tmp_path / "run"


@pytest.fixture
def cuts(monkeypatch):
    calls = []
    monkeypatch.setattr(trim_cli, "trim_bundle", lambda src, dst, max_zoom: calls.append((src, dst, max_zoom)))
    return calls


def test_the_bundler_output_is_cut_by_default(working_dir, cuts, tmp_path):
    out = tmp_path / "RBT-LITE-Z10" / "RBT.mbtiles"

    init_trim(working_dir=working_dir, output_path=out, max_zoom=10)

    assert cuts == [(working_dir / "bundled" / "joined.mbtiles", out, 10)]


def test_an_explicit_input_is_used_as_given(working_dir, cuts, tmp_path):
    source = tmp_path / "TERRAIN.mbtiles"
    source.write_bytes(b"")

    init_trim(working_dir=working_dir, output_path=tmp_path / "out.mbtiles", max_zoom=8, input_path=source)

    assert cuts[0][0] == source


def test_a_missing_bundle_fails_before_the_working_directory_is_created(tmp_path, cuts):
    with pytest.raises(FileNotFoundError):
        init_trim(working_dir=tmp_path / "typo", output_path=tmp_path / "out.mbtiles", max_zoom=9)

    assert cuts == []
    assert not (tmp_path / "typo").exists()


def test_a_missing_explicit_input_fails(working_dir, cuts, tmp_path):
    with pytest.raises(FileNotFoundError):
        init_trim(working_dir=working_dir, output_path=tmp_path / "out.mbtiles", max_zoom=9,
                  input_path=tmp_path / "nope.mbtiles")

    assert cuts == []


def test_the_run_summary_records_the_cut(working_dir, cuts, tmp_path):
    reporter = init_trim(working_dir=working_dir, output_path=tmp_path / "RBT.mbtiles", max_zoom=9)

    assert reporter.overall_status == "SUCCESS"
    summary = json.loads(next((working_dir / "logs").glob("*/summary.json")).read_text())
    assert summary["invoked_command"] == "abt trim"
    assert [(s["stage"], s["status"]) for s in summary["stages"]] == [("trim", "SUCCESS")]


def test_a_failed_cut_exits_one(working_dir, monkeypatch, tmp_path):
    def fail(src, dst, max_zoom):
        raise ValueError("no tiles at or below z9")
    monkeypatch.setattr(trim_cli, "trim_bundle", fail)

    result = CliRunner().invoke(trim_cli.app, [
        "-w", str(working_dir), "-o", str(tmp_path / "out.mbtiles"), "-z", "9"])

    assert result.exit_code == 1
