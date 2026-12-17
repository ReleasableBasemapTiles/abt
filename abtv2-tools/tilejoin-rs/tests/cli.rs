//! End-to-end tests for the abt-tilejoin binary: `join` on small hand-built
//! inputs, read back tile by tile, and `compare`. The unit tests in
//! src/main.rs cover the protobuf framing on its own.
//!
//! Nothing here runs tile-join. Checking abt-tilejoin against it needs
//! tippecanoe, which CI doesn't have: bench/scripts/05_correctness.sh does
//! that on real data.

use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use rusqlite::{Connection, params};

fn binary() -> &'static str {
    env!("CARGO_BIN_EXE_abt-tilejoin")
}

fn scratch_dir(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "abt_tilejoin_cli_test_{label}_{}_{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

// ------------------------------------------------------------ fixtures ---

fn varint(mut v: u64, out: &mut Vec<u8>) {
    while v >= 0x80 {
        out.push((v as u8 & 0x7f) | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
}

/// One serialized Tile.layers entry (field 3): the layer's name, `features`
/// empty Feature messages, extent 4096 and version 2, as tippecanoe writes.
fn layer(name: &str, features: usize) -> Vec<u8> {
    let mut body = Vec::new();
    body.push(0x0a); // Layer.name = 1, length-delimited
    varint(name.len() as u64, &mut body);
    body.extend_from_slice(name.as_bytes());
    for _ in 0..features {
        body.extend_from_slice(&[0x12, 0x00]); // Layer.features = 2, empty
    }
    body.extend_from_slice(&[0x28, 0x80, 0x20]); // Layer.extent = 5: 4096
    body.extend_from_slice(&[0x78, 0x02]); // Layer.version = 15: 2
    let mut out = vec![0x1a]; // Tile.layers = 3, length-delimited
    varint(body.len() as u64, &mut out);
    out.extend_from_slice(&body);
    out
}

fn gzip(raw: &[u8]) -> Vec<u8> {
    let mut enc = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::default());
    enc.write_all(raw).unwrap();
    enc.finish().unwrap()
}

fn gunzip(blob: &[u8]) -> Vec<u8> {
    let mut raw = Vec::new();
    flate2::read::GzDecoder::new(blob).read_to_end(&mut raw).unwrap();
    raw
}

/// (layer name, feature count) for each layer of a raw tile, in stored order.
fn layers_of(raw: &[u8]) -> Vec<(String, usize)> {
    fn read_varint(buf: &[u8], pos: &mut usize) -> u64 {
        let (mut v, mut shift) = (0u64, 0);
        loop {
            let b = buf[*pos];
            *pos += 1;
            v |= ((b & 0x7f) as u64) << shift;
            if b < 0x80 {
                return v;
            }
            shift += 7;
        }
    }
    let mut out = Vec::new();
    let mut pos = 0;
    while pos < raw.len() {
        assert_eq!(raw[pos], 0x1a, "a tile holds only layers");
        pos += 1;
        let len = read_varint(raw, &mut pos) as usize;
        let body = &raw[pos..pos + len];
        pos += len;
        let (mut name, mut features, mut p) = (String::new(), 0, 0);
        while p < body.len() {
            let tag = read_varint(body, &mut p);
            match tag & 7 {
                0 => {
                    read_varint(body, &mut p);
                }
                2 => {
                    let n = read_varint(body, &mut p) as usize;
                    match tag >> 3 {
                        1 => name = String::from_utf8(body[p..p + n].to_vec()).unwrap(),
                        2 => features += 1,
                        _ => {}
                    }
                    p += n;
                }
                w => panic!("wire type {w} in a fixture layer"),
            }
        }
        out.push((name, features));
    }
    out
}

struct Input<'a> {
    /// The layer id declared in the `json` metadata row; None writes no row.
    declares: Option<&'a str>,
    /// (zoom, column, row, stored blob)
    tiles: Vec<(i64, i64, i64, Vec<u8>)>,
    minzoom: i64,
    maxzoom: i64,
    bounds: &'a str,
}

fn write_metadata(conn: &Connection, input: &Input) {
    conn.execute_batch("CREATE TABLE metadata (name TEXT, value TEXT); CREATE UNIQUE INDEX name ON metadata (name);")
        .unwrap();
    let mut rows = vec![
        ("minzoom".to_string(), input.minzoom.to_string()),
        ("maxzoom".to_string(), input.maxzoom.to_string()),
        ("bounds".to_string(), input.bounds.to_string()),
        // Rows of the input's own that the join must not carry over.
        ("name".to_string(), "an input".to_string()),
        ("generator_options".to_string(), "tippecanoe --lots".to_string()),
    ];
    if let Some(id) = input.declares {
        let json = format!(r#"{{"vector_layers":[{{"id":"{id}","fields":{{"kind":"String"}}}}],"tilestats":{{"layerCount":1}}}}"#);
        rows.push(("json".to_string(), json));
    }
    for (name, value) in rows {
        conn.execute("INSERT INTO metadata VALUES (?1, ?2)", params![name, value]).unwrap();
    }
}

/// A plain `tiles` table: what the bundler's zoom trim (`_trim_mbtiles`)
/// hands to the join.
fn write_plain(path: &Path, input: &Input) {
    let conn = Connection::open(path).unwrap();
    conn.execute_batch("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);")
        .unwrap();
    for (z, x, y, blob) in &input.tiles {
        conn.execute("INSERT INTO tiles VALUES (?1, ?2, ?3, ?4)", params![z, x, y, blob]).unwrap();
    }
    write_metadata(&conn, input);
}

/// The map/images tables and `tiles` view that tippecanoe and tile-join
/// write, which is what every export layer is.
fn write_tippecanoe_layout(path: &Path, input: &Input) {
    let conn = Connection::open(path).unwrap();
    conn.execute_batch(
        "CREATE TABLE map (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_id TEXT);
         CREATE UNIQUE INDEX map_index ON map (zoom_level, tile_column, tile_row);
         CREATE TABLE images (zoom_level INTEGER, tile_data BLOB, tile_id TEXT);
         CREATE UNIQUE INDEX images_id ON images (zoom_level, tile_id);
         CREATE VIEW tiles AS SELECT map.zoom_level AS zoom_level, map.tile_column AS tile_column,
             map.tile_row AS tile_row, images.tile_data AS tile_data
             FROM map JOIN images ON images.tile_id = map.tile_id AND images.zoom_level = map.zoom_level;",
    )
    .unwrap();
    for (i, (z, x, y, blob)) in input.tiles.iter().enumerate() {
        let id = format!("t{i}");
        conn.execute("INSERT INTO map VALUES (?1, ?2, ?3, ?4)", params![z, x, y, id]).unwrap();
        conn.execute("INSERT INTO images VALUES (?1, ?2, ?3)", params![z, blob, id]).unwrap();
    }
    write_metadata(&conn, input);
}

/// A `tiles` table and nothing else: no metadata table at all, which a file
/// from outside the export stage (`bundler -q`) may be.
fn write_bare(path: &Path, tiles: &[(i64, i64, i64, Vec<u8>)]) {
    let conn = Connection::open(path).unwrap();
    conn.execute_batch("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);")
        .unwrap();
    for (z, x, y, blob) in tiles {
        conn.execute("INSERT INTO tiles VALUES (?1, ?2, ?3, ?4)", params![z, x, y, blob]).unwrap();
    }
}

/// Replaces one metadata row of a fixture, or adds it. `None` stores NULL.
fn set_metadata(path: &Path, name: &str, value: Option<&str>) {
    let conn = Connection::open(path).unwrap();
    conn.execute("INSERT OR REPLACE INTO metadata (name, value) VALUES (?1, ?2)", params![name, value]).unwrap();
}

/// Two inputs with a layer each: both have tile 0/0/0, only `a` has 1/1/0.
fn two_layers(dir: &Path) -> (PathBuf, PathBuf) {
    let (a, b) = (dir.join("a.mbtiles"), dir.join("b.mbtiles"));
    write_tippecanoe_layout(
        &a,
        &Input {
            declares: Some("alpha"),
            tiles: vec![(0, 0, 0, gzip(&layer("alpha", 2))), (1, 1, 0, gzip(&layer("alpha", 5)))],
            minzoom: 0,
            maxzoom: 1,
            bounds: "5.5,49.25,6.75,50.5",
        },
    );
    write_plain(
        &b,
        &Input {
            declares: Some("beta"),
            tiles: vec![(0, 0, 0, gzip(&layer("beta", 3)))],
            minzoom: 0,
            maxzoom: 0,
            bounds: "5.0,49.5,6.5,50.75",
        },
    );
    (a, b)
}

fn join(out: &Path, inputs: &[&Path], extra: &[&str]) -> Output {
    Command::new(binary())
        .arg("join")
        .args(["-n", "Joined", "--threads", "2"])
        .args(extra)
        .arg("--output")
        .arg(out)
        .args(inputs)
        .output()
        .unwrap()
}

fn assert_ok(output: &Output) {
    assert!(output.status.success(), "stderr: {}", String::from_utf8_lossy(&output.stderr));
}

fn stored_tiles(path: &Path) -> Vec<(i64, i64, i64, Vec<u8>)> {
    let conn = Connection::open(path).unwrap();
    let mut stmt = conn
        .prepare("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles ORDER BY zoom_level, tile_column, tile_row")
        .unwrap();
    let rows = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))).unwrap();
    rows.map(Result::unwrap).collect()
}

