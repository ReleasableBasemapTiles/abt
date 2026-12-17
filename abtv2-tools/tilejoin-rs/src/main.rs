//! abt-tilejoin: a `tile-join` replacement for inputs that each bring their
//! own layer names. It began as the prototype the Rust assessment measured
//! against `tile-join`, and the measurement options it grew are still here
//! (`--mode`, `--locking`, `--chunk`, `--mmap-mb`, `--no-check`): bench/ uses
//! them.
//!
//! `join` merges N vector mbtiles into one by concatenating, per tile, the
//! raw (gunzipped) Mapbox Vector Tile bytes of every input that has that
//! tile, then gzipping once. An MVT is a protobuf message whose only
//! top-level field is `repeated Layer layers = 3`, and concatenating
//! serialized protobuf messages merges their repeated fields, so no feature
//! is decoded. That is only correct while no two inputs carry a layer of the
//! same name in the same tile. `join` checks that twice: against the layers
//! the inputs declare in their metadata, before it reads a tile, and on
//! every merged tile, for an input that declares nothing.
//!
//! `compare` checks two mbtiles against each other on every tile: same tile
//! keys, same layer names, same feature count per layer.

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::mpsc;
use std::time::Instant;

use anyhow::{Context, Result, anyhow, bail};
use clap::{Parser, Subcommand, ValueEnum};
use rayon::prelude::*;
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};

#[derive(Parser)]
#[command(name = "abt-tilejoin", version)]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Merge mbtiles by concatenating raw tile bytes.
    Join(JoinArgs),
    /// Compare two mbtiles on every tile: keys, layer names, feature counts.
    Compare {
        a: PathBuf,
        b: PathBuf,
        #[arg(long)]
        threads: Option<usize>,
    },
}

#[derive(Clone, Copy, PartialEq, Eq, ValueEnum, Debug)]
enum Codec {
    /// flate2, with whichever backend this binary was built with.
    Flate2,
    /// libdeflate (C), through the libdeflater crate.
    Libdeflate,
}

#[derive(Clone, Copy, PartialEq, Eq, ValueEnum, Debug)]
enum Mode {
    /// gunzip every input tile, concatenate, gzip once (the real thing).
    Recompress,
    /// MEASUREMENT ONLY: concatenate the inputs' gzip members without
    /// touching them. A multi-member gzip stream that most tile clients
    /// will not read past its first member. Shows the read + write floor.
    GzipMembers,
}

#[derive(Parser)]
struct JoinArgs {
    /// Input mbtiles, each holding its own distinctly named layer(s).
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    #[arg(short, long)]
    output: PathBuf,
    /// Worker threads (the SQLite writer is one more thread). Default: all cores.
    #[arg(long)]
    threads: Option<usize>,
    /// Copy a tile that only one input has straight through, still gzipped.
    #[arg(long)]
    passthrough: bool,
    /// gzip level. tippecanoe and tile-join 2.79.0 use zlib's default, 6.
    #[arg(long, default_value_t = 6)]
    level: u32,
    #[arg(long, value_enum, default_value_t = Codec::Flate2)]
    codec: Codec,
    #[arg(long, value_enum, default_value_t = Mode::Recompress)]
    mode: Mode,
    /// Tile keys handed to a worker at a time.
    #[arg(long, default_value_t = 4)]
    chunk: usize,
    /// Value of the `name` metadata row.
    #[arg(short = 'n', long, default_value = "test")]
    name: String,
    /// Skip both duplicate-layer-name checks, the one on the inputs'
    /// metadata and the one on every merged tile (to time the second).
    #[arg(long)]
    no_check: bool,
    /// How the inputs are opened. `ro` is what vundler-rs does and takes and
    /// drops a POSIX file lock around every single-tile query.
    #[arg(long, value_enum, default_value_t = Locking::Immutable)]
    locking: Locking,
    /// PRAGMA mmap_size for the input connections, in MiB (0 = read with pread).
    #[arg(long, default_value_t = 0)]
    mmap_mb: u64,
    /// Page cache of each input connection, in KiB (0 = SQLite's default,
    /// about 8 MiB once full). There are inputs x threads of these.
    #[arg(long, default_value_t = 0)]
    reader_cache_kb: i64,
}

#[derive(Clone, Copy, PartialEq, Eq, ValueEnum, Debug)]
enum Locking {
    /// `?mode=ro`: SQLite locks and unlocks the file for each query.
    Ro,
    /// `?mode=ro` plus one read transaction held open per connection, so the
    /// shared lock is taken once.
    RoTxn,
    /// `?immutable=1`: no locking and no change detection at all. Only safe
    /// because nothing writes the inputs while the join runs.
    Immutable,
}

static READ_OPTS: std::sync::OnceLock<(Locking, u64, i64)> = std::sync::OnceLock::new();

fn main() -> Result<()> {
    raise_fd_limit();
    match Cli::parse().cmd {
        Cmd::Join(a) => join(&a),
        Cmd::Compare { a, b, threads } => compare(&a, &b, threads),
    }
}

/// File descriptors a join needs beyond its input connections: the standard
/// streams, the output database, and the temporary files SQLite sorts the
/// output's index in.
const FD_HEADROOM: u64 = 16;

/// The soft open-file limit to ask for, given the hard one. macOS rejects a
/// soft limit above OPEN_MAX (10240) even when the hard limit is
/// "unlimited". Linux takes the hard limit itself, and the cap must not
/// apply there: 62 inputs on a 192-thread host is 11,904 connections.
fn wanted_fd_limit(hard: libc::rlim_t, macos: bool) -> libc::rlim_t {
    if macos { hard.min(10240) } else { hard }
}

