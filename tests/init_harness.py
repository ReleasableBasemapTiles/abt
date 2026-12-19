"""Runs the real init.sh with stand-ins for everything it starts.

`$PYTHON` is replaced by a script that records each abt-tools.py stage it is
asked to run instead of running it, and leaves behind the files a later step
looks for. `pmtiles` gets a stand-in so the preflight that looks for it
passes, `abt-tilejoin` gets one when a test asks for it, `duckdb` and `aws`
get one unless a test asks for none, so no test reaches a real DuckDB, S3 or
the network, and where the host has no flock(1) (macOS) a stand-in makes the
same flock(2) call on the inherited descriptor. `sqlite3` gets one only
where the PATH init.sh is given has none.

Every run downloads the contours, so `aws s3 cp` is the stand-in's main job:
it leaves an mbtiles where the real one would, from the root in
$ABT_CONTOURS_S3, which run_init sets to CONTOURS_ROOT.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

INIT_SH = Path(__file__).resolve().parents[1] / "init.sh"

# The root run_init gives init.sh to download the contours from, unless a
# test names another. init.sh has no default of its own: the real root is a
# private bucket, and this repository is public.
CONTOURS_ROOT = "s3://contours.test"

# Stands in for `$PYTHON $ABT_TOOLS <stage> ...`. One line per stage goes to
# $STUB_LOG, and "<stage> <ABT_DATA_VERSION> <arguments>" to $STUB_LOG.args.
# Anything else init.sh runs through $PYTHON (check_proj_agreement.py, the
# inline layer-id script) is not a stage and is not logged. A stage named in
# $STUB_FAIL exits 1, as "<stage>" or "<stage>:<flag>" for one invocation.
# Each variable named in $STUB_RECORD_ENV goes to $STUB_LOG.env as
# "<stage> <name>=<value>", with "(unset)" for one the stage wasn't given.
# `publish --find-styles-version` isn't a stage either: it prints
# $STUB_STYLES_VERSION (2.1.0 unless set; set empty, it fails) and goes to
# $STUB_LOG.styles instead. A tag_crs.py call, which init.sh makes for a
# reprojected contours file with no crs row, goes to $STUB_LOG.tag as
# "<epsg> <file>"; the file is left as it was.
STUB_PYTHON = """#!/usr/bin/env bash
[[ "${1-}" != */tag_crs.py ]] || echo "${*:2}" >> "$STUB_LOG.tag"
[[ "${1-}" == "$ABT_TOOLS" ]] || exit 0
stage="$2"
shift 2
if [[ "$stage" == publish && " $* " == *" --find-styles-version "* ]]; then
  echo "$*" >> "$STUB_LOG.styles"
  [[ -n "${STUB_STYLES_VERSION-2.1.0}" ]] || { echo "stub: no styles version could be found" >&2; exit 1; }
  echo "${STUB_STYLES_VERSION-2.1.0}"
  exit 0
fi
echo "$stage" >> "$STUB_LOG"
echo "$stage ${ABT_DATA_VERSION-} $*" >> "$STUB_LOG.args"
for name in ${STUB_RECORD_ENV-}; do
  echo "$stage $name=${!name-(unset)}" >> "$STUB_LOG.env"
done
for failing in ${STUB_FAIL-}; do
  if [[ "$failing" == "$stage" || ( "$failing" == "$stage":* && " $* " == *" ${failing#*:} "* ) ]]; then
    echo "stub: $stage failed" >&2
    exit 1
  fi
