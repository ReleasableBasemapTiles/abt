-- =============================================================================
-- LAYER: Small-Scale Land Cover
-- Schema:        export
-- Intermediates: landcover.small_leveled, landcover.small_generalized,
--                landcover.small_src, landcover.small_urban (transient)
-- Sources:       aux_data.overture_land_cover
-- Depends on:    007_builtup_area.sql (landuse.builtuparea_overture)
-- =============================================================================


-- -----------------------------------------------------------------------------
-- Small-scale (z0–z9) land cover from Overture's small-scale land cover band
-- (cartography.max_zoom <= 7, derived from ESA WorldCover). It replaces the
-- MODIS layer an earlier schema used at these zooms; the OSM-based
-- landcover_polygon (z4 up) takes over at larger scales. The two overlap at
-- z4–z9 so a style can fade one into the other, and this layer can stay as a
-- faint underlay where OSM has no land cover.
--
-- The band is already smooth, so edges are left alone (tippecanoe simplifies
-- them with --detect-shared-borders, which keeps neighbouring classes'
-- shared edges identical). What clutters it at small scales is fragments:
-- small islands of one class inside another, and the matching holes. So each
-- zoom level z (4–7) keeps the polygons at least 3 pixels across at that zoom,
-- (3 * zres(z))² in Web Mercator area (= screen pixels at any latitude), and
-- fills non-city holes under the same size so a dropped island takes its
-- surrounding class rather than leaving a gap. z8–z9 show the z7 level: the
-- band has no detail beyond z7, so more levels would only add rows.
--
-- z1–z3 get levels of their own too, and z0 shows z1's, but for those the
-- edges are what matters. z0–z3 used to show level 4: 6.7k polygons with
-- 2.07M vertices, most of them on the edges of large polygons (dropping
-- fragments from level 7 to level 4 removes 69% of the polygons but 23% of the
-- vertices). That made the z0 tile 237 KB and z0–z3 slow to draw on a phone.
-- The band isn't a clean coverage, though: nearly every polygon's edges miss
-- its neighbours' (ST_CoverageInvalidEdges flags 6.3k of the 6.7k), so
-- simplifying classes one by one, as tippecanoe does, opens gaps and overlaps
-- between them, and --detect-shared-borders finds no shared borders to keep.
-- So each of these levels is, in Web Mercator:
--
--   1. cleaned into a coverage with ST_CoverageClean: overlaps go to one
--      neighbour, and gaps up to the level's fragment size, including the ones
--      dropped fragments leave, to the surrounding classes. That fills small
--      city holes too, which is fine below z4, where built-up isn't drawn;
--   2. simplified to 1 pixel with ST_CoverageSimplify, which moves each
--      shared edge once, so neighbours still meet.
--
-- That leaves 69k vertices at z1, 84k at z2 and 131k at z3. Cleaning takes
-- about 90 s a level.
--
-- urban is not a class here: builtup_polygon (007) draws cities, from
-- generalized Overture urban areas at z4–z6 and OSM land use from z7. The
-- band's own urban holes don't match that built-up. The band comes from
-- WorldCover, where leafy suburbs (>=10% canopy) are tree cover, so its
-- forest ran under the z4–z6 built-up fill and showed through wherever a
-- style draws built-up translucent. So the polygons are clipped by 007's
-- generalized urban areas, and both kinds of hole are kept at every level,
-- whatever their size: the clipped ones, so the land cover stops at the
-- built-up edge, and the band's own urban ones, so no forest or crop is
-- drawn over a city built-up leaves out. Where built-up doesn't cover a
-- whole city (OSM land use at z7 can be patchy), the background shows
-- instead.
-- -----------------------------------------------------------------------------

BEGIN;
CREATE SCHEMA IF NOT EXISTS landcover;
COMMIT;

BEGIN;
DROP TABLE IF EXISTS landcover.small_src, landcover.small_urban,
    landcover.small_leveled CASCADE;

-- Polygons, with Overture's snow named `ice` as in the older MODIS layer,
-- minus the generalized built-up areas they overlap.
CREATE TABLE landcover.small_src AS
WITH band AS (
    SELECT CASE subtype WHEN 'snow' THEN 'ice' ELSE subtype END    AS subclass,
           d.geom                                                    AS geometry
    FROM aux_data.overture_land_cover,
         LATERAL ST_Dump(ST_MakeValid(geometry)) d
    WHERE max_zoom <= 7
      AND subtype <> 'urban'
      AND ST_GeometryType(d.geom) = 'ST_Polygon'
)
SELECT b.subclass,
       d.geom::geometry(Polygon, 4326)                               AS geometry