fn metadata(path: &Path) -> std::collections::BTreeMap<String, String> {
    let conn = Connection::open(path).unwrap();
    let mut stmt = conn.prepare("SELECT name, value FROM metadata").unwrap();
    let rows = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).unwrap();
    rows.map(Result::unwrap).collect()
}

/// `vector_layers` of the `json` row.
fn vector_layers(path: &Path) -> Vec<serde_json::Value> {
    let json: serde_json::Value = serde_json::from_str(&metadata(path)["json"]).unwrap();
    json["vector_layers"].as_array().unwrap().clone()
}

// ---------------------------------------------------------------- join ---

#[test]
fn a_tile_two_inputs_share_holds_both_layers_and_every_feature() {
    let dir = scratch_dir("merge");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let tiles = stored_tiles(&out);
    assert_eq!(tiles.iter().map(|t| (t.0, t.1, t.2)).collect::<Vec<_>>(), vec![(0, 0, 0), (1, 1, 0)]);
    // In the order the inputs were given, which is the order tile-join keeps.
    assert_eq!(layers_of(&gunzip(&tiles[0].3)), vec![("alpha".to_string(), 2), ("beta".to_string(), 3)]);
    assert_eq!(layers_of(&gunzip(&tiles[1].3)), vec![("alpha".to_string(), 5)]);
}

