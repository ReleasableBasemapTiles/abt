#!/bin/bash
# Step 0 of the dataset: fetch the Geofabrik Luxembourg extract and convert it
# once to a GeoPackage in EPSG:3857 (points, lines, multipolygons). These are
# the two commands that were run by hand at the start of the spike.
# An existing data/base.gpkg stops ogr2ogr: delete it to convert again.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$root/data/dl"
cd "$root/data"
OGR2OGR=${OGR2OGR:-ogr2ogr}
[ -f dl/luxembourg-latest.osm.pbf ] || curl -fL --retry 2 -o dl/luxembourg-latest.osm.pbf \
  https://download.geofabrik.de/europe/luxembourg-latest.osm.pbf
"$OGR2OGR" -f GPKG base.gpkg dl/luxembourg-latest.osm.pbf \
  --config OSM_MAX_TMPFILE_SIZE 2000 --config OGR_INTERLEAVED_READING YES \
  -t_srs EPSG:3857 -lco SPATIAL_INDEX=NO points lines multipolygons
