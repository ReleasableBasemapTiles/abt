import json
import re
import subprocess
import sys
import time
import typer
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Callable, Dict, List, Optional, Tuple
from pathlib import Path

import boto3
import requests
from botocore.exceptions import BotoCoreError, ClientError

from .bundler import resolve_data_version
from ..download.downloader import get_retry_session
from ..publish import (
    Destination,
    LocalFile,
    Plan,
    PublishError,
    ReleaseBucket,
    build_plan,
    check_local_files,
    check_remote_state,
    collect_local_files,
    describe_plan,
    execute_plan,
    format_bytes,
    read_remote_state,
    sha256_of,
    LATEST,
    MANIFEST_NAME,
    RELEASES,
)
from ..schema import ProcessingDirectorySchema
from ..utils.run_reporter import RunReporter
from ..utils.fields import (
    publish_working_dir_field,
    publish_destination_field,
    publish_styles_version_field,
    publish_schema_version_field,
    publish_data_version_field,
    publish_sha256_field,
    publish_preflight_field,
    publish_execute_field,
    publish_find_styles_version_field,
)

DEFAULT_DESTINATION = "s3://releasable-basemap-tiles"

# The published style whose own metadata names the styles release it is.
# Asked for a styles version only when latest/manifest.json has none, as on
# the first publish to a bucket.
STYLE_URL = "https://tileserver.releasablebasemaptiles.io/styles/RBT-GRAY/style.json"

# MAJOR.MINOR.PATCH with an optional pre-release or build part. Loose about
# that part on purpose: `git describe` between tags gives 2.2.1-15-g468c12f.
_SEMVER = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?", re.ASCII)


def normalise_version(value: str, what: str) -> str:
    """Returns a schema or styles version without the leading `v` a git tag
    has, so the manifest carries 2.2.1 whether it came from a tag or a flag.
    Raises PublishError if what is left isn't a semver version."""
    version = value[1:] if value.startswith("v") else value
    if not _SEMVER.fullmatch(version):
        raise PublishError(f"the {what} version must be a semver version like 1.4.0 (got {value!r})")
    return version


def git_describe(directory: Path) -> Optional[str]:
    """`git describe --tags` for the checkout holding `directory`: the tag
    it is on, or tag-N-gSHA when it is N commits past one. None where there
    is no git, no checkout or no tag."""
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "describe", "--tags"],
            capture_output=True, text=True,
        )
    except OSError:
        return None
    described = result.stdout.strip()
    return described if result.returncode == 0 and described else None


def resolve_schema_version(schema_version: Optional[str]) -> str:
    """The schema version for the manifest: the one given, else this
    checkout's git tag. Raises PublishError when neither is available."""
    if schema_version is not None:
        return normalise_version(schema_version, "schema")
    described = git_describe(Path(__file__).resolve().parent)
    if described is None:
        raise PublishError(
            "the schema version could not be read from git (no checkout, or no tag): "
            "pass --schema-version or set ABT_SCHEMA_VERSION"
        )
    return normalise_version(described, "schema")


def _require_styles_version(styles_version: Optional[str]) -> str:
    if styles_version is None:
        raise PublishError("a styles version is required to publish: pass --styles-version or set ABT_STYLES_VERSION")
    return normalise_version(styles_version, "styles")


def _fetch_json(url: str) -> Any:
    with get_retry_session().get(url) as response:
        response.raise_for_status()
        return response.json()


def _styles_field(document: Any, path: Tuple[str, ...]) -> str:
    """The string at `path` in a parsed JSON document, as a styles version.
    Raises ValueError naming the path when it isn't there, or PublishError
    when it isn't semver."""
    value = document
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"it has no {'.'.join(path)}")
        value = value[key]
    if not isinstance(value, str):
        raise ValueError(f"its {'.'.join(path)} is {value!r}, not a string")
    return normalise_version(value, "styles")


