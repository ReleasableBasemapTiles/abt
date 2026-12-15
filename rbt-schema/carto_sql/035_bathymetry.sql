-- =============================================================================
-- LAYER: Bathymetry
-- Schema:        export
-- Intermediates: water.bathymetry_depth, water.bathymetry_small
-- Sources:       aux_data.ne_10m_bathymetry_k_200
--                aux_data.ne_10m_bathymetry_j_1000
--                aux_data.ne_10m_bathymetry_i_2000
--                aux_data.ne_10m_bathymetry_h_3000
--                aux_data.ne_10m_bathymetry_g_4000
--                aux_data.ne_10m_bathymetry_f_5000
--                aux_data.ne_10m_bathymetry_e_6000
--                aux_data.ne_10m_bathymetry_d_7000
--                aux_data.ne_10m_bathymetry_c_8000
--                aux_data.ne_10m_bathymetry_b_9000
--                aux_data.ne_10m_bathymetry_a_10000
-- =============================================================================


-- -----------------------------------------------------------------------------
-- SCHEMA
-- -----------------------------------------------------------------------------

BEGIN;
CREATE SCHEMA IF NOT EXISTS water;
COMMIT;


-- -----------------------------------------------------------------------------
-- water.bathymetry_depth — everything at least each Natural Earth depth deep
--
-- Each Natural Earth file covers everything deeper than its depth, so the
-- files overlap: the 3000 m polygon lies inside the 2000 m one, and so on.
-- Not exactly, though: a deeper file pokes outside the next shallower one by
-- up to 0.04% of its area (release 4.1.0). Subtracting only the next deeper
-- depth then let a band overlap the band two below it in thin strips along
-- the contours, which drew as lines once a style blurred the fill. So each
-- depth here is the union of its own file and every deeper one, built from
-- the deepest up: every depth then lies exactly inside the shallower ones,
-- and the bands below can't overlap. Some source polygons are invalid, hence
-- ST_MakeValid.
--
-- The 0 m file (L_0) is not loaded. Its outer edge is Natural Earth's 1:10m
-- coastline, up to ~1 km off the OSM coastline ocean_polygon uses, so the
-- 0–200 m band would bleed onto land or leave slivers at z7–z8. The shelf
-- shows the ocean_polygon fill instead.
-- -----------------------------------------------------------------------------

BEGIN;
DROP TABLE IF EXISTS water.bathymetry_depth CASCADE;
CREATE TABLE water.bathymetry_depth AS
WITH RECURSIVE per_depth AS (
    SELECT
        depth,
        ST_Union(ST_MakeValid(geometry))                            AS geometry,
        row_number() OVER (ORDER BY depth DESC)                     AS rn
    FROM (
        SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_k_200
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_j_1000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_i_2000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_h_3000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_g_4000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_f_5000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_e_6000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_d_7000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_c_8000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_b_9000
        UNION ALL SELECT depth, geometry FROM aux_data.ne_10m_bathymetry_a_10000
    ) src
    WHERE geometry IS NOT NULL
    GROUP BY depth
),
-- Deepest first: each depth is its own polygon plus the one below it.
cumulative AS (
    SELECT rn, depth, geometry FROM per_depth WHERE rn = 1
    UNION ALL
    SELECT p.rn, p.depth, ST_Union(p.geometry, c.geometry)
    FROM cumulative c
    JOIN per_depth p ON p.rn = c.rn + 1
)
SELECT depth, geometry::geometry(Geometry, 4326) AS geometry
FROM cumulative;
COMMIT;


