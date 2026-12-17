import typer
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from typing import Annotated, List, Optional, Tuple
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from .bundler import resolve_data_version
from .publish import make_s3_client
from ..schema import DataSchema, ProcessingDirectorySchema
from ..aux_data_model import AuxDataLayer
from ..osm_data_model import OSMProcessingModel, prep_osm
from ..parallel import ParallelExecutor
from ..publish import Destination, PublishError, format_bytes
from ..utils.logger import get_logger
from ..utils.run_reporter import RunReporter, run_stages
from ..download.aux_cache import AuxCache, AuxCacheMiss, SNAPSHOTS_TO_KEEP, read_source, write_source
from ..download.downloader import Downloader, DownloadFile, Extractor
from ..utils.fields import (
    working_dir_field,
    schema_dir_field,
    data_type_field,
    CliDataType,
    num_workers_field,
    osm_key_field,
    aux_cache_field,
    update_aux_cache_field,
    aux_cache_version_field,
    default_num_workers,
)


def utc_stamp(moment: datetime) -> str:
    """A time as S3 metadata and the source records carry it: 2026-12-16T03:00:00Z."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cached_copy_note(record: dict) -> str:
    """What a run says about a download that is a copy from the S3 cache,
    from the record beside it (see AuxDownloadTask._take_from_cache)."""
    fetched = f", fetched from its source {record['fetched_at']}" if record.get("fetched_at") else ""
    return (
        f"taken from the S3 cache: snapshot {record['snapshot']}{fetched} "
        f"(source failed: {record['origin_error']})"
    )


class AuxDownloadTask(BaseModel):
    """One auxiliary source's download, then its extraction if it's zipped,
    then its upload to the S3 cache if the run updates it, as a single task,
    so each source is extracted as soon as its own download finishes. A
    local source has no download step and an unzipped one no extraction
    step.

    With a cache, a source whose own download fails is taken from the
    newest snapshot that holds it, and the task carries on: a planet build
    shouldn't stop because one host is down for the day. The download is
    then recorded as a success with a message saying it is a cached copy.

    Attributes:
        name: The task's name in logs and the run summary: the downloaded
            file's name, or a local source's zip name.
        downloader: Fetches the source, or None for a local source.
        extractor: Unpacks the zip, or None if the source isn't zipped.
        cache: The S3 cache this source is kept in, or None: no cache was
            given, or the source isn't one that is cached (see prep_aux).
        snapshot: The data version whose snapshot the download is uploaded
            to, or None when the run doesn't update the cache.
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    downloader: Optional[Downloader] = None
    extractor: Optional[Extractor] = None
    cache: Optional[AuxCache] = None
    snapshot: Optional[str] = None

    @property
    def download_path(self) -> Path:
        """Where the downloaded file lands."""
        return self.downloader.output_dir / self.downloader.filename

    @property
    def source_url(self) -> str:
        return str(self.downloader.downloader.url)

    @property
    def cached_copy(self) -> Optional[dict]:
        """The record beside the downloaded file if it says the file is a
        copy from the cache, else None. A record whose file has since been
        deleted describes nothing."""
        if self.cache is None or not self.download_path.exists():
            return None
        record = read_source(self.download_path)
        return record if record is not None and record.get("source") == "cache" else None

    def _download(self) -> Optional[str]:
        """Fetches the source, or failing that takes it from the cache, and
        records beside the file which it was. The downloader skips a file
        that is already in place, and that file keeps the record it has: a
        rerun after the source has come back still has last month's copy on
        disk, and still says so.

        Returns:
            What cached_copy_note says if the file is a cached copy.
        """
        if self.cache is None:
            self.downloader.download()
            return None
        path = self.download_path
        in_place = path.exists()
        try:
            self.downloader.download()
        except Exception as origin_error:
            self._take_from_cache(origin_error)
        else:
            if not in_place:
                write_source(path, {
                    "source": "origin",
                    "url": self.source_url,
                    "fetched_at": utc_stamp(datetime.now(timezone.utc)),
                })
        record = self.cached_copy
        return cached_copy_note(record) if record is not None else None

    def _take_from_cache(self, origin_error: Exception) -> None:
        """Replaces a failed download with the newest cached copy. If there
        is none, or the cache can't be reached, the download fails with
        both reasons."""
        path = self.download_path
        try:
            copy = self.cache.fetch(self.name, path)
        except AuxCacheMiss as miss:
            raise RuntimeError(f"{origin_error}; and {miss}") from origin_error
        except Exception as cache_error:
            raise RuntimeError(f"{origin_error}; and the S3 cache could not be read: {cache_error}") from origin_error
        record = {
            "source": "cache",
            "url": self.source_url,
            "snapshot": copy.snapshot,
            "origin_snapshot": copy.origin_snapshot,
            "fetched_at": copy.fetched_at,
            "taken_at": utc_stamp(datetime.now(timezone.utc)),
            "origin_error": str(origin_error),
        }
        write_source(path, record)
        get_logger(
            name=Path(self.name).stem, directory=self.downloader.log_dir, process_stage="download"
        ).warning(f"{self.name} {cached_copy_note(record)}")

    def _upload(self) -> str:
        """Puts the downloaded file in this run's snapshot. A file with no
        record beside it was downloaded before the cache was in use, and
        its own timestamp is the best there is for when. A cached copy goes
        in too, marked with the snapshot its bytes were fetched in, so that
        every snapshot holds every source."""
        path = self.download_path
        record = read_source(path) or {}
        metadata = {
            "source-url": self.source_url,
            "fetched-at": record.get("fetched_at")
            or utc_stamp(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)),
        }
        if record.get("source") == "cache":
            metadata["carried-from"] = record["origin_snapshot"]
        url = self.cache.url(self.snapshot, self.name)
        if self.cache.store(path, self.snapshot, self.name, metadata):
            return f"uploaded to {url} ({format_bytes(path.stat().st_size)})"
        return f"{url} already holds it"

    def run(self, reporter: RunReporter) -> None:
        """Runs the steps, recording them as the download, aux_extraction
        and aux_cache stages -- see run_stages. A step whose predecessor
        failed is recorded as not attempted: the upload comes after the
        extraction because unpacking is the first proof that what the
        source sent is the file and not, say, an error page."""
        steps = []
        if self.downloader is not None:
            steps.append(("download", self._download))
        if self.extractor is not None:
            steps.append(("aux_extraction", self.extractor.extract))
        if self.cache is not None and self.snapshot is not None:
            steps.append(("aux_cache", self._upload))
        run_stages(task=self.name, stages=steps, reporter=reporter)