done
args=("$@")
for (( i = 0; i < ${#args[@]}; i++ )); do
  if [[ "${args[$i]}" == "-w" ]]; then
    case "$stage" in
      bundler) mkdir -p "${args[$i+1]}/bundled"; : > "${args[$i+1]}/bundled/joined.mbtiles" ;;
      pmtiles) : > "${args[$i+1]}/bundled/joined.pmtiles" ;;
    esac
  fi
done
exit 0
"""

STUB_PMTILES = """#!/usr/bin/env bash
exit 0
"""

# Each call's arguments go to $STUB_LOG.duckdb; it exits $STUB_DUCKDB_EXIT.
STUB_DUCKDB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG.duckdb"
exit "${STUB_DUCKDB_EXIT-0}"
"""

# Stands in for the AWS CLI. Each call's arguments go to $STUB_LOG.aws.
# `s3 cp <source> <file>` leaves <file> as the real one would: an SQLite
# file with the metadata table of an mbtiles, holding a crs row when
# $STUB_CONTOURS_CRS says one, or with $STUB_CONTOURS_BROKEN set, a file
# that is no database at all, as a download cut short is. It makes no
# directory, so init.sh has to. A source with one of the words in
# $STUB_AWS_FAIL in it fails, as an object that isn't there or can't be read
# does.
STUB_AWS = f"""#!{sys.executable}
import os, sqlite3, sys
args = sys.argv[1:]
with open(os.environ["STUB_LOG"] + ".aws", "a") as log:
    log.write(" ".join(args) + "\\n")
if args[:2] == ["s3", "cp"]:
    source, destination = [a for a in args[2:] if not a.startswith("--")]
    for failing in os.environ.get("STUB_AWS_FAIL", "").split():
        if failing in source:
            sys.exit("stub: download failed: " + source)
    if os.environ.get("STUB_CONTOURS_BROKEN"):
        with open(destination, "w") as broken:
            broken.write("cut short, so not a database\\n" * 40)
        sys.exit(0)
    con = sqlite3.connect(destination)
    with con:
        con.execute("CREATE TABLE metadata (name text, value text)")
        con.execute("INSERT INTO metadata VALUES ('format', 'pbf')")
        if os.environ.get("STUB_CONTOURS_CRS"):
            con.execute("INSERT INTO metadata VALUES ('crs', ?)", (os.environ["STUB_CONTOURS_CRS"],))
    con.close()
"""

# What init.sh asks the sqlite3 CLI: one query, one value a line.
STUB_SQLITE3 = f"""#!{sys.executable}
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
for row in con.execute(sys.argv[2]):
    print("|".join(str(value) for value in row))
"""

# Only looked for, by the --join-tool tilejoin-rs preflight: the bundler that
# would run it is a stand-in too.
STUB_TILEJOIN = """#!/usr/bin/env bash
exit 0
"""

STUB_FLOCK = f"""#!{sys.executable}
import fcntl, sys
operation, descriptor = fcntl.LOCK_EX, None
for arg in sys.argv[1:]:
    if arg == "-n":
        operation |= fcntl.LOCK_NB
    elif arg == "-s":
        operation = (operation & fcntl.LOCK_NB) | fcntl.LOCK_SH
    elif arg != "-x":
        descriptor = int(arg)
try:
    fcntl.flock(descriptor, operation)
except OSError:
    sys.exit(1)
"""

# The tool I/O settings setup_ubuntu.sh writes to a file init.sh sources.
IO_SETTINGS = (
    "OGR_PG_CURSOR_PAGE", "OGR_SQLITE_CACHE", "OGR_SQLITE_SYNCHRONOUS", "CPL_TMPDIR", "SQLITE_TMPDIR",
    "IMPOSM_CACHE_CONFIG", "PYTHON_JIT",
)

# Variables a developer's shell may carry that would steer init.sh.
_INHERITED = (
    "ABT_RUN_DIR", "ABT_OVERTURE_DIR", "ABT_JOBS", "ABT_S3_BUCKET_PREFIX", "ABT_DATA_VERSION",
    "ABT_STYLES_VERSION", "ABT_SCHEMA_VERSION", "ABT_AUX_CACHE", "ABT_CONTOURS_S3",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_DEFAULT_REGION", "AWS_PROFILE",
    *IO_SETTINGS,
)


def run_init(
    tmp_path: Path,
    args: Sequence[str] = ("--no-upload", "--projections", "3857"),
    with_pmtiles: bool = True,
    with_tilejoin: bool = False,
    with_duckdb: bool = True,
    with_aws: bool = True,
    **overrides: str,
) -> subprocess.CompletedProcess:
    """Runs init.sh with the data root at tmp_path/rbt and the contours root
    at CONTOURS_ROOT. `overrides` are environment variables set on top, such
    as ABT_RUN_DIR, or ABT_CONTOURS_S3="" for a host that names no root.
    With `with_pmtiles` false there is no pmtiles on PATH at all, nor
    anything else from outside the system directories. `with_tilejoin` puts
    a stand-in abt-tilejoin on PATH. `with_duckdb` and `with_aws` false
    leave out the stand-in duckdb and aws; pair either with `with_pmtiles`
    false for a PATH without one."""
    # Without pmtiles, also drop every directory that isn't the system's
    # own, so one installed on this host (Homebrew, /usr/local) can't stand in.
    path = os.environ["PATH"] if with_pmtiles else "/usr/bin:/bin"
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stubs = {"python-stub": STUB_PYTHON}
    if with_pmtiles:
        stubs["pmtiles"] = STUB_PMTILES
    if with_tilejoin:
        stubs["abt-tilejoin"] = STUB_TILEJOIN
    if with_duckdb:
        stubs["duckdb"] = STUB_DUCKDB
    if with_aws:
        stubs["aws"] = STUB_AWS
    if shutil.which("flock") is None:
        stubs["flock"] = STUB_FLOCK
    if shutil.which("sqlite3", path=path) is None:
        stubs["sqlite3"] = STUB_SQLITE3
    for name, body in stubs.items():
        (stub_dir / name).write_text(body)
        (stub_dir / name).chmod(0o755)
    (tmp_path / "schema" / "export").mkdir(parents=True, exist_ok=True)
    (tmp_path / "abt-tools.py").touch()

    env = dict(
        os.environ,
        PATH=f"{stub_dir}{os.pathsep}{path}",
        PYTHON=str(stub_dir / "python-stub"),
        ABT_TOOLS=str(tmp_path / "abt-tools.py"),
        ABT_SCHEMA_DIR=str(tmp_path / "schema"),
        ABT_WORKSPACE_DIR=str(tmp_path / "rbt"),
        STUB_LOG=str(tmp_path / "stages.log"),
        # No settings file unless a test names one: a host set up by
        # setup_ubuntu.sh has the real one in /etc/profile.d.
        ABT_IO_ENV_FILE="",
    )
    for name in _INHERITED:
        env.pop(name, None)
    env["ABT_CONTOURS_S3"] = CONTOURS_ROOT
    env.update(overrides)
    # bash by its full path, found on the caller's PATH: the PATH given to
    # init.sh may be cut down to the system directories, where macOS keeps a
    # bash too old for the script.
    return subprocess.run(
        [shutil.which("bash"), str(INIT_SH), *args],
        env=env, capture_output=True, text=True, timeout=60,
    )


def stages_run(tmp_path: Path) -> List[str]:
    """The stages init.sh ran, in the order they started."""
    log = tmp_path / "stages.log"
    return log.read_text().split() if log.exists() else []


def stage_calls(tmp_path: Path, stage: str) -> List[Dict[str, object]]:
    """Each invocation of `stage`: its arguments and the ABT_DATA_VERSION it
    was started with."""
    log = tmp_path / "stages.log.args"
    calls = []
    for line in log.read_text().splitlines() if log.exists() else []:
        name, data_version, *arguments = line.split(" ")
        if name == stage:
            calls.append({"data_version": data_version, "args": [a for a in arguments if a]})
    return calls


def stage_env(tmp_path: Path, stage: str) -> Dict[str, str]:
    """The $STUB_RECORD_ENV variables as the last invocation of `stage` saw
    them: "(unset)" for one it wasn't given."""
    log = tmp_path / "stages.log.env"
    seen = {}
    for line in log.read_text().splitlines() if log.exists() else []:
        name, _, assignment = line.partition(" ")
        if name == stage:
            variable, _, value = assignment.partition("=")
            seen[variable] = value
    return seen


def _log_lines(tmp_path: Path, suffix: str) -> List[str]:
    log = tmp_path / f"stages.log{suffix}"
    return log.read_text().splitlines() if log.exists() else []


def styles_lookups(tmp_path: Path) -> List[str]:
    """The arguments of each `publish --find-styles-version` init.sh ran."""
    return _log_lines(tmp_path, ".styles")


def duckdb_calls(tmp_path: Path) -> List[str]:
    """The arguments of each call init.sh made to the stand-in duckdb."""
    return _log_lines(tmp_path, ".duckdb")


def aws_calls(tmp_path: Path) -> List[str]:
    """The arguments of each call init.sh made to the stand-in aws. The
    contours downloads run at once, so their order isn't fixed."""
    return _log_lines(tmp_path, ".aws")


def contours_downloads(tmp_path: Path) -> List[Tuple[str, str]]:
    """Each `aws s3 cp` init.sh ran, as (source, destination), sorted."""
    downloads = []
    for line in aws_calls(tmp_path):
        arguments = line.split(" ")
        if arguments[:2] == ["s3", "cp"]:
            source, destination = [a for a in arguments[2:] if not a.startswith("--")]
            downloads.append((source, destination))
    return sorted(downloads)


def contours_tagged(tmp_path: Path) -> List[str]:
    """Each contours file init.sh had tag_crs.py tag, as "<epsg> <file>"."""
    return _log_lines(tmp_path, ".tag")


def stage_env_lines(tmp_path: Path, stage: str) -> List[str]:
    """Every $STUB_RECORD_ENV line `stage` wrote, as "<name>=<value>", one
    per variable per invocation, in order."""
    prefix = f"{stage} "
    return [line[len(prefix):] for line in _log_lines(tmp_path, ".env") if line.startswith(prefix)]
