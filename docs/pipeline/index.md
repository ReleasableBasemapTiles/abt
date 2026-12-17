# Pipeline Stages

One page per `abt-tools.py` command, in the order a build runs them. Each page gives the command's flags, what it reads and writes, and what to know before a rerun. [Pipeline](../overview/pipeline.md) shows how the stages connect.

| Stage | What it does |
|---|---|
| [Download](download.md) | Fetches the OpenStreetMap PBF and the auxiliary datasets |
| [Import](import.md) | Loads both into PostgreSQL: OSM through imposm, the auxiliary data through `ogr2ogr` |
| [Carto](carto.md) | Runs the `carto_sql` scripts, which build one `export.*` materialized view per layer |
| [Export](export.md) | Writes each view to FlatGeobuf, then tiles it into one `.mbtiles` per layer |
| [Bundler](bundler.md) | Joins the per-layer files into one tileset |
| [Vundler](vundler.md) | Optional. Converts the tileset to an Esri Compact Cache V2 bundle |
| [PMTiles](pmtiles.md) | Optional. Converts the tileset to a single-file PMTiles archive |
| [Publish](publish.md) | Puts a three-projection build into the S3 release layout |

[Overture](overture.md) isn't an `abt-tools.py` stage. That page covers the standalone scripts that build the `building_polygon` layer from Overture Maps data, which `bundler` then folds in, and the script that prepares the Overture land cover extract.

The [CLI reference](../reference/cli.md) has every flag of every command on one page.