def find_styles_version(
    bucket: ReleaseBucket,
    fetch_style: Optional[Callable[[str], Any]] = None,
) -> Tuple[str, str]:
    """The styles version to publish with when none is given, and where it
    came from. First the one latest/manifest.json records, so a release goes
    with the same styles as the one it replaces. Else, as on the first
    publish to a bucket, the version the published RBT-GRAY style gives
    itself. Read-only.

    Args:
        bucket: The destination's release bucket.
        fetch_style: Returns the parsed JSON at a URL. Defaults to an HTTP
            GET with retries.

    Raises:
        PublishError: If neither source has one, with why for each.
    """
    manifest_url = bucket.destination.url(LATEST + MANIFEST_NAME)
    reasons = []
    try:
        manifest = json.loads(bucket.read(LATEST + MANIFEST_NAME))
        return _styles_field(manifest, ("styles",)), manifest_url
    except (BotoCoreError, ClientError, ValueError, PublishError) as e:
        # Missing (the first publish), unreadable or unusable: the style is
        # still worth asking. A bucket the credentials can't read fails the
        # preflight that follows anyway.
        reasons.append(f"{manifest_url}: {e}")
        print(f"[styles] nothing usable in {manifest_url} ({e}); asking {STYLE_URL}", file=sys.stderr)
    try:
        style = (fetch_style or _fetch_json)(STYLE_URL)
        return _styles_field(style, ("metadata", "version:info", "style:version")), STYLE_URL
    except (requests.RequestException, ValueError, PublishError) as e:
        reasons.append(f"{STYLE_URL}: {e}")
    raise PublishError(
        "no styles version could be found (" + "; ".join(reasons) + "): "
        "pass --styles-version or set ABT_STYLES_VERSION"
    )


def make_s3_client():
    """An S3 client on the default credential chain (environment, profile,
    instance role). No session token is asked for: long-lived keys work."""
    return boto3.client("s3")


def caller_identity() -> str:
    """The ARN the AWS credentials in use belong to."""
    return boto3.client("sts").get_caller_identity()["Arn"]


def _hash_files(files: List[LocalFile]) -> Dict[str, str]:
    # One thread per file: hashlib releases the GIL while it hashes, and the
    # files are on local disk.
    with ThreadPoolExecutor(max_workers=len(files)) as pool:
        return dict(zip((f.relative for f in files), pool.map(lambda f: sha256_of(f.path), files)))


def interrupted_help(plan: Plan, destination: Destination) -> str:
    """What to tell the operator when a publish stops part-way. Nothing is
    retried or undone here, and the next run refuses a latest/ it can't
    account for, so they need to know which state the bucket is in.

    The manifest is the thing to look at first. A failure does not mean it
    is gone: the request that failed may have been the one moving it out,
    which leaves the old one, or the one writing the new one, which S3 can
    have applied before the error. Deleting files from latest/ on the
    assumption that it has no manifest would then break a live release.
    """
    manifest = f"{LATEST}manifest.json"
    lines = [
        f"The publish of {plan.version} stopped part-way. Nothing is retried or undone automatically. "
        f"Look at {destination.url(LATEST)} before changing anything:",
        f"  If {manifest} names {plan.version}, the publish finished and only its confirmation was lost: "
        "there is nothing to do.",
    ]
    if plan.previous_version is None:
        lines.append(
            f"  If {LATEST} has no manifest.json: delete the RBT.* files it left in {LATEST} (leave TERRAIN.*) "
            "and run publish --execute again."
        )
    else:
        outgoing = f"{RELEASES}{plan.previous_version}/"
        lines += [
            f"  If {manifest} still names {plan.previous_version}, nothing in {LATEST} was changed: delete "
            f"{outgoing}, which holds a partial copy, and run publish --execute again.",
            f"  If {LATEST} has no manifest.json and {outgoing} holds every file of {plan.previous_version} "
            f"(it was copied in full before anything was deleted from {LATEST}): delete the RBT.* files left "
            f"in {LATEST} (leave TERRAIN.*) and run publish --execute again.",
            f"  If {LATEST} has no manifest.json and {outgoing} is incomplete, {LATEST} still holds all of "
            f"{plan.previous_version}: copy {outgoing}manifest.json back to {manifest}, delete {outgoing}, "
            "and run publish --execute again.",
        ]
    return "\n".join(lines)