/// Every worker thread keeps one connection per input, so a join holds
/// inputs x threads file descriptors: 62 inputs on 16 threads is 992, and
/// the default soft limit is 256 on macOS and 1024 on Linux.
fn raise_fd_limit() {
    unsafe {
        let mut lim = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut lim) == 0 {
            let want = wanted_fd_limit(lim.rlim_max, cfg!(target_os = "macos"));
            if lim.rlim_cur < want {
                lim.rlim_cur = want;
                libc::setrlimit(libc::RLIMIT_NOFILE, &lim);
            }
        }
    }
}

/// How many files this process may have open, after `raise_fd_limit`.
fn open_file_limit() -> Option<u64> {
    unsafe {
        let mut lim = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        (libc::getrlimit(libc::RLIMIT_NOFILE, &mut lim) == 0).then_some(lim.rlim_cur as u64)
    }
}

/// What to stop with when `limit` open files cannot hold a connection to
/// every input on every thread. Without it the join fails at whichever
/// connection is one too many, with SQLite's "unable to open database
/// file", which names neither the limit nor a way out.
fn open_file_shortfall(inputs: usize, threads: usize, limit: u64) -> Option<String> {
    let connections = inputs as u64 * threads as u64;
    if connections + FD_HEADROOM <= limit {
        return None;
    }
    let fits = limit.saturating_sub(FD_HEADROOM) / inputs.max(1) as u64;
    let way_out = if fits >= 1 {
        format!("raise the limit (ulimit -n) or pass --threads {fits}")
    } else {
        "raise the limit (ulimit -n)".to_string()
    };
    Some(format!(
        "this join keeps {inputs} inputs open on each of {threads} threads, {connections} files at once, \
         and this process may open {limit}: {way_out}"
    ))
}

// ---------------------------------------------------------------- sqlite ---

/// The `file:` URI SQLite opens `path` by, with `query` as its parameters.
/// The inputs are opened by URI because that is the only way to say
/// `immutable=1`. SQLite reads three characters of a URI's path as its own:
/// `?` starts the parameters, `#` a fragment it drops, and `%` an escaped
/// byte. A working directory named `run#2` held no file SQLite could find
/// until these were escaped. An absolute path gets an empty authority
/// (`file:///rbt/...`), so one that starts with `//` isn't read as a host.
fn sqlite_uri(path: &Path, query: &str) -> String {
    let mut uri = String::from(if path.is_absolute() { "file://" } else { "file:" });
    for c in path.display().to_string().chars() {
        match c {
            '%' => uri.push_str("%25"),
            '?' => uri.push_str("%3f"),
            '#' => uri.push_str("%23"),
            c => uri.push(c),
        }
    }
    uri.push('?');
    uri.push_str(query);
    uri
}

fn open_readonly(path: &Path) -> Result<Connection> {
    let (locking, mmap_mb, cache_kb) = *READ_OPTS.get_or_init(|| (Locking::Immutable, 0, 0));
    let uri = sqlite_uri(path, if locking == Locking::Immutable { "immutable=1" } else { "mode=ro" });
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let conn = Connection::open_with_flags(uri, flags).with_context(|| format!("opening {}", path.display()))?;
    if mmap_mb > 0 {
        conn.pragma_update(None, "mmap_size", (mmap_mb << 20) as i64)?;
    }
    if cache_kb > 0 {
        conn.pragma_update(None, "cache_size", -cache_kb)?;
    }
    if locking == Locking::RoTxn {
        conn.execute_batch("BEGIN")?;
    }
    Ok(conn)
}

/// SQLite's compile-time options as `PRAGMA compile_options` gives them,
/// without the SQLITE_ prefix.
fn sqlite_compile_options() -> Result<Vec<String>> {
    let conn = Connection::open_in_memory()?;
    let mut stmt = conn.prepare("PRAGMA compile_options")?;
    let options = stmt.query_map([], |r| r.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
    Ok(options)
}

/// What to tell the user when this binary's SQLite was built with
/// SQLITE_ENABLE_MEMORY_MANAGEMENT, as rusqlite's bundled build is unless
/// LIBSQLITE3_FLAGS says otherwise. The option makes every connection in
/// the process share one page cache behind one mutex, and `join` holds a
/// connection per input on every thread. This crate's .cargo/config.toml
/// undefines it, but cargo reads that file from the directory it is run in
/// and its parents, not from the manifest's: `cargo build --manifest-path`
/// from the repository root builds without it and says nothing.
fn shared_page_cache_warning(compile_options: &[String]) -> Option<&'static str> {
    compile_options.iter().any(|o| o == "ENABLE_MEMORY_MANAGEMENT").then_some(
        "warning: this abt-tilejoin was built with SQLite's shared page cache (SQLITE_ENABLE_MEMORY_MANAGEMENT), \
         so its threads wait on one lock: 25.1 s against 6.8 s at 16 threads on the test set. \
         Run cargo build in the crate's own directory, where .cargo/config.toml turns that off.",
    )
}

fn has_table(conn: &Connection, name: &str) -> Result<bool> {
    let n: i64 = conn.query_row(
        "SELECT count(*) FROM sqlite_master WHERE type IN ('table','view') AND name = ?1",
        [name],
        |r| r.get(0),
    )?;
    Ok(n > 0)
}

/// (zoom, column, row) packed so that sorting the integer sorts by
/// (zoom, column, row), the order of tippecanoe's `map_index`.
fn pack(z: i64, x: i64, y: i64) -> u64 {
    ((z as u64) << 56) | ((x as u64) << 28) | (y as u64)
}

fn unpack(k: u64) -> (i64, i64, i64) {
    ((k >> 56) as i64, ((k >> 28) & 0x0fff_ffff) as i64, (k & 0x0fff_ffff) as i64)
}