#[test]
fn passthrough_copies_a_tile_only_one_input_has_byte_for_byte() {
    let dir = scratch_dir("passthrough");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &["--passthrough"]));

    let tiles = stored_tiles(&out);
    assert_eq!(tiles[1].3, gzip(&layer("alpha", 5)));
    // The shared tile is still merged.
    assert_eq!(layers_of(&gunzip(&tiles[0].3)).len(), 2);
}

#[test]
fn an_input_whose_tiles_are_not_gzipped_is_joined_and_the_result_gzipped() {
    // tippecanoe --no-tile-compression. The export stage doesn't pass it,
    // but a -q input from elsewhere might have been built that way.
    let dir = scratch_dir("uncompressed");
    let (a, b) = (dir.join("a.mbtiles"), dir.join("b.mbtiles"));
    let raw = |declares, name| Input {
        declares: Some(declares),
        tiles: vec![(0, 0, 0, layer(name, 1))],
        minzoom: 0,
        maxzoom: 0,
        bounds: "0,0,1,1",
    };
    write_plain(&a, &raw("alpha", "alpha"));
    write_plain(&b, &raw("beta", "beta"));
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let tiles = stored_tiles(&out);
    assert_eq!(layers_of(&gunzip(&tiles[0].3)), vec![("alpha".to_string(), 1), ("beta".to_string(), 1)]);
}

