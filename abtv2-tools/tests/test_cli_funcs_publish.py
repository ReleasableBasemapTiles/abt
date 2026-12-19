"""Tests for the publish command: that it plans without writing unless
--execute is given, what --preflight checks before a build exists, where the
schema and styles versions come from (and what --find-styles-version finds),
and its exit codes. S3 and STS are stand-ins (publish_fakes.FakeS3), git is
replaced where it is read, and the published style is never fetched."""

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from botocore.exceptions import NoCredentialsError
from typer.testing import CliRunner

from abt.cli_funcs import publish as publish_cli
from abt.cli_funcs.publish import find_styles_version, init_publish, normalise_version, resolve_schema_version
from abt.publish import Destination, PublishError, ReleaseBucket, sha256_of
from publish_fakes import BUCKET, FakeS3, make_build, published_release

ENTRY_POINT = Path(__file__).resolve().parent.parent / "abt-tools.py"
DESTINATION = f"s3://{BUCKET}"
NEW = "2026-12-16.0"
OLD = "2026-10-08.0"
ENVIRONMENT = ("ABT_S3_BUCKET_PREFIX", "ABT_STYLES_VERSION", "ABT_SCHEMA_VERSION", "ABT_DATA_VERSION")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def s3(monkeypatch):
    """A bucket holding the previous release, reached through the command."""
    client = FakeS3(published_release(OLD))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn:aws:iam::111122223333:user/tester")
    return client


@pytest.fixture
def git_tag(monkeypatch):
    """Makes this checkout's tag v2.2.1."""
    monkeypatch.setattr(publish_cli, "git_describe", lambda directory: "v2.2.1")


@pytest.fixture
def build(tmp_path):
    return make_build(tmp_path, version=NEW)


def run(build, **options):
    options.setdefault("destination", DESTINATION)
    return init_publish(working_dir=build, **options)


# --- the dry run ------------------------------------------------------------------

def test_without_execute_nothing_is_written(build, s3, capsys):
    reporter = run(build)

    assert s3.mutations == []
    assert reporter.overall_status == "SUCCESS"
    output = capsys.readouterr().out
    assert "DRY RUN" in output and "--execute" in output
    assert f"releases/{OLD}/manifest.json" in output
    assert "arn:aws:iam::111122223333:user/tester" in output


def test_a_dry_run_needs_no_styles_version_and_no_git(build, s3, monkeypatch):
    monkeypatch.setattr(publish_cli, "git_describe", lambda directory: None)

    assert run(build).overall_status == "SUCCESS"


def test_a_dry_run_still_refuses_a_version_already_published(tmp_path, s3):
    with pytest.raises(PublishError, match="already"):
        run(make_build(tmp_path, version=OLD))

    assert s3.mutations == []


def test_a_dry_run_that_cannot_reach_s3_shows_the_local_plan(build, monkeypatch, capsys):
    def no_credentials():
        raise NoCredentialsError()

    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FakeS3())
    monkeypatch.setattr(publish_cli, "caller_identity", no_credentials)

    reporter = run(build)

    assert reporter.overall_status == "SUCCESS"
    output = capsys.readouterr().out
    assert "WARNING" in output and "could not be read" in output
    assert "latest/4087/RBT.pmtiles" in output


def test_a_dry_run_fails_on_a_build_that_is_not_ready(build, s3):
    (build / "bundled" / "joined.pmtiles").unlink()

    with pytest.raises(PublishError, match="joined.pmtiles"):
        run(build)


# --- --execute ----------------------------------------------------------------------

def test_execute_publishes_and_records_it(build, s3, git_tag):
    reporter = run(build, styles_version="1.4.0", execute=True)

    manifest = json.loads(s3.objects["latest/manifest.json"])
    assert (manifest["version"], manifest["schema"], manifest["styles"]) == (NEW, "2.2.1", "1.4.0")
    assert f"releases/{OLD}/manifest.json" in s3.objects
    assert reporter.overall_status == "SUCCESS"
    summary = json.loads(next((build / "logs").glob("*/summary.json")).read_text())
    assert summary["invoked_command"] == "abt publish"
    assert [(s["stage"], s["status"]) for s in summary["stages"]] == [("publish", "SUCCESS")]


