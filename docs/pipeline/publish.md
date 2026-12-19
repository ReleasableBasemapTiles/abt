# Publish

`publish` puts a finished build into the RBT release layout in S3. It checks the build and the
bucket, prints what it would do, and stops there: **nothing is written without `--execute`**.

```bash
python abt-tools.py publish -w <3857 working_dir> [--destination s3://bucket[/prefix]] \
  [--styles-version X.Y.Z] [--schema-version X.Y.Z] [--data-version YYYY-MM-DD.N] \
  [--sha256] [--preflight | --execute | --find-styles-version]
```

A release is EPSG:3857, EPSG:3395 and EPSG:4087 together, so the command publishes all three or
none. `-w` is the 3857 build's working directory, and the other two are read from
`<working_dir>-3395` and `<working_dir>-4087`, as [`init.sh`](../walkthroughs/init-sh.md) names
them.

## The release layout

```text
s3://releasable-basemap-tiles/
├── latest/                    newest release only
│   ├── manifest.json          written last
│   ├── 3857/RBT.mbtiles, RBT.pmtiles, TERRAIN.mbtiles, TERRAIN.pmtiles
│   ├── 3395/RBT.btis,    TERRAIN.btis
│   └── 4087/RBT.mbtiles, RBT.pmtiles, TERRAIN.mbtiles, TERRAIN.pmtiles
└── releases/<data version>/   previous releases, same layout, with manifest.json
```