#[test]
fn the_output_is_a_plain_tiles_table_with_one_row_a_tile() {
    // Not the map/images layout tile-join writes: abt-vundler and the
    // bundler's own checks read either.
    let dir = scratch_dir("layout");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");
    assert_ok(&join(&out, &[&a, &b], &[]));

    let conn = Connection::open(&out).unwrap();
    let kind: String =
        conn.query_row("SELECT type FROM sqlite_master WHERE name = 'tiles'", [], |r| r.get(0)).unwrap();
    assert_eq!(kind, "table");
    let duplicate = conn.execute("INSERT INTO tiles VALUES (0, 0, 0, x'00')", []);
    assert!(duplicate.is_err(), "the tile key must be unique");
}

#[test]
fn metadata_takes_the_given_name_and_the_union_of_the_inputs() {
    let dir = scratch_dir("metadata");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");
    assert_ok(&join(&out, &[&a, &b], &[]));

    let rows = metadata(&out);
    assert_eq!(rows["name"], "Joined");
    assert_eq!(rows["format"], "pbf");
    assert_eq!((rows["minzoom"].as_str(), rows["maxzoom"].as_str()), ("0", "1"));
    assert_eq!(rows["bounds"], "5.000000,49.250000,6.750000,50.750000");
    assert!(rows["generator"].starts_with("abt-tilejoin "), "{}", rows["generator"]);
    let json: serde_json::Value = serde_json::from_str(&rows["json"]).unwrap();
    let ids: Vec<&str> = json["vector_layers"].as_array().unwrap().iter().map(|l| l["id"].as_str().unwrap()).collect();
    assert_eq!(ids, vec!["alpha", "beta"]);
    assert_eq!(json["vector_layers"][0]["fields"]["kind"], "String");
    // Rows tile-join writes and this doesn't. The bundler supplies the first
    // three from the schema and strips the others from tile-join's output.
    for absent in ["center", "description", "attribution", "generator_options"] {
        assert!(!rows.contains_key(absent), "{absent}");
    }
    assert!(json.get("tilestats").is_none());
}

#[test]
fn the_metadata_table_lets_the_bundler_replace_a_row() {
    // write_mbtiles_metadata in abt/export/mbtiles_metadata.py runs INSERT OR
    // REPLACE, which only replaces where `name` is unique.
    let dir = scratch_dir("metadata_index");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");
    assert_ok(&join(&out, &[&a, &b], &[]));

    let conn = Connection::open(&out).unwrap();
    conn.execute("INSERT OR REPLACE INTO metadata (name, value) VALUES ('name', 'Renamed')", []).unwrap();
    let names: Vec<String> = conn
        .prepare("SELECT value FROM metadata WHERE name = 'name'")
        .unwrap()
        .query_map([], |r| r.get(0))
        .unwrap()
        .map(Result::unwrap)
        .collect();
    assert_eq!(names, vec!["Renamed"]);
}

#[test]
fn the_zoom_range_is_that_of_the_tiles_written() {
    // Not what the inputs' minzoom and maxzoom rows say. Those describe the
    // build each input came from, and the tiles are what the output holds.
    let dir = scratch_dir("zooms");
    let (a, b) = two_layers(&dir);
    set_metadata(&a, "maxzoom", Some("14"));
    set_metadata(&b, "maxzoom", Some("fourteen"));
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let rows = metadata(&out);
    assert_eq!((rows["minzoom"].as_str(), rows["maxzoom"].as_str()), ("0", "1"));
}