/// All tile keys of one mbtiles, read from `map` when it exists (tippecanoe
/// and tile-join output) so that no blob page is touched, else from `tiles`.
fn list_keys(path: &Path) -> Result<Vec<u64>> {
    let conn = open_readonly(path)?;
    let table = if has_table(&conn, "map")? { "map" } else { "tiles" };
    let mut stmt = conn.prepare(&format!("SELECT zoom_level, tile_column, tile_row FROM {table}"))?;
    let mut keys = stmt
        .query_map([], |r| Ok(pack(r.get(0)?, r.get(1)?, r.get(2)?)))?
        .collect::<rusqlite::Result<Vec<u64>>>()?;
    keys.sort_unstable();
    Ok(keys)
}

/// The layer ids an input declares: `vector_layers[].id` in the `json` row
/// of its metadata, which tippecanoe writes for every tileset. Empty for an
/// input with no such row.
fn declared_layers(path: &Path) -> Result<BTreeSet<String>> {
    let conn = open_readonly(path)?;
    if !has_table(&conn, "metadata")? {
        return Ok(BTreeSet::new());
    }
    let json: Option<String> =
        conn.query_row("SELECT value FROM metadata WHERE name = 'json'", [], |r| r.get(0)).optional()?;
    let Some(json) = json else {
        return Ok(BTreeSet::new());
    };
    let json: serde_json::Value =
        serde_json::from_str(&json).with_context(|| format!("the json metadata row of {}", path.display()))?;
    let ids = json.get("vector_layers").and_then(|l| l.as_array()).into_iter().flatten();
    Ok(ids.filter_map(|l| l.get("id").and_then(|id| id.as_str()).map(str::to_string)).collect())
}

/// Stops the join before any tile is read when two inputs declare the same
/// layer. The per-tile check in `join` finds the same clash only at the
/// first tile both inputs have, which on a planet can be hours in, and never
/// if they share no tile: then the output would list the layer twice in
/// `vector_layers`. tile-join accepts such inputs and merges the features.
fn check_declared_layers(inputs: &[PathBuf]) -> Result<()> {
    let mut declared_by: BTreeMap<String, &Path> = BTreeMap::new();
    for path in inputs {
        for id in declared_layers(path)? {
            if let Some(first) = declared_by.insert(id.clone(), path) {
                bail!(
                    "layer {id:?} is declared by both {} and {}: abt-tilejoin joins layers without merging their \
                     features, so every input needs its own layer names. tile-join merges such inputs.",
                    first.display(),
                    path.display()
                );
            }
        }
    }
    Ok(())
}

// One read-only connection per (worker thread, input), opened on first use
// and kept for the life of the thread, as vundler-rs keeps one per thread.
thread_local! {
    static CONNS: RefCell<Vec<Option<Connection>>> = const { RefCell::new(Vec::new()) };
}

const FETCH_SQL: &str = "SELECT tile_data FROM tiles WHERE zoom_level = ?1 AND tile_column = ?2 AND tile_row = ?3";

/// Runs `f` on the tile's blob, borrowed from SQLite (no copy), or on `None`
/// when this input has no such tile.
fn with_tile<T>(paths: &[PathBuf], input: usize, key: u64, f: impl FnOnce(Option<&[u8]>) -> Result<T>) -> Result<T> {
    CONNS.with(|cell| {
        let mut conns = cell.borrow_mut();
        if conns.len() < paths.len() {
            conns.resize_with(paths.len(), || None);
        }
        if conns[input].is_none() {
            conns[input] = Some(open_readonly(&paths[input])?);
        }
        let conn = conns[input].as_ref().unwrap();
        let (z, x, y) = unpack(key);
        let mut stmt = conn.prepare_cached(FETCH_SQL)?;
        let mut rows = stmt.query(params![z, x, y])?;
        match rows.next()? {
            Some(row) => f(Some(row.get_ref(0)?.as_blob()?)),
            None => f(None),
        }
    })
}

// ------------------------------------------------------------------ gzip ---

fn is_gzip(b: &[u8]) -> bool {
    b.len() >= 18 && b[0] == 0x1f && b[1] == 0x8b
}

thread_local! {
    static INFLATER: RefCell<libdeflater::Decompressor> = RefCell::new(libdeflater::Decompressor::new());
    static DEFLATER: RefCell<Option<(u32, libdeflater::Compressor)>> = const { RefCell::new(None) };
}

/// Appends the gunzipped tile to `raw`. A blob that is not gzip (tippecanoe
/// --no-tile-compression) is appended as it is.
fn gunzip_into(codec: Codec, blob: &[u8], raw: &mut Vec<u8>) -> Result<()> {
    if !is_gzip(blob) {
        raw.extend_from_slice(blob);
        return Ok(());
    }
    // The gzip trailer's ISIZE is the uncompressed length (mod 2^32).
    let raw_len = u32::from_le_bytes(blob[blob.len() - 4..].try_into().unwrap()) as usize;
    match codec {
        Codec::Flate2 => {
            raw.reserve(raw_len);
            flate2::bufread::GzDecoder::new(blob).read_to_end(raw)?;
        }
        Codec::Libdeflate => {
            let start = raw.len();
            raw.resize(start + raw_len, 0);
            let n = INFLATER
                .with(|d| d.borrow_mut().gzip_decompress(blob, &mut raw[start..]))
                .map_err(|e| anyhow!("libdeflate gunzip: {e:?}"))?;
            raw.truncate(start + n);
        }
    }
    Ok(())
}

fn gzip(codec: Codec, level: u32, raw: &[u8]) -> Result<Vec<u8>> {
    match codec {
        Codec::Flate2 => {
            let mut enc = flate2::write::GzEncoder::new(Vec::with_capacity(raw.len() / 2 + 64), flate2::Compression::new(level));
            enc.write_all(raw)?;
            Ok(enc.finish()?)
        }
        Codec::Libdeflate => DEFLATER.with(|cell| {
            let mut slot = cell.borrow_mut();
            if slot.as_ref().map(|(l, _)| *l) != Some(level) {
                let lvl = libdeflater::CompressionLvl::new(level as i32).map_err(|e| anyhow!("libdeflate level: {e:?}"))?;
                *slot = Some((level, libdeflater::Compressor::new(lvl)));
            }
            let comp = &mut slot.as_mut().unwrap().1;
            let mut out = vec![0u8; comp.gzip_compress_bound(raw.len())];
            let n = comp.gzip_compress(raw, &mut out).map_err(|e| anyhow!("libdeflate gzip: {e:?}"))?;
            out.truncate(n);
            Ok(out)
        }),
    }
}