| Published as | Built from |
|---|---|
| `3857/RBT.mbtiles`, `4087/RBT.mbtiles`, `3395/RBT.btis` | that projection's `bundled/joined.mbtiles` |
| `3857/RBT.pmtiles`, `4087/RBT.pmtiles` | that projection's `bundled/joined.pmtiles`, from the [`pmtiles`](pmtiles.md) stage |
| `TERRAIN.*` | nothing here. See [TERRAIN](#terrain). |

`latest/manifest.json` is what says `latest/` is complete. It leaves `latest/` before anything
else moves and is written back last, so a reader never finds a manifest that describes files
being replaced. Read the manifest first, and treat a `latest/` without one as a publish in
progress.

The same bucket also holds `aux-cache/<data version>/`, the [aux cache](download.md#aux-cache)
that `download` keeps. It isn't part of the release layout: `publish` neither reads nor writes
it, and `init.sh --publish` fills it at `[1/7]`.

!!! note "The bucket is Requester Pays"
    `s3://releasable-basemap-tiles` charges requests and transfer to the caller, so anonymous
    requests are refused. `publish` sends `RequestPayer=requester` on every call. To read the
    bucket yourself, pass `--request-payer requester` to `aws s3 cp` or `aws s3api`.

## Flags

| Flag | Environment variable | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | — | required | The 3857 build's working directory. |
| `--destination` | `ABT_S3_BUCKET_PREFIX` | `s3://releasable-basemap-tiles` | Root of the release layout, as `s3://bucket` or `s3://bucket/prefix`. |
| `--styles-version` | `ABT_STYLES_VERSION` | — | Semver version of the styles this release goes with, for the manifest. Required with `--execute` and `--preflight`. A leading `v` is dropped. `init.sh` fills it in with `--find-styles-version` when it isn't set. |
| `--schema-version` | `ABT_SCHEMA_VERSION` | this checkout's `git describe --tags` | Semver version of the schema the release was built from, for the manifest. A leading `v` is dropped. |
| `--data-version` | `ABT_DATA_VERSION` | the version the bundles carry | The release's data version, `YYYY-MM-DD.N`. When given, the bundles must carry it. |
| `--sha256` | — | off | Records a SHA-256 for each uploaded file in the manifest. Reads every file once more, before anything is written. |
| `--preflight` | — | off | Only checks the bucket, without reading the build. |
| `--execute` | — | off | Publishes. Without it the command is a dry run. |
| `--find-styles-version` | — | off | Only prints the styles version to publish with on stdout; see [The styles version](#the-styles-version). Reads the bucket, writes nothing. |

## What it checks

On the build, before it contacts S3:

- All five files exist: a bundle for each projection, and an archive for 3857 and 4087.
- Every bundle carries the same `version` row (see
  [Bundler](bundler.md#notable-behavior-edge-cases)), and it's a data version.
- Each bundle carries the `crs` row its projection calls for: none for 3857, `EPSG:<srs>` for
  the others.
- Each archive is a PMTiles file and is no older than the bundle beside it. An older one means
  the bundler ran again and the `pmtiles` stage didn't.

On the bucket, read-only:

- `latest/` doesn't hold tiles without a manifest, which is what an interrupted publish leaves.
  A `latest/` that holds only `TERRAIN.*` is fine: that's a bucket before its first release.
- The data version isn't the one in `latest/`, isn't under `releases/`, and isn't older than
  the one in `latest/`. Versions are compared by date and counter, so `2026-12-16.00` is
  `2026-12-16.0`.
- `releases/<version in latest/>/` doesn't exist yet, so moving `latest/` there can't merge two
  copies of a release.

Every failed check is reported and the command exits 1. The dry run then prints the AWS
identity in use, each object that would move to `releases/`, each file that would be uploaded,
and the sizes.

A dry run that can't read the bucket (no credentials, no access, no network) still checks the build, prints
the upload half of the plan with a warning, and exits 0. `--preflight` and `--execute` fail
instead.

`--preflight` runs only the bucket checks, plus the styles and schema versions, so it can run
before a build exists. `init.sh --publish` runs it before it starts a multi-day build. Without
`--data-version` or `ABT_DATA_VERSION` it checks today's UTC date with `.0`, the bundler's own
default.

## The styles version

`--find-styles-version` prints the styles version a release should go with when none is
given, so `init.sh --publish` can run without `ABT_STYLES_VERSION`. It looks in two places,
in order:

1. The `styles` field of `latest/manifest.json` in the destination, so a release goes with
   the same styles as the one it replaces.
2. The `metadata["version:info"]["style:version"]` field of
   `https://tileserver.releasablebasemaptiles.io/styles/RBT-GRAY/style.json`. This is used
   when `latest/` has no manifest (the first publish to a bucket), or when the manifest's
   value isn't usable.

The version goes to stdout and where it came from goes to stderr. If neither place has a
semver version, the command exits 1 and says why for each. When a release needs newer
styles than the one before it, set `ABT_STYLES_VERSION`: a value that is set is always used.

## What `--execute` does

In this order:

1. Copies `latest/manifest.json` to `releases/<previous version>/` and deletes it from
   `latest/`.
2. Copies every other object in `latest/` to `releases/<previous version>/`, server-side, and
   checks each copy's size.
3. Deletes the previous `RBT.*` objects from `latest/`. This happens only after every copy has
   succeeded, so a failed copy leaves `latest/` whole. `TERRAIN.*` isn't deleted.
4. Uploads the five new files to `latest/` and checks each one's size.
5. Writes `latest/manifest.json`.

Nothing is ever deleted from `releases/`. When there are more than three past releases, the
plan names the oldest as candidates to delete by hand.

## The manifest

```json
{
  "manifestVersion": 1,
  "version": "2026-12-16.0",
  "date": "2026-12-16",
  "schema": "2.2.1",
  "styles": "1.4.0",
  "projections": {
    "3395": {
      "name": "WGS 84 / World Mercator",
      "files": {
        "RBT.btis": { "bytes": 104857600000 },
        "TERRAIN.btis": { "bytes": 322122547200 }
      }
    },
    "3857": { "name": "WGS 84 / Pseudo-Mercator", "files": { "...": {} } },
    "4087": { "name": "WGS 84 / World Equidistant Cylindrical", "files": { "...": {} } }
  }
}
```

- `version` is the data version, and `date` is its date part.
- `files` lists what `latest/<srs>/` holds when the manifest is written, with each size as S3
  reports it. That includes `TERRAIN.*`.
- With `--sha256`, each uploaded file also gets a `sha256`. A carried-forward TERRAIN file keeps
  the hash the previous manifest gave it, as long as its size still matches. A publish that
  starts from a `latest/` with no manifest, as the re-run after an interrupted one does, has no
  hash to carry, and its manifest gives TERRAIN sizes only.

## TERRAIN

Nothing in this repository builds the terrain tilesets, and `publish` never uploads them. It
carries them forward: the `TERRAIN.*` objects in `latest/` stay where they are, and each is
copied once into the outgoing release, so every release under `releases/` is complete.

To change the terrain, put the new `TERRAIN.*` files in `latest/<srs>/` by hand before you
publish. The next release's manifest records whatever is there. If a `TERRAIN.*` file is missing
from `latest/`, the plan warns and the manifest leaves it out.

## Credentials

`publish` uses boto3's default credential chain: environment variables, a profile, or an
instance role. Long-lived keys work; no session token is required. The identity needs
`s3:ListBucket` on the bucket and `s3:GetObject`, `s3:PutObject` and `s3:DeleteObject` on its
objects.

## If a publish stops part-way

Nothing is retried or undone automatically, and the command prints the cases below when it
stops. Look at `latest/manifest.json` before you change anything. A failed request doesn't mean
the manifest is gone: S3 can apply a write and lose the answer.

- **`latest/manifest.json` names the new version.** The publish finished, and only the answer
  to its last write was lost. There's nothing to do.
- **`latest/manifest.json` still names the previous version.** Nothing in `latest/` was changed.
  Delete `releases/<previous version>/`, which holds a partial copy, and run `publish --execute`
  again.
- **`latest/` has no manifest, and `releases/<previous version>/` is complete.** The previous
  release was copied in full before anything was deleted. Delete the `RBT.*` files left in
  `latest/`, leave `TERRAIN.*`, and run `publish --execute` again.
- **`latest/` has no manifest, and `releases/<previous version>/` is incomplete.** `latest/`
  still holds every file of the previous release. Copy
  `releases/<previous version>/manifest.json` back to `latest/manifest.json`, delete
  `releases/<previous version>/`, and run `publish --execute` again.

A first release has no previous version: if `latest/` has no manifest, delete the `RBT.*` files
left there and run `publish --execute` again. Until `latest/` is put right, the next `publish`
refuses to run, because it holds `RBT.*` files and no manifest.

!!! warning "A failed transfer can leave parts in the bucket"
    Files this large are uploaded, and copied, in parts. When such a transfer fails, boto3 asks
    S3 to abort it, but that one request isn't marked requester-pays, and S3 refuses an unmarked
    request from any account but the bucket owner's. The parts already sent then stay in the
    bucket: no object listing shows them, and the bucket owner pays to store them. List them
    with `aws s3api list-multipart-uploads --bucket releasable-basemap-tiles --request-payer
    requester` and remove each with `aws s3api abort-multipart-upload`, or give the bucket a
    lifecycle rule that aborts incomplete multipart uploads.

## Run summary

Once the build has passed its checks, `publish` writes
[`summary.json`](../operate/working-directory.md#summaryjson) under `logs/<run_id>/` in the
3857 working directory. It holds one task, named after the data version: in stage `plan` for a
dry run, and in stage `publish` with `--execute`. `--preflight` reads no build and writes no
summary, and neither does a run that stops at the checks on the build.

## Examples

```bash
# Dry run against the default bucket
python abt-tools.py publish -w /rbt/run-planet

# Publish
python abt-tools.py publish -w /rbt/run-planet --styles-version 1.4.0 --execute

# Try the whole flow against a scratch prefix first
python abt-tools.py publish -w /rbt/run-planet --destination s3://my-bucket/rbt-test \
  --styles-version 1.4.0 --execute
```

## See also

- [PMTiles](pmtiles.md) — builds the archives this command uploads.
- [init.sh Orchestrator](../walkthroughs/init-sh.md) — runs this command as its last step.
- [Bundler](bundler.md) — sets the data version each bundle carries.
- [Troubleshooting](../operate/troubleshooting.md#pmtiles-and-publish) — a `latest/` with
  no manifest, `AccessDenied`, bundles with different data versions.
