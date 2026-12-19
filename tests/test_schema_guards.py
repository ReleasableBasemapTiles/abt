"""Cross-checks between rbt-schema and abtv2-tools that nothing enforces at
run time until hours into a build, or ever:

- export/<file>.json's layer_id must name an export.* table or view that
  carto_sql creates. The binding is by name alone, so a typo on either side
  makes the layer fail at export, after every earlier stage has run.
- A script that reads abt.dissolve_shards must never shard by a literal
  count. Its fan-out loops run 0 .. abt.dissolve_shards - 1, so a shard
  column computed `% 16` leaves every shard past the setting unprocessed,
  and those rows are silently missing from the output.
- execution_plan.yml must cover every carto_sql script exactly once, with
  weights only for scripts in its groups. `carto` runs this check itself
  only before it runs the groups (a plan and -n above 1); at -n 1, the
  default below 12 vCPUs, it runs every script in filename order and never
  checks. Running it here on the real schema makes a drift fail in CI
  whatever -n a build would use.
- A group script may only create a schema or extension that the plan
  creates up front, so concurrent groups never race to create it first.
- Groups run concurrently, so a script may read a table, view or function
  that another script creates only if the plan orders the two: the creator
  in the prefix, or earlier in the same group. Otherwise the reader races
  the creator and fails, or reads the previous run's table, depending on
  which group gets a connection first.
- A layer script's `-- Sources:` header must list exactly the osm.* and
  aux_data.* tables its SQL reads. docs/schema/database.md is generated from
  the headers, so a table missing from one is missing from the lineage page,
  and a table that is no longer read stays on it.
- The lifecycle helpers in 001_set_schema.sql run once per row of the road,
  rail, power and runway tables, hundreds of millions of times on the planet.
  PostgreSQL inlines a SQL function into the calling query only when its body
  is one SELECT of an expression; with a sub-SELECT or a FROM it runs the
  function through the executor for every row and reports nothing.
- An aux config's ca_cert must be one PEM CA certificate under
  import/aux_data/certs/, and every file there must be some config's
  ca_cert. `download` reads it only when it fetches that source, and
  setup_ubuntu.sh adds every file there to the host's trust store, so an
  orphan would be trusted for nothing.
"""

import importlib.util
import json
import re
import ssl
import sys
from pathlib import Path

import pytest

REPO_DIR = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_DIR / "rbt-schema"
CARTO_SQL_DIR = SCHEMA_DIR / "carto_sql"
AUX_DATA_DIR = SCHEMA_DIR / "import" / "aux_data"

sys.path.insert(0, str(REPO_DIR / "abtv2-tools"))

from abt.carto_processing_model import CartoExecutionPlan, CartoProcessingModel  # noqa: E402
from abt.schema import DataSchema  # noqa: E402
from abt.utils.pg_config import PGConfig  # noqa: E402

CREATES_EXPORT_RELATION = re.compile(
    r"\bCREATE\s+(?:MATERIALIZED\s+VIEW|(?:UNLOGGED\s+)?TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?export\.(\w+)",
    re.IGNORECASE,
)
# `x % 16`, `x %% 16` (a modulus inside format()) or mod(x, 16), but not a
# positional format() placeholder such as %1$s.
LITERAL_MODULUS = re.compile(
    r"%{1,2}\s*(\d+)(?![\d$])|\bmod\s*\((?:[^,()]|\([^()]*\))+,\s*(\d+)\s*\)", re.IGNORECASE
)
CREATES_SCHEMA = re.compile(r"\bCREATE\s+SCHEMA\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.IGNORECASE)
CREATES_EXTENSION = re.compile(r"\bCREATE\s+EXTENSION\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.IGNORECASE)
# A schema-qualified function, table or view that a script creates.
CREATES_OBJECT = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|(?:UNLOGGED\s+)?TABLE|MATERIALIZED\s+VIEW|VIEW)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(\w+\.\w+)",
    re.IGNORECASE,
)
# A table that `import` loads: imposm writes osm.*, ogr2ogr writes aux_data.*.
SOURCE_TABLE = re.compile(r"\b((?:osm|aux_data)\.[a-z_][a-z_0-9]*)\b", re.IGNORECASE)
# A LANGUAGE SQL function written the way 001_set_schema.sql writes them:
# the options between RETURNS and AS, then a $func$-quoted body.
SQL_FUNCTION = re.compile(
    r"\bCREATE\s+OR\s+REPLACE\s+FUNCTION\s+(public\.\w+)\s*\([^)]*\)\s*"
    r"RETURNS\s+(?P<options>[^$]*?)\bAS\s+\$func\$(?P<body>.*?)\$func\$",
    re.IGNORECASE | re.DOTALL,
)
# Called once per input row by the line-layer scripts.
PER_ROW_SQL_FUNCTIONS = ("public.lifecycle_type", "public.lifecycle_subject")