// ------------------------------------------------------------- protobuf ----

fn varint(buf: &[u8], pos: &mut usize) -> Result<u64> {
    let mut v = 0u64;
    let mut shift = 0;
    loop {
        let b = *buf.get(*pos).ok_or_else(|| anyhow!("truncated varint"))?;
        *pos += 1;
        v |= ((b & 0x7f) as u64) << shift;
        if b < 0x80 {
            return Ok(v);
        }
        shift += 7;
        if shift > 63 {
            bail!("varint too long");
        }
    }
}

/// Calls `f(field number, payload)` for every length-delimited field of a
/// message and `g(field number, value)` for every varint field; skips the
/// fixed-width ones. Nothing nested is decoded.
fn fields<'a>(msg: &'a [u8], mut f: impl FnMut(u64, &'a [u8]), mut g: impl FnMut(u64, u64)) -> Result<()> {
    let mut pos = 0;
    while pos < msg.len() {
        let tag = varint(msg, &mut pos)?;
        let (field, wire) = (tag >> 3, tag & 7);
        match wire {
            0 => g(field, varint(msg, &mut pos)?),
            1 => pos += 8,
            2 => {
                let len = varint(msg, &mut pos)? as usize;
                let end = pos.checked_add(len).filter(|e| *e <= msg.len()).ok_or_else(|| anyhow!("field overruns message"))?;
                f(field, &msg[pos..end]);
                pos = end;
            }
            5 => pos += 4,
            w => bail!("unsupported wire type {w}"),
        }
    }
    if pos != msg.len() {
        bail!("fixed-width field overruns message");
    }
    Ok(())
}

struct LayerInfo<'a> {
    name: &'a [u8],
    features: u64,
    version: u64,
    extent: u64,
}

/// The layers of a raw tile: Tile.layers = 3; Layer.name = 1, .features = 2,
/// .extent = 5 (default 4096), .version = 15 (default 1).
fn layers(tile: &[u8]) -> Result<Vec<LayerInfo<'_>>> {
    let mut out = Vec::new();
    let mut err = None;
    fields(
        tile,
        |field, layer| {
            if field != 3 {
                return;
            }
            let (mut name, mut features): (&[u8], u64) = (b"", 0);
            let (mut version, mut extent) = (1u64, 4096u64);
            let r = fields(
                layer,
                |f, payload| match f {
                    1 => name = payload,
                    2 => features += 1,
                    _ => {}
                },
                |f, v| match f {
                    5 => extent = v,
                    15 => version = v,
                    _ => {}
                },
            );
            if let Err(e) = r {
                err = Some(e);
            }
            out.push(LayerInfo { name, features, version, extent });
        },
        |_, _| {},
    )?;
    match err {
        Some(e) => Err(e),
        None => Ok(out),
    }
}

// ------------------------------------------------------------------ join ---

#[derive(Default)]
struct Stats {
    tiles_passthrough: AtomicU64,
    tiles_merged: AtomicU64,
    blobs_read: AtomicU64,
    bytes_in: AtomicU64,
    bytes_raw: AtomicU64,
    bytes_out: AtomicU64,
    layers_out: AtomicU64,
    max_tile_out: AtomicU64,
    // Wall time summed over the worker threads, in nanoseconds.
    ns_read: AtomicU64,
    ns_gunzip: AtomicU64,
    ns_check: AtomicU64,
    ns_gzip: AtomicU64,
    ns_send: AtomicU64,
}

fn ns(t: Instant) -> u64 {
    t.elapsed().as_nanos() as u64
}

struct Batch(Vec<(u64, Vec<u8>)>);