def _only_task(build):
    summary = json.loads(next((build / "logs").glob("*/summary.json")).read_text())
    (stage,) = summary["stages"]
    (task,) = stage["tasks"]
    return stage["stage"], task


@pytest.mark.parametrize("execute, stage", [(True, "publish"), (False, "plan")])
def test_the_summary_records_how_long_the_run_took(build, s3, git_tag, monkeypatch, execute, stage):
    # The uploads are tens of gigabytes; the duration is what lets a run be
    # compared with the last one, and a dry run with its publish.
    clock = iter([50.0, 95.25])
    monkeypatch.setattr(publish_cli.time, "monotonic", lambda: next(clock))
    run(build, styles_version="1.4.0", execute=execute)
    assert _only_task(build) == (stage, {"task": NEW, "status": "SUCCESS", "duration_s": 45.25})


def test_a_dry_run_that_cannot_reach_s3_still_records_its_duration(build, monkeypatch):
    def no_credentials():
        raise NoCredentialsError()

    clock = iter([10.0, 10.5])
    monkeypatch.setattr(publish_cli.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FakeS3())
    monkeypatch.setattr(publish_cli, "caller_identity", no_credentials)
    run(build)
    assert _only_task(build) == ("plan", {"task": NEW, "status": "SUCCESS", "duration_s": 0.5})


def test_a_failed_publish_records_how_long_it_ran(build, monkeypatch, git_tag):
    class FailingS3(FakeS3):
        def upload_file(self, *args, **kwargs):
            raise RuntimeError("connection reset")

    clock = iter([0.0, 600.0])
    monkeypatch.setattr(publish_cli.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FailingS3(published_release(OLD)))
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")
    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)
    stage, task = _only_task(build)
    assert (stage, task["status"], task["duration_s"]) == ("publish", "FAILED", 600.0)


def test_execute_without_a_styles_version_writes_nothing(build, s3, git_tag):
    with pytest.raises(PublishError, match="styles"):
        run(build, execute=True)

    assert s3.mutations == []


def test_execute_cannot_proceed_when_s3_is_unreachable(build, monkeypatch, git_tag):
    def no_credentials():
        raise NoCredentialsError()

    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FakeS3())
    monkeypatch.setattr(publish_cli, "caller_identity", no_credentials)

    with pytest.raises(NoCredentialsError):
        run(build, styles_version="1.4.0", execute=True)


def test_a_failed_publish_is_recorded_in_the_summary(build, monkeypatch, git_tag):
    class FailingS3(FakeS3):
        def upload_file(self, *args, **kwargs):
            raise RuntimeError("connection reset")

    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FailingS3(published_release(OLD)))
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")

    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)

    summary = json.loads(next((build / "logs").glob("*/summary.json")).read_text())
    assert summary["overall_status"] == "FAILED"
    assert "connection reset" in summary["stages"][0]["tasks"][0]["error"]


class _StopsS3(FakeS3):
    """Fails one request, the second of its kind, then behaves. The second,
    so the publish stops with that step half done: the manifest copied and
    a tile file not, or one new file uploaded and the rest not."""

    def __init__(self, objects, failing):
        super().__init__(objects)
        self.failing = failing
        self.seen = 0

    def _maybe_fail(self, operation):
        if self.failing == operation:
            self.seen += 1
            if self.seen == 2:
                self.failing = None
                raise RuntimeError("connection reset")

    def copy(self, CopySource, **kwargs):
        self._maybe_fail("copy")
        return super().copy(CopySource=CopySource, **kwargs)

    def upload_file(self, **kwargs):
        self._maybe_fail("upload")
        return super().upload_file(**kwargs)


