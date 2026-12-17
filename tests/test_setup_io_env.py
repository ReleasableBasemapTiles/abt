"""setup_ubuntu.sh writes /etc/profile.d/99-abt-io-tuning.sh, the settings the
pipeline's tools read from the environment, and /etc/abt/imposm-cache.json,
which imposm reads at start.

Both are text the script prints from a function, so these tests read that
text. The imposm keys are the ones its cache/config.go decodes: a key it
doesn't know is ignored without an error, so a typo here would tune nothing.
"""

import json
import os
import re
import subprocess

import pytest

from setup_functions import call, needs_bash

pytestmark = needs_bash

GIB_KB = 1024 * 1024

# omniscale/imposm3 cache/config.go: the databases, and the options each
# takes. Coords takes the two bunch options as well.
IMPOSM_DATABASES = {"Coords", "Nodes", "Ways", "Relations", "CoordsIndex", "WaysIndex"}
IMPOSM_OPTIONS = {
    "CacheSizeM", "MaxOpenFiles", "BlockRestartInterval", "WriteBufferSizeM", "BlockSizeK", "MaxFileSizeM",
}
IMPOSM_COORDS_OPTIONS = IMPOSM_OPTIONS | {"BunchSize", "BunchCacheCapacity"}


def _exports(text: str) -> dict:
    """Each variable the file exports, with the value it gets when nothing
    set it first: the file writes NAME="${NAME:-value}"."""
    exports = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            name, value = line[len("export "):].split("=", 1)
            value = value.strip('"')
            default = re.fullmatch(r"\$\{%s:-(.*)\}" % re.escape(name), value)
            exports[name] = default.group(1) if default else value
    return exports


def test_the_env_file_points_gdal_and_sqlite_temp_files_at_the_workspace():
    # Both default to /var/tmp or /tmp, on the root disk.
    exports = _exports(call("io_tuning_env", "/rbt/tmp", "", "false"))

    assert exports["CPL_TMPDIR"] == "/rbt/tmp"
    assert exports["SQLITE_TMPDIR"] == "/rbt/tmp"


