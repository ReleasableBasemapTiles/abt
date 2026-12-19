"""setup_ubuntu.sh installs the newest release of each tool, and picks the
PostgreSQL major to run.

What "newest" is comes from text the script fetches: apt's package index,
go.dev's release list, sqlite.org's download page. The functions that read
that text are called here with samples of it. So is the one decision that can
lose data: a host that already has a cluster keeps its major, since a newer
server can't start on an older data directory.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from setup_functions import call, needs_bash, run

pytestmark = needs_bash

REPO = Path(__file__).resolve().parents[1]

# `apt-cache search --names-only '^postgresql-[0-9]+(-postgis-3)?$'` with the
# PGDG repository added.
APT_SEARCH = """\
postgresql-17 - The World's Most Advanced Open Source Relational Database
postgresql-17-postgis-3 - Geographic objects support for PostgreSQL 17
postgresql-18 - The World's Most Advanced Open Source Relational Database
postgresql-18-postgis-3 - Geographic objects support for PostgreSQL 18
postgresql-19 - The World's Most Advanced Open Source Relational Database
postgresql-19-postgis-3 - Geographic objects support for PostgreSQL 19
postgresql-9 - made up, to check the majors are compared as numbers
postgresql-9-postgis-3 - made up
"""


def test_the_newest_major_with_postgis_is_picked():
    assert call("resolve_pg_major", stdin=APT_SEARCH) == "19"


def test_a_major_without_a_postgis_build_is_passed_over():
    # A new major reaches the repository before PostGIS is built for it.
    listing = APT_SEARCH + "postgresql-20 - The World's Most Advanced Open Source Relational Database\n"

    assert call("resolve_pg_major", stdin=listing) == "19"


def test_no_major_at_all_is_an_error():
    result = run("resolve_pg_major", stdin="postgresql-common - PostgreSQL database-cluster manager\n")

    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize(
    "requested, existing, latest, force, expected",
    [
        ("", "", "19", "false", "19"),          # a fresh host gets the newest
        ("", "18", "19", "false", "18"),        # an existing cluster keeps its major
        ("", "18", "19", "true", "18"),         # ...and a reinit alone doesn't move it
        ("18", "", "19", "false", "18"),        # a pinned major on a fresh host
        ("18", "18", "19", "false", "18"),
        ("19", "18", "19", "true", "19"),       # the documented way to move
        ("latest", "", "19", "false", "19"),
        ("latest", "19", "19", "false", "19"),
    ],
)
def test_the_major_to_run(requested, existing, latest, force, expected):
    assert call("pg_major_choice", requested, existing, latest, force) == expected


@pytest.mark.parametrize(
    "requested, existing",
    [
        ("19", "18"),
        ("latest", "18"),
        # Older than the cluster too: 18 can't read a 19 data directory
        # either, which is what PG_MAJOR=18 on an upgraded host asks for.
        ("18", "19"),
    ],
)
def test_a_major_that_differs_from_the_cluster_is_refused(requested, existing):
    # PostgreSQL 19 can't start on an 18 data directory, and the script would
    # otherwise stop the running server before finding that out.
    result = run("pg_major_choice", requested, existing, "19", "false")

    assert result.returncode != 0
    assert result.stdout == ""
    assert "FORCE_REINIT_POSTGRES=true" in result.stderr


def test_the_running_clusters_data_directory_is_read_from_its_unit():
    unit = """\
