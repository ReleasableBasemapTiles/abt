"""Layer definitions for the throwaway tile-join benchmark dataset.

Each entry: (layer name, source OGR layer in base.gpkg, SELECT attribute list,
WHERE clause, geometry kind, tippecanoe minimum zoom).

The tippecanoe flags per geometry kind copy what rbt-schema/export/*.json
uses most often (see FLAGS below); the fixed flags copy
abt/export/tile_layer_model.py::tippecanoe_cmd_for.
"""
import os
from pathlib import Path

H = "hstore_get_value(other_tags,'{}')".format
# Numeric attributes, so the join is tested on int / negative int / float values and not
# only strings. COALESCE(..., 0) keeps the column numeric: OGR types a SQL result column
# from its first row, and a NULL there would turn the whole column into strings.
I = "coalesce(CAST(hstore_get_value(other_tags,'{}') AS INTEGER), 0)".format
F = "coalesce(CAST(hstore_get_value(other_tags,'{}') AS REAL), 0.0)".format
ZORDER = I("layer") + " AS z_order"
LEN = "round(ST_Length(geom), 1) AS length_m"
AREA = "round(ST_Area(geom), 1) AS area"

LAYERS = [
    # ---- lines -----------------------------------------------------------
    ("road_major", "lines", f"name, highway AS subclass, {H('ref')} AS ref, {ZORDER}, {I('maxspeed')} AS maxspeed, {LEN}",
     "highway IN ('motorway','motorway_link','trunk','trunk_link','primary','primary_link')", "line", 5),
    ("road_secondary", "lines", f"name, highway AS subclass, {H('ref')} AS ref, {ZORDER}, {I('maxspeed')} AS maxspeed",
     "highway IN ('secondary','secondary_link','tertiary','tertiary_link')", "line", 8),
    ("road_minor", "lines", f"name, highway AS subclass, {H('surface')} AS surface, {ZORDER}",
     "highway IN ('residential','unclassified','living_street','road')", "line", 11),
    ("road_service", "lines", f"name, highway AS subclass, {H('service')} AS service",
     "highway = 'service'", "line", 13),
    ("road_track", "lines", f"name, highway AS subclass, {H('tracktype')} AS tracktype",
     "highway = 'track'", "line", 12),
    ("road_path", "lines", f"name, highway AS subclass, {H('surface')} AS surface, {ZORDER}",
     "highway IN ('path','footway','cycleway','steps','pedestrian','bridleway')", "line", 13),
    ("rail_line", "lines", f"name, railway AS subclass, {H('usage')} AS usage, {ZORDER}, {I('maxspeed')} AS maxspeed",
     "railway IS NOT NULL", "line", 8),
    ("water_line", "lines", "name, waterway AS subclass",
     "waterway IN ('river','canal')", "line", 7),
    ("stream_line", "lines", "name, waterway AS subclass",
     "waterway IN ('stream','ditch','drain')", "line", 11),
    ("powerline_line", "lines", f"{H('power')} AS subclass, {I('voltage')} AS voltage, {LEN}",
     "other_tags LIKE '%\"power\"=>\"line\"%' OR other_tags LIKE '%\"power\"=>\"minor_line\"%'", "line", 9),
    ("barrier_line", "lines", "barrier AS subclass",
     "barrier IS NOT NULL", "line", 13),
    ("pipeline_line", "lines", f"man_made AS subclass, {H('substance')} AS substance",
     "man_made = 'pipeline'", "line", 10),
    ("adm_lines", "lines", f"name, {I('admin_level')} AS admin_level",
     "other_tags LIKE '%\"boundary\"=>\"administrative\"%'", "line", 4),
    # ---- polygons --------------------------------------------------------
    ("building_polygon", "multipolygons",
     f"name, building AS subclass, {I('building:levels')} AS levels, {F('height')} AS height",
     "building IS NOT NULL", "polygon", 13),
    ("forest_polygon", "multipolygons", "coalesce(landuse, \"natural\") AS subclass",
     "landuse = 'forest' OR \"natural\" = 'wood'", "polygon_coalesce", 7),
    ("farmland_polygon", "multipolygons", "landuse AS subclass",
     "landuse IN ('farmland','farmyard','orchard','vineyard')", "polygon_coalesce", 9),
    ("meadow_polygon", "multipolygons", f"landuse AS subclass, {AREA}",
     "landuse IN ('meadow','grass')", "polygon", 10),
    ("builtup_polygon", "multipolygons", "name, landuse AS subclass",
     "landuse = 'residential'", "polygon", 8),
    ("industrial_polygon", "multipolygons", "name, landuse AS subclass",
     "landuse IN ('industrial','commercial','retail')", "polygon", 10),
    ("scrub_polygon", "multipolygons", f"\"natural\" AS subclass, {AREA}",
     "\"natural\" IN ('scrub','heath','grassland','wetland')", "polygon", 10),
    ("water_polygon", "multipolygons", f"name, coalesce(\"natural\", landuse) AS subclass, {H('water')} AS water, {AREA}",
     "\"natural\" = 'water' OR landuse IN ('reservoir','basin')", "polygon", 6),
    ("park_polygon", "multipolygons", "name, leisure AS subclass",
     "leisure IN ('park','garden','nature_reserve','playground')", "polygon", 10),
    ("pitch_polygon", "multipolygons", "name, leisure AS subclass, sport",
     "leisure IN ('pitch','sports_centre','stadium','track','golf_course')", "polygon", 12),
    ("cemetery_polygon", "multipolygons", "name, coalesce(landuse, amenity) AS subclass",
     "landuse = 'cemetery' OR amenity = 'grave_yard'", "polygon", 12),
    ("parking_polygon", "multipolygons", f"name, amenity AS subclass, {H('parking')} AS parking",
     "amenity = 'parking'", "polygon", 13),
    ("school_polygon", "multipolygons", "name, amenity AS subclass",
     "amenity IN ('school','university','college','hospital','kindergarten')", "polygon", 12),
    ("airport_polygon", "multipolygons", "name, aeroway AS subclass",
     "aeroway IS NOT NULL", "polygon", 9),
    ("quarry_polygon", "multipolygons", "name, landuse AS subclass",
     "landuse IN ('quarry','military','landfill','construction','brownfield')", "polygon", 10),
    ("protected_polygon", "multipolygons", "name, boundary AS subclass",
     "boundary IN ('protected_area','national_park')", "polygon", 6),
    # ---- points ----------------------------------------------------------
    ("place_labels", "points", f"name, place AS subclass, {I('population')} AS population",
     "place IS NOT NULL", "point", 4),
    ("poi_amenity", "points", f"name, {H('amenity')} AS subclass",
     "other_tags LIKE '%\"amenity\"=>%'", "point", 13),
    ("poi_shop", "points", f"name, {H('shop')} AS subclass",
     "other_tags LIKE '%\"shop\"=>%'", "point", 13),
    ("poi_tourism", "points", f"name, {H('tourism')} AS subclass",
     "other_tags LIKE '%\"tourism\"=>%'", "point", 12),
    ("power_tower_point", "points", f"{H('power')} AS subclass",
     "other_tags LIKE '%\"power\"=>\"tower\"%' OR other_tags LIKE '%\"power\"=>\"pole\"%'", "point", 13),
    ("barrier_point", "points", "barrier AS subclass",
     "barrier IS NOT NULL", "point", 13),
    ("tree_point", "points", f"{H('leaf_type')} AS leaf_type",
     "other_tags LIKE '%\"natural\"=>\"tree\"%'", "point", 14),
    ("crossing_point", "points", "highway AS subclass",
     "highway IN ('crossing','traffic_signals','stop','give_way')", "point", 13),
    ("bus_stop_point", "points", "name, highway AS subclass",
     "highway = 'bus_stop'", "point", 12),
    ("man_made_point", "points", "name, man_made AS subclass",
     "man_made IS NOT NULL", "point", 12),
    ("address_point", "points", f"{H('addr:housenumber')} AS housenumber, {H('addr:street')} AS street",
     "other_tags LIKE '%\"addr:housenumber\"=>%'", "point", 14),
    ("peak_point", "points", f"name, {F('ele')} AS ele",
     "other_tags LIKE '%\"natural\"=>\"peak\"%'", "point", 9),
    ("station_point", "points", f"name, {H('railway')} AS subclass",
     "other_tags LIKE '%\"railway\"=>%'", "point", 10),
]

