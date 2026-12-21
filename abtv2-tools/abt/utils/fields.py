"""
fields.py

This module centralizes the definition of command-line interface (CLI)
enums and `typer.Option` fields used across the Army Basemap Tiles (ABT) CLI.
It ensures consistent argument definitions, help text, and type annotations
for various commands related to data processing.
"""

from datetime import datetime
from typing import Optional
from enum import Enum
import os
import re
import typer


def default_num_workers(divisor: int = 3, floor: int = 4) -> int:
    """Computes a parallelism default scaled to the host's core count.

    Returns `floor` on small hosts -- matching this tool's historical fixed
    default of 4, tuned for the 8 vCPU tier documented in the READMEs -- and
    scales up on larger hosts, so a big single-host server doesn't need an
    explicit -n/--num-workers just to make use of its cores. `divisor` lets
    each call site leave more headroom for tasks that already spawn their
    own multi-threaded subprocess per worker (e.g. tippecanoe in `export`).
    Always overridable via -n/--num-workers.
    """
    cpu_count = os.cpu_count() or floor
    return max(floor, cpu_count // divisor)


class CliDataType(str, Enum):
    """Enumeration for specifying the type of data to process in CLI commands."""
    OSM = 'osm'
    AUX = 'aux'
    ALL = 'all'


# --- Field Aliases ---
# These define the short and long form command-line flags for each option.
working_dir_aliases = ['-w', '--working-dir']
schema_dir_aliases = ['-s', '--schema-dir']
pg_config_aliases = ['-p', '--pg-config']
max_zoom_aliases = ['-z', '--max-zoom']
additional_mbtiles_aliases = ['-q', '--additional-mbtiles']
num_workers_aliases = ['-n', '--num-workers']
carto_concurrency_aliases = ['-n', '--carto-concurrency']
data_type_aliases = ['-d', '--data-type']
osm_key_aliases = ['-k', '--osm-key']
force_aliases = ['-f', '--force']
clip_aux_aliases = ['-c', '--clip-aux']

### Debug Options
single_aux_file_aliases = ['-a', '--aux-file']

projection_override_aliases = ['--projection-override']
output_name_aliases = ['-o', '--output-name']
join_tool_aliases = ['--join-tool']
data_version_aliases = ['--data-version']
vundler_input_aliases = ['-i', '--input-path']
vundler_output_dir_aliases = ['-o', '--output-dir']
pmtiles_input_aliases = ['-i', '--input-path']
pmtiles_output_aliases = ['-o', '--output-path']
trim_input_aliases = ['-i', '--input-path']
trim_output_aliases = ['-o', '--output-path']

# --- Field Options ---
# These define the actual Typer options with their help text and default values.

working_dir_field = typer.Option(
    ...,  # Indicates this option is required
    *working_dir_aliases,
    help="Specifies the path to the directory for downloading, extracting, and building datasets. If the directory does not exist, it will be created automatically."
)

schema_dir_field = typer.Option(
    ...,
    *schema_dir_aliases,
    help="The schema directory -- in practice your rbt-schema checkout. It must contain "
         "import/osm/, import/aux_data/, carto_sql/ and export/ (see the Schema "
         "Reference in the docs).",
)

pg_config_field = typer.Option(
    ..., # Default value 'env'
    *pg_config_aliases,
    help='Defines the PostgreSQL/PostGIS connection. You can either use "env" to connect using environment variables (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE) or provide a connection string in the format: "<host>,<port>,<username>,<password>,<database_name>"',
)

max_zoom_field = typer.Option(
    ..., # Default value 13
    *max_zoom_aliases,
    help="Highest zoom level to produce. export caps each layer's own maximum zoom "
         "(from its export/*.json) at this level; vundler converts every level up to it.",
)

optional_max_zoom_field = typer.Option(
    ..., # Default value None (no cap); see cli_bundler
    *max_zoom_aliases,
    help="Cap the bundled output at this zoom level. Omit for no cap (full resolution).",
)

additional_mbtiles_field = typer.Option(
    ..., # Default value [], making it optional
    *additional_mbtiles_aliases,
    # Named here because Typer's own label for a repeatable option changed:
    # 0.27 showed <path> and 0.29 shows <list[Path]>. docs/reference/cli.md is
    # generated from the help, and the Docs workflow fails a pull request whose
    # committed page differs, so the label must not depend on the Typer installed.
    metavar="<path>",
    help="(Optional, repeatable) Path to an externally-produced mbtiles file to fold into "
         "the bundle -- e.g. contours. Pass multiple times to include more than one.",
)

num_workers_field = typer.Option(
    ..., # Default computed per-command by default_num_workers(); see each command
    *num_workers_aliases,
    help="Number of parallel workers: aux downloads (download), aux imports (import), "
         "layers (export) or conversion threads (vundler). Defaults to a value scaled "
         "to this host's CPU count (minimum 4); pass explicitly to override.",
)

carto_concurrency_field = typer.Option(
    ..., # Default computed by default_num_workers(); see cli_carto_runner
    *carto_concurrency_aliases,
    help="Number of independent carto_sql script groups to run concurrently "
         "against Postgres -- see rbt-schema/carto_sql/execution_plan.yml "
         "for how scripts are grouped. Defaults to a value scaled to this "
         "host's CPU count (1, i.e. fully sequential, on the documented "
         "8 vCPU tier). Falls back to today's fully sequential, one-script-"
         "at-a-time behavior if execution_plan.yml is absent from "
         "--schema-dir, or if this is set to 1.",
)

data_type_field = typer.Option(
    ..., # Required, as there's no default given CliDataType
    *data_type_aliases,
    help=(
        "Which data to download or import. 'osm': the --osm-key extract, one "
        "file, imported with imposm. 'aux': the import/aux_data/*.json sources, "
        "--num-workers at a time, imported with ogr2ogr. 'all': both, the OSM "
        "extract alongside the aux sources."
    ),
)

osm_key_field = typer.Option(
    ...,
    *osm_key_aliases,
    help="Which OSM data to use: 'planet' for the full planet, or a Geofabrik "
         "extract id such as 'norway' (the ids in "
         "download.geofabrik.de/index-v1.json).",
)

force_field = typer.Option(
    ...,
    *force_aliases,
    help="Re-import OSM data even if the schema is already populated. Without this, "
         "import aborts rather than silently overwriting an existing OSM import "
         "(a full re-import can take 24+ hours).",
)

clip_aux_field = typer.Option(
    ...,
    *clip_aux_aliases,
    help="Clip auxiliary (global) data imports to the bounding box of the "
         "--osm-key GeoFabrik extract, for fast test builds. Ignored when "
         "--osm-key is 'planet' or omitted.",
)


single_aux_file_field = typer.Option(
    ...,
    *single_aux_file_aliases,
    help="Base name of one import/aux_data/*.json config to import, without the "
         "directory or .json -- e.g. 'dos_lsib' for import/aux_data/dos_lsib.json.",
)


def validate_projection_override(value: Optional[str]) -> Optional[str]:
    """Ensures --projection-override is either unset or a strict 'EPSG:<code>' string."""
    if value is None:
        return None
    if not re.fullmatch(r"EPSG:\d+", value):
        raise typer.BadParameter('Must be in the form "EPSG:<code>", e.g. "EPSG:3395"')
    return value


projection_override_field = typer.Option(
    ...,
    *projection_override_aliases,
    callback=validate_projection_override,
    help=(
        "ADVANCED / NON-STANDARD: Overrides the CRS tippecanoe assumes for exported "
        "geometry (default: WGS84 -> Web Mercator). Data is reprojected to the given "
        "EPSG code in PostGIS, then tippecanoe is told (falsely) that it is already "
        "receiving EPSG:3857 data, skipping its normal reprojection. This is an "
        "undocumented tippecanoe compatibility trick -- see "
        "github.com/mapbox/tippecanoe/issues/422. NOTE: this only makes sense for a "
        "target projection that uses meters as its unit (like EPSG:3857 itself) -- "
        "e.g. EPSG:3395, 5041, 5042. This is NOT enforced/validated; passing a "
        "degrees-based or otherwise incompatible EPSG code will silently produce "
        "garbled tiles. Output tiles will NOT conform to the MBTiles 1.3 spec; "
        "'crs' (and, for bundled output, 'btp_schema_version'/'changelog_url') "
        "metadata rows are added per the BTIS convention so downstream tools can "
        "still detect this. Must be given as \"EPSG:<code>\", e.g. \"EPSG:3395\"."
    ),
)

output_name_field = typer.Option(
    ...,
    *output_name_aliases,
    help="Filename for the bundled output. Defaults to joined.mbtiles.",
)

# The choices come from the parameter's type (bundler_model.JoinTool), so
# they aren't repeated here.
join_tool_field = typer.Option(
    ...,
    *join_tool_aliases,
    help=(
        "Program that joins the layers. tile-join is tippecanoe's. tilejoin-rs runs "
        "abt-tilejoin, which is experimental: it joins each tile's layers without decoding "
        "them, and stops if two inputs bring a layer of the same name."
    ),
)

DATA_VERSION_FORMAT = "YYYY-MM-DD.N"
_DATA_VERSION_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.\d+", re.ASCII)


def check_data_version(value: str) -> str:
    """Returns `value` if it is a data version -- a date, a dot and a build
    counter, like 2026-10-08.0 -- and raises ValueError saying what is wrong
    with it otherwise. The date has to be a real one."""
    match = _DATA_VERSION_RE.fullmatch(value)
    if match is None:
        raise ValueError(f"data version must look like {DATA_VERSION_FORMAT}, e.g. 2026-10-08.0 (got {value!r})")
    try:
        datetime.strptime(match.group(1), "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"data version {value!r} does not start with a real date")
    return value


def validate_data_version(value: Optional[str]) -> Optional[str]:
    """Ensures --data-version is either unset or a data version (see check_data_version)."""
    if value is None:
        return None
    try:
        return check_data_version(value)
    except ValueError as e:
        raise typer.BadParameter(str(e))


data_version_field = typer.Option(
    ...,
    *data_version_aliases,
    envvar="ABT_DATA_VERSION",
    callback=validate_data_version,
    help="Version stamped on the bundle, as YYYY-MM-DD.N: the build date (UTC) and a "
         "counter for rebuilds on the same day, e.g. 2026-10-08.1. Defaults to the UTC "
         "date the bundler starts on, with .0, so pass it only to name a same-day "
         "rebuild. The flag wins over the ABT_DATA_VERSION environment variable.",
)

vundler_input_field = typer.Option(
    ...,
    *vundler_input_aliases,
    help="Path to the source .mbtiles file. Defaults to <working-dir>/bundled/joined.mbtiles.",
)

vundler_output_dir_field = typer.Option(
    ...,
    *vundler_output_dir_aliases,
    help="Output package directory. Defaults to <working-dir>/bundled/vundled/p12.",
)


pmtiles_input_field = typer.Option(
    ...,
    *pmtiles_input_aliases,
    help="Path to the source .mbtiles file. Defaults to <working-dir>/bundled/joined.mbtiles.",
)

pmtiles_output_field = typer.Option(
    ...,
    *pmtiles_output_aliases,
    help="Path of the PMTiles archive to write. Its directory is also pmtiles' --tmpdir. "
         "Defaults to the input's name with a .pmtiles extension, in <working-dir>/bundled.",
)

trim_input_field = typer.Option(
    ...,
    *trim_input_aliases,
    help="Path to the source .mbtiles file. Defaults to <working-dir>/bundled/joined.mbtiles.",
)

trim_output_field = typer.Option(
    ...,
    *trim_output_aliases,
    help="Path of the cut .mbtiles file to write. Its directory is created if it isn't there.",
)

trim_max_zoom_field = typer.Option(
    ...,
    *max_zoom_aliases,
    help="Keep the tiles at this zoom level and below.",
)

aux_cache_field = typer.Option(
    ...,
    '--aux-cache',
    envvar="ABT_AUX_CACHE",
    help="Where dated snapshots of the aux downloads are kept in S3, as "
         "s3://bucket/prefix: one folder per data version, holding each remote source's "
         "file as it was downloaded. When a source's own download fails, its file is "
         "taken from the newest snapshot that holds it, and the run says so. Nothing is "
         "written there without --update-aux-cache.",
)

update_aux_cache_field = typer.Option(
    ...,
    '--update-aux-cache',
    help="Upload each aux download to <aux-cache>/<data version>/ once it has downloaded "
         "and, if zipped, extracted. Writes to S3, with the AWS credentials boto3 finds. "
         "Needs --aux-cache. A file the snapshot already holds is not sent again.",
)

aux_cache_version_field = typer.Option(
    ...,
    *data_version_aliases,
    envvar="ABT_DATA_VERSION",
    callback=validate_data_version,
    help="The snapshot --update-aux-cache uploads to, as YYYY-MM-DD.N. Defaults to "
         "today's UTC date with .0. Give a build the same version here as its bundler "
         "gets, and the snapshot is named for the release it went into. The flag wins "
         "over the ABT_DATA_VERSION environment variable.",
)

publish_working_dir_field = typer.Option(
    ...,
    *working_dir_aliases,
    help="The 3857 build's working directory. The other projections are read from "
         "<working-dir>-3395 and <working-dir>-4087, as init.sh names them.",
)

publish_destination_field = typer.Option(
    ...,
    '--destination',
    envvar="ABT_S3_BUCKET_PREFIX",
    help="Where the release layout (latest/ and releases/) is rooted, as s3://bucket or "
         "s3://bucket/prefix.",
)

publish_styles_version_field = typer.Option(
    ...,
    '--styles-version',
    envvar="ABT_STYLES_VERSION",
    help="Semver version of the styles this release goes with, recorded in the manifest. "
         "Required with --execute and --preflight (--find-styles-version prints what "
         "to pass).",
)

publish_schema_version_field = typer.Option(
    ...,
    '--schema-version',
    envvar="ABT_SCHEMA_VERSION",
    help="Semver version of the schema the release was built from, recorded in the "
         "manifest. Defaults to this checkout's git tag (git describe --tags).",
)

publish_data_version_field = typer.Option(
    ...,
    *data_version_aliases,
    envvar="ABT_DATA_VERSION",
    callback=validate_data_version,
    help="The release's data version, as YYYY-MM-DD.N. Defaults to the version the "
         "bundles carry, which must match it when given. With --preflight, before any "
         "bundle exists, it defaults to today's UTC date with .0.",
)

publish_sha256_field = typer.Option(
    ...,
    '--sha256',
    help="Record a SHA-256 in the manifest for each file uploaded. Reads every file "
         "once more before anything is written.",
)

publish_preflight_field = typer.Option(
    ...,
    '--preflight',
    help="Only check that the bucket can be reached and can take this data version, "
         "without reading the build. For running before a long build.",
)

publish_execute_field = typer.Option(
    ...,
    '--execute',
    help="Publish for real. Without it the command prints what it would do and writes "
         "nothing.",
)

publish_find_styles_version_field = typer.Option(
    ...,
    '--find-styles-version',
    help="Only print the styles version a publish would use when none is given: the one "
         "in latest/manifest.json, else the one the published RBT-GRAY style gives "
         "itself. Read-only. init.sh uses it when ABT_STYLES_VERSION is unset.",
)
