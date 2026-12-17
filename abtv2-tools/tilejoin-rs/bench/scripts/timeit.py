#!/usr/bin/env python3
"""Run one command and record wall time, CPU time and peak RSS.

usage: timeit.py <results.tsv> <label> [--size FILE] -- <command...>

Stands in for `/usr/bin/time -l`: inside the sandboxed shell the benchmark
ran in, that tool fails on `sysctl kern.clockrate` and prints no resource
lines. The
numbers here come from the same place its numbers do, the rusage that
wait4() returns for the child (ru_maxrss is bytes on macOS).
"""
import os
import sys
import time

args = sys.argv[1:]
tsv, label = args[0], args[1]
rest = args[2:]
size_file = None
if rest[0] == "--size":
    size_file, rest = rest[1], rest[2:]
assert rest[0] == "--"
cmd = rest[1:]

log = open(tsv + ".log", "ab")
log.write(f"\n### {label}: {' '.join(cmd)[:2000]}\n".encode())
log.flush()
t0 = time.perf_counter()
pid = os.fork()
if pid == 0:
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    os.execvp(cmd[0], cmd)
_, status, ru = os.wait4(pid, 0)
wall = time.perf_counter() - t0
rc = os.waitstatus_to_exitcode(status)
size = os.path.getsize(size_file) if size_file and os.path.exists(size_file) else -1
row = [label, f"{wall:.2f}", f"{ru.ru_utime:.2f}", f"{ru.ru_stime:.2f}", f"{ru.ru_utime + ru.ru_stime:.2f}",
       f"{ru.ru_maxrss / 2**20:.0f}", str(size), str(rc)]
new = not os.path.exists(tsv)
with open(tsv, "a") as f:
    if new:
        f.write("label\twall_s\tuser_s\tsys_s\tcpu_s\tpeak_rss_mib\tout_bytes\trc\n")
    f.write("\t".join(row) + "\n")
print("\t".join(row), flush=True)
sys.exit(rc)