def test_the_temp_dir_is_exported_only_while_it_exists(tmp_path):
    # A CPL_TMPDIR that isn't there makes GDAL fail to create its temp files,
    # and the workspace may not be mounted when a shell starts.
    missing = tmp_path / "not-mounted"
    env_file = tmp_path / "io.sh"
    env_file.write_text(call("io_tuning_env", str(missing), "", "false") + "\n")
    probe = '. "$1" && echo "cpl=${CPL_TMPDIR-unset} sqlite=${SQLITE_TMPDIR-unset} page=$OGR_PG_CURSOR_PAGE"'

    def sourced() -> str:
        result = subprocess.run(
            ["sh", "-c", probe, "_", str(env_file)],
            capture_output=True, text=True, timeout=30,
            env={k: v for k, v in os.environ.items() if k not in ("CPL_TMPDIR", "SQLITE_TMPDIR")},
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    assert sourced() == "cpl=unset sqlite=unset page=10000"
    missing.mkdir()
    assert sourced() == f"cpl={missing} sqlite={missing} page=10000"


def test_the_env_file_sets_the_gdal_fetch_size_and_sqlite_cache():
    exports = _exports(call("io_tuning_env", "/rbt/tmp", "", "false"))

    assert exports["OGR_PG_CURSOR_PAGE"] == "10000"
    assert exports["OGR_SQLITE_CACHE"] == "1024"
    assert exports["OGR_SQLITE_SYNCHRONOUS"] == "OFF"


def test_imposm_is_pointed_at_its_cache_config_only_when_there_is_one():
    without = _exports(call("io_tuning_env", "/rbt/tmp", "", "false"))
    with_config = _exports(call("io_tuning_env", "/rbt/tmp", "/etc/abt/imposm-cache.json", "false"))

    assert "IMPOSM_CACHE_CONFIG" not in without
    assert with_config["IMPOSM_CACHE_CONFIG"] == "/etc/abt/imposm-cache.json"


def test_the_python_jit_is_opt_in():
    assert "PYTHON_JIT" not in _exports(call("io_tuning_env", "/rbt/tmp", "", "false"))
    assert _exports(call("io_tuning_env", "/rbt/tmp", "", "true"))["PYTHON_JIT"] == "1"


def test_the_env_file_is_valid_posix_sh(tmp_path):
    # /etc/profile sources profile.d with whatever sh the login shell is.
    env_file = tmp_path / "io.sh"
    env_file.write_text(call("io_tuning_env", str(tmp_path), "/etc/abt/imposm-cache.json", "true") + "\n")

    result = subprocess.run(
        ["sh", "-c", '. "$1" && echo "$CPL_TMPDIR $IMPOSM_CACHE_CONFIG $PYTHON_JIT"', "_", str(env_file)],
        capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"{tmp_path} /etc/abt/imposm-cache.json 1"


def test_a_value_exported_before_the_file_is_sourced_survives(tmp_path):
    # init.sh sources the file on every start, so a build started as
    # `OGR_PG_CURSOR_PAGE=50000 bash init.sh` to try another fetch size would
    # otherwise be put back to the file's value without a word.
    env_file = tmp_path / "io.sh"
    env_file.write_text(call("io_tuning_env", str(tmp_path), "/etc/abt/imposm-cache.json", "true") + "\n")
    names = (
        "OGR_PG_CURSOR_PAGE", "OGR_SQLITE_CACHE", "OGR_SQLITE_SYNCHRONOUS", "CPL_TMPDIR", "SQLITE_TMPDIR",
        "IMPOSM_CACHE_CONFIG", "PYTHON_JIT",
    )
    probe = '. "$1" && echo "' + " ".join(f"${name}" for name in names) + '"'
    clean = {k: v for k, v in os.environ.items() if k not in names}

    def sourced(**preset: str) -> list:
        result = subprocess.run(
            ["sh", "-c", probe, "_", str(env_file)],
            capture_output=True, text=True, timeout=30, env={**clean, **preset},
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.split()

    assert sourced() == ["10000", "1024", "OFF", str(tmp_path), str(tmp_path), "/etc/abt/imposm-cache.json", "1"]
    mine = {name: f"mine-{index}" for index, name in enumerate(names)}
    assert sourced(**mine) == list(mine.values())


def test_a_large_host_gets_an_imposm_cache_config_with_keys_imposm_reads():
    config = json.loads(call("imposm_cache_config", 512 * GIB_KB))

    assert set(config) <= IMPOSM_DATABASES
    assert "Coords" in config
    for database, options in config.items():
        allowed = IMPOSM_COORDS_OPTIONS if database == "Coords" else IMPOSM_OPTIONS
        assert set(options) <= allowed, database
        assert all(isinstance(value, int) and value > 0 for value in options.values()), database


def test_the_imposm_caches_are_raised_from_the_16_mb_default():
    config = json.loads(call("imposm_cache_config", 512 * GIB_KB))

    for database, options in config.items():
        assert options["CacheSizeM"] >= 512, database
        assert options["MaxOpenFiles"] >= 1024, database
        assert options["MaxFileSizeM"] >= 128, database


def test_a_small_host_keeps_imposms_own_defaults():
    assert call("imposm_cache_config", 32 * GIB_KB) == ""


@pytest.mark.parametrize(
    "mem_kb, expected",
    [
        (2048 * GIB_KB, 1048576),   # never more than 1 GiB
        (512 * GIB_KB, 1048576),
        (256 * GIB_KB, 524288),
        (125 * GIB_KB, 256000),     # a "128 GB" host, as the kernel reports it: 250 MiB
        (32 * GIB_KB, 131072),      # never less than 128 MiB
    ],
)
def test_the_sqlite_built_for_tippecanoe_gets_a_page_cache_sized_to_the_host(mem_kb, expected):
    # tippecanoe and tile-join set no cache pragma, so they run with whatever
    # SQLITE_DEFAULT_CACHE_SIZE their SQLite was compiled with: 2 MB. The
    # cache is per open database, and tile-join opens one per layer, about 62
    # at once: at RAM/512 each they can take an eighth of the host between
    # them, where a flat 1 GiB was half of a 128 GB one.
    assert call("sqlite_cache_kib", mem_kb) == str(expected)
