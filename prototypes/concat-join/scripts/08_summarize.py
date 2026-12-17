#!/usr/bin/env python3
"""Turn bench.tsv (+ bench.tsv.log) into the tables of the report.

usage: 08_summarize.py data/<set>/out/bench.tsv
"""
import collections
import json
import statistics
import sys

tsv = sys.argv[1]
rows = []
with open(tsv) as f:
    header = f.readline().rstrip("\n").split("\t")
    for line in f:
        rows.append(dict(zip(header, line.rstrip("\n").split("\t"))))

# the spike's own JSON report for each run, by label
reports = {}
label = None
with open(tsv + ".log", errors="replace") as f:
    for line in f:
        if line.startswith("### "):
            label = line[4:].split(": ", 1)[0]
        elif line.startswith('{"') and label:
            reports[label] = json.loads(line)

groups = collections.OrderedDict()
for r in rows:
    key = r["label"].rsplit("|run", 1)[0]
    groups.setdefault(key, []).append(r)


def fmt(vals, prec=1):
    return " / ".join(f"{float(v):.{prec}f}" for v in vals)


print("| tool / config | threads | wall s (each run) | median | user+sys CPU s (each run) | peak RSS MiB | output bytes |")
print("|---|---|---|---|---|---|---|")
med = {}
for key, rs in groups.items():
    parts = key.split("|")
    threads = next(p for p in parts if p.startswith("t=")).removeprefix("t=")
    name = " ".join(p for p in parts if not p.startswith("t="))
    walls = [float(r["wall_s"]) for r in rs]
    med[key] = statistics.median(walls)
    bad = [r["rc"] for r in rs if r["rc"] != "0"]
    sizes = sorted({r["out_bytes"] for r in rs})
    print(f"| {name} | {threads} | {fmt(walls, 2)} | {med[key]:.2f} | {fmt([r['cpu_s'] for r in rs])} | "
          f"{fmt([r['peak_rss_mib'] for r in rs], 0)} | {' / '.join(sizes)} |" + (f" rc={bad}" if bad else ""))

print("\nspeedup over tile-join at the same thread setting (median wall / median wall; CPU = median user+sys):")
tj = {k.split("|")[1].split("(")[0]: (med[k], statistics.median(float(r["cpu_s"]) for r in rs))
      for k, rs in groups.items() if k.startswith("tile-join")}
tj = {k.replace("t=unset", "t=" + next((p.split("(")[1].rstrip(")") for g in groups for p in g.split("|") if p.startswith("t=unset(")), "?")): v
      for k, v in tj.items()}
print("| config | threads | wall speedup | CPU ratio |")
print("|---|---|---|---|")
for key, rs in groups.items():
    if key.startswith("tile-join"):
        continue
    t = next(p for p in key.split("|") if p.startswith("t="))
    if t in tj:
        cpu = statistics.median(float(r["cpu_s"]) for r in rs)
        print(f"| {' '.join(p for p in key.split('|') if not p.startswith('t='))} | {t[2:]} | {tj[t][0] / med[key]:.1f}x | {tj[t][1] / cpu:.1f}x |")

print("\nwhere the spike's time goes (first run of each config; seconds):")
print("| config | threads | wall | read | gunzip | layer check | gzip | workers blocked on writer | writer: insert | writer: index | enumerate |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for key, rs in groups.items():
    rep = reports.get(rs[0]["label"])
    if not rep:
        continue
    w, p = rep["wall_s"], rep["worker_thread_seconds_summed"]
    t = next(q for q in key.split("|") if q.startswith("t="))[2:]
    print(f"| {' '.join(q for q in key.split('|') if not q.startswith('t='))} | {t} | {w['total']:.2f} | {p['read']:.1f} | {p['gunzip']:.1f} | "
          f"{p['layer_check']:.1f} | {p['gzip']:.1f} | {p['blocked_on_writer']:.1f} | {w['writer_insert']:.2f} | {w['writer_create_index']:.2f} | {w['enumerate']:.2f} |")
print("(read / gunzip / layer check / gzip / blocked are summed over the worker threads; the writer columns are one thread's wall time)")
