# PMTiles

`pmtiles` converts the bundle that [`bundler`](bundler.md) wrote into a single-file
[PMTiles](https://docs.protomaps.com/pmtiles/) archive, which a client can read over HTTP range
requests without a tile server. It runs the `pmtiles` CLI
([protomaps/go-pmtiles](https://github.com/protomaps/go-pmtiles)) and does no conversion itself.

The stage is optional when you run the pipeline by hand. [`init.sh`](../walkthroughs/init-sh.md)
runs it for EPSG:3857 and EPSG:4087 once every bundler has finished, and
[`publish`](publish.md) needs both archives.

```bash
python abt-tools.py pmtiles -w <working_dir> [-i input_path] [-o output_path]
```

## Flags

| Flag | Required | Default | Description |
|---|---|---|---|
| `-w`, `--working-dir` | yes | — | Root directory; used to resolve the default input and output below. |
| `-i`, `--input-path` | no | `bundled/joined.mbtiles` (or `bundled/joined.btis`, if present) | The bundle to convert. |
| `-o`, `--output-path` | no | the input's name with a `.pmtiles` extension, in `bundled/` | The archive to write. Its directory is also where `pmtiles` keeps its temp file. |

## What it runs

```bash
pmtiles convert --tmpdir <output dir> <input> <output dir>/.partial/<name>.pmtiles
```

- **`--tmpdir` is the directory the archive is written to.** `pmtiles convert` first writes
  every tile to a temp file about the size of the finished archive. By default that file goes to
  the system temp directory, which on a build host is a root volume far smaller than a planet
  bundle. The output directory is the one place known to have room for the archive, so the temp
  file goes there too.
- **The output directory needs about twice the archive's size free**: the temp file and the
  archive exist together while the archive is written. `init.sh` converts 3857 and 4087 at once,
  each in its own working directory.
- **The archive is built under `bundled/.partial/` and moved into place last.** `pmtiles`
  writes its output only at the end, as one long copy out of the temp file, so a run killed
  during that copy would otherwise leave a truncated archive where `publish` looks for a finished
  one. An archive from an earlier run stays in place until the new one is complete.
- **A failed run cleans up after `pmtiles`.** `pmtiles` removes its temp file only when it
  finishes; on an error or a kill it leaves the file behind. The stage deletes the temp files
  that appeared during its own run, and the partial archive.
- **An empty or missing bundle is refused** before `pmtiles` starts, with a message to run
  the bundler first.

## Projections

`pmtiles convert` copies each tile to the same z/x/y address and doesn't reproject or re-encode
it. A bundle built with `--projection-override` therefore gives an archive that's non-standard in
the same way the bundle is: its tiles are addressed as if they were Web Mercator while holding
another projection's coordinates. The bundle's `crs` and `version` metadata rows are carried into
the archive's JSON metadata, so a reader can tell which projection it holds.

## Installing `pmtiles`

The command runs `pmtiles` from `PATH`. `setup_ubuntu.sh` installs release 1.31.2 to
`/usr/local/bin` and checks the download against a pinned SHA-256 (`INSTALL_PMTILES`,
`PMTILES_VERSION`; see [Configuration](../install/configuration.md#tool-versions-and-build-refs)). For a manual install, see
step 9 of [Ubuntu Setup](../install/ubuntu.md#9-pmtiles-cli-optional).

## Logs

`pmtiles`' output goes to `logs/<run_id>/joined_pmtiles.log`, and the run's
[`summary.json`](../overview/working-directory.md#summaryjson) records one `pmtiles` task, named
after the input file. The command exits 1 if the conversion fails.

Every run converts the whole bundle again: see
[What reruns skip](../overview/working-directory.md#what-reruns-skip).

## See also

- [Bundler](bundler.md) — the stage that produces this command's input.
- [Publish](publish.md) — uploads the archive as `RBT.pmtiles`.
- [Working Directory](../overview/working-directory.md) — where each file lands.
- [Troubleshooting](../reference/troubleshooting.md#pmtiles-and-publish) — `pmtiles` not on
  `PATH`, or no space left for the conversion.