-- -----------------------------------------------------------------------------
-- water.bathymetry_small — generalized depth bands for z0–z4 (levels 1–4)
--
-- Tiled from the full 1:10m polygons, the z0 tile held 537k bathymetry
-- vertices in 20k features (1.5 MB of its 2.6 MB), 54–72% of every z0–z4
-- tile's vertices: tippecanoe simplifies each feature, but keeps the
-- thousands of small islands and the ST_Subdivide seams. That was slow to
-- draw on mobile. At z5 the share falls to 31%, and at z6 to 10%, so only
-- z1–z4 get their own level each, built before tiling, and z0 draws z1's.
-- A level is drawn from its zoom up to the next one, stretched to almost
-- twice its size at the top of that range, and a z0 level of its own read as
-- too coarse at zoom 0.99 (the shelves around Svalbard and Franz Josef Land
-- lost their islands). With z1's detail the z0 tile is 49 KB, against 842 KB
-- for the full bands. Each level is made like this:
--
--   1. Each depth's polygons smaller than min_px pixels across at that zoom,
--      (min_px * ZRes(z))² in Web Mercator area, are dropped, measured on the
--      outer ring, and holes under the same size are filled.
--   2. What's left is simplified to tolerance_px pixels and smoothed, except
--      within 3 tolerances of the map's edges (±180°, ±85.05°), where the
--      depths keep their source edges.
--   3. Each depth is clipped to the generalized depth above it, shallowest
--      first, so the depths stay nested after simplifying.
--   4. The bands are cut from those nested depths as for the full layer, so
--      they still don't overlap and leave no gaps between them.
--
-- Dropping a polygon can't open a hole: a deeper polygon lies inside a hole
-- of the shallower one, so if the hole is too small to keep, the polygon in
-- it is too. Not subdivided: at these zooms a band is a few thousand
-- vertices, and the subdivide seams were part of the problem.
--
-- ZRes is for 256 px tiles, as in 009a: on RBT's 512 px tiles min_px 1.5 is
-- about 3 screen pixels and tolerance_px 1 about 2. min_px was 3 at first,
-- but that dropped the seamount chains and the speckled crests of the
-- mid-ocean ridges, which are many small shallow patches; 1.5 keeps most of
-- them for about 1.2-1.6x the vertices. Web Mercator stops at ±85.0511°, so
-- the depths are clipped there before they're projected.
-- -----------------------------------------------------------------------------

BEGIN;
DROP TABLE IF EXISTS water.bathymetry_small CASCADE;
CREATE TABLE water.bathymetry_small AS
WITH RECURSIVE settings AS (
    SELECT 1.5::double precision AS min_px,        -- drop polygons and fill holes smaller than this
           1.0::double precision AS tolerance_px   -- simplify to this
),
levels AS (
    SELECT z,
           s.tolerance_px * ZRes(z)                                 AS tolerance,
           power(s.min_px * ZRes(z), 2)                             AS min_area
    FROM generate_series(1, 4) AS z, settings s
),
-- shallowest first; depth_max comes from the full set, so a band keeps its
-- range when the deeper depth is dropped at a level
depths AS (
    SELECT
        depth,
        lead(depth) OVER (ORDER BY depth)                           AS depth_max,
        row_number() OVER (ORDER BY depth)                          AS rn,
        ST_Transform(ST_CollectionExtract(ST_Intersection(geometry,
            ST_MakeEnvelope(-180, -85.0511, 180, 85.0511, 4326)), 3), 3857) AS geometry
    FROM water.bathymetry_depth
),
polygons AS (
    SELECT
        l.z, l.tolerance, d.rn, d.depth, d.depth_max,
        ST_MakePolygon(
            ST_ExteriorRing(p.geom),
            ARRAY(
                SELECT ST_ExteriorRing(r.geom)
                FROM ST_DumpRings(p.geom) r
                WHERE r.path[1] > 0
                  AND ST_Area(r.geom) >= l.min_area
            )
        )                                                           AS geometry
    FROM depths d
    CROSS JOIN levels l
    CROSS JOIN LATERAL ST_Dump(d.geometry) p
    WHERE ST_Area(ST_MakePolygon(ST_ExteriorRing(p.geom))) >= l.min_area
),
-- unioned first: a filled hole can cover another polygon of the same depth
unioned AS (
    SELECT z, rn, depth, depth_max, max(tolerance) AS tolerance, ST_Union(geometry) AS geometry
    FROM polygons
    GROUP BY z, rn, depth, depth_max
),
-- Simplifying alone left long straight edges and sharp corners, which read as
-- jagged shards at z0-z1. So the simplified outline is rounded with two
-- passes of Chaikin smoothing (each pass cuts every corner at a quarter and
-- three quarters of its edges, doubling the vertices), then simplified again
-- at a quarter of a pixel to drop the points left on near-straight runs.
-- About 1.2-1.6x the vertices of simplifying alone (tested on the Natural
-- Earth source in shapely).
--
-- Edges are first split to at most 4 tolerances, so no corner moves more
-- than about a tolerance. Without that, the corners where the map's edges
-- meet (±180° and the ±85.05° cut, both thousands of km long) were cut back
-- by a quarter of those edges: a big diagonal notch at the top of z0.
--
-- Natural Earth cuts its polygons at the antimeridian, so every depth has a
-- straight edge along ±180°. Simplifying moved the corners where a contour
-- meets that edge, so a deeper depth stopped short of 180° and the shallower
-- band showed through as a pale line down the meridian (tested at z3: 374 of
-- 512 points along it differed from the other side). So within 3 tolerances
-- of the map's edges each depth keeps its unsimplified shape instead, and
-- meets them where the source does.
smoothed AS (
    SELECT
        z, rn, depth, depth_max, tolerance, geometry,
        -- smoothing can make close rings cross, so it's made valid before the overlays
        ST_MakeValid(ST_SimplifyPreserveTopology(
            ST_ChaikinSmoothing(ST_Segmentize(
                ST_SimplifyPreserveTopology(geometry, tolerance), 4 * tolerance), 2),
            tolerance / 4), 'method=structure')                     AS smooth,
        ST_MakeEnvelope(-20037508.3427892 + 3 * tolerance, -20037508.3427892 + 3 * tolerance,
                         20037508.3427892 - 3 * tolerance,  20037508.3427892 - 3 * tolerance, 3857) AS core
    FROM unioned
),
simplified AS (
    SELECT
        z, rn, depth, depth_max,
        ST_CollectionExtract(ST_MakeValid(
            ST_Union(ST_Intersection(smooth, core), ST_Difference(geometry, core)),
            'method=structure'), 3)                                 AS geometry
    FROM smoothed
),
nested AS (
    SELECT z, rn, depth, depth_max, geometry
    FROM simplified
    WHERE rn = 1
    UNION ALL
    SELECT s.z, s.rn, s.depth, s.depth_max,
           ST_CollectionExtract(ST_Intersection(s.geometry, n.geometry), 3)
    FROM nested n
    JOIN simplified s ON s.z = n.z AND s.rn = n.rn + 1
)
SELECT
    n.z                                                             AS z_level,
    n.depth,
    n.depth_max,
    ST_CollectionExtract(CASE WHEN d.geometry IS NULL THEN n.geometry
                              ELSE ST_Difference(n.geometry, d.geometry)
                         END, 3)                                    AS geometry