def strip_comments_and_literals(text: str) -> str:
    """SQL without its -- comments and single-quoted literals, which mention
    table names and shard counts without acting on them."""
    text = re.sub(r"--[^\n]*", "", text)
    return re.sub(r"'(?:[^']|'')*'", "''", text)


def sql_code(path: Path) -> str:
    return strip_comments_and_literals(path.read_text())


def carto_sql_scripts():
    return sorted(CARTO_SQL_DIR.glob("*.sql"))


def literal_moduli(code: str):
    return [a or b for a, b in LITERAL_MODULUS.findall(code)]


@pytest.fixture(scope="module")
def plan():
    return CartoExecutionPlan.load(CARTO_SQL_DIR / "execution_plan.yml")


def test_every_export_layer_has_a_carto_sql_relation():
    created = {name for sql in carto_sql_scripts() for name in CREATES_EXPORT_RELATION.findall(sql_code(sql))}
    layer_ids = {
        path.name: json.loads(path.read_text())["layer_id"] for path in sorted((SCHEMA_DIR / "export").glob("*.json"))
    }
    assert layer_ids, "no export/*.json found"
    missing = {name: layer_id for name, layer_id in layer_ids.items() if layer_id not in created}
    assert not missing, f"layer_ids with no CREATE ... export.<layer_id> in carto_sql: {missing}"


@pytest.mark.parametrize(
    "code, moduli",
    [
        ("(row_number() OVER (ORDER BY n DESC) - 1) % 16 AS shard", ["16"]),
        ("WHERE abs(osm_id) %% 16 = %s", ["16"]),
        ("WHERE mod(abs(osm_id), 16) = 0", ["16"]),
        ("abs(osm_id) % COALESCE(current_setting('abt.dissolve_shards', true)::int, 16)", []),
        ("WHERE abs(osm_id) %% %s = %s", []),
        ("SELECT %1$s, %2$s FROM t", []),
    ],
)
def test_literal_modulus_detection(code, moduli):
    assert literal_moduli(strip_comments_and_literals(code)) == moduli


def test_dissolve_shard_readers_never_shard_by_a_literal_count():
    readers = [sql for sql in carto_sql_scripts() if "abt.dissolve_shards" in sql.read_text()]
    assert readers, "no carto_sql script reads abt.dissolve_shards any more; retire this test"
    offenders = {sql.name: literal_moduli(sql_code(sql)) for sql in readers}
    offenders = {name: moduli for name, moduli in offenders.items() if moduli}
    assert not offenders, (
        "modulus by a literal in a script that reads abt.dissolve_shards; use "
        f"COALESCE(current_setting('abt.dissolve_shards', true)::int, 16) instead: {offenders}"
    )


def unordered_reads(scripts: dict[str, str], plan) -> list[str]:
    """Each "<reader> reads <object> from <creator>" where the plan doesn't
    run the creator first. `scripts` maps a filename to its code. Only
    schema-qualified names are seen: an unqualified call such as zres() is
    not, and neither is a name built at run time."""
    position = {name: ("prefix", 0, i) for i, name in enumerate(plan.prefix)}
    position |= {name: ("group", g, i) for g, group in enumerate(plan.groups) for i, name in enumerate(group)}
    position |= {name: ("suffix", 0, i) for i, name in enumerate(plan.suffix)}

    def runs_before(creator, reader):
        (c_stage, c_group, c_index), (r_stage, r_group, r_index) = position[creator], position[reader]
        if c_stage != r_stage:
            return ("prefix", "group", "suffix").index(c_stage) < ("prefix", "group", "suffix").index(r_stage)
        return (c_stage != "group" or c_group == r_group) and c_index < r_index

    problems = []
    for creator, code in scripts.items():
        for created in sorted({name.lower() for name in CREATES_OBJECT.findall(code)}):
            reads_it = re.compile(rf"(?<![\w.]){re.escape(created)}\b", re.IGNORECASE)
            for reader, reader_code in scripts.items():
                if reader != creator and reads_it.search(reader_code) and not runs_before(creator, reader):
                    problems.append(f"{reader} reads {created} from {creator}")
    return problems


