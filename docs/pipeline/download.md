# Download

`download` is the first pipeline stage. It fetches the raw OpenStreetMap PBF extract
and/or the auxiliary source files listed under `--schema-dir`'s `import/aux_data/`,
staging them under `--working-dir` for the [`import`](import.md) stage to load into
PostgreSQL. A rerun leaves alone every file that's already in place: see
[What reruns skip](../overview/working-directory.md#what-reruns-skip).

```bash
python abt-tools.py download -w <working_dir> -s <schema_dir> -d {osm,aux,all} [-n workers] [-k osm_key] \
  [--aux-cache s3://bucket/prefix] [--update-aux-cache] [--data-version YYYY-MM-DD.N]
```

## Flags

| Flag | Required | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | yes | — | Root directory for downloaded/extracted data; created automatically if missing. |
| `-s`, `--schema-dir` | yes | — | Schema/config directory (`--schema-dir` of [`rbt-schema`](../schema/index.md)). |
| `-d`, `--data-type` | yes | — | `osm`, `aux`, or `all`. `osm` downloads the Geofabrik/planet PBF; `aux` downloads (and extracts, if zipped) every source under `import/aux_data/`, in parallel across `-n` workers; `all` downloads both at once: the OSM extract on a thread of its own, alongside the aux sources on all `-n` workers. |
| `-n`, `--num-workers` | no | scaled to host CPU count, minimum 4 | Parallel workers for the aux sources; each worker downloads a source and then extracts it if it's zipped. Has no effect on the OSM download, which is always a single stream (or, for `-k planet`, a single coordinated `aria2c` invocation — see below). |
| `-k`, `--osm-key` | no | **`planet`** | Geofabrik extract key (e.g. `norway`) or `planet` for a full-planet PBF. |
| `--aux-cache` | no | none (or `ABT_AUX_CACHE`) | Where the [aux cache](#aux-cache) is, as `s3://bucket/prefix`. An aux source whose own download fails is taken from the newest snapshot there that holds it. |
| `--update-aux-cache` | no | off | Uploads each aux download to `<aux-cache>/<data version>/`. Needs `--aux-cache`. The only thing `download` writes to S3. |
| `--data-version` | no | today's UTC date plus `.0` (or `ABT_DATA_VERSION`) | The snapshot `--update-aux-cache` uploads to, as `YYYY-MM-DD.N`. |

!!! warning "`-k`/`--osm-key` defaults to `planet`"
    Omitting `-k` downloads the entire planet PBF, not a small extract. Always pass an
    explicit Geofabrik key (e.g. `-k norway`) unless a full-planet download is actually
    intended — see the [Norway walkthrough](../walkthroughs/norway.md) for a small-extract
    example and the [Planet walkthrough](../walkthroughs/planet.md) for the full build.

## Notable behavior & edge cases

- **Skips existing files.** `download` only fills in what's missing under
  `--working-dir`, so re-running it after a partial or interrupted run resumes
  rather than restarting. To fetch one file again, delete it and rerun.
- **Each zipped aux source is extracted as soon as it downloads**, by the same
  worker. If its download fails, the run summary records its extraction as
  `not attempted (download failed)`.
- **`-d all` overlaps the OSM download with the aux downloads.** Run
  `download -d osm` and then `download -d aux` to keep them apart.
- **`-k planet` goes through `aria2c`, not a plain HTTP GET.** Geofabrik extracts
  publish exactly one URL each, so any non-`planet` key keeps using the original
  single-stream `requests` downloader. For `planet` specifically,
  `abt/download/planet_mirrors.py` queries the public planet mirrors it knows
  concurrently, cross-checks their reported MD5/date/size to agree on one current
  file, and hands every URL serving it to `aria2c` at once — which downloads
  segments from all of them in parallel, aggregating their bandwidth instead of
  being capped by any single mirror.
- **MD5 verification is mandatory for `planet`.** If the mirrors can't be
  reconciled into one trustworthy hash, the download fails outright rather than
  proceeding unverified.
- **`aria2c` reserves the planet file with `fallocate`.** `download` passes
  `--file-allocation=falloc`, so the 80+ GB file is reserved at once instead
  of being written out as zeros first (`aria2c`'s default), and
  `--disk-cache=64M`, so the segments reach the disk in larger writes. ext4,
  XFS and btrfs support `fallocate`. Where the working directory's filesystem
  doesn't (NFS before 4.2, most FUSE mounts), `aria2c` stops with a
  `fallocate` error: set `ABT_ARIA2_FILE_ALLOCATION` to `prealloc`, `trunc` or
  `none` in the environment and rerun.
- **Requires the `aria2` package — but only for `-k planet`.** `setup_ubuntu.sh`
  installs it as part of provisioning; see [Ubuntu Setup](../install/ubuntu.md).
  A non-`planet` download has no `aria2c` dependency.

!!! tip "Confirming a Geofabrik key"
    The full set of valid `-k`/`--osm-key` values is Geofabrik's live index at
    `https://download.geofabrik.de/index-v1.json` (each entry's `id` field is a
    valid key); the corresponding PBF is published at
    `https://download.geofabrik.de/<id>-latest.osm.pbf`. For the error an unknown
    key gives, see [Troubleshooting](../reference/troubleshooting.md#geofabrik-keys).

## Aux cache

The aux sources are other people's servers. When one is down this stage fails, and
nothing after it can run. `--aux-cache` names a place in S3 where earlier runs left
what they downloaded, as dated snapshots:

```text
s3://releasable-basemap-tiles/aux-cache/
└── <data version>/    one snapshot per run that passed --update-aux-cache
    └── <file>         each remote source's file as downloaded, never its extraction
```

### Reading it

With `--aux-cache`, a source whose own download fails after its retries is taken from
the newest snapshot that holds it. Its task is still `SUCCESS`, with a `message` in
`summary.json`, and the stage ends by listing every file that is such a copy:

```text
--- WARNING: 1 aux source is a cached copy, because its own host failed ---
  Populated_Places.zip: taken from the S3 cache: snapshot 2026-11-16.0, fetched from its source 2026-11-16T03:10:22Z (source failed: ...)
```

The exit code stays 0, so the build carries on with an older file for that source.

- A source that no snapshot holds, or a cache that can't be read (no AWS credentials,
  say), fails as it does without a cache. Its error gives both reasons.
- A source that answers is never looked up, so a run in which every source answers
  needs no credentials.
- Only a download that fails falls back. A source that answers `200` with the wrong
  content isn't detected here: a zip that won't extract fails the stage, and anything
  subtler shows up at `import` or later.

`download` skips a file that's already in place, so a cached copy stays until you
delete it. With a cache, each file it fetches gets a `.<file>.source.json` beside it
that says whether it came from the source or the cache, and when. A rerun reads that
record and repeats the warning: the source may be back, but the file on disk is still
the copy. See [Troubleshooting](../reference/troubleshooting.md#download-and-import)
for how to replace it.

### Writing it

With `--update-aux-cache` as well, each remote source's file is uploaded to
`<aux-cache>/<data version>/` once it has downloaded and, if zipped, extracted.
Unpacking is the first proof that a `200` response was the file and not an error page.

- A file the snapshot already holds at the same size isn't sent again, so a rerun
  uploads nothing.
- A cached copy is uploaded too, so every snapshot holds every source, and a release's
  aux inputs are all under its data version.
- A failed upload fails the stage. A cache that quietly stops being refreshed is found
  out on the day it's needed.
- Nothing is ever deleted. The stage ends by naming the snapshots older than the
  newest three, for someone to delete by hand.

Each object's S3 metadata says where its bytes are from:

| Metadata | Holds |
|---|---|
| `source-url` | The source's `url`. |
| `fetched-at` | When the bytes left that URL, in UTC. For a file downloaded before the cache was in use, the file's own timestamp. |
| `carried-from` | Only on a cached copy: the snapshot whose run fetched the bytes. |

### What isn't cached

- A `local_path` source, which is in the schema already.
- The OSM extract.
- A source whose config sets [`"cache": false`](../schema/aux-data.md).

### Credentials and `init.sh`

The cache uses the AWS credentials `boto3` finds and marks every request Requester
Pays, as the [release bucket](publish.md#the-release-layout) needs.
[`init.sh`](../walkthroughs/init-sh.md) passes `--aux-cache` on every run, by default
`$ABT_S3_BUCKET_PREFIX/aux-cache`, and `--update-aux-cache` only with `--publish`.

!!! warning "`--update-aux-cache` writes to the bucket you name"
    To try it, point `--aux-cache` at a scratch prefix. The default location is in the
    bucket every consumer of the release reads.

## See also

- [Norway walkthrough](../walkthroughs/norway.md) — full worked example against a
  small Geofabrik extract.
- [Planet walkthrough](../walkthroughs/planet.md) — full worked example of a
  planet-scale `-k planet` build.
- [Ubuntu Setup](../install/ubuntu.md) — installs the `aria2` package this stage
  needs for `-k planet`.
- [Auxiliary Data](../schema/aux-data.md) — the `import/aux_data/*.json` config
  format this stage downloads sources for.
- [Working Directory](../overview/working-directory.md) — where the downloads land,
  and what a rerun skips.
- [Troubleshooting](../reference/troubleshooting.md#download-and-import) — a planet
  download by accident, a failed source, a cached copy to replace.
- [Import](import.md) — the next pipeline stage, which loads what `download` fetched.