#[test]
fn inputs_without_metadata_give_a_zoom_range_and_no_bounds() {
    // With no row to read, the zoom range used to come out as the largest
    // and smallest integers, and the bounds as four 300-digit numbers.
    let dir = scratch_dir("no_metadata");
    let (a, b) = (dir.join("a.mbtiles"), dir.join("b.mbtiles"));
    write_bare(&a, &[(2, 1, 1, gzip(&layer("alpha", 1)))]);
    write_bare(&b, &[(4, 3, 3, gzip(&layer("beta", 1)))]);
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let rows = metadata(&out);
    assert_eq!((rows["minzoom"].as_str(), rows["maxzoom"].as_str()), ("2", "4"));
    assert!(!rows.contains_key("bounds"), "{:?}", rows.get("bounds"));
    assert!(vector_layers(&out).is_empty());
}

#[test]
fn a_layers_zoom_range_is_narrowed_to_its_inputs_tiles() {
    // bundler -z hands over copies cut at the cap, each with its json row as
    // the export stage wrote it: a layer built to z14 still says 14 in a
    // bundle cut at z1.
    let dir = scratch_dir("layer_zooms");
    let (a, b) = two_layers(&dir);
    set_metadata(&a, "json", Some(r#"{"vector_layers":[{"id":"alpha","minzoom":0,"maxzoom":14,"fields":{}}]}"#));
    set_metadata(&b, "json", Some(r#"{"vector_layers":[{"id":"beta","fields":{}}]}"#));
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let layers = vector_layers(&out);
    assert_eq!((layers[0]["id"].as_str(), layers[0]["minzoom"].as_i64(), layers[0]["maxzoom"].as_i64()), (Some("alpha"), Some(0), Some(1)));
    // A layer that gave no range gets its input's.
    assert_eq!((layers[1]["id"].as_str(), layers[1]["minzoom"].as_i64(), layers[1]["maxzoom"].as_i64()), (Some("beta"), Some(0), Some(0)));
}

#[test]
fn an_input_with_no_tiles_adds_no_layer_and_no_bounds() {
    // What bundler -z leaves of a layer that starts above the cap: a file
    // with the layer's metadata and not one tile.
    let dir = scratch_dir("empty_input");
    let (a, _) = two_layers(&dir);
    let empty = dir.join("empty.mbtiles");
    write_plain(
        &empty,
        &Input { declares: Some("gamma"), tiles: vec![], minzoom: 12, maxzoom: 14, bounds: "-170,-80,170,80" },
    );
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &empty], &[]));

    let rows = metadata(&out);
    let ids: Vec<String> = vector_layers(&out).iter().map(|l| l["id"].as_str().unwrap().to_string()).collect();
    assert_eq!(ids, vec!["alpha"]);
    assert_eq!(rows["bounds"], "5.500000,49.250000,6.750000,50.500000");
    assert_eq!((rows["minzoom"].as_str(), rows["maxzoom"].as_str()), ("0", "1"));
}

#[test]
fn a_join_that_writes_no_tile_gives_no_zoom_range() {
    let dir = scratch_dir("no_tiles");
    let (a, b) = (dir.join("a.mbtiles"), dir.join("b.mbtiles"));
    let empty = |declares| Input { declares: Some(declares), tiles: vec![], minzoom: 12, maxzoom: 14, bounds: "0,0,1,1" };
    write_plain(&a, &empty("alpha"));
    write_plain(&b, &empty("beta"));
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    let rows = metadata(&out);
    assert!(stored_tiles(&out).is_empty());
    for absent in ["minzoom", "maxzoom", "bounds"] {
        assert!(!rows.contains_key(absent), "{absent}: {:?}", rows.get(absent));
    }
    assert_eq!(rows["name"], "Joined");
    assert!(vector_layers(&out).is_empty());
}

#[test]
fn a_metadata_row_with_no_value_is_passed_over() {
    // tippecanoe writes a value in every row, so only a file from elsewhere
    // has a NULL. The join used to read every row of every input as text
    // once all the tiles were written, and stopped there, naming no file.
    let dir = scratch_dir("null_metadata");
    let (a, b) = two_layers(&dir);
    set_metadata(&a, "description", None);
    set_metadata(&a, "bounds", None);
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    // b's alone.
    assert_eq!(metadata(&out)["bounds"], "5.000000,49.500000,6.500000,50.750000");
}

#[test]
fn a_bounds_row_that_is_not_four_numbers_is_left_out_with_a_warning() {
    let dir = scratch_dir("bad_bounds");
    let (a, b) = two_layers(&dir);
    set_metadata(&a, "bounds", Some("west,south,east,north"));
    let out = dir.join("out.mbtiles");

    let output = join(&out, &[&a, &b], &[]);

    assert_ok(&output);
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("warning") && stderr.contains("bounds") && stderr.contains("a.mbtiles"), "{stderr}");
    assert_eq!(metadata(&out)["bounds"], "5.000000,49.500000,6.500000,50.750000");
}