[Service]
Type=forking
User=postgres
Environment=PGDATA=/rbt/pgdata/18
Environment=PATH=/usr/lib/postgresql/18/bin:/usr/bin:/bin
ExecStart=/usr/lib/postgresql/18/bin/pg_ctl start -D /rbt/pgdata/18 -l /var/log/postgresql/postgresql-18-main.log -w -t 120
"""

    assert call("unit_pgdata", stdin=unit) == "/rbt/pgdata/18"


UNIT_ARGS = (
    "19", "/rbt/pgdata/19", "/usr/lib/postgresql/19/bin",
    "/var/log/postgresql/postgresql-19-main.log", 1048576, 3600,
)


def test_the_unit_waits_for_the_filesystem_its_data_directory_is_on():
    # An array mounted with nofail isn't ordered before local-fs.target, so
    # at boot the unit could start first, on the empty mount point.
    unit = call("pg_unit_file", *UNIT_ARGS)

    assert "RequiresMountsFor=/rbt/pgdata/19" in unit.splitlines()


def test_the_data_directory_is_read_back_from_the_unit_the_script_writes():
    unit = call("pg_unit_file", *UNIT_ARGS)

    assert call("unit_pgdata", stdin=unit) == "/rbt/pgdata/19"


def test_systemd_gives_pg_ctl_longer_than_pg_ctl_gives_postgres():
    # When pg_ctl gives up first it only reports the failure. When systemd
    # does, it kills a postmaster that is still replaying WAL or writing its
    # shutdown checkpoint, and the next start replays it all again.
    unit = call("pg_unit_file", *UNIT_ARGS)

    assert re.search(r"^ExecStart=.* -w -t 3600$", unit, re.M)
    assert re.search(r"^ExecStop=.* -m fast -t 3600$", unit, re.M)
    assert int(re.search(r"^TimeoutStartSec=(\d+)$", unit, re.M)[1]) > 3600
    assert int(re.search(r"^TimeoutStopSec=(\d+)$", unit, re.M)[1]) > 3600


@pytest.mark.parametrize(
    "named, unit_dir, has_cluster, force, refused",
    [
        ("", "/rbt/pgdata/18", "false", "false", True),            # the array isn't mounted
        ("", "/rbt/pgdata/18", "true", "false", False),
        ("", "", "false", "false", False),                         # a fresh host: no unit yet
        ("/data/pg", "/rbt/pgdata/18", "false", "false", False),   # the operator named a directory
        ("", "/rbt/pgdata/18", "false", "true", False),            # and here asked for a new cluster
        # Outside the workspace, where no cluster is kept: the new one goes
        # under the workspace whatever this directory holds.
        ("", "/var/lib/postgresql/18/main", "false", "false", False),
    ],
)
def test_a_unit_whose_data_directory_holds_no_cluster_stops_the_run(named, unit_dir, has_cluster, force, refused):
    # Read as a fresh host, it got the newest major and an empty cluster on
    # the root disk, and the unit was rewritten to run that one.
    result = run("pg_cluster_missing", named, unit_dir, has_cluster, force, "/rbt", uses=["path_under"])

    assert (result.returncode == 0) is refused


@pytest.mark.parametrize(
    "workspace, path, under",
    [
        ("/rbt", "/rbt/pgdata/18", True),
        ("/rbt/", "/rbt/pgdata/18", True),
        ("/rbt", "/rbt/pgdata/18/", True),
        ("/rbt", "/rbt", True),
        ("/rbt", "/rbt2/pgdata/18", False),     # a sibling that shares the prefix
        ("/rbt", "/var/lib/postgresql/18/main", False),
        ("/rbt", "", False),
    ],
)
def test_a_path_is_under_the_workspace_only_below_its_own_directory(workspace, path, under):
    assert (run("path_under", workspace, path).returncode == 0) is under


@pytest.mark.parametrize(
    "named, unit_dir, has_cluster, replaced",
    [
        # The cluster an earlier run put on the root disk.
        ("", "/var/lib/postgresql/18/main", "true", True),
        ("", "/rbt/pgdata/18", "true", False),
        # PG_DATA_DIR names it on this run: the operator wants it there.
        ("/var/lib/postgresql/18/main", "/var/lib/postgresql/18/main", "true", False),
        # PG_DATA_DIR names the new place: the unit's old cluster still goes.
        ("/rbt/pgdata/18", "/var/lib/postgresql/18/main", "true", True),
        ("", "/var/lib/postgresql/18/main", "false", False),  # nothing there to delete
        ("", "", "false", False),                             # a fresh host: no unit yet
    ],
)
def test_the_units_cluster_is_replaced_when_it_is_outside_the_workspace(named, unit_dir, has_cluster, replaced):
    result = run("pg_cluster_to_replace", named, unit_dir, has_cluster, "/rbt", uses=["path_under"])

    assert (result.returncode == 0) is replaced
    assert result.stdout == (f"{unit_dir}\n" if replaced else "")


@pytest.mark.parametrize(
    "workspace, major, existing_dir, existing_major, expected",
    [
        ("/rbt", "19", "", "", "/rbt/pgdata/19"),                          # a fresh host
        ("/rbt/", "19", "", "", "/rbt/pgdata/19"),
        ("/rbt", "18", "/rbt/pgdata/18", "18", "/rbt/pgdata/18"),          # a re-run keeps it
        ("/rbt", "18", "/rbt/custom", "18", "/rbt/custom"),
        ("/rbt", "19", "/rbt/pgdata/18", "18", "/rbt/pgdata/19"),          # a new major, a new directory
    ],
)
def test_a_new_cluster_goes_under_the_workspace(workspace, major, existing_dir, existing_major, expected):
    assert call("pg_default_data_dir", workspace, major, existing_dir, existing_major) == expected


@pytest.mark.parametrize(
    "requested, cluster, client, expected",
    [
        ("", "18", "19", "18"),         # two majors installed: psql is the newer one's
        ("latest", "18", "19", "18"),
        ("19", "18", "19", "18"),       # only an 18 server can run an 18 directory
        ("18", "", "19", "18"),         # no cluster to ask
        ("", "", "19", "19"),
        ("latest", "", "19", "19"),
    ],
)
def test_without_an_install_the_major_is_the_clusters(requested, cluster, client, expected):
    assert call("pg_major_without_install", requested, cluster, client) == expected


# `pg_lsclusters -h` on a host where Ubuntu's postgresql package created its
# usual cluster, and someone added a second one beside it.
PG_LSCLUSTERS = """\
17 main    5433 down   postgres /var/lib/postgresql/17/main /var/log/postgresql/postgresql-17-main.log
18 main    5432 online postgres /var/lib/postgresql/18/main /var/log/postgresql/postgresql-18-main.log
18 scratch 5434 online postgres /var/lib/postgresql/18/scratch /var/log/postgresql/postgresql-18-scratch.log
"""


def drop(major: str, force: str, listing: str):
    return run("pg_main_cluster_to_drop", major, force, "/rbt", stdin=listing, uses=["path_under"])


@pytest.mark.parametrize("force", ["false", "true"])
def test_a_packaged_main_cluster_outside_the_workspace_is_dropped(force):
    # The cluster belongs under the workspace, so one outside it goes, even
    # on a host set up by hand from the install guide, where it holds the
    # import: the guide's own steps put it there.
    result = drop("18", force, PG_LSCLUSTERS)

    assert result.returncode == 0
    assert result.stdout == "/var/lib/postgresql/18/main\n"


IN_WORKSPACE = PG_LSCLUSTERS.replace("/var/lib/postgresql/18/main", "/rbt/pgdata/18")


def test_a_packaged_main_cluster_under_the_workspace_is_not_dropped_unasked():
    # Only one an operator put under the workspace on purpose is kept, and
    # the script still can't share its port.
    result = drop("18", "false", IN_WORKSPACE)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "/rbt/pgdata/18" in result.stderr
    assert "FORCE_REINIT_POSTGRES=true" in result.stderr
    assert "pg_dropcluster --stop 18 main" in result.stderr


def test_a_reinit_drops_the_packaged_main_cluster_under_the_workspace():
    assert drop("18", "true", IN_WORKSPACE).stdout == "/rbt/pgdata/18\n"


@pytest.mark.parametrize(
    "major, listing",
    [
        ("19", PG_LSCLUSTERS),      # another major's cluster isn't on this one's port
        ("18", PG_LSCLUSTERS.replace("18 main   ", "18 import ")),  # only main is the one a package creates
        ("18", ""),                 # what create_main_cluster=false leaves: no cluster at all
    ],
)
@pytest.mark.parametrize("force", ["false", "true"])
def test_without_a_packaged_main_cluster_of_this_major_there_is_nothing_to_drop(major, listing, force):
    result = drop(major, force, listing)

    assert result.returncode == 0
    assert result.stdout == ""


PG18_GUCS = "io_method io_workers io_combine_limit io_max_combine_limit"
PG19_GUCS = "io_method io_min_workers io_max_workers io_combine_limit io_max_combine_limit"


def test_postgres_18_sizes_its_io_workers_with_io_workers():
    sql = call("pg_io_sql", PG18_GUCS, "worker", 16, 256, "false")

    assert "ALTER SYSTEM SET io_method = 'worker';" in sql
    assert "ALTER SYSTEM SET io_workers = 16;" in sql
    assert "io_max_workers" not in sql


def test_postgres_19_sizes_them_with_io_max_workers():
    # 19 replaced io_workers with a pool that grows to io_max_workers. Setting
    # the old name there fails the whole ALTER SYSTEM batch.
    sql = call("pg_io_sql", PG19_GUCS, "worker", 16, 256, "false")

    assert "ALTER SYSTEM SET io_max_workers = 16;" in sql
    assert "ALTER SYSTEM SET io_workers" not in sql


def test_the_setting_names_are_read_one_per_line_as_psql_prints_them():
    # Section 5 passes `psql -tA` output, one name per line. Matched as one
    # string, no name would be found and no I/O setting written at all.
    sql = call("pg_io_sql", PG18_GUCS.replace(" ", "\n"), "worker", 16, 256, "false")

    assert "ALTER SYSTEM SET io_method = 'worker';" in sql
    assert "ALTER SYSTEM SET io_workers = 16;" in sql
    assert "ALTER SYSTEM SET io_max_combine_limit = '256kB';" in sql
    assert "ALTER SYSTEM SET io_combine_limit = '256kB';" in sql


def test_the_combine_limit_is_raised_with_its_ceiling_first():
    # io_combine_limit can't exceed io_max_combine_limit, so the ceiling goes
    # first.
    sql = call("pg_io_sql", PG19_GUCS, "worker", 16, 256, "false")

    assert sql.index("io_max_combine_limit = '256kB'") < sql.index("SET io_combine_limit = '256kB'")


def test_postgres_17_gets_the_combine_limit_and_no_aio_settings():
    # 17 has io_combine_limit and none of the rest; 16 has none of them.
    sql = call("pg_io_sql", "io_combine_limit", "worker", 16, 256, "false")

    assert "io_method" not in sql
    assert "io_workers" not in sql
    assert "io_max_combine_limit" not in sql
    assert "ALTER SYSTEM SET io_combine_limit = '256kB';" in sql


def test_postgres_17_is_not_asked_for_more_than_its_256_kb_ceiling():
    # 17 combines at most 32 blocks. On an array with mdadm's default 512k
    # chunk, a larger value fails the whole ALTER SYSTEM batch.
    sql = call("pg_io_sql", "io_combine_limit", "worker", 16, 512, "false")

    assert "ALTER SYSTEM SET io_combine_limit = '256kB';" in sql


def test_postgres_18_takes_a_combine_limit_of_a_whole_512k_chunk():
    sql = call("pg_io_sql", PG18_GUCS, "worker", 16, 512, "false")

    assert "ALTER SYSTEM SET io_max_combine_limit = '512kB';" in sql
    assert "ALTER SYSTEM SET io_combine_limit = '512kB';" in sql


def test_fsync_stays_on_unless_asked_for():
    safe = call("pg_io_sql", PG19_GUCS, "worker", 16, 256, "false")
    unsafe = call("pg_io_sql", PG19_GUCS, "worker", 16, 256, "true")

    # RESET, so that a rerun without PG_CRASH_UNSAFE turns them back on.
    assert "ALTER SYSTEM RESET fsync;" in safe
    assert "ALTER SYSTEM RESET full_page_writes;" in safe
    assert "ALTER SYSTEM SET fsync = off;" in unsafe
    assert "ALTER SYSTEM SET full_page_writes = off;" in unsafe


@pytest.mark.parametrize(
    "chunk_kb, expected",
    [
        (256, "256"),
        (64, "128"),        # never under Postgres's own default
        (2048, "1024"),     # never over its maximum
    ],
)
def test_the_combine_limit_is_one_chunk_within_what_postgres_allows(chunk_kb, expected):
    assert call("io_combine_limit_kb", chunk_kb) == expected


GO_RELEASES = json.dumps([
    {
        "version": "go1.28rc1", "stable": False,
        "files": [{"filename": "go1.28rc1.linux-amd64.tar.gz", "os": "linux", "arch": "amd64",
                   "sha256": "c" * 64, "kind": "archive"}],
    },
    {
        "version": "go1.27.5", "stable": True,
        "files": [
            {"filename": "go1.27.5.src.tar.gz", "os": "", "arch": "", "sha256": "0" * 64, "kind": "source"},
            {"filename": "go1.27.5.linux-amd64.tar.gz", "os": "linux", "arch": "amd64",
             "sha256": "a" * 64, "kind": "archive"},
            {"filename": "go1.27.5.linux-arm64.tar.gz", "os": "linux", "arch": "arm64",
             "sha256": "b" * 64, "kind": "archive"},
            {"filename": "go1.27.5.darwin-arm64.pkg", "os": "darwin", "arch": "arm64",
             "sha256": "d" * 64, "kind": "installer"},
        ],
    },
    {
        "version": "go1.26.12", "stable": True,
        "files": [{"filename": "go1.26.12.linux-amd64.tar.gz", "os": "linux", "arch": "amd64",
                   "sha256": "e" * 64, "kind": "archive"}],
    },
])

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


@needs_jq
@pytest.mark.parametrize("arch, sha", [("amd64", "a" * 64), ("arm64", "b" * 64)])
def test_the_newest_stable_go_is_picked_with_its_checksum(arch, sha):
    assert call("go_release", "latest", arch, stdin=GO_RELEASES) == f"go1.27.5 {sha}"


@needs_jq
def test_a_pinned_go_is_looked_up_by_version():
    assert call("go_release", "go1.26.12", "amd64", stdin=GO_RELEASES) == f"go1.26.12 {'e' * 64}"


@needs_jq
def test_a_go_release_that_is_not_listed_is_an_error():
    # Without a checksum the archive would be installed unverified.
    result = run("go_release", "go1.20.1", "amd64", stdin=GO_RELEASES)

    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize(
    "tag, arch, expected",
    [
        ("v2.0.1", "amd64", "duckdb-cli-linux-amd64.tar.gz"),
        ("v2.0.0", "arm64", "duckdb-cli-linux-arm64.tar.gz"),
        ("v10.1.0", "amd64", "duckdb-cli-linux-amd64.tar.gz"),
        ("", "amd64", "duckdb-cli-linux-amd64.tar.gz"),     # "latest", and the tag couldn't be read
        ("v1.5.6", "amd64", "duckdb_cli-linux-amd64.zip"),
        ("v0.10.3", "arm64", "duckdb_cli-linux-arm64.zip"),
    ],
)
def test_the_duckdb_archive_is_named_as_its_release_names_it(tag, arch, expected):
    # 2.0.0 renamed the CLI archive and made it a tarball. The old name is a
    # 404 on every release since, "latest" included.
    assert call("duckdb_asset", tag, arch) == expected


def test_the_installed_pmtiles_release_is_read_from_what_it_prints():
    printed = "pmtiles 1.31.2, commit 0a1b2c3d, built at 2026-05-01T09:30:00Z\n"

    assert call("pmtiles_release", stdin=printed) == "1.31.2"


def test_a_pmtiles_built_without_a_version_is_not_any_release():
    assert call("pmtiles_release", stdin="pmtiles dev, commit none, built at unknown\n") == "dev"
    assert call("pmtiles_release", stdin="") == ""


# sqlite.org/download.html carries this comment for scripts to read.
SQLITE_DOWNLOAD_PAGE = """\
<html><body>
<a href='2026/sqlite-autoconf-3550000.tar.gz'>sqlite-autoconf-3550000.tar.gz</a>
<!-- Download product data for scripts to read
PRODUCT,VERSION,RELATIVE-URL,SIZE-IN-BYTES,SHA3-HASH
PRODUCT,3.55.0,2026/sqlite-amalgamation-3550000.zip,2890123,1111111111111111111111111111111111111111111111111111111111111111
PRODUCT,3.55.0,2026/sqlite-autoconf-3550000.tar.gz,3418765,21ba795069fe2197759d1622c281c299e1953c6640c327bc5604e2b0a8367a27
PRODUCT,3.55.0,2026/sqlite-tools-linux-x64-3550000.zip,2456789,2222222222222222222222222222222222222222222222222222222222222222
-->
</body></html>
"""


def test_the_sqlite_source_release_is_read_from_the_download_page():
    assert call("sqlite_release", stdin=SQLITE_DOWNLOAD_PAGE) == (
        "3.55.0 2026/sqlite-autoconf-3550000.tar.gz "
        "21ba795069fe2197759d1622c281c299e1953c6640c327bc5604e2b0a8367a27"
    )


def test_a_download_page_without_the_product_table_is_an_error():
    result = run("sqlite_release", stdin="<html><body>moved</body></html>\n")

    assert result.returncode != 0
    assert result.stdout == ""


def _workflow_pythons(name: str) -> tuple:
    """Every `python-version:` value in the workflow, unquoted, and its number of setup-python steps."""
    text = (REPO / ".github" / "workflows" / name).read_text()
    versions = [v.strip().strip("\"'") for v in re.findall(r"python-version:\s*(\S.*)", text)]
    return versions, len(re.findall(r"uses:\s*actions/setup-python@", text))


def test_the_env_files_python_is_read_as_major_minor():
    assert call("env_python_minor", stdin="dependencies:\n  - python=3.15\n  - gdal\n") == "3.15"


def test_ci_tests_the_python_the_conda_env_installs():
    # The script recreates the env when this pin moves, so CI has to be
    # testing the interpreter the host will run.
    pinned = call("env_python_minor", stdin=(REPO / "abtv2-tools" / "env.yaml").read_text())

    assert re.fullmatch(r"3\.\d+", pinned)
    for workflow in ("tests.yml", "docs.yml"):
        versions, steps = _workflow_pythons(workflow)
        # Every setup-python step names the pin: one that names none runs the
        # runner's default Python, and one that reads a matrix isn't checked.
        assert steps >= 1, workflow
        assert versions == [pinned] * steps, workflow