fn join(args: &JoinArgs) -> Result<()> {
    let t_start = Instant::now();
    READ_OPTS.set((args.locking, args.mmap_mb, args.reader_cache_kb)).ok();
    if args.inputs.len() > 128 {
        bail!("which inputs hold a tile is tracked in a u128: at most 128 inputs");
    }
    let shared_page_cache = shared_page_cache_warning(&sqlite_compile_options()?);
    if let Some(warning) = shared_page_cache {
        eprintln!("{warning}");
    }
    if !args.no_check {
        check_declared_layers(&args.inputs)?;
    }
    let threads = args.threads.unwrap_or_else(|| std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1));
    if let Some(shortfall) = open_file_limit().and_then(|limit| open_file_shortfall(args.inputs.len(), threads, limit)) {
        bail!(shortfall);
    }
    let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build()?;

    // 1. Union of tile keys, with a bitmask of the inputs that hold each one.
    let per_input: Vec<Vec<u64>> =
        pool.install(|| args.inputs.par_iter().map(|p| list_keys(p)).collect::<Result<Vec<_>>>())?;
    let mut pairs: Vec<(u64, u8)> = Vec::with_capacity(per_input.iter().map(Vec::len).sum());
    for (i, keys) in per_input.iter().enumerate() {
        pairs.extend(keys.iter().map(|k| (*k, i as u8)));
    }
    let input_tiles: Vec<usize> = per_input.iter().map(Vec::len).collect();
    drop(per_input);
    pool.install(|| pairs.par_sort_unstable());
    let mut work: Vec<(u64, u128)> = Vec::new();
    for (k, i) in pairs.iter().copied() {
        match work.last_mut() {
            Some((last, mask)) if *last == k => *mask |= 1u128 << i,
            _ => work.push((k, 1u128 << i)),
        }
    }
    drop(pairs);
    let enumerate_s = t_start.elapsed().as_secs_f64();

    // 2. The writer: one thread, one connection, no journal, no fsync.
    if args.output.exists() {
        std::fs::remove_file(&args.output)?;
    }
    let (tx, rx) = mpsc::sync_channel::<Batch>(4 * threads);
    let out_path = args.output.clone();
    let writer = std::thread::spawn(move || -> Result<(f64, f64, f64)> {
        let mut conn = Connection::open(&out_path)?;
        conn.execute_batch(
            "PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA locking_mode = EXCLUSIVE;
             PRAGMA cache_size = -262144;
             CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);
             CREATE TABLE metadata (name TEXT, value TEXT);",
        )?;
        let (mut insert_s, mut pending) = (0f64, 0usize);
        let mut txn = conn.transaction()?;
        for Batch(tiles) in rx {
            let t = Instant::now();
            {
                let mut stmt = txn.prepare_cached("INSERT INTO tiles VALUES (?1, ?2, ?3, ?4)")?;
                for (key, data) in &tiles {
                    let (z, x, y) = unpack(*key);
                    stmt.execute(params![z, x, y, data])?;
                }
            }
            pending += tiles.len();
            if pending >= 100_000 {
                txn.commit()?;
                txn = conn.transaction()?;
                pending = 0;
            }
            insert_s += t.elapsed().as_secs_f64();
        }
        let t = Instant::now();
        txn.commit()?;
        let commit_s = t.elapsed().as_secs_f64();
        let t = Instant::now();
        conn.execute_batch("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);")?;
        Ok((insert_s, commit_s, t.elapsed().as_secs_f64()))
    });

    // 3. The workers.
    let stats = Stats::default();
    let t_work = Instant::now();
    let result = pool.install(|| {
        // with_max_len(1): rayon's adaptive splitter stops halving once it
        // has ~2x threads pieces and only splits a piece further if another
        // thread steals it. The keys are sorted by zoom, so the first piece
        // holds every low-zoom tile, which are by far the biggest, and it is
        // never stolen: one thread ground through it alone while the other
        // 15 finished and idled. Measured on the 172k-tile test set at 16
        // threads (flate2/miniz_oxide): 28.1 s without this line, 9.9 s with.
        work.par_chunks(args.chunk).with_max_len(1).try_for_each_with(tx, |tx, chunk| -> Result<()> {
            let mut batch = Vec::with_capacity(chunk.len());
            let mut raw: Vec<u8> = Vec::new();
            let mut starts: Vec<usize> = Vec::new();
            for &(key, mask) in chunk {
                let n_inputs = mask.count_ones();
                let mut out: Option<Vec<u8>> = None;
                raw.clear();
                starts.clear();
                let (mut t_read, mut t_gunzip) = (0u64, 0u64);
                for input in (0..args.inputs.len()).filter(|i| mask >> i & 1 == 1) {
                    let t = Instant::now();
                    with_tile(&args.inputs, input, key, |blob| {
                        let blob = blob.ok_or_else(|| anyhow!("tile vanished from input {input}"))?;
                        t_read += ns(t);
                        stats.bytes_in.fetch_add(blob.len() as u64, Relaxed);
                        if (n_inputs == 1 && args.passthrough) || args.mode == Mode::GzipMembers {
                            match &mut out {
                                None => out = Some(blob.to_vec()),
                                Some(o) => o.extend_from_slice(blob),
                            }
                        } else {
                            let t = Instant::now();
                            starts.push(raw.len());
                            gunzip_into(args.codec, blob, &mut raw)?;
                            t_gunzip += ns(t);
                        }
                        Ok(())
                    })?;
                }
                stats.blobs_read.fetch_add(n_inputs as u64, Relaxed);
                stats.ns_read.fetch_add(t_read, Relaxed);
                stats.ns_gunzip.fetch_add(t_gunzip, Relaxed);
                let data = match out {
                    Some(o) => {
                        stats.tiles_passthrough.fetch_add(1, Relaxed);
                        o
                    }
                    None => {
                        if !args.no_check {
                            // No two inputs may bring a layer of the same name
                            // into one tile: tile-join would merge their
                            // features, concatenation would write two layers.
                            let t = Instant::now();
                            let mut names: Vec<&[u8]> = Vec::new();
                            for (i, s) in starts.iter().enumerate() {
                                let end = starts.get(i + 1).copied().unwrap_or(raw.len());
                                for l in layers(&raw[*s..end])? {
                                    names.push(l.name);
                                }
                            }
                            stats.layers_out.fetch_add(names.len() as u64, Relaxed);
                            names.sort_unstable();
                            if let Some(w) = names.windows(2).find(|w| w[0] == w[1]) {
                                let (z, x, y) = unpack(key);
                                bail!("layer {:?} comes from more than one input in tile {z}/{x}/{y}", String::from_utf8_lossy(w[0]));
                            }
                            stats.ns_check.fetch_add(ns(t), Relaxed);
                        }
                        let t = Instant::now();
                        let gz = gzip(args.codec, args.level, &raw)?;
                        stats.ns_gzip.fetch_add(ns(t), Relaxed);
                        stats.bytes_raw.fetch_add(raw.len() as u64, Relaxed);
                        stats.tiles_merged.fetch_add(1, Relaxed);
                        gz
                    }
                };
                stats.bytes_out.fetch_add(data.len() as u64, Relaxed);
                stats.max_tile_out.fetch_max(data.len() as u64, Relaxed);
                batch.push((key, data));
            }
            let t = Instant::now();
            tx.send(Batch(batch)).map_err(|_| anyhow!("writer thread stopped"))?;
            stats.ns_send.fetch_add(ns(t), Relaxed);
            Ok(())
        })
    });
    let work_s = t_work.elapsed().as_secs_f64();
    // try_for_each_with dropped every sender, so the writer drains and stops.
    let (insert_s, commit_s, index_s) = writer.join().map_err(|_| anyhow!("writer panicked"))??;
    result?;

    // 4. Metadata.
    let t = Instant::now();
    write_metadata(args)?;
    let metadata_s = t.elapsed().as_secs_f64();

    // 5. Report (JSON on stdout).
    let mut hist: BTreeMap<u32, u64> = BTreeMap::new();
    for (_, mask) in &work {
        *hist.entry(mask.count_ones()).or_default() += 1;
    }
    let g = |a: &AtomicU64| a.load(Relaxed);
    let secs = |a: &AtomicU64| (a.load(Relaxed) as f64 / 1e9 * 1000.0).round() / 1000.0;
    let report = serde_json::json!({
        "threads": threads, "passthrough": args.passthrough, "level": args.level,
        "codec": format!("{:?}", args.codec), "flate2_backend": flate2_backend(), "mode": format!("{:?}", args.mode),
        "locking": format!("{:?}", args.locking), "mmap_mb": args.mmap_mb, "chunk": args.chunk, "reader_cache_kb": args.reader_cache_kb,
        "sqlite_shared_page_cache": shared_page_cache.is_some(),
        "inputs": args.inputs.len(), "input_tiles_total": input_tiles.iter().sum::<usize>(),
        "tiles_out": work.len(), "tiles_passthrough": g(&stats.tiles_passthrough), "tiles_merged": g(&stats.tiles_merged),
        "blobs_read": g(&stats.blobs_read), "bytes_in_gz": g(&stats.bytes_in), "bytes_raw_merged": g(&stats.bytes_raw),
        "bytes_out_gz": g(&stats.bytes_out), "max_tile_out": g(&stats.max_tile_out), "layers_in_merged_tiles": g(&stats.layers_out),
        "inputs_per_tile_histogram": hist,
        "wall_s": {
            "enumerate": enumerate_s, "workers": work_s, "writer_insert": insert_s, "writer_final_commit": commit_s,
            "writer_create_index": index_s, "metadata": metadata_s, "total": t_start.elapsed().as_secs_f64(),
        },
        "worker_thread_seconds_summed": {
            "read": secs(&stats.ns_read), "gunzip": secs(&stats.ns_gunzip), "layer_check": secs(&stats.ns_check),
            "gzip": secs(&stats.ns_gzip), "blocked_on_writer": secs(&stats.ns_send),
        },
    });
    println!("{report}");
    Ok(())
}