def _interrupted(build, monkeypatch, capsys, failing):
    client = _StopsS3(published_release(OLD), failing)
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")
    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)
    assert "latest/manifest.json" not in client.objects
    return client, capsys.readouterr().err


def test_a_publish_stopped_during_the_uploads_can_be_finished_as_it_says(build, monkeypatch, git_tag, capsys):
    client, advice = _interrupted(build, monkeypatch, capsys, failing="upload")
    assert f"releases/{OLD}/" in advice and "delete the RBT.* files" in advice

    # The next run refuses until the operator has done what the advice says.
    with pytest.raises(PublishError, match="no manifest.json"):
        run(build, styles_version="1.4.0", execute=True)
    for key in [key for key in client.objects if key.startswith("latest/") and "/RBT." in key]:
        del client.objects[key]
    run(build, styles_version="1.4.0", execute=True)

    assert json.loads(client.objects["latest/manifest.json"])["version"] == NEW
    assert client.objects[f"releases/{OLD}/3857/RBT.mbtiles"] == f"{OLD} 3857/RBT.mbtiles".encode()
    assert client.objects["latest/3857/TERRAIN.mbtiles"] == f"{OLD} 3857/TERRAIN.mbtiles".encode()


def test_a_publish_stopped_during_the_rotation_can_be_undone_as_it_says(build, monkeypatch, git_tag, capsys):
    client, advice = _interrupted(build, monkeypatch, capsys, failing="copy")
    assert f"copy releases/{OLD}/manifest.json back to latest/manifest.json" in advice

    # Nothing was deleted from latest/ but the manifest, so putting it back
    # and dropping the partial copy is the state before the publish.
    client.objects["latest/manifest.json"] = client.objects[f"releases/{OLD}/manifest.json"]
    for key in [key for key in client.objects if key.startswith(f"releases/{OLD}/")]:
        del client.objects[key]
    assert client.objects == published_release(OLD)
    run(build, styles_version="1.4.0", execute=True)

    assert json.loads(client.objects["latest/manifest.json"])["version"] == NEW


def test_a_publish_whose_last_write_landed_is_not_taken_for_an_unfinished_one(build, monkeypatch, git_tag, capsys):
    # S3 applied the manifest write and the response was lost. latest/ is a
    # complete, live release: advice to clear it would break that release.
    class LosesTheLastAnswer(FakeS3):
        def put_object(self, **kwargs):
            super().put_object(**kwargs)
            raise RuntimeError("connection reset")

    client = LosesTheLastAnswer(published_release(OLD))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")

    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)

    advice = capsys.readouterr().err
    assert f"If latest/manifest.json names {NEW}" in advice and "nothing to do" in advice
    assert advice.index("nothing to do") < advice.index("delete the RBT.* files")
    assert json.loads(client.objects["latest/manifest.json"])["version"] == NEW
    with pytest.raises(PublishError, match="already the release in latest/"):
        run(build, styles_version="1.4.0", execute=True)


def test_a_publish_stopped_before_the_manifest_left_says_latest_is_untouched(build, monkeypatch, git_tag, capsys):
    class CannotDelete(FakeS3):
        def delete_object(self, **kwargs):
            raise RuntimeError("access denied")

    client = CannotDelete(published_release(OLD))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")

    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)

    advice = capsys.readouterr().err
    assert f"If latest/manifest.json still names {OLD}, nothing in latest/ was changed" in advice
    # As it says: dropping the partial copy is the state before the publish.
    for key in [key for key in client.objects if key.startswith(f"releases/{OLD}/")]:
        del client.objects[key]
    assert client.objects == published_release(OLD)


def test_a_first_publish_that_stops_says_to_clear_latest(build, monkeypatch, git_tag, capsys):
    client = _StopsS3({}, failing="upload")
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "caller_identity", lambda: "arn")

    with pytest.raises(RuntimeError):
        run(build, styles_version="1.4.0", execute=True)

    advice = capsys.readouterr().err
    assert "delete the RBT.* files" in advice and "releases/" not in advice


