"""setup_ubuntu.sh sizes Postgres and the kernel from the host's cores and RAM.

It used to pick one of two fixed blocks by RAM alone, so a 64-core / 512 GB
host got the 48-core / 384 GB numbers, and a 16-core / 128 GB host got 44
worker processes. pg_sizing is the function that prints every default; these
tests feed it the two hosts docs/install/performance.md documents, whose
numbers must not move, and the hosts it used to get wrong.
"""

import pytest

from setup_functions import call, needs_bash, run

pytestmark = needs_bash

GIB_KB = 1024 * 1024


def _sizing(nproc: int, mem_kb: int, max_connections: int = 400) -> dict:
    out = call("pg_sizing", nproc, mem_kb, max_connections)
    return dict(line.split("=", 1) for line in out.splitlines())


def test_the_small_reference_host_keeps_its_documented_block():
    sizing = _sizing(8, 32 * GIB_KB)

    assert sizing == {
        "PG_SHARED_BUFFERS": "8GB",
        "PG_EFFECTIVE_CACHE_SIZE": "24GB",
        "PG_MAINTENANCE_WORK_MEM": "2GB",
        "PG_WORK_MEM": "20MB",
        "PG_AUTOVACUUM_WORK_MEM": "1GB",
        "PG_MAX_WORKER_PROCESSES": "10",
        "PG_MAX_PARALLEL_WORKERS": "10",
        "PG_MAX_PARALLEL_WORKERS_PER_GATHER": "4",
        "PG_MAX_PARALLEL_MAINTENANCE_WORKERS": "2",
        "PG_MAX_WAL_SIZE": "8GB",
        "PG_IO_WORKERS": "4",
    }


def test_the_planet_reference_host_keeps_its_documented_block():
    sizing = _sizing(48, 384 * GIB_KB)

    assert sizing == {
        "PG_SHARED_BUFFERS": "96GB",
        "PG_EFFECTIVE_CACHE_SIZE": "192GB",
        "PG_MAINTENANCE_WORK_MEM": "8GB",
        "PG_WORK_MEM": "245MB",
        "PG_AUTOVACUUM_WORK_MEM": "1GB",
        "PG_MAX_WORKER_PROCESSES": "44",
        "PG_MAX_PARALLEL_WORKERS": "40",
        "PG_MAX_PARALLEL_WORKERS_PER_GATHER": "8",
        "PG_MAX_PARALLEL_MAINTENANCE_WORKERS": "8",
        "PG_MAX_WAL_SIZE": "64GB",
        "PG_IO_WORKERS": "12",
    }


def test_a_64_core_512_gb_host_is_sized_past_the_planet_block():
    sizing = _sizing(64, 512 * GIB_KB)

    assert sizing == {
        "PG_SHARED_BUFFERS": "128GB",
        "PG_EFFECTIVE_CACHE_SIZE": "256GB",
        "PG_MAINTENANCE_WORK_MEM": "10GB",
        "PG_WORK_MEM": "256MB",
        "PG_AUTOVACUUM_WORK_MEM": "1GB",
        "PG_MAX_WORKER_PROCESSES": "60",
        "PG_MAX_PARALLEL_WORKERS": "56",
        "PG_MAX_PARALLEL_WORKERS_PER_GATHER": "8",
        "PG_MAX_PARALLEL_MAINTENANCE_WORKERS": "8",
        "PG_MAX_WAL_SIZE": "85GB",
        "PG_IO_WORKERS": "16",
    }


@pytest.mark.parametrize(
    "max_wal_size, expected",
    [
        ("8GB", "2GB"),         # the small block
        ("64GB", "16GB"),       # the planet block
        ("85GB", "21GB"),       # 64 cores, 512 GB
        ("83GB", "20GB"),
        ("128GB", "32GB"),
        ("2GB", "512MB"),       # the quarter isn't a whole GB
        ("32000MB", "8000MB"),
        ("4096", "1024MB"),     # a bare max_wal_size is in MB
        ("1TB", "256GB"),
        ("64 GB", "16GB"),
    ],
)
def test_min_wal_size_is_a_quarter_of_the_max_wal_size_in_use(max_wal_size, expected):
    # It was a quarter of the default max_wal_size, whatever PG_MAX_WAL_SIZE
    # said: with PG_MAX_WAL_SIZE=8GB on the planet host it was 21GB, and
    # Postgres kept more WAL recycled than it would ever let accumulate.
    assert call("pg_min_wal_size", max_wal_size) == expected


def test_a_max_wal_size_that_is_not_a_size_is_an_error():
    result = run("pg_min_wal_size", "plenty")

    assert result.returncode != 0
    assert result.stdout == ""