#[test]
fn an_input_whose_json_row_is_not_json_stops_the_join_before_anything_is_written() {
    // --no-check, so that the declared-layer check isn't what reads the row.
    // The join used to find this only after writing every tile.
    let dir = scratch_dir("bad_json");
    let (a, b) = two_layers(&dir);
    set_metadata(&b, "json", Some("{not json"));
    let out = dir.join("out.mbtiles");

    let output = join(&out, &[&a, &b], &["--no-check"]);

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("json") && stderr.contains("b.mbtiles"), "{stderr}");
    assert!(!out.exists(), "nothing may be written for inputs the join can't describe");
}

#[test]
fn an_existing_output_is_replaced() {
    // tile-join refuses without --force. The bundler clears its staging
    // path first either way.
    let dir = scratch_dir("replace");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");
    fs::write(&out, b"left by a run that was killed").unwrap();

    assert_ok(&join(&out, &[&a, &b], &[]));

    assert_eq!(stored_tiles(&out).len(), 2);
}

#[test]
fn a_layer_two_inputs_bring_into_one_tile_stops_the_join() {
    // Neither input declares its layer, so the tile itself is the only
    // place the clash shows. tile-join would merge the two layers' features;
    // concatenating them would write the layer twice.
    let dir = scratch_dir("shared_in_tile");
    let (a, b) = (dir.join("a.mbtiles"), dir.join("b.mbtiles"));
    let undeclared = |features| Input {
        declares: None,
        tiles: vec![(3, 4, 5, gzip(&layer("road", features)))],
        minzoom: 3,
        maxzoom: 3,
        bounds: "0,0,1,1",
    };
    write_plain(&a, &undeclared(1));
    write_plain(&b, &undeclared(2));

    let output = join(&dir.join("out.mbtiles"), &[&a, &b], &[]);

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains(r#"layer "road" comes from more than one input in tile 3/4/5"#), "{stderr}");
}

#[test]
fn inputs_that_declare_the_same_layer_are_refused_before_anything_is_written() {
    // The two never meet in a tile here, so the per-tile check has nothing
    // to find, and on a planet it would find the first shared tile only
    // hours in. Their metadata says it at once.
    let dir = scratch_dir("shared_declared");
    let (a, b) = (dir.join("first.mbtiles"), dir.join("second.mbtiles"));
    let declaring = |x| Input {
        declares: Some("building_polygon"),
        tiles: vec![(1, x, 0, gzip(&layer("building_polygon", 1)))],
        minzoom: 1,
        maxzoom: 1,
        bounds: "0,0,1,1",
    };
    write_tippecanoe_layout(&a, &declaring(0));
    write_plain(&b, &declaring(1));
    let out = dir.join("out.mbtiles");

    let output = join(&out, &[&a, &b], &[]);

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains(r#"layer "building_polygon" is declared by both"#), "{stderr}");
    assert!(stderr.contains("first.mbtiles") && stderr.contains("second.mbtiles"), "{stderr}");
    assert!(!out.exists(), "nothing may be written once the inputs are known to clash");
}

#[test]
fn no_check_joins_inputs_that_declare_the_same_layer() {
    // The bench's switch for timing the checks: with it the caller answers
    // for the layer names.
    let dir = scratch_dir("shared_declared_no_check");
    let (a, b) = (dir.join("first.mbtiles"), dir.join("second.mbtiles"));
    let declaring = |x| Input {
        declares: Some("building_polygon"),
        tiles: vec![(1, x, 0, gzip(&layer("building_polygon", 1)))],
        minzoom: 1,
        maxzoom: 1,
        bounds: "0,0,1,1",
    };
    write_plain(&a, &declaring(0));
    write_plain(&b, &declaring(1));
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &["--no-check"]));

    assert_eq!(stored_tiles(&out).len(), 2);
}