def test_sha256_is_off_unless_asked_for(build, s3, git_tag):
    run(build, styles_version="1.4.0", execute=True)

    files = json.loads(s3.objects["latest/manifest.json"])["projections"]["3857"]["files"]
    assert all("sha256" not in entry for entry in files.values())


def test_sha256_hashes_the_uploaded_files(build, s3, git_tag):
    run(build, styles_version="1.4.0", execute=True, sha256=True)

    files = json.loads(s3.objects["latest/manifest.json"])["projections"]["3857"]["files"]
    assert files["RBT.mbtiles"]["sha256"] == sha256_of(build / "bundled" / "joined.mbtiles")
    assert files["RBT.pmtiles"]["sha256"] == sha256_of(build / "bundled" / "joined.pmtiles")
    assert "sha256" not in files["TERRAIN.mbtiles"]


def test_the_data_version_given_must_be_the_one_built(build, s3, git_tag):
    with pytest.raises(PublishError, match="2026-12-17.0"):
        run(build, styles_version="1.4.0", data_version="2026-12-17.0", execute=True)

    assert s3.mutations == []


# --- --preflight --------------------------------------------------------------------

def test_preflight_checks_the_bucket_before_any_build_exists(tmp_path, s3, git_tag, capsys):
    result = run(tmp_path / "not-built-yet", styles_version="1.4.0", data_version=NEW, preflight=True)

    assert result is None
    assert s3.mutations == []
    assert not (tmp_path / "not-built-yet").exists()
    assert "Preflight passed" in capsys.readouterr().out


def test_preflight_refuses_a_version_that_is_already_published(tmp_path, s3, git_tag):
    with pytest.raises(PublishError, match="already"):
        run(tmp_path, styles_version="1.4.0", data_version=OLD, preflight=True)


def test_preflight_needs_the_styles_version_a_publish_will_need(tmp_path, s3, git_tag):
    with pytest.raises(PublishError, match="styles"):
        run(tmp_path, data_version=NEW, preflight=True)


def test_preflight_fails_when_s3_is_unreachable(tmp_path, monkeypatch, git_tag):
    def no_credentials():
        raise NoCredentialsError()

    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FakeS3())
    monkeypatch.setattr(publish_cli, "caller_identity", no_credentials)

    with pytest.raises(NoCredentialsError):
        run(tmp_path, styles_version="1.4.0", data_version=NEW, preflight=True)


def test_preflight_and_execute_cannot_be_combined(build, s3, git_tag):
    with pytest.raises(PublishError, match="--preflight"):
        run(build, styles_version="1.4.0", preflight=True, execute=True)

    assert s3.mutations == []


# --- versions -----------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [("1.4.0", "1.4.0"), ("v1.4.0", "1.4.0"),
                                             ("2.2.1-15-g468c12f", "2.2.1-15-g468c12f"), ("1.0.0-rc.1", "1.0.0-rc.1")])
def test_a_version_loses_its_leading_v(given, expected):
    assert normalise_version(given, "styles") == expected


@pytest.mark.parametrize("bad", ["", "latest", "1.4", "v", "1.4.0 ", "2026-12-16.0"])
def test_a_version_that_is_not_semver_is_rejected(bad):
    with pytest.raises(PublishError, match="styles"):
        normalise_version(bad, "styles")


def test_the_schema_version_defaults_to_the_checkouts_tag(git_tag):
    assert resolve_schema_version(None) == "2.2.1"


def test_a_given_schema_version_wins_over_git(git_tag):
    assert resolve_schema_version("v3.0.0") == "3.0.0"


def test_a_checkout_past_its_tag_says_how_far(monkeypatch):
    monkeypatch.setattr(publish_cli, "git_describe", lambda directory: "v2.2.1-15-g468c12f")
    assert resolve_schema_version(None) == "2.2.1-15-g468c12f"


