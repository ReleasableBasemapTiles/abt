---
paths:
  - "abtv2-tools/vundler-rs/**/*"
  - "abtv2-tools/tilejoin-rs/**/*"
  - "abtv2-tools/tilejoin-rs/.cargo/config.toml"
  - "abtv2-tools/*/Cargo.toml"
---

# Rust (`abtv2-tools/vundler-rs/`, `abtv2-tools/tilejoin-rs/`)

<!-- Loaded when a file matching `paths` is read or edited. CLAUDE.md's table lists it. -->

Both crates are edition 2024, and the Python stages run their binaries from `PATH`. "vundler-rs"
and "tilejoin-rs" in `CONTEXT.md` say why each is built the way it is. Paths here are relative to
`abtv2-tools/` unless they start with `docs/`, `tests/`, or `.github/`.

- `vundler-rs/tests/reference/vundler_reference.py` is a frozen transcription of the Python
  implementation from before the port, and the golden tests use it as the oracle. **Never edit
  it to match new output.** The golden tests compare semantically: per-tile payloads plus
  `metadata.json`, not byte-identical bundle files.
- **Keep `docs/reference/tilejoin-rs.md` current.** It lists how `abt-tilejoin`'s output differs
  from `tile-join`'s, so a change to what the binary writes changes that page.
- **Run cargo for `abt-tilejoin` from inside `tilejoin-rs/`.** cargo reads `.cargo/config.toml`
  from the directory it runs in, and that file sets the SQLite build flags. A build made with
  `--manifest-path` from elsewhere is correct but 3.7 times slower at 16 threads; `join` warns
  about it, and one test in `tests/cli.rs` checks only a build that did read the file.
- `tilejoin-rs/bench/` is a measurement harness that CI doesn't run. `bench/results/` holds the
  numbers `docs/project/rust-assessment.md` quotes: don't regenerate or edit them.
- **A new crate under `abtv2-tools/` needs its own job in `.github/workflows/tests.yml`,** with
  a cargo cache keyed on the compiler and the crate. `tests/test_ci_cargo_cache.py` fails
  without one. Add the crate's directory to this file's `paths` too.