def init_aux_cache(
    aux_cache: Optional[str],
    update_aux_cache: bool,
    data_version: Optional[str],
) -> Tuple[Optional[AuxCache], Optional[str]]:
    """The cache at `aux_cache`, and the snapshot this run uploads to: the
    data version, by default today's UTC date with .0, or None unless the
    run updates the cache. (None, None) when no cache is given.

    Raises:
        ValueError: If `aux_cache` isn't an s3:// URL, `data_version` isn't a
            data version, or the cache is to be updated and none was given.
    """
    if not aux_cache:
        if update_aux_cache:
            raise ValueError("--update-aux-cache needs --aux-cache: it says where to upload to")
        return None, None
    try:
        destination = Destination.parse(aux_cache)
    except PublishError:
        raise ValueError(f"--aux-cache must look like s3://bucket/prefix (got {aux_cache!r})")
    # The client is made when S3 is first needed, not here, so a run that
    # uploads nothing needs no AWS credentials. A signed client, unlike the
    # anonymous one the Overture download uses: the release bucket is
    # Requester Pays and answers an unsigned request with 403.
    cache = AuxCache(destination, lambda: make_s3_client())
    return cache, resolve_data_version(data_version) if update_aux_cache else None


def report_cached_copies(tasks: List[AuxDownloadTask]) -> None:
    """Prints which downloads are copies from the S3 cache, if any are. The
    build carries on with them, so this is where it is said out loud that
    part of it is not this month's data."""
    copies = [(task.name, task.cached_copy) for task in tasks if task.downloader is not None]
    copies = [(name, record) for name, record in copies if record is not None]
    if not copies:
        return
    one = len(copies) == 1
    print(
        f"--- WARNING: {len(copies)} aux source{' is a cached copy' if one else 's are cached copies'}, "
        f"because {'its' if one else 'their'} own host failed ---"
    )
    for name, record in copies:
        print(f"  {name}: {cached_copy_note(record)}")