def test_without_a_tag_the_schema_version_has_to_be_given(monkeypatch):
    monkeypatch.setattr(publish_cli, "git_describe", lambda directory: None)
    with pytest.raises(PublishError, match="--schema-version"):
        resolve_schema_version(None)


def test_the_tag_is_read_from_the_checkout_this_code_is_in(monkeypatch):
    asked = []
    monkeypatch.setattr(publish_cli, "git_describe", lambda directory: asked.append(directory) or "v2.2.1")

    resolve_schema_version(None)

    assert asked == [Path(publish_cli.__file__).resolve().parent]


@pytest.mark.parametrize("answer, expected", [
    (SimpleNamespace(returncode=0, stdout="v2.2.1\n", stderr=""), "v2.2.1"),
    (SimpleNamespace(returncode=128, stdout="", stderr="fatal: No names found"), None),
    (SimpleNamespace(returncode=0, stdout="\n", stderr=""), None),
], ids=["tagged", "no-tags", "empty"])
def test_git_describe_gives_the_tag_or_nothing(monkeypatch, tmp_path, answer, expected):
    commands = []
    monkeypatch.setattr(publish_cli.subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or answer)

    assert publish_cli.git_describe(tmp_path) == expected
    assert commands == [["git", "-C", str(tmp_path), "describe", "--tags"]]


def test_git_describe_gives_nothing_where_git_is_not_installed(monkeypatch, tmp_path):
    def no_git(cmd, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(publish_cli.subprocess, "run", no_git)

    assert publish_cli.git_describe(tmp_path) is None


# --- finding the styles version -------------------------------------------------------

MANIFEST_URL = f"{DESTINATION}/latest/manifest.json"
# The part of the published RBT-GRAY style.json that names its version.
STYLE = {"version": 8, "metadata": {"version:info": {"schema:version": "2.1.0", "style:version": "2.1.0"}}}


def manifest_with(**fields) -> bytes:
    return json.dumps({"manifestVersion": 1, "version": OLD, **fields}).encode()


def bucket_holding(manifest=None) -> ReleaseBucket:
    """A bucket whose latest/ holds a release with `manifest`, or nothing."""
    objects = published_release(OLD, manifest=manifest) if manifest is not None else {}
    return ReleaseBucket(FakeS3(objects), Destination.parse(DESTINATION))


def never_fetched(url):
    raise AssertionError(f"{url} was fetched")


def unreachable(url):
    raise requests.ConnectionError("tileserver down")


def test_the_styles_version_is_the_one_latest_was_published_with():
    found = find_styles_version(bucket_holding(manifest_with(styles="v2.0.2")), never_fetched)

    assert found == ("2.0.2", MANIFEST_URL)


def test_with_nothing_in_latest_the_styles_version_is_the_published_styles(capsys):
    fetched = []

    def fetch(url):
        fetched.append(url)
        return STYLE

    assert find_styles_version(bucket_holding(), fetch) == ("2.1.0", publish_cli.STYLE_URL)
    assert fetched == [publish_cli.STYLE_URL]
    assert "NoSuchKey" in capsys.readouterr().err


@pytest.mark.parametrize("manifest", [
    manifest_with(),
    manifest_with(styles="latest"),
    manifest_with(styles=2),
    b"not json",
], ids=["no styles", "not semver", "not a string", "not json"])
def test_a_manifest_without_a_usable_styles_version_falls_back_to_the_style(manifest):
    assert find_styles_version(bucket_holding(manifest), lambda url: STYLE) == ("2.1.0", publish_cli.STYLE_URL)


@pytest.mark.parametrize("fetch", [
    lambda url: {"version": 8},
    lambda url: {"metadata": {"version:info": {"style:version": "dev"}}},
    unreachable,
], ids=["no version", "not semver", "unreachable"])
def test_with_neither_source_the_lookup_fails_and_names_both(fetch):
    with pytest.raises(PublishError) as refusal:
        find_styles_version(bucket_holding(), fetch)

    message = str(refusal.value)
    assert MANIFEST_URL in message and publish_cli.STYLE_URL in message
    assert "ABT_STYLES_VERSION" in message


@pytest.mark.parametrize("mode", ["preflight", "execute"])
def test_find_styles_version_does_nothing_else(build, s3, git_tag, mode):
    with pytest.raises(PublishError, match="--find-styles-version"):
        run(build, styles_version="1.4.0", find_styles=True, **{mode: True})

    assert s3.mutations == []


# --- the command --------------------------------------------------------------------

def invoke(*args, env=None):
    return CliRunner().invoke(publish_cli.app, list(args), env=env)


def test_the_command_is_a_dry_run_by_default(build, s3):
    result = invoke("-w", str(build), "--destination", DESTINATION)

    assert result.exit_code == 0, result.output
    assert s3.mutations == []
    assert "DRY RUN" in result.output


def test_the_command_publishes_with_execute(build, s3, git_tag):
    result = invoke("-w", str(build), "--destination", DESTINATION, "--styles-version", "1.4.0", "--execute")

    assert result.exit_code == 0, result.output
    assert json.loads(s3.objects["latest/manifest.json"])["version"] == NEW


def test_the_command_reads_its_settings_from_the_environment(build, s3, git_tag):
    result = invoke("-w", str(build), "--execute", env={
        "ABT_S3_BUCKET_PREFIX": DESTINATION, "ABT_STYLES_VERSION": "v1.5.0",
        "ABT_SCHEMA_VERSION": "3.0.0", "ABT_DATA_VERSION": NEW,
    })

    assert result.exit_code == 0, result.output
    manifest = json.loads(s3.objects["latest/manifest.json"])
    assert (manifest["schema"], manifest["styles"]) == ("3.0.0", "1.5.0")


def test_the_command_prints_only_the_styles_version_on_stdout(tmp_path, monkeypatch):
    client = FakeS3(published_release(OLD, manifest=manifest_with(styles="2.0.2")))
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: client)
    monkeypatch.setattr(publish_cli, "_fetch_json", never_fetched)

    result = invoke("-w", str(tmp_path / "no-build"), "--destination", DESTINATION, "--find-styles-version")

    assert result.exit_code == 0, result.output
    assert result.stdout == "2.0.2\n"
    assert MANIFEST_URL in result.stderr
    assert client.mutations == []
    assert not (tmp_path / "no-build").exists()


