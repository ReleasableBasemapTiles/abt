"""setup_ubuntu.sh stops and deletes a Postgres cluster outside the workspace,
once a new one runs under it (pg_cluster_to_replace picks it).

Deleting a cluster is the one thing here that loses a database, so the
helpers that do it are lifted out and run against real directories under
tmp_path, with stand-ins for sudo and pg_ctl: sudo runs the command as the
test's user, and pg_ctl reports a postmaster while a marker file exists.
"""

import os
from pathlib import Path

import pytest

from setup_functions import needs_bash, run

pytestmark = needs_bash

HELPERS = ["path_under", "pg_replaced_ctl"]

SUDO = """\
#!/bin/sh
if [ "$1" = "-u" ]; then shift 2; fi
exec "$@"
"""

PG_CTL = """\
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1" in
    status) [ -e "$STUB_RUNNING" ] ;;
    stop) if [ -n "$STUB_STOP_WORKS" ]; then rm -f "$STUB_RUNNING"; fi ;;
esac
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in (("sudo", SUDO), ("pg_ctl", PG_CTL)):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)

    old = tmp_path / "var/lib/postgresql/18/main"
    old.mkdir(parents=True)
    (old / "PG_VERSION").write_text("18\n")
    (old / "base").mkdir()
    (old / ".s.PGSQL.lock").write_text("")

    workspace = tmp_path / "rbt"
    (workspace / "pgdata/18").mkdir(parents=True)

    monkeypatch.setenv("PATH", f"{stubs}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "pg_ctl.log"))
    monkeypatch.setenv("STUB_RUNNING", str(tmp_path / "running"))
    monkeypatch.delenv("STUB_STOP_WORKS", raising=False)
    monkeypatch.setenv("PG_BIN_DIR", str(stubs))
    # No /usr/lib/postgresql/99, even on a CI runner with Postgres installed,
    # so the stand-in pg_ctl is the one found.
    monkeypatch.setenv("PG_REPLACE_MAJOR", "99")
    monkeypatch.setenv("PG_REPLACE_DIR", str(old))
    monkeypatch.setenv("PG_DATA_DIR", str(workspace / "pgdata/18"))
    monkeypatch.setenv("ABT_WORKSPACE_DIR", str(workspace))
    monkeypatch.setenv("PG_CTL_TIMEOUT", "3600")
    return tmp_path


def pg_ctl_calls(host: Path) -> list:
    log = host / "pg_ctl.log"
    return log.read_text().splitlines() if log.exists() else []


def delete():
    return run("pg_replaced_delete", uses=HELPERS)


def test_the_replaced_cluster_is_deleted(host):
    result = delete()

    assert result.returncode == 0, result.stderr
    assert not (host / "var/lib/postgresql/18/main").exists()
    assert (host / "var/lib/postgresql/18").is_dir()   # only the cluster's own directory goes
    assert (host / "rbt/pgdata/18").is_dir()


def test_a_running_cluster_is_not_deleted(host):
    (host / "running").write_text("")

    result = delete()

    assert result.returncode == 0
    assert (host / "var/lib/postgresql/18/main/PG_VERSION").is_file()
    assert "not deleting" in result.stderr


@pytest.mark.parametrize("where", ["rbt/old", "rbt/pgdata/18"])
def test_a_cluster_under_the_workspace_is_never_deleted(host, monkeypatch, where):
    # rbt/pgdata/18 is also the cluster this run set up.
    target = host / where
    target.mkdir(parents=True, exist_ok=True)
    (target / "PG_VERSION").write_text("18\n")
    monkeypatch.setenv("PG_REPLACE_DIR", str(target))

    result = delete()

    assert result.returncode == 0
    assert (target / "PG_VERSION").is_file()
    assert "not deleting" in result.stderr


def test_the_cluster_this_run_set_up_is_never_deleted(host, monkeypatch):
    # PG_DATA_DIR set outside the workspace on this run, and somehow chosen
    # for replacement too.
    monkeypatch.setenv("PG_DATA_DIR", str(host / "var/lib/postgresql/18/main"))

    result = delete()

    assert result.returncode == 0
    assert (host / "var/lib/postgresql/18/main/PG_VERSION").is_file()


def test_a_directory_pg_dropcluster_already_removed_is_skipped(host, monkeypatch):
    monkeypatch.setenv("PG_REPLACE_DIR", str(host / "gone"))

    result = delete()

    assert result.returncode == 0
    assert result.stderr == ""


def test_a_running_cluster_is_stopped(host, monkeypatch):
    (host / "running").write_text("")
    monkeypatch.setenv("STUB_STOP_WORKS", "1")

    result = run("pg_replaced_stop", uses=HELPERS)

    assert result.returncode == 0, result.stderr
    old = host / "var/lib/postgresql/18/main"
    assert f"stop -D {old} -m fast -w -t 3600" in pg_ctl_calls(host)


def test_a_cluster_that_will_not_stop_fails_the_stop(host):
    # The new cluster takes its port: the caller stops the run before initdb.
    (host / "running").write_text("")

    result = run("pg_replaced_stop", uses=HELPERS)

    assert result.returncode != 0
    assert (host / "var/lib/postgresql/18/main/PG_VERSION").is_file()


def test_a_stopped_cluster_is_left_alone(host):
    result = run("pg_replaced_stop", uses=HELPERS)

    assert result.returncode == 0
    assert [c for c in pg_ctl_calls(host) if c.startswith("stop")] == []