fn flate2_backend() -> &'static str {
    if cfg!(feature = "zlib-sys") {
        "zlib (system libz)"
    } else if cfg!(feature = "zlib-rs") {
        "zlib-rs"
    } else {
        "miniz_oxide"
    }
}

/// Just enough metadata for the result to open as a vector tileset: zoom
/// range, the union of the inputs' bounds, and the inputs' `vector_layers`
/// in one array. Not what tile-join writes: the tilejoin-rs reference page
/// in the abt docs lists the differences.
fn write_metadata(args: &JoinArgs) -> Result<()> {
    let (mut minzoom, mut maxzoom) = (i64::MAX, i64::MIN);
    let mut bounds = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
    let mut vector_layers: Vec<serde_json::Value> = Vec::new();
    for path in &args.inputs {
        let conn = open_readonly(path)?;
        if !has_table(&conn, "metadata")? {
            continue;
        }
        let mut stmt = conn.prepare("SELECT name, value FROM metadata")?;
        let rows = stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
        for row in rows {
            let (name, value) = row?;
            match name.as_str() {
                "minzoom" => minzoom = minzoom.min(value.parse()?),
                "maxzoom" => maxzoom = maxzoom.max(value.parse()?),
                "bounds" => {
                    let b: Vec<f64> = value.split(',').map(|v| v.trim().parse()).collect::<Result<_, _>>()?;
                    if b.len() == 4 {
                        bounds = [bounds[0].min(b[0]), bounds[1].min(b[1]), bounds[2].max(b[2]), bounds[3].max(b[3])];
                    }
                }
                "json" => {
                    let v: serde_json::Value = serde_json::from_str(&value)?;
                    if let Some(layers) = v.get("vector_layers").and_then(|l| l.as_array()) {
                        vector_layers.extend(layers.iter().cloned());
                    }
                }
                _ => {}
            }
        }
    }
    vector_layers.sort_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
    let conn = Connection::open(&args.output)?;
    conn.execute_batch("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; CREATE UNIQUE INDEX name ON metadata (name);")?;
    let rows = [
        ("name", args.name.clone()),
        ("format", "pbf".to_string()),
        ("type", "overlay".to_string()),
        ("version", "2".to_string()),
        ("minzoom", minzoom.to_string()),
        ("maxzoom", maxzoom.to_string()),
        ("bounds", format!("{:.6},{:.6},{:.6},{:.6}", bounds[0], bounds[1], bounds[2], bounds[3])),
        ("generator", concat!("abt-tilejoin ", env!("CARGO_PKG_VERSION")).to_string()),
        ("json", serde_json::json!({ "vector_layers": vector_layers }).to_string()),
    ];
    for (name, value) in rows {
        conn.execute("INSERT INTO metadata (name, value) VALUES (?1, ?2)", params![name, value])?;
    }
    Ok(())
}

// --------------------------------------------------------------- compare ---

/// layer name -> (features, version, extent), for one stored tile.
fn summarize(blob: &[u8]) -> Result<BTreeMap<Vec<u8>, (u64, u64, u64)>> {
    let mut raw = Vec::new();
    if is_gzip(blob) {
        // MultiGzDecoder, so that a `--mode gzip-members` output is read whole.
        flate2::bufread::MultiGzDecoder::new(blob).read_to_end(&mut raw)?;
    } else {
        raw.extend_from_slice(blob);
    }
    let mut out = BTreeMap::new();
    for l in layers(&raw)? {
        if out.insert(l.name.to_vec(), (l.features, l.version, l.extent)).is_some() {
            bail!("layer {:?} appears twice in one tile", String::from_utf8_lossy(l.name));
        }
    }
    Ok(out)
}

