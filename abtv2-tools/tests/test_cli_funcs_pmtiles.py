"""Tests for the pmtiles command: which bundle it converts and where the
archive goes by default, the run summary it writes, and its exit code. The
conversion itself (abt.pmtiles.convert) is replaced."""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from abt.cli_funcs import pmtiles as pmtiles_cli
from abt.cli_funcs.pmtiles import init_pmtiles

ENTRY_POINT = Path(__file__).resolve().parent.parent / "abt-tools.py"


@pytest.fixture
def working_dir(tmp_path):
    """A working directory holding a bundler output."""
    bundled = tmp_path / "run" / "bundled"
    bundled.mkdir(parents=True)
    (bundled / "joined.mbtiles").write_bytes(b"")
    return tmp_path / "run"


@pytest.fixture
def conversions(monkeypatch):
    """Replaces convert with a recorder; returns the calls made."""
    calls = []
    monkeypatch.setattr(
        pmtiles_cli, "convert",
        lambda mbtiles_path, output_path, log_dir: calls.append((mbtiles_path, output_path, log_dir)),
    )
    return calls


def test_the_bundler_output_is_converted_next_to_itself(working_dir, conversions):
    init_pmtiles(working_dir=working_dir)

    mbtiles_path, output_path, log_dir = conversions[0]
    assert mbtiles_path == working_dir / "bundled" / "joined.mbtiles"
    assert output_path == working_dir / "bundled" / "joined.pmtiles"
    assert log_dir.parent == working_dir / "logs"  # this run's logs/<run_id>/


def test_a_btis_bundle_gives_a_pmtiles_of_the_same_name(working_dir, conversions):
    (working_dir / "bundled" / "joined.mbtiles").rename(working_dir / "bundled" / "joined.btis")

    init_pmtiles(working_dir=working_dir)

    assert conversions[0][:2] == (working_dir / "bundled" / "joined.btis", working_dir / "bundled" / "joined.pmtiles")


def test_explicit_input_and_output_paths_are_used_as_given(working_dir, conversions, tmp_path):
    source, target = tmp_path / "elsewhere" / "small.mbtiles", tmp_path / "archives" / "small-z10.pmtiles"

    init_pmtiles(working_dir=working_dir, input_path=source, output_path=target)

    assert conversions[0][:2] == (source, target)


def test_an_explicit_input_is_named_after_itself_by_default(working_dir, conversions, tmp_path):
    init_pmtiles(working_dir=working_dir, input_path=tmp_path / "elsewhere" / "small.mbtiles")

    assert conversions[0][1] == working_dir / "bundled" / "small.pmtiles"


def test_a_missing_bundle_fails_before_the_working_directory_is_created(tmp_path, conversions):
    with pytest.raises(FileNotFoundError):
        init_pmtiles(working_dir=tmp_path / "typo")

    assert conversions == []
    assert not (tmp_path / "typo").exists()


def test_the_run_summary_records_the_conversion(working_dir, conversions):
    reporter = init_pmtiles(working_dir=working_dir)

    assert reporter.overall_status == "SUCCESS"
    summary = json.loads(next((working_dir / "logs").glob("*/summary.json")).read_text())
    assert summary["invoked_command"] == "abt pmtiles"
    assert [(s["stage"], s["status"]) for s in summary["stages"]] == [("pmtiles", "SUCCESS")]


def test_a_failed_conversion_is_recorded_and_raised(working_dir, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("pmtiles: no space left on device")

    monkeypatch.setattr(pmtiles_cli, "convert", fail)

    with pytest.raises(RuntimeError):
        init_pmtiles(working_dir=working_dir)

    summary = json.loads(next((working_dir / "logs").glob("*/summary.json")).read_text())
    assert summary["overall_status"] == "FAILED"
    assert "no space left" in summary["stages"][0]["tasks"][0]["error"]


# --- the command ------------------------------------------------------------

def invoke(*args):
    return CliRunner().invoke(pmtiles_cli.app, list(args))


def test_the_command_exits_zero_on_success(working_dir, conversions):
    result = invoke("-w", str(working_dir))

    assert result.exit_code == 0, result.output
    assert len(conversions) == 1


def test_the_command_exits_one_when_the_conversion_fails(working_dir, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(pmtiles_cli, "convert", fail)

    result = invoke("-w", str(working_dir))

    assert result.exit_code == 1
    assert "boom" in result.output


def test_the_command_takes_input_and_output_paths(working_dir, conversions, tmp_path):
    result = invoke("-w", str(working_dir), "-i", str(tmp_path / "a.mbtiles"), "-o", str(tmp_path / "b.pmtiles"))

    assert result.exit_code == 0, result.output
    assert conversions[0][:2] == (tmp_path / "a.mbtiles", tmp_path / "b.pmtiles")


def test_help_stops_before_the_args_section():
    help_text = typer.main.get_command(pmtiles_cli.app).help
    assert "Args:" not in help_text.split("\f")[0]


def test_the_command_is_registered_on_the_entry_point():
    spec = importlib.util.spec_from_file_location("abt_tools_entry", ENTRY_POINT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    result = CliRunner().invoke(module.app, ["pmtiles", "--help"])

    assert result.exit_code == 0, result.output
    # Unstyled: under GITHUB_ACTIONS Typer colours its help, and the colouring
    # splits "--flag" into "-" and "-flag", so the flag isn't in the raw text.
    assert "--tmpdir" in re.sub(r"\x1b\[[0-9;]*m", "", result.output)
