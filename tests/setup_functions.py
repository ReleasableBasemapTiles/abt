"""Calls one function of setup_ubuntu.sh on its own.

The script reconfigures the host it runs on (sysctl, a systemd unit, initdb),
so no test runs it. Everything it decides from the host's cores, RAM, storage
and package index sits in functions that read their arguments or stdin and
print their answer. Each is lifted out with sed, the way
test_setup_role_sql.py lifts pg_role_sql, and called here with made-up hosts.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Sequence

import pytest

SETUP_SH = Path(__file__).resolve().parents[1] / "setup_ubuntu.sh"

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

# A function is lifted from its `name() {` line to the first `}` in column 0,
# so it must not hold one before its end. `uses` names the other functions it
# calls, lifted the same way.
#
# The sed program is built in a variable first. Written inline, inside
# "$(...)", macOS's bash 3.2 brace-expands its `{...,...}` and hands sed two
# broken programs.
_LIFT = """
script="$1"; shift
names="$1"; shift
for name in $names; do
    program="/^${name}() {\\$/,/^}\\$/p"
    eval "$(sed -n "$program" "$script")"
done
"$@"
"""


def run(function: str, *args: object, stdin: str = "", uses: Sequence[str] = ()) -> subprocess.CompletedProcess:
    names = " ".join([*uses, function])
    result = subprocess.run(
        ["bash", "-c", _LIFT, "_", str(SETUP_SH), names, function, *[str(a) for a in args]],
        input=stdin, capture_output=True, text=True, timeout=30,
    )
    # 127 is bash's "command not found": the function was renamed or removed.
    # A test that expects a refusal must not pass on that.
    assert result.returncode != 127, f"{function} is not a function in setup_ubuntu.sh: {result.stderr}"
    return result


def call(function: str, *args: object, stdin: str = "", uses: Sequence[str] = ()) -> str:
    """The function's stdout, with the trailing newline dropped. Fails the test if it failed."""
    result = run(function, *args, stdin=stdin, uses=uses)
    assert result.returncode == 0, f"{function} exited {result.returncode}: {result.stderr}"
    return result.stdout.rstrip("\n")