fn compare(a: &Path, b: &Path, threads: Option<usize>) -> Result<()> {
    let threads = threads.unwrap_or_else(|| std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1));
    let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build()?;
    let paths = [a.to_path_buf(), b.to_path_buf()];
    let (ka, kb) = (list_keys(a)?, list_keys(b)?);
    let only_a = ka.iter().filter(|k| kb.binary_search(k).is_err()).count();
    let only_b = kb.iter().filter(|k| ka.binary_search(k).is_err()).count();
    let common: Vec<u64> = ka.iter().copied().filter(|k| kb.binary_search(k).is_ok()).collect();

    let (layer_set_diff, count_diff, header_diff) = (AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0));
    let (features_a, features_b, layers_a, identical_bytes) =
        (AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0));
    let examples = std::sync::Mutex::new(Vec::<String>::new());
    pool.install(|| {
        common.par_chunks(4).with_max_len(1).try_for_each(|chunk| -> Result<()> {
            for &key in chunk {
                let (mut same_bytes, sa) = with_tile(&paths, 0, key, |blob| {
                    let blob = blob.ok_or_else(|| anyhow!("missing"))?;
                    Ok((blob.to_vec(), summarize(blob)?))
                })?;
                let sb = with_tile(&paths, 1, key, |blob| {
                    let blob = blob.ok_or_else(|| anyhow!("missing"))?;
                    if blob != same_bytes.as_slice() {
                        same_bytes.clear();
                    }
                    summarize(blob)
                })?;
                if !same_bytes.is_empty() {
                    identical_bytes.fetch_add(1, Relaxed);
                }
                layers_a.fetch_add(sa.len() as u64, Relaxed);
                features_a.fetch_add(sa.values().map(|v| v.0).sum::<u64>(), Relaxed);
                features_b.fetch_add(sb.values().map(|v| v.0).sum::<u64>(), Relaxed);
                let kind = if !sa.keys().eq(sb.keys()) {
                    Some((&layer_set_diff, "layer names differ"))
                } else if sa.iter().zip(sb.iter()).any(|(x, y)| x.1.0 != y.1.0) {
                    Some((&count_diff, "feature counts differ"))
                } else if sa != sb {
                    Some((&header_diff, "layer version or extent differs"))
                } else {
                    None
                };
                if let Some((counter, what)) = kind {
                    counter.fetch_add(1, Relaxed);
                    let mut ex = examples.lock().unwrap();
                    if ex.len() < 10 {
                        let (z, x, y) = unpack(key);
                        let show = |s: &BTreeMap<Vec<u8>, (u64, u64, u64)>| {
                            s.iter().map(|(k, v)| format!("{}:{}/v{}/e{}", String::from_utf8_lossy(k), v.0, v.1, v.2)).collect::<Vec<_>>().join(" ")
                        };
                        ex.push(format!("{z}/{x}/{y} (tms row): {what}\n    A: {}\n    B: {}", show(&sa), show(&sb)));
                    }
                }
            }
            Ok(())
        })
    })?;
    let g = |a: &AtomicU64| a.load(Relaxed);
    println!("tiles: A={} B={} common={} only_in_A={only_a} only_in_B={only_b}", ka.len(), kb.len(), common.len());
    println!("layers in A (summed over tiles): {}   features: A={} B={}", g(&layers_a), g(&features_a), g(&features_b));
    println!(
        "tiles whose layer names differ: {}   feature counts differ: {}   only layer version/extent differs: {}   byte-identical blobs: {}",
        g(&layer_set_diff), g(&count_diff), g(&header_diff), g(&identical_bytes)
    );
    for e in examples.lock().unwrap().iter() {
        println!("  {e}");
    }
    let ok = only_a == 0 && only_b == 0 && g(&layer_set_diff) == 0 && g(&count_diff) == 0 && g(&header_diff) == 0;
    println!("{}", if ok { "COMPARE OK" } else { "COMPARE FOUND DIFFERENCES" });
    if !ok {
        std::process::exit(2);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn varint_reads_one_byte_and_many() {
        let mut pos = 0;
        assert_eq!(varint(&[0x05], &mut pos).unwrap(), 5);
        assert_eq!(pos, 1);
        // 4096 = 0x1000: low seven bits 0 with the continuation bit, then 0x20.
        let mut pos = 0;
        assert_eq!(varint(&[0x80, 0x20, 0xff], &mut pos).unwrap(), 4096);
        assert_eq!(pos, 2);
        let mut pos = 0;
        assert_eq!(varint(&[0xff; 9].iter().copied().chain([0x01]).collect::<Vec<u8>>(), &mut pos).unwrap(), u64::MAX);
    }

    #[test]
    fn varint_refuses_a_truncated_or_overlong_value() {
        assert!(varint(&[0x80], &mut 0).is_err());
        assert!(varint(&[], &mut 0).is_err());
        assert!(varint(&[0x80; 11], &mut 0).is_err());
    }

    #[test]
    fn the_shared_page_cache_warning_is_for_a_build_with_memory_management_only() {
        let options = |names: &[&str]| names.iter().map(|n| n.to_string()).collect::<Vec<_>>();
        // What rusqlite's bundled SQLite reports when built with its own flags.
        let stock = options(&["ENABLE_MEMORY_MANAGEMENT", "THREADSAFE=1"]);
        // What it reports under this crate's .cargo/config.toml.
        let tuned = options(&["DEFAULT_MEMSTATUS=0", "THREADSAFE=1"]);

        let warning = shared_page_cache_warning(&stock).expect("a stock build must be warned about");
        assert!(warning.contains(".cargo/config.toml"), "{warning}");
        assert_eq!(shared_page_cache_warning(&tuned), None);
    }

    #[test]
    fn the_open_file_limit_asked_for_is_the_hard_limit_except_on_macos() {
        // A planet join on a 192-thread Linux host holds 62 x 192 = 11,904
        // connections: the macOS cap must not apply there.
        assert_eq!(wanted_fd_limit(1 << 20, false), 1 << 20);
        assert_eq!(wanted_fd_limit(4096, false), 4096);
        // macOS reports an "unlimited" hard limit and still refuses more
        // than OPEN_MAX.
        assert_eq!(wanted_fd_limit(libc::rlim_t::MAX, true), 10240);
        assert_eq!(wanted_fd_limit(4096, true), 4096);
    }

    #[test]
    fn a_join_whose_connections_fit_the_open_file_limit_goes_ahead() {
        // 62 inputs on 48 threads is 2,976 connections.
        assert_eq!(open_file_shortfall(62, 48, 1 << 20), None);
        assert_eq!(open_file_shortfall(62, 48, 2976 + FD_HEADROOM), None);
    }

    #[test]
    fn a_join_that_needs_more_open_files_is_told_the_limit_and_the_threads_that_fit() {
        let message = open_file_shortfall(62, 48, 1024).expect("2,976 connections do not fit in 1,024");

        assert!(message.contains("62 inputs"), "{message}");
        assert!(message.contains("2976 files"), "{message}");
        assert!(message.contains("may open 1024"), "{message}");
        // (1024 - 16) / 62 = 16 threads fit.
        assert!(message.contains("ulimit -n") && message.contains("--threads 16"), "{message}");
    }

    #[test]
    fn a_limit_too_low_for_one_thread_offers_only_a_higher_limit() {
        let message = open_file_shortfall(62, 4, 64).expect("248 connections do not fit in 64");

        assert!(message.contains("ulimit -n"), "{message}");
        assert!(!message.contains("--threads"), "{message}");
    }

    #[test]
    fn a_sqlite_uri_escapes_what_a_uri_would_read_as_its_own() {
        assert_eq!(
            sqlite_uri(Path::new("/rbt/run#2/50%25?/a.mbtiles"), "immutable=1"),
            "file:///rbt/run%232/50%2525%3f/a.mbtiles?immutable=1"
        );
        // Spaces and non-ASCII letters mean nothing to SQLite's URI parser.
        assert_eq!(sqlite_uri(Path::new("/rbt/a b/\u{e9}.mbtiles"), "mode=ro"), "file:///rbt/a b/\u{e9}.mbtiles?mode=ro");
    }

    #[test]
    fn a_sqlite_uri_keeps_a_relative_path_relative_and_a_double_slash_a_path() {
        assert_eq!(sqlite_uri(Path::new("bundled/a.mbtiles"), "mode=ro"), "file:bundled/a.mbtiles?mode=ro");
        // file://host/path: without the empty authority SQLite would read
        // "rbt" here as a host name and refuse it.
        assert_eq!(sqlite_uri(Path::new("//rbt/a.mbtiles"), "mode=ro"), "file:////rbt/a.mbtiles?mode=ro");
    }

    #[test]
    fn pack_orders_keys_by_zoom_then_column_then_row_and_unpacks() {
        let mut keys = vec![pack(14, 0, 0), pack(3, 7, 1), pack(3, 2, 9), pack(3, 2, 4)];
        keys.sort_unstable();
        assert_eq!(keys.iter().map(|k| unpack(*k)).collect::<Vec<_>>(), vec![(3, 2, 4), (3, 2, 9), (3, 7, 1), (14, 0, 0)]);
        // The largest column and row of zoom 14, the deepest the pipeline tiles.
        assert_eq!(unpack(pack(14, 16383, 16383)), (14, 16383, 16383));
    }

    /// Tile.layers = 3 holding Layer.name = 1 and `features` empty
    /// Layer.features = 2, followed by whatever `tail` adds to the layer.
    fn layer_bytes(name: &str, features: usize, tail: &[u8]) -> Vec<u8> {
        let mut body = vec![0x0a, name.len() as u8];
        body.extend_from_slice(name.as_bytes());
        for _ in 0..features {
            body.extend_from_slice(&[0x12, 0x00]);
        }
        body.extend_from_slice(tail);
        let mut out = vec![0x1a, body.len() as u8];
        out.extend_from_slice(&body);
        out
    }

    #[test]
    fn layers_reads_each_layers_name_and_feature_count_without_decoding_features() {
        // Extent 4096 and version 2, as tippecanoe writes them.
        let mut tile = layer_bytes("road", 3, &[0x28, 0x80, 0x20, 0x78, 0x02]);
        tile.extend(layer_bytes("water", 0, &[]));

        let found = layers(&tile).unwrap();

        assert_eq!(found.len(), 2);
        assert_eq!((found[0].name, found[0].features, found[0].extent, found[0].version), (&b"road"[..], 3, 4096, 2));
        // A layer that sets neither gets the format's defaults.
        assert_eq!((found[1].name, found[1].features, found[1].extent, found[1].version), (&b"water"[..], 0, 4096, 1));
    }

    #[test]
    fn layers_skips_fixed_width_fields_and_refuses_a_field_that_overruns() {
        // A fixed32 (wire type 5) and a fixed64 (wire type 1) inside the layer.
        let tile = layer_bytes("a", 1, &[0x3d, 1, 2, 3, 4, 0x41, 1, 2, 3, 4, 5, 6, 7, 8]);
        assert_eq!(layers(&tile).unwrap()[0].features, 1);

        // The layer says 9 bytes follow and only 3 do.
        assert!(layers(&[0x1a, 0x09, 0x0a, 0x01, b'a']).is_err());
        // Inside the layer, the name says 5 bytes follow and only 1 does.
        assert!(layers(&[0x1a, 0x03, 0x0a, 0x05, b'a']).is_err());
    }
}
