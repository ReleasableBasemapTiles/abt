"""setup_ubuntu.sh rebuilds abt-tilejoin when the files cargo builds it from
have changed, and keeps the installed binary otherwise. It tells the two
apart by a hash of those files.

`.cargo/config.toml` has to be one of them. It holds the SQLite compile
flags that took a 16-thread join from 25.1 s to 6.8 s, and nothing under
`src/` changes when they do: a hash of the sources alone would keep a binary
built with the old flags.

tilejoin_source_hash is the function that prints the hash. It is lifted out
of the script and called on a made-up crate, since the script itself
reconfigures the host it runs on.
"""

import shutil
from pathlib import Path

import pytest

from setup_functions import call, needs_bash

pytestmark = [
    needs_bash,
    pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs sha256sum"),
]


def _crate(root: Path) -> Path:
    crate = root / "tilejoin-rs"
    (crate / "src").mkdir(parents=True)
    (crate / ".cargo").mkdir()
    (crate / "Cargo.toml").write_text('[package]\nname = "abt-tilejoin"\n')
    (crate / "Cargo.lock").write_text("version = 4\n")
    (crate / "src" / "main.rs").write_text("fn main() {}\n")
    (crate / ".cargo" / "config.toml").write_text('[env]\nLIBSQLITE3_FLAGS = "-DA"\n')
    return crate


def _hash(crate: Path) -> str:
    return call("tilejoin_source_hash", crate)


def test_the_hash_is_a_sha256_and_the_same_on_every_call(tmp_path):
    crate = _crate(tmp_path)

    first = _hash(crate)

    assert len(first) == 64 and set(first) <= set("0123456789abcdef")
    assert _hash(crate) == first


@pytest.mark.parametrize("changed", [
    "Cargo.toml",
    "Cargo.lock",
    "src/main.rs",
    ".cargo/config.toml",
])
def test_a_change_to_a_file_cargo_builds_from_changes_the_hash(tmp_path, changed):
    crate = _crate(tmp_path)
    before = _hash(crate)

    with (crate / changed).open("a") as f:
        f.write("# changed\n")

    assert _hash(crate) != before


def test_a_new_source_file_changes_the_hash(tmp_path):
    crate = _crate(tmp_path)
    before = _hash(crate)

    (crate / "src" / "merge.rs").write_text("pub fn merge() {}\n")

    assert _hash(crate) != before


def test_build_output_and_the_bench_harness_do_not_change_the_hash(tmp_path):
    """A build writes target/, and bench/ is scripts and recorded results:
    hashing either would rebuild on every run, or on a README edit."""
    crate = _crate(tmp_path)
    before = _hash(crate)

    (crate / "target" / "release").mkdir(parents=True)
    (crate / "target" / "release" / "abt-tilejoin").write_bytes(b"\x7fELF")
    (crate / "bench").mkdir()
    (crate / "bench" / "README.md").write_text("# bench\n")
    (crate / "tests").mkdir()
    (crate / "tests" / "cli.rs").write_text("#[test] fn t() {}\n")

    assert _hash(crate) == before


def test_the_hash_does_not_depend_on_where_it_is_called_from(tmp_path, monkeypatch):
    crate = _crate(tmp_path)
    before = _hash(crate)

    monkeypatch.chdir(tmp_path)

    assert _hash(crate) == before