def test_unordered_read_detection():
    class Plan:
        prefix = ["001.sql"]
        groups = [["a.sql", "b.sql"], ["c.sql"]]
        suffix = ["099.sql"]

    scripts = {
        "001.sql": "CREATE OR REPLACE FUNCTION public.f(x text) RETURNS text",
        "a.sql": "CREATE UNLOGGED TABLE s.t AS SELECT public.f(x) FROM osm.x",
        "b.sql": "CREATE MATERIALIZED VIEW export.b AS SELECT * FROM s.t",
        "c.sql": "CREATE MATERIALIZED VIEW export.c AS SELECT * FROM osm.y",
        "099.sql": "SELECT * FROM export.b, export.c, s.t",
    }
    assert unordered_reads(scripts, Plan) == []
    scripts["c.sql"] += " JOIN s.t USING (id)"
    assert unordered_reads(scripts, Plan) == ["c.sql reads s.t from a.sql"]
    # Reading it before the creator in the same group is no better.
    scripts["c.sql"] = "CREATE MATERIALIZED VIEW export.c AS SELECT 1"
    scripts["a.sql"] += " JOIN export.b USING (id)"
    assert unordered_reads(scripts, Plan) == ["a.sql reads export.b from b.sql"]
    # A longer name that merely ends with the created one is another object.
    scripts["a.sql"] = "CREATE UNLOGGED TABLE s.t AS SELECT * FROM other.export.b, export.b_parts"
    assert unordered_reads(scripts, Plan) == []


def test_scripts_read_only_objects_the_plan_creates_first(plan):
    scripts = {sql.name: sql_code(sql) for sql in carto_sql_scripts()}
    problems = unordered_reads(scripts, plan)
    assert not problems, (
        "a script reads an object that a script in another group creates; put the reader after the "
        f"creator in one group, or create the object in a prefix script: {problems}"
    )