FROM nested n
LEFT JOIN nested d ON d.z = n.z AND d.rn = n.rn + 1;
COMMIT;


-- -----------------------------------------------------------------------------
-- export.bathymetry_polygon — non-overlapping depth bands
--
-- Each band is its depth's polygon minus the next deeper one, so a style
-- needs one fill layer stepped on depth, and draw order within the layer
-- doesn't matter (stacked overlapping fills would, and tippecanoe's --hilbert
-- reorders features). depth_max is NULL for the deepest band (10000 m).
-- Subdivided to ≤1024 vertices like ocean_polygon: the 3000–5000 m bands are
-- single multipolygons of ~900k vertices each.
--
-- z_level picks the rows each zoom tiles (the filter in
-- export/bathymetry_polygon.json): 1–4 are water.bathymetry_small's levels
-- (z0 tiles level 1), 5 is these full bands, tiled at z5–z8.
-- -----------------------------------------------------------------------------

BEGIN;
DROP MATERIALIZED VIEW IF EXISTS export.bathymetry_polygon CASCADE;
CREATE MATERIALIZED VIEW export.bathymetry_polygon AS
WITH bands AS (
    SELECT
        s.depth,
        d.depth AS depth_max,
        CASE WHEN d.geometry IS NULL THEN s.geometry
             ELSE ST_Difference(s.geometry, d.geometry)
        END AS geometry
    FROM water.bathymetry_depth s
    LEFT JOIN LATERAL (
        SELECT depth, geometry
        FROM water.bathymetry_depth n
        WHERE n.depth > s.depth
        ORDER BY n.depth
        LIMIT 1
    ) d ON true
)
SELECT
    b.depth::int                                                    AS depth,
    b.depth_max::int                                                AS depth_max,
    5                                                               AS z_level,
    p.geom::geometry(Polygon, 4326)                                 AS geometry
FROM bands b,
LATERAL ST_Subdivide(ST_CollectionExtract(ST_MakeValid(b.geometry), 3), 1024) AS sub(geom),
LATERAL ST_Dump(sub.geom) AS p
WHERE NOT ST_IsEmpty(p.geom)

UNION ALL

SELECT
    s.depth::int                                                    AS depth,
    s.depth_max::int                                                AS depth_max,
    s.z_level,
    ST_Transform(p.geom, 4326)::geometry(Polygon, 4326)             AS geometry
FROM water.bathymetry_small s,
LATERAL ST_Dump(s.geometry) AS p
WHERE NOT ST_IsEmpty(p.geom);

CREATE INDEX idx_bathymetry_polygon_geometry ON export.bathymetry_polygon USING gist (geometry);
CREATE INDEX idx_bathymetry_polygon_z_level  ON export.bathymetry_polygon USING btree (z_level);
COMMIT;