FROM band b
LEFT JOIN LATERAL (
    SELECT ST_Union(u.geometry) AS geometry
    FROM landuse.builtuparea_overture u
    WHERE u.geometry && b.geometry
      AND ST_Intersects(u.geometry, b.geometry)
) c ON true,
LATERAL ST_Dump(CASE WHEN c.geometry IS NULL THEN b.geometry
                     ELSE ST_Difference(b.geometry, c.geometry) END) d
WHERE ST_GeometryType(d.geom) = 'ST_Polygon';

CREATE TABLE landcover.small_urban AS
SELECT geometry
FROM aux_data.overture_land_cover
WHERE max_zoom <= 7 AND subtype = 'urban';

CREATE INDEX idx_landcover_small_urban_geometry ON landcover.small_urban USING gist(geometry);
COMMIT;

-- Web Mercator area, the unit zres is in. Clipped to Web Mercator's latitude
-- limit first: snow polygons reach 90°S and 90°N, which have no Mercator y.
BEGIN;
CREATE TABLE landcover.small_leveled AS
WITH levels AS (
    SELECT z, power(3 * zres(z), 2) AS min_area FROM generate_series(1, 7) AS z
),
src AS (
    SELECT subclass, geometry,
           ST_Area(ST_Transform(ST_Intersection(geometry,
               ST_MakeEnvelope(-180, -85.0511, 180, 85.0511, 4326)), 3857)) AS area
    FROM landcover.small_src
)
SELECT
    l.z                                                              AS z_level,
    s.subclass,
    ST_MakePolygon(
        ST_ExteriorRing(s.geometry),
        ARRAY(
            SELECT ST_ExteriorRing(r.geom)
            FROM ST_DumpRings(s.geometry) r
            WHERE r.path[1] > 0
              AND (
                  -- a city: always stays a hole, whatever its size
                  EXISTS (
                      SELECT 1 FROM landcover.small_urban u
                      WHERE u.geometry && r.geom
                        AND ST_Intersects(u.geometry, ST_PointOnSurface(r.geom))
                  )
                  OR EXISTS (
                      SELECT 1 FROM landuse.builtuparea_overture u
                      WHERE u.geometry && r.geom
                        AND ST_Intersects(u.geometry, ST_PointOnSurface(r.geom))
                  )
                  -- anything else: stays only if at least the level's minimum
                  OR ST_Area(ST_Transform(ST_Intersection(r.geom,
                         ST_MakeEnvelope(-180, -85.0511, 180, 85.0511, 4326)), 3857)) >= l.min_area
              )
        )
    )::geometry(Polygon, 4326)                                       AS geometry
FROM src s
JOIN levels l ON s.area >= l.min_area;
COMMIT;


-- Levels 1–3, cleaned and simplified (see the top of the file). The coverage
-- functions are window functions; each level is one coverage, so one partition.
-- Clipped to Web Mercator's latitude limit before it's projected.
BEGIN;
DROP TABLE IF EXISTS landcover.small_generalized CASCADE;
CREATE TABLE landcover.small_generalized AS
WITH projected AS (
    SELECT z_level, subclass,
           ST_Transform(ST_Intersection(geometry,
               ST_MakeEnvelope(-180, -85.0511, 180, 85.0511, 4326)), 3857) AS geometry
    FROM landcover.small_leveled
    WHERE z_level <= 3
),
cleaned AS (
    SELECT z_level, subclass,
           ST_CoverageClean(geometry, 3 * zres(z_level)) OVER (PARTITION BY z_level) AS geometry
    FROM projected
),
simplified AS (
    SELECT z_level, subclass,
           ST_CoverageSimplify(geometry, zres(z_level)) OVER (PARTITION BY z_level) AS geometry
    FROM cleaned
    WHERE geometry IS NOT NULL AND NOT ST_IsEmpty(geometry)
)
SELECT z_level, subclass,
       ST_Transform(d.geom, 4326)::geometry(Polygon, 4326)              AS geometry
FROM simplified,
     LATERAL ST_Dump(geometry) d
WHERE ST_GeometryType(d.geom) = 'ST_Polygon';
COMMIT;

-- -----------------------------------------------------------------------------
-- export.landcover_small_polygon
-- -----------------------------------------------------------------------------

BEGIN;
DROP MATERIALIZED VIEW IF EXISTS export.landcover_small_polygon CASCADE;
CREATE MATERIALIZED VIEW export.landcover_small_polygon AS
SELECT subclass, z_level, geometry
FROM landcover.small_leveled
WHERE z_level >= 4
UNION ALL
SELECT subclass, z_level, geometry
FROM landcover.small_generalized;

CREATE INDEX idx_landcover_small_geometry ON export.landcover_small_polygon USING gist(geometry);
CREATE INDEX idx_landcover_small_z_level  ON export.landcover_small_polygon USING btree(z_level);
COMMIT;

BEGIN;
DROP TABLE landcover.small_src, landcover.small_urban;
COMMIT;
