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