def report_aux_cache(cache: AuxCache, snapshot: str) -> None:
    """Prints what the run added to its snapshot, and the snapshots old
    enough that someone may want to delete them. Nothing here deletes any."""
    uploaded = cache.uploaded
    print(
        f"--- Aux cache: uploaded {len(uploaded)} file{'' if len(uploaded) == 1 else 's'} "
        f"({format_bytes(sum(uploaded.values()))}) to {cache.url(snapshot)} ---"
    )
    try:
        surplus = cache.surplus()
    except Exception:
        # The bucket couldn't be listed, so no upload got through either,
        # and each of them has said why.
        return
    if surplus:
        print(
            f"Snapshots older than the newest {SNAPSHOTS_TO_KEEP} are kept until someone "
            f"deletes them by hand: {', '.join(surplus)}"
        )


def prep_aux(
    data_schema: DataSchema,
    processing_directory: ProcessingDirectorySchema,
    cache: Optional[AuxCache] = None,
    snapshot: Optional[str] = None,
) -> List[AuxDownloadTask]:
    """Prepares the auxiliary data sources for downloading.

    Reads every import/aux_data/*.json config and builds one AuxDownloadTask
    per source that has anything to fetch or unpack: every remote source,
    plus local ones that are zipped.

    A source is kept in the cache when it is one file fetched from a URL and
    its config doesn't say `"cache": false`. A local source is in the schema
    already.

    Args:
        data_schema: The data schema configuration containing paths to auxiliary data files.
        processing_directory: The schema for processing directories where auxiliary
                              data will be downloaded.
        cache: The S3 cache, or None to run without one.
        snapshot: The snapshot of `cache` to upload the downloads to, or
            None to upload nothing.

    Returns:
        The tasks, in config order.
    """
    tasks = []
    for layer in map(AuxDataLayer.from_file, data_schema.aux_files):
        if layer.is_local and not layer.zipped:
            continue
        downloader = None if layer.is_local else layer.init_download(
            output_directory=processing_directory.aux_download_dir,
            log_dir=processing_directory.download_log_dir
        )
        extractor = layer.init_extraction(processing_directory.aux_download_dir)
        name = downloader.name if downloader is not None else extractor.name
        cached = downloader is not None and layer.cache and isinstance(downloader.downloader, DownloadFile)
        tasks.append(AuxDownloadTask(
            name=name, downloader=downloader, extractor=extractor,
            cache=cache if cached else None, snapshot=snapshot if cached else None,
        ))
    return tasks


def download_osm(osm_processing: OSMProcessingModel, reporter: RunReporter) -> None:
    """Downloads the OSM extract, recording the outcome in the download
    stage. A failure is recorded and printed, not raised, so the aux
    downloads running alongside it carry on."""
    print("--- Downloading OSM data ---")
    try:
        run_stages(
            task=osm_processing.osm_data.filename,
            stages=[("download", lambda: osm_processing.init_download().download())],
            reporter=reporter,
        )
        print("--- OSM download complete ---")
    except Exception as e:
        print(f"--- OSM download failed: {e} ---")

