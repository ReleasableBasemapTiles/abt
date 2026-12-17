"""The Tests workflow tests every Rust crate, and keys each cargo cache on
the compiler and on the crate.

A cache holds a crate's target/, which only the rustc that wrote it can
reuse. Keyed on Cargo.lock alone, the first run after a stable release
restored the old target/, rebuilt every crate, and saved nothing because its
key had hit: so did every run after it, until Cargo.lock next changed.

With two crates the keys must also differ between them. Two jobs saving
under one key would each restore the other's target/, find nothing of their
own in it, and the first to finish would keep the other from saving.
"""

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "tests.yml"

# Every crate in the tree. A crate added later with no job of its own fails
# test_every_crate_has_a_job_that_tests_it.
CRATES = sorted(p.parent.relative_to(REPO).as_posix() for p in REPO.glob("abtv2-tools/*/Cargo.toml"))


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _cache_index(steps):
    """The index of the step that caches a target/ directory, or None."""
    for index, step in enumerate(steps):
        if str(step.get("uses", "")).startswith("actions/cache@") and "target" in step["with"]["path"]:
            return index
    return None


def _cargo_cache_jobs():
    """`(job id, steps, index of the cache step)` for every job that caches a target/."""
    found = []
    for job_id, job in _jobs().items():
        index = _cache_index(job["steps"])
        if index is not None:
            found.append((job_id, job["steps"], index))
    return found


def _job_for(crate):
    """The steps of the job whose commands run in `crate`."""
    for job in _jobs().values():
        if job.get("defaults", {}).get("run", {}).get("working-directory") == crate:
            return job["steps"]
    raise AssertionError(f"no job of the Tests workflow runs in {crate}")


def _compiler_version_output(steps, cache_index):
    """The `steps.<id>.outputs.<name>` an earlier step fills from `rustc --version`."""
    for step in steps[:cache_index]:
        written = re.search(r'echo "(\w+)=\$\(rustc --version[^"]*\)" >> "\$GITHUB_OUTPUT"', step.get("run", ""))
        if written and "id" in step:
            return f"steps.{step['id']}.outputs.{written.group(1)}"
    raise AssertionError("no step before the cache records `rustc --version` as an output")


def _key_prefix(key):
    """A cache key up to the Cargo.lock hash that ends it."""
    return key.split("${{ hashFiles(")[0]


def test_the_tree_has_both_crates():
    # The tests below are parametrized over CRATES: an empty list would pass
    # them all by running none.
    assert CRATES == ["abtv2-tools/tilejoin-rs", "abtv2-tools/vundler-rs"]


@pytest.mark.parametrize("crate", CRATES)
def test_every_crate_has_a_job_that_tests_it(crate):
    steps = _job_for(crate)

    # --locked: a Cargo.lock that no longer matches Cargo.toml fails here,
    # not on a host that builds the binary for a run.
    assert any(step.get("run", "").strip() == "cargo test --locked" for step in steps)


@pytest.mark.parametrize("crate", CRATES)
def test_a_crates_job_caches_its_own_target_under_its_own_lock_file(crate):
    steps = _job_for(crate)
    cache_index = _cache_index(steps)
    assert cache_index is not None, f"the job for {crate} caches no target/"
    cache = steps[cache_index]["with"]

    assert f"{crate}/target" in cache["path"].split()
    assert f"hashFiles('{crate}/Cargo.lock')" in cache["key"]


@pytest.mark.parametrize("crate", CRATES)
def test_the_cache_key_names_the_compiler_version(crate):
    steps = _job_for(crate)
    cache_index = _cache_index(steps)

    assert _compiler_version_output(steps, cache_index) in steps[cache_index]["with"]["key"]


@pytest.mark.parametrize("crate", CRATES)
def test_a_cache_from_another_compiler_is_never_restored(crate):
    # A restore key without the version would bring back a target/ this
    # compiler rebuilds anyway, and the save after it would carry both.
    steps = _job_for(crate)
    cache_index = _cache_index(steps)
    version = _compiler_version_output(steps, cache_index)

    restore_keys = str(steps[cache_index]["with"].get("restore-keys", "")).splitlines()
    assert restore_keys, "a Cargo.lock change should still reuse this compiler's target/"
    assert all(version in key for key in restore_keys)


def test_every_job_that_caches_a_target_is_a_crates_job():
    # A cache step outside the jobs above would get none of these checks.
    cached = {job_id for job_id, _, _ in _cargo_cache_jobs()}
    crate_jobs = {
        job_id for job_id, job in _jobs().items()
        if job.get("defaults", {}).get("run", {}).get("working-directory") in CRATES
    }

    assert cached == crate_jobs


def test_no_two_jobs_share_a_cache():
    caches = [steps[index]["with"] for _, steps, index in _cargo_cache_jobs()]
    prefixes = [_key_prefix(cache["key"]) for cache in caches]

    assert len(set(prefixes)) == len(prefixes), f"two jobs save under the same key: {prefixes}"
    # A restore key is a prefix match, so one job's must not reach another
    # job's saved caches either.
    for cache, own in zip(caches, prefixes):
        for restore_key in str(cache.get("restore-keys", "")).splitlines():
            reached = [prefix for prefix in prefixes if prefix.startswith(restore_key) or restore_key.startswith(prefix)]
            assert reached == [own], f"restore key {restore_key!r} matches the caches of {reached}"