#[test]
fn inputs_are_opened_under_a_directory_name_a_uri_would_read_differently() {
    // Each input is opened by file: URI, which is how SQLite is told a file
    // is immutable. In a URI `?` starts the query, `#` the fragment and
    // `%25` is a `%`, so a working directory named like this one has to be
    // escaped on the way in. tile-join opens it without a URI.
    let dir = scratch_dir("uri").join("run#2 is 100%25 done?");
    fs::create_dir_all(&dir).unwrap();
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");

    assert_ok(&join(&out, &[&a, &b], &[]));

    assert_eq!(stored_tiles(&out).len(), 2);
    assert_ok(&compare(&out, &out));
}

#[test]
fn the_default_build_compresses_with_zlib_rs() {
    // The default build is the one a host gets. On the 43-input test set,
    // recompressing every tile as the bundler's join does, zlib-rs took
    // 6.95 s at 16 threads and 63.6 s at one, where flate2's own default,
    // miniz_oxide, took 9.48 s and 97.6 s (bench/results/bench_summary.txt).
    // This fails, as it should, when the tests are built with another
    // backend's feature.
    let dir = scratch_dir("backend");
    let (a, b) = two_layers(&dir);

    let output = join(&dir.join("out.mbtiles"), &[&a, &b], &[]);

    assert_ok(&output);
    let report: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(report["flate2_backend"], "zlib-rs");
}

#[test]
fn join_warns_exactly_when_its_sqlite_has_the_shared_page_cache() {
    // Which of the two this binary is depends on where cargo was run: it
    // reads .cargo/config.toml from the working directory, not from the
    // manifest's. Either way the warning and the report have to agree.
    let dir = scratch_dir("sqlite_build");
    let (a, b) = two_layers(&dir);

    let output = join(&dir.join("out.mbtiles"), &[&a, &b], &[]);

    assert_ok(&output);
    let report: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    let shared = report["sqlite_shared_page_cache"].as_bool().expect("the report says how SQLite was built");
    let warned = String::from_utf8_lossy(&output.stderr).contains("shared page cache");
    assert_eq!(warned, shared);
}