# Flags by geometry kind: the most common `additional_flags` strings in
# rbt-schema/export/*.json for each kind.
FLAGS = {
    "line": ["--simplify-only-low-zooms"],
    "polygon": ["--simplify-only-low-zooms", "--no-tiny-polygon-reduction-at-maximum-zoom"],
    "polygon_coalesce": ["--simplify-only-low-zooms", "--no-tiny-polygon-reduction-at-maximum-zoom",
                         "--hilbert", "--coalesce", "--detect-longitude-wraparound"],
    "point": ["--drop-rate=1"],
}

# One "cell" = the Luxembourg extract clipped to this EPSG:3857 box.
CELL = (630000.0, 6335000.0, 737000.0, 6486000.0)
# Grid pitch. Deliberately NOT a multiple of the z14 tile size (2445.98 m) so
# that replicated cells do not produce byte-identical tiles.
PITCH_X = 109357.3
PITCH_Y = 153211.7

# The prototype's own directory, one level above scripts/. Everything the
# scripts write goes under <it>/data, which .gitignore leaves out.
SPIKE = str(Path(__file__).resolve().parent.parent)
# Each tool comes from PATH unless its variable names another one. ogrinfo is
# taken from beside ogr2ogr (01_extract.py swaps the name).
OGR2OGR = os.environ.get("OGR2OGR", "ogr2ogr")
TIPPECANOE = os.environ.get("TIPPECANOE", "tippecanoe")