def init_publish(
    working_dir: Path,
    destination: str = DEFAULT_DESTINATION,
    styles_version: Optional[str] = None,
    schema_version: Optional[str] = None,
    data_version: Optional[str] = None,
    sha256: bool = False,
    preflight: bool = False,
    execute: bool = False,
    find_styles: bool = False,
) -> Optional[RunReporter]:
    """Publishes a finished build to the release layout in S3, or says what
    publishing it would do.

    Args:
        working_dir: The 3857 build's working directory; the other
            projections are read from <working_dir>-<srs>.
        destination: Root of the release layout, s3://bucket[/prefix].
        styles_version: Semver styles version for the manifest. Required
            with `execute` and `preflight`.
        schema_version: Semver schema version for the manifest. Defaults to
            this checkout's git tag.
        data_version: The release's data version. Defaults to the one the
            bundles carry, and must equal it when given.
        sha256: Record a SHA-256 for each uploaded file in the manifest.
        preflight: Only check the bucket, without reading the build.
        execute: Write to the bucket. Without it, nothing is written.
        find_styles: Only print the styles version to publish with (see
            find_styles_version) to stdout, for init.sh to read.

    Returns:
        The run's reporter, or None for a preflight or find_styles (which
        read no build and so have no working directory to write a summary
        into).

    Raises:
        PublishError: If a check on the build or the bucket fails.
    """
    if preflight and execute:
        raise PublishError("--preflight and --execute can't be combined: a preflight never writes")
    if find_styles and (preflight or execute):
        raise PublishError("--find-styles-version can't be combined with --preflight or --execute: it only prints a version")
    target = Destination.parse(destination)

    if find_styles:
        version, source = find_styles_version(ReleaseBucket(make_s3_client(), target))
        print(f"[styles] {version}, from {source}", file=sys.stderr)
        # stdout carries the version alone: init.sh reads it from there.
        print(version)
        return None

    if preflight:
        # Everything a publish at the end of the build would refuse on, that
        # can be known before the build exists.
        version = resolve_data_version(data_version)
        _require_styles_version(styles_version)
        resolve_schema_version(schema_version)
        print(f"--- AWS identity: {caller_identity()} ---")
        state = read_remote_state(ReleaseBucket(make_s3_client(), target))
        previous = check_remote_state(state, version)
        print(f"--- Preflight passed: {target.url()} can take {version} "
              f"(latest/ holds {previous or 'no release'}) ---")
        return None

    # Before the working directories are created, so a mistyped
    # --working-dir fails here instead of leaving an empty tree behind.
    files = collect_local_files(working_dir)
    version = check_local_files(files, data_version)
    processing_directory = ProcessingDirectorySchema.init_working_directories(working_dir=working_dir)
    reporter = RunReporter(run_id=processing_directory.run_id, command="abt publish")
    stage = "publish" if execute else "plan"
    # From here to the record: reading the bucket, hashing and the uploads.
    started = time.monotonic()

    def record(status: str, error: Optional[str] = None) -> None:
        reporter.record(stage=stage, task=version, status=status, error=error, duration_s=time.monotonic() - started)

    try:
        styles = schema = None
        if execute:
            styles = _require_styles_version(styles_version)
            schema = resolve_schema_version(schema_version)
        elif styles_version is not None:
            normalise_version(styles_version, "styles")

        bucket = ReleaseBucket(make_s3_client(), target)
        try:
            print(f"--- AWS identity: {caller_identity()} ---")
            state = read_remote_state(bucket)
        except (BotoCoreError, ClientError) as e:
            if execute:
                raise
            # A dry run is still worth having on a host with no credentials
            # (init.sh ends with one): it has checked the build, and says
            # plainly that it could not check the bucket.
            print(f"--- Release {version} -> {target.url()} ---")
            for file in files:
                print(f"  {file.path} -> {LATEST}{file.relative} ({format_bytes(file.size)})")
            print(f"WARNING: {target.url()} could not be read ({e}), so this plan leaves out what is there now "
                  "and what would move to releases/. The build itself passed its checks.")
            print("--- DRY RUN: nothing was written. Re-run with --execute to publish. ---")
            record("SUCCESS")
            return reporter

        check_remote_state(state, version)
        plan = build_plan(state, files, version)
        for line in describe_plan(plan, target):
            print(line)
        if not execute:
            print("--- DRY RUN: nothing was written. Re-run with --execute to publish. ---")
            record("SUCCESS")
            return reporter

        # Hashed before the first write: a read error here costs nothing,
        # and after it would leave latest/ half published.
        hashes = _hash_files(files) if sha256 else {}
        print(f"--- Publishing {version} ---")
        try:
            execute_plan(bucket, plan, state, schema_version=schema, styles_version=styles, hashes=hashes)
        except BaseException:
            print(interrupted_help(plan, target), file=sys.stderr)
            raise
        record("SUCCESS")
        print(f"--- Published {version} to {target.url(LATEST)} ---")
    except Exception as e:
        record("FAILED", error=str(e))
        raise
    finally:
        reporter.write_summary(processing_directory.summary_file)
        print(f"Run summary: {processing_directory.summary_file}")

    return reporter