def test_the_command_exits_one_when_no_styles_version_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(publish_cli, "make_s3_client", lambda: FakeS3())
    monkeypatch.setattr(publish_cli, "_fetch_json", unreachable)

    result = invoke("-w", str(tmp_path), "--destination", DESTINATION, "--find-styles-version")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "no styles version could be found" in result.stderr


def test_the_command_exits_one_on_a_refusal(tmp_path, s3):
    result = invoke("-w", str(make_build(tmp_path, version=OLD)), "--destination", DESTINATION)

    assert result.exit_code == 1
    assert "already" in result.output


def test_the_command_rejects_a_malformed_data_version(build, s3):
    result = invoke("-w", str(build), "--destination", DESTINATION, "--data-version", "tomorrow")

    assert result.exit_code == 2
    assert s3.mutations == []


def test_the_default_destination_is_the_release_bucket():
    assert publish_cli.DEFAULT_DESTINATION == "s3://releasable-basemap-tiles"


def test_the_command_is_registered_on_the_entry_point():
    spec = importlib.util.spec_from_file_location("abt_tools_entry", ENTRY_POINT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    result = CliRunner().invoke(module.app, ["publish", "--help"])

    assert result.exit_code == 0, result.output
    # Unstyled: under GITHUB_ACTIONS Typer colours its help, and the colouring
    # splits "--flag" into "-" and "-flag", so the flag isn't in the raw text.
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--execute" in help_text and "--preflight" in help_text

