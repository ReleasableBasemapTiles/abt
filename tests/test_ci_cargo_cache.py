"""The Tests workflow's cargo cache must be keyed on the compiler.

The cache holds vundler-rs/target/, which only the rustc that wrote it can
reuse. Keyed on Cargo.lock alone, the first run after a stable release
restored the old target/, rebuilt every crate, and saved nothing because its
key had hit: so did every run after it, until Cargo.lock next changed.
"""

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "tests.yml"


def _cargo_cache_job():
    """The steps of the job that caches target/, and the index of that step."""
    for job in yaml.safe_load(WORKFLOW.read_text())["jobs"].values():
        for index, step in enumerate(job["steps"]):
            if str(step.get("uses", "")).startswith("actions/cache@") and "target" in step["with"]["path"]:
                return job["steps"], index
    raise AssertionError("no actions/cache step holds a target/ directory")


def _compiler_version_output(steps, cache_index):
    """The `steps.<id>.outputs.<name>` an earlier step fills from `rustc --version`."""
    for step in steps[:cache_index]:
        written = re.search(r'echo "(\w+)=\$\(rustc --version[^"]*\)" >> "\$GITHUB_OUTPUT"', step.get("run", ""))
        if written and "id" in step:
            return f"steps.{step['id']}.outputs.{written.group(1)}"
    raise AssertionError("no step before the cache records `rustc --version` as an output")


def test_the_cache_key_names_the_compiler_version():
    steps, cache_index = _cargo_cache_job()

    assert _compiler_version_output(steps, cache_index) in steps[cache_index]["with"]["key"]


def test_a_cache_from_another_compiler_is_never_restored():
    # A restore key without the version would bring back a target/ this
    # compiler rebuilds anyway, and the save after it would carry both.
    steps, cache_index = _cargo_cache_job()
    version = _compiler_version_output(steps, cache_index)

    restore_keys = str(steps[cache_index]["with"].get("restore-keys", "")).splitlines()
    assert restore_keys, "a Cargo.lock change should still reuse this compiler's target/"
    assert all(version in key for key in restore_keys)