def db_schema_hook():
    """docs/_hooks/gen_db_schema.py, whose header parser decides what the
    lineage page shows. Using it here keeps this check and the page in step."""
    spec = importlib.util.spec_from_file_location("gen_db_schema", REPO_DIR / "docs" / "_hooks" / "gen_db_schema.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    return hook


def test_sources_headers_list_exactly_the_tables_each_script_reads(plan):
    hook = db_schema_hook()
    intermediates = hook._build_intermediate_token_re(plan.custom_schemas)
    wrong = {}
    for sql in carto_sql_scripts():
        header = hook._parse_script(sql, intermediates)
        if header is None:  # 000, 001 and 099 build no layer and have no LAYER header
            continue
        listed = {table for table, _annotation in header["sources"]}
        code = sql_code(sql)
        # 027 creates two aux_data lookup tables of its own; those aren't sources.
        own = {name.lower() for name in CREATES_OBJECT.findall(code)}
        read = {name.lower() for name in SOURCE_TABLE.findall(code)} - own
        if listed != read:
            wrong[sql.name] = {"listed, not read": sorted(listed - read), "read, not listed": sorted(read - listed)}
    assert not wrong, f"-- Sources: headers that disagree with the SQL below them: {wrong}"


def why_not_inlinable(options: str, body: str) -> list[str]:
    """The reasons PostgreSQL's inline_function() would refuse this SQL
    function, of the ones a source check can see: more than one SELECT (a
    sub-SELECT), a FROM clause, or a SET clause on the function."""
    reasons = []
    if len(re.findall(r"\bSELECT\b", body, re.IGNORECASE)) != 1:
        reasons.append("body is not a single SELECT (a sub-SELECT stops inlining)")
    if re.search(r"\bFROM\b", body, re.IGNORECASE):
        reasons.append("body has a FROM clause")
    if re.search(r"\bSET\s+\w+", options, re.IGNORECASE):
        reasons.append("function has a SET clause")
    return reasons


@pytest.mark.parametrize(
    "options, body, inlinable",
    [
        ("text LANGUAGE SQL IMMUTABLE ", "SELECT COALESCE(a, 'x');", True),
        ("text LANGUAGE SQL IMMUTABLE ", "SELECT CASE WHEN a = ANY (public.f()) THEN a END;", True),
        ("text LANGUAGE SQL IMMUTABLE ", "SELECT COALESCE(a, (SELECT s FROM unnest(b) AS u(s) LIMIT 1));", False),
        ("text LANGUAGE SQL IMMUTABLE ", "SELECT s FROM unnest(b) AS u(s) LIMIT 1;", False),
        ("text LANGUAGE SQL IMMUTABLE SET search_path = public ", "SELECT a;", False),
    ],
)
def test_inlinable_detection(options, body, inlinable):
    assert (not why_not_inlinable(options, strip_comments_and_literals(body))) == inlinable


def test_per_row_sql_functions_can_be_inlined():
    code = sql_code(CARTO_SQL_DIR / "001_set_schema.sql")
    functions = {m.group(1).lower(): m for m in SQL_FUNCTION.finditer(code)}
    missing = [name for name in PER_ROW_SQL_FUNCTIONS if name not in functions]
    assert not missing, f"not found in 001_set_schema.sql; update PER_ROW_SQL_FUNCTIONS: {missing}"
    blocked = {
        name: reasons
        for name in PER_ROW_SQL_FUNCTIONS
        if (reasons := why_not_inlinable(functions[name].group("options"), functions[name].group("body")))
    }
    assert not blocked, f"PostgreSQL can't inline these per-row functions: {blocked}"


def test_lifecycle_type_has_a_prefix_tag_arm_for_every_state_in_order():
    """lifecycle_type() spells out one `<state>:<base_key>` arm per state so
    that it stays inlinable. A state added to lifecycle_states() without an
    arm would be detected as a key or value but never as a prefix tag."""
    text = (CARTO_SQL_DIR / "001_set_schema.sql").read_text()
    functions = {m.group(1).lower(): m.group("body") for m in SQL_FUNCTION.finditer(text)}
    states = re.findall(r"'(\w+)'", functions["public.lifecycle_states"])
    assert states, "lifecycle_states() lists no states"
    arms = re.findall(r"'(\w+):'\s*\|\|\s*base_key", functions["public.lifecycle_type"])
    assert arms == states


def test_execution_plan_covers_every_carto_sql_script(plan, tmp_path):
    assert plan is not None, "carto_sql/execution_plan.yml is missing"
    data_schema = DataSchema(base_schema_dir=SCHEMA_DIR)
    carto = CartoProcessingModel(
        sql_files=data_schema.carto_sql_layers,
        pg_config=PGConfig(host="localhost", port=5432, user="u", password="p", database="d", log_path=tmp_path),
        log_dir=tmp_path,
        execution_plan_path=data_schema.carto_execution_plan_path,
    )
    carto._validate_plan_covers_all_files(plan)


def test_group_scripts_only_create_schemas_and_extensions_the_plan_creates(plan):
    group_scripts = {name for group in plan.groups for name in group}
    unplanned = {}
    for sql in carto_sql_scripts():
        if sql.name not in group_scripts:
            continue
        code = sql_code(sql)
        schemas = set(CREATES_SCHEMA.findall(code)) - set(plan.custom_schemas)
        extensions = set(CREATES_EXTENSION.findall(code)) - set(plan.extensions)
        if schemas or extensions:
            unplanned[sql.name] = sorted(schemas | extensions)
    assert not unplanned, (
        "group scripts create schemas/extensions missing from execution_plan.yml's "
        f"custom_schemas/extensions: {unplanned}"
    )


def test_every_aux_ca_cert_is_one_ca_certificate_and_none_is_unused():
    named = {}
    for config in sorted(AUX_DATA_DIR.glob("*.json")):
        ca_cert = json.loads(config.read_text()).get("ca_cert")
        if ca_cert is not None:
            named[config.name] = (AUX_DATA_DIR / ca_cert).resolve()

    for config, path in named.items():
        assert path.parent == (AUX_DATA_DIR / "certs").resolve(), f"{config}: {path} is not in certs/"
        assert path.is_file(), f"{config}: {path} does not exist"
        pem = path.read_text()
        assert pem.count("-----BEGIN CERTIFICATE-----") == 1, f"{path} must hold exactly one certificate"
        stats = ssl.create_default_context(cafile=str(path)).cert_store_stats()
        assert stats["x509_ca"] == 1, f"{path} is not a CA certificate"

    unused = sorted(p.name for p in (AUX_DATA_DIR / "certs").glob("*.pem") if p.resolve() not in named.values())
    assert not unused, f"certs/ files no aux config names as its ca_cert: {unused}"