def init_downloader(
    working_dir: Path,
    schema_dir: Path,
    data_type: CliDataType,
    num_workers: int,
    osm_key: str,
    aux_cache: Optional[str] = None,
    update_aux_cache: bool = False,
    data_version: Optional[str] = None,
):
    """Initializes and runs the data download process.

    Orchestrates the download of OpenStreetMap (OSM) data, auxiliary data, or both,
    based on the specified data_type. The OSM extract downloads on a thread
    of its own, so with ALL it downloads alongside the auxiliary sources,
    which run num_workers at a time, each extracted as soon as it's
    downloaded.

    Args:
        working_dir: The root directory for all data processing and storage.
        schema_dir: The directory containing the data schema definitions.
        data_type: The type of data to download (OSM, AUX, or ALL).
        num_workers: The number of parallel workers for downloading auxiliary data.
        aux_cache: Where the S3 cache of the aux downloads is, as
            s3://bucket/prefix, or None to run without one.
        update_aux_cache: Upload each aux download to the cache once it has
            downloaded and extracted. The only thing here that writes to S3.
        data_version: The snapshot to upload to, as YYYY-MM-DD.N. Defaults
            to today's UTC date with .0.

    Raises:
        ValueError: If an unsupported data_type is provided, or the cache
            settings don't make sense (see init_aux_cache).
    """
    if data_type not in [CliDataType.OSM, CliDataType.AUX, CliDataType.ALL]:
        raise ValueError(f"Invalid data_type specified: {data_type}")
    cache, snapshot = init_aux_cache(aux_cache, update_aux_cache, data_version)

    data_schema = DataSchema(base_schema_dir=schema_dir)
    processing_directory = ProcessingDirectorySchema.init_working_directories(working_dir=working_dir)
    reporter = RunReporter(run_id=processing_directory.run_id, command="abt download")

    osm_processing = None
    if data_type in [CliDataType.OSM, CliDataType.ALL]:
        print("--- Preparing OSM data ---")
        osm_processing = prep_osm(
            data_schema=data_schema,
            processing_directory=processing_directory,
            osm_index=osm_key
        )
    aux_tasks = []
    if data_type in [CliDataType.AUX, CliDataType.ALL]:
        print("--- Preparing auxiliary data ---")
        aux_tasks = prep_aux(
            data_schema=data_schema,
            processing_directory=processing_directory,
            cache=cache,
            snapshot=snapshot,
        )

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="osm_download") as osm_thread:
        osm_download = None
        if osm_processing is not None:
            osm_download = osm_thread.submit(download_osm, osm_processing, reporter)
        if data_type in [CliDataType.AUX, CliDataType.ALL]:
            print("--- Downloading and extracting auxiliary data ---")
            ParallelExecutor(
                log_dir=processing_directory.download_log_dir,
                max_workers=num_workers,
                instance='download'
            ).run(objects=aux_tasks, action=partial(AuxDownloadTask.run, reporter=reporter))
            print("--- Auxiliary data download complete ---")
            report_cached_copies(aux_tasks)
            if cache is not None and snapshot is not None:
                report_aux_cache(cache, snapshot)
    if osm_download is not None:
        osm_download.result()

    reporter.write_summary(processing_directory.summary_file)
    print(f"Run summary: {processing_directory.summary_file}")
    return reporter

app = typer.Typer()

@app.command("download")
def cli_download(
    working_dir: Annotated[Path, working_dir_field],
    schema_dir: Annotated[Path, schema_dir_field],
    data_type: Annotated[CliDataType, data_type_field],
    num_workers: Annotated[int, num_workers_field] = default_num_workers(divisor=4),
    osm_key: Annotated[str, osm_key_field]="planet",
    aux_cache: Annotated[Optional[str], aux_cache_field] = None,
    update_aux_cache: Annotated[bool, update_aux_cache_field] = False,
    data_version: Annotated[Optional[str], aux_cache_version_field] = None,
):
    """Download the OSM extract and/or the auxiliary data sources.

    Files land in <working-dir>/osm and <working-dir>/aux_downloads, and
    finished files from an earlier run are skipped. Each zipped aux source
    is extracted as soon as it downloads.

    With --aux-cache, an aux source whose own download fails is taken from
    the newest snapshot of it in S3, and the run ends by naming every file
    that is such a copy. With --update-aux-cache as well, each aux download
    is uploaded to this run's snapshot. Nothing is written to S3 without
    --update-aux-cache.
    \f
    Args:
        working_dir: The root directory for all processing tasks.
        schema_dir: The directory where schema definitions are located.
        data_type: The type of data to download (OSM, AUX, or ALL).
        num_workers: The number of concurrent aux downloads.
        osm_key: 'planet' or a Geofabrik extract id.
        aux_cache: Where the S3 cache of the aux downloads is.
        update_aux_cache: Upload the aux downloads to the cache.
        data_version: The snapshot to upload to, as YYYY-MM-DD.N.
    """
    try:
        reporter = init_downloader(
            working_dir=working_dir,
            schema_dir=schema_dir,
            data_type=data_type,
            num_workers=num_workers,
            osm_key=osm_key,
            aux_cache=aux_cache,
            update_aux_cache=update_aux_cache,
            data_version=data_version,
        )
    except Exception as e:
        typer.echo(f"Error during download process: {e}. Check logs for details.", err=True)
        raise typer.Exit(code=1)
    if reporter.overall_status != "SUCCESS":
        typer.echo(f"Download finished with status {reporter.overall_status}. See summary for details.", err=True)
        raise typer.Exit(code=1)

if __name__ == "__main__":
    app()