def test_shared_buffers_is_a_quarter_of_what_the_kernel_reports():
    # A "512 GB" instance reports about 503 GiB: firmware and the kernel keep
    # the rest. A quarter of the nominal figure would be more than a quarter
    # of the RAM there is.
    mem_kb = 527_862_972

    sizing = _sizing(64, mem_kb)

    assert sizing["PG_SHARED_BUFFERS"] == f"{mem_kb // 1024 // 4}MB"
    assert sizing["PG_EFFECTIVE_CACHE_SIZE"] == f"{mem_kb // 1024 // 2}MB"
    assert sizing["PG_MAINTENANCE_WORK_MEM"] == "10GB"
    assert sizing["PG_MAX_WAL_SIZE"] == "83GB"


def test_the_parallel_settings_follow_the_cores_not_the_ram():
    # Finding P5: 128 GB with 16 vCPUs used to get the planet block's 44
    # worker processes.
    sizing = _sizing(16, 128 * GIB_KB)

    assert sizing["PG_MAX_WORKER_PROCESSES"] == "12"
    assert sizing["PG_MAX_PARALLEL_WORKERS"] == "10"
    assert sizing["PG_MAX_PARALLEL_WORKERS_PER_GATHER"] == "8"
    assert sizing["PG_MAX_PARALLEL_MAINTENANCE_WORKERS"] == "4"
    assert sizing["PG_SHARED_BUFFERS"] == "32GB"


def test_a_very_large_host_stops_at_the_caps():
    sizing = _sizing(192, 2048 * GIB_KB)

    assert sizing["PG_SHARED_BUFFERS"] == "128GB"
    assert sizing["PG_MAINTENANCE_WORK_MEM"] == "16GB"
    assert sizing["PG_WORK_MEM"] == "256MB"
    assert sizing["PG_MAX_WAL_SIZE"] == "128GB"
    assert sizing["PG_MAX_PARALLEL_WORKERS_PER_GATHER"] == "8"
    assert sizing["PG_IO_WORKERS"] == "32"


def test_a_small_vm_gets_megabytes_and_the_floors():
    sizing = _sizing(2, 3 * GIB_KB)

    assert sizing["PG_SHARED_BUFFERS"] == "768MB"
    assert sizing["PG_EFFECTIVE_CACHE_SIZE"] == "2304MB"
    assert sizing["PG_WORK_MEM"] == "16MB"
    assert sizing["PG_MAX_WORKER_PROCESSES"] == "10"
    assert sizing["PG_MAX_PARALLEL_WORKERS_PER_GATHER"] == "2"
    assert sizing["PG_IO_WORKERS"] == "4"


def test_work_mem_shrinks_as_max_connections_grows():
    # work_mem is per sort or hash, per backend: a quarter of RAM is spread
    # over the connections the server will accept.
    assert _sizing(48, 384 * GIB_KB, max_connections=800)["PG_WORK_MEM"] == "122MB"


@pytest.mark.parametrize(
    "tier, host_nproc, host_mem_kb, expected",
    [
        ("auto", 64, 527_862_972, "64 527862972"),
        ("planet", 64, 527_862_972, f"48 {384 * GIB_KB}"),
        ("small", 64, 527_862_972, f"8 {32 * GIB_KB}"),
        # A tier's RAM is capped to the host's, or Postgres would not start.
        ("planet", 8, 32_000_000, "48 32000000"),
        ("small", 2, 4_000_000, "8 4000000"),
        # MemTotal could not be read: the small block, as before.
        ("auto", 64, "", f"8 {32 * GIB_KB}"),
        ("planet", 64, "", f"48 {384 * GIB_KB}"),
    ],
)
def test_the_tier_picks_the_host_the_sizing_is_for(tier, host_nproc, host_mem_kb, expected):
    assert call("sizing_inputs", tier, host_nproc, host_mem_kb) == expected


def test_an_unknown_tier_is_refused():
    assert run("sizing_inputs", "huge", 64, 527_862_972).returncode != 0


@pytest.mark.parametrize(
    "mem_kb, expected",
    [
        (32 * GIB_KB, 131072),         # 128 MB
        (384 * GIB_KB, 1572864),       # 1.5 GB
        (512 * GIB_KB, 2097152),       # 2 GB
        (2048 * GIB_KB, 2097152),      # capped
    ],
)
def test_min_free_kbytes_is_ram_over_256_up_to_2_gb(mem_kb, expected):
    assert call("vm_min_free_kbytes", mem_kb) == str(expected)


@pytest.mark.parametrize(
    "mode, shared_buffers_kb, wanted",
    [
        ("try", 128 * GIB_KB, True),
        ("try", 32 * GIB_KB, True),
        # Under 32 GB the page tables are small; not worth pinning the RAM.
        ("try", 8 * GIB_KB, False),
        ("on", 8 * GIB_KB, True),
        ("off", 128 * GIB_KB, False),
    ],
)
def test_huge_pages_are_reserved_for_a_large_shared_buffers(mode, shared_buffers_kb, wanted):
    assert (run("huge_pages_wanted", mode, shared_buffers_kb).returncode == 0) is wanted