app = typer.Typer()

@app.command("publish")
def cli_publish(
    working_dir: Annotated[Path, publish_working_dir_field],
    destination: Annotated[str, publish_destination_field] = DEFAULT_DESTINATION,
    styles_version: Annotated[Optional[str], publish_styles_version_field] = None,
    schema_version: Annotated[Optional[str], publish_schema_version_field] = None,
    data_version: Annotated[Optional[str], publish_data_version_field] = None,
    sha256: Annotated[bool, publish_sha256_field] = False,
    preflight: Annotated[bool, publish_preflight_field] = False,
    execute: Annotated[bool, publish_execute_field] = False,
    find_styles: Annotated[bool, publish_find_styles_version_field] = False,
):
    """Publish a finished build to the release layout in S3. A dry run unless --execute is given.

    Moves the release in latest/ to releases/<its version>/, uploads the
    three projections' bundles (and the 3857 and 4087 PMTiles archives) to
    latest/, and writes latest/manifest.json last. TERRAIN files are carried
    forward, not uploaded. The bucket is Requester Pays.
    \f
    Args:
        working_dir: The 3857 build's working directory.
        destination: Root of the release layout, s3://bucket[/prefix].
        styles_version: Semver styles version for the manifest.
        schema_version: Semver schema version for the manifest. Defaults to
            this checkout's git tag.
        data_version: The release's data version, as YYYY-MM-DD.N.
        sha256: Record a SHA-256 for each uploaded file.
        preflight: Only check the bucket, without reading the build.
        execute: Write to the bucket.
        find_styles: Only print the styles version a publish would use.
    """
    try:
        reporter = init_publish(
            working_dir=working_dir,
            destination=destination,
            styles_version=styles_version,
            schema_version=schema_version,
            data_version=data_version,
            sha256=sha256,
            preflight=preflight,
            execute=execute,
            find_styles=find_styles,
        )
    except Exception as e:
        typer.echo(f"Error during publish process: {e}", err=True)
        raise typer.Exit(code=1)
    if reporter is not None and reporter.overall_status != "SUCCESS":
        typer.echo(f"Publish finished with status {reporter.overall_status}. See summary for details.", err=True)
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