#[test]
fn a_build_that_read_the_crates_cargo_config_has_private_page_caches() {
    // cargo gives .cargo/config.toml's [env] to rustc as well as to
    // libsqlite3-sys's build script, so this is the flag exactly when the
    // build read that file: one made in the crate's directory, as CI and
    // setup_ubuntu.sh make it. Then SQLite must report the option gone. If
    // libsqlite3-sys stopped honouring the variable, the join would be 3.7
    // times slower at 16 threads and nothing else here would notice.
    let flags = option_env!("LIBSQLITE3_FLAGS").unwrap_or("");
    if !flags.split_whitespace().any(|flag| flag == "-USQLITE_ENABLE_MEMORY_MANAGEMENT") {
        return;
    }
    let dir = scratch_dir("sqlite_private_cache");
    let (a, b) = two_layers(&dir);

    let output = join(&dir.join("out.mbtiles"), &[&a, &b], &[]);

    assert_ok(&output);
    let report: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(report["sqlite_shared_page_cache"], false);
    assert!(!String::from_utf8_lossy(&output.stderr).contains("shared page cache"));
}

#[cfg(unix)]
#[test]
fn a_join_that_needs_more_open_files_than_allowed_stops_before_writing() {
    let dir = scratch_dir("fd_limit");
    let (a, b) = two_layers(&dir);
    let out = dir.join("out.mbtiles");
    std::fs::write(&out, b"the previous bundle").unwrap();

    // sh's `ulimit -n` lowers the hard limit along with the soft one, so the
    // binary cannot raise it again. Two inputs on 64 threads is 128
    // connections; (64 - 16) / 2 = 24 threads would fit.
    let output = Command::new("sh")
        .arg("-c")
        .arg(r#"ulimit -n 64 && exec "$0" "$@""#)
        .arg(binary())
        .args(["join", "--threads", "64", "--output"])
        .arg(&out)
        .args([&a, &b])
        .output()
        .unwrap();

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("128 files at once"), "{stderr}");
    assert!(stderr.contains("may open 64"), "{stderr}");
    assert!(stderr.contains("--threads 24"), "{stderr}");
    assert_eq!(std::fs::read(&out).unwrap(), b"the previous bundle");
}

#[test]
fn version_flag_names_the_binary() {
    let output = Command::new(binary()).arg("--version").output().unwrap();

    assert_ok(&output);
    assert_eq!(String::from_utf8_lossy(&output.stdout).trim(), concat!("abt-tilejoin ", env!("CARGO_PKG_VERSION")));
}

// ------------------------------------------------------------- compare ---

fn compare(a: &Path, b: &Path) -> Output {
    Command::new(binary()).arg("compare").arg(a).arg(b).output().unwrap()
}

#[test]
fn compare_passes_two_joins_of_the_same_inputs() {
    let dir = scratch_dir("compare_same");
    let (a, b) = two_layers(&dir);
    let (recompressed, passed_through) = (dir.join("one.mbtiles"), dir.join("two.mbtiles"));
    assert_ok(&join(&recompressed, &[&a, &b], &[]));
    assert_ok(&join(&passed_through, &[&a, &b], &["--passthrough"]));

    let output = compare(&recompressed, &passed_through);

    assert_ok(&output);
    assert!(String::from_utf8_lossy(&output.stdout).contains("COMPARE OK"));
}

#[test]
fn compare_fails_when_a_layer_has_lost_a_feature() {
    let dir = scratch_dir("compare_diff");
    let (a, b) = two_layers(&dir);
    let joined = dir.join("joined.mbtiles");
    assert_ok(&join(&joined, &[&a, &b], &[]));
    let short = dir.join("short.mbtiles");
    write_plain(
        &short,
        &Input {
            declares: Some("alpha"),
            tiles: vec![
                (0, 0, 0, gzip(&[layer("alpha", 2), layer("beta", 2)].concat())),
                (1, 1, 0, gzip(&layer("alpha", 5))),
            ],
            minzoom: 0,
            maxzoom: 1,
            bounds: "0,0,1,1",
        },
    );

    let output = compare(&joined, &short);

    assert_eq!(output.status.code(), Some(2));
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(stdout.contains("feature counts differ: 1"), "{stdout}");
    assert!(stdout.contains("COMPARE FOUND DIFFERENCES"), "{stdout}");
}
