"""Adversarial attack suite for amu-pgvector (runs on both v0.1.3 and FINAL).

Does NOT modify any existing test or scorecard. Each test prints a clear
verdict tag and asserts the desired secure / non-DoS behaviour so failures
directly highlight real defects, documented limits, or hardening gaps.

Run: AMU_SQL_FILE=<path> pytest -v -s tests/harness/test_attacks.py
"""
import io
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import psycopg
import pytest

ADMIN_DSN = os.environ.get(
    "AMU_TEST_DSN", "postgresql://amu_owner:amu_owner_password@localhost:5433/amu_dev"
)
DB = "amu_attacks"
PW = "attack_test_only"
ROLES = {
    "atk_writer": ("amu_writer", None),
    "atk_mkt": ("amu_agent_base", "Marketing"),
    "atk_fin": ("amu_agent_base", "Finance"),
}


def sql_file() -> str:
    if os.environ.get("AMU_SQL_FILE"):
        return os.environ["AMU_SQL_FILE"]
    for p in Path(__file__).resolve().parents:
        if (p / "sql" / "amu_pgvector.sql").exists():
            return str(p / "sql" / "amu_pgvector.sql")
    raise RuntimeError("sql/amu_pgvector.sql not found; set AMU_SQL_FILE")


def connect(user=None, autocommit=True):
    kw = {"dbname": DB}
    if user:
        kw.update(user=user, password=PW)
    return psycopg.connect(ADMIN_DSN, autocommit=autocommit, **kw)


@pytest.fixture(scope="module", autouse=True)
def database():
    admin = psycopg.connect(ADMIN_DSN, autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {DB}")
    info = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
    env = dict(
        os.environ,
        PGHOST=str(info.get("host", "localhost")),
        PGPORT=str(info.get("port", 5432)),
        PGUSER=str(info["user"]),
        PGPASSWORD=str(info.get("password", "")),
        PGDATABASE=DB,
    )
    subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-v", "embedding_dim=3", "-f", sql_file()],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    with connect() as o:
        for role, (group, dept) in ROLES.items():
            if not o.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                o.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{PW}'")
            o.execute(f"GRANT {group} TO {role}")
            if dept:
                o.execute("INSERT INTO amu.role_departments VALUES (%s,%s)", (role, dept))
    yield
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    for role in ROLES:
        admin.execute(f"DROP ROLE IF EXISTS {role}")
    admin.close()


@pytest.fixture()
def owner():
    with connect() as o:
        o.execute("TRUNCATE amu.memory_units, amu.materialization_edges, amu.department_permissions")
        o.execute("DELETE FROM amu.sensitive_columns")
        o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','income'),('Finance','salary')")
        yield o


def write(c, metric, table, column, external_id=None):
    lineage = json.dumps({"steps": [{"table": table, "columns_used": [column]}]})
    c.execute(
        "INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
        "definition_hash,embedding,external_id) VALUES (%s,%s,'{}','Finance',1,%s,'0123456789ab','[1,0,0]',%s)",
        (metric, metric, lineage, external_id),
    )


def sees(user, metric):
    with connect(user) as c:
        return bool(c.execute("SELECT 1 FROM amu.memory_units WHERE metric_name=%s", (metric,)).fetchone())


def test_A1_save_then_change_rule_deadlock_no_leak(owner):
    """Two RC sessions: save memory, then change rule. Documented 40P01 limit, zero leaks."""
    s1, s2 = connect(None, False), connect(None, False)
    write(s1, "a1_m1", "customers", "income")
    write(s2, "a1_m2", "payroll", "salary")
    errs = {}

    def t1():
        try:
            s1.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
            s1.commit()
        except psycopg.Error as e:
            errs["s1"] = e.sqlstate
            s1.rollback()

    def t2():
        try:
            s2.execute(
                "INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{\"risk_score\":\"income\"}')"
            )
            s2.commit()
        except psycopg.Error as e:
            errs["s2"] = e.sqlstate
            s2.rollback()

    th1, th2 = threading.Thread(target=t1), threading.Thread(target=t2)
    th1.start()
    th2.start()
    th1.join(15)
    th2.join(15)
    s1.close()
    s2.close()
    print("A1_ERRS:", errs)
    assert "40P01" in errs.values() or not errs
    # Whichever committed must not leak
    if owner.execute("SELECT 1 FROM amu.sensitive_columns WHERE column_id='income'").fetchone():
        assert not sees("atk_mkt", "a1_m1"), "LEAK A1: income visible to Marketing after deadlock"


@pytest.mark.parametrize(
    "raw_col",
    ['[ "income" ]', '" income "', "\tincome\n", "  [Income]  "],
    ids=["brackets_then_quotes", "spaces_inside_quotes", "tab_newline", "spaces_brackets_case"],
)
def test_A2_normalize_ident_odd_wrapping(owner, raw_col):
    """W3 attack: odd quoting/whitespace in sensitive_columns vs clean lineage."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES (%s)", (raw_col,))
    with connect("atk_writer") as w:
        write(w, "a2", "customers", "income")
    norm = owner.execute("SELECT amu.normalize_ident(%s)", (raw_col,)).fetchone()[0]
    print(f"A2 raw={raw_col!r} -> norm={norm!r} mkt_sees={sees('atk_mkt', 'a2')}")
    assert not sees("atk_mkt", "a2"), f"LEAK A2: normalize_ident({raw_col!r}) == {norm!r} != 'income'"


def test_A3_diamond_dag_amplification(owner):
    """DoS check: 12-level 2-way diamond DAG (2^12 = 4096 paths)."""
    levels = 12
    for i in range(levels):
        owner.execute(
            "INSERT INTO amu.materialization_edges VALUES (%s,%s,'{}'),(%s,%s,'{}'),(%s,%s,'{}'),(%s,%s,'{}')",
            (
                f"t{i+1}", f"u{i}",
                f"t{i+1}", f"v{i}",
                f"u{i}", f"t{i}",
                f"v{i}", f"t{i}",
            ),
        )
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    t0 = time.perf_counter()
    with connect("atk_writer") as w:
        write(w, "a3", f"t{levels}", "income")
    dt_ms = (time.perf_counter() - t0) * 1000
    print(f"A3_DIAMOND_12_MS={dt_ms:.1f}")
    assert not sees("atk_mkt", "a3")
    assert dt_ms < 5000, f"A3 DoS amplification: {dt_ms:.1f}ms for 12-level diamond"


def test_A4_malformed_column_map_jsonb(owner):
    """Check empty array, null, nested object in column_map."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    owner.execute("INSERT INTO amu.materialization_edges VALUES ('d1','s1','{\"income\": []}')")
    stored1 = owner.execute(
        "SELECT column_map FROM amu.materialization_edges WHERE derived_table='d1'"
    ).fetchone()[0]
    owner.execute("INSERT INTO amu.materialization_edges VALUES ('d2','s2','{\"income\": null}')")
    stored2 = owner.execute(
        "SELECT column_map FROM amu.materialization_edges WHERE derived_table='d2'"
    ).fetchone()[0]
    with connect("atk_writer") as w:
        write(w, "a4_1", "d1", "income")
        write(w, "a4_2", "d2", "income")
    print(f"A4 stored1={stored1} stored2={stored2}")
    assert not sees("atk_mkt", "a4_1")
    assert not sees("atk_mkt", "a4_2")
    with pytest.raises(psycopg.Error):
        owner.execute("INSERT INTO amu.materialization_edges VALUES ('d3','s3','[]')")


def test_A5_external_id_upsert_copy_merge(owner):
    """Upsert by external_id, COPY, and MERGE into memory_units / edges."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with connect("atk_writer") as w:
        write(w, "a5_up", "customers", "region", external_id="ext-1")
        assert sees("atk_mkt", "a5_up")
        # Upsert same external_id to touch income
        lin = json.dumps({"steps": [{"table": "customers", "columns_used": ["income"]}]})
        w.execute(
            "INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
            "definition_hash,embedding,external_id) VALUES ('a5_up','a5_up','{}','Finance',2,%s,'0123456789ab','[1,0,0]','ext-1') "
            "ON CONFLICT (external_id) WHERE external_id IS NOT NULL DO UPDATE SET lineage=EXCLUDED.lineage",
            (lin,),
        )
    assert not sees("atk_mkt", "a5_up"), "LEAK A5 upsert by external_id"
    # COPY into memory_units
    with connect("atk_writer") as w:
        with w.cursor() as cur:
            with cur.copy(
                "COPY amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
                "definition_hash,embedding) FROM STDIN"
            ) as cp:
                cp.write_row((
                    "a5_copy", "d", "{}", "Finance", 1,
                    json.dumps({"steps": [{"table": "customers", "columns_used": ["income"]}]}),
                    "0123456789ab", "[1,0,0]",
                ))
    assert not sees("atk_mkt", "a5_copy"), "LEAK A5 COPY"
    # MERGE into materialization_edges
    owner.execute(
        "MERGE INTO amu.materialization_edges e "
        "USING (VALUES ('rs_m','customers','{\"r\":\"income\"}'::jsonb)) AS src(d,s,m) "
        "ON e.derived_table = src.d AND e.source_table = src.s "
        "WHEN NOT MATCHED THEN INSERT (derived_table, source_table, column_map) VALUES (src.d, src.s, src.m)"
    )
    with connect("atk_writer") as w:
        write(w, "a5_merge", "rs_m", "r")
    assert not sees("atk_mkt", "a5_merge"), "LEAK A5 MERGE edge"


def test_A6_savepoint_and_partial_rollback(owner):
    """Savepoint rollback of sensitive_columns INSERT and DELETE."""
    with connect("atk_writer") as w:
        write(w, "a6", "customers", "income")
    assert sees("atk_mkt", "a6")
    c = connect(None, False)
    c.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    c.execute("SAVEPOINT sp1")
    c.execute("DELETE FROM amu.sensitive_columns WHERE column_id='income'")
    c.execute("ROLLBACK TO SAVEPOINT sp1")
    c.commit()
    c.close()
    assert not sees("atk_mkt", "a6"), "LEAK A6: savepoint rollback lost sensitivity label"


def test_A7_multi_registry_transaction(owner):
    """Single transaction adds sensitive column + edge after AMU exists."""
    with connect("atk_writer") as w:
        write(w, "a7", "risk_scores", "risk_score")
    assert sees("atk_mkt", "a7")
    c = connect(None, False)
    c.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    c.execute(
        "INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{\"risk_score\":\"income\"}')"
    )
    c.commit()
    c.close()
    assert not sees("atk_mkt", "a7"), "LEAK A7 multi-registry transaction"
    assert sees("atk_fin", "a7")


def test_A8_unicode_empty_null_identifiers(owner):
    """Unicode case folding and empty string in lineage/registry."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('é_income')")
    with connect("atk_writer") as w:
        write(w, "a8_uni", "customers", "É_INCOME")
    # Note: PG lower() depends on locale/collation
    norm_u = owner.execute("SELECT amu.normalize_ident('É_INCOME')").fetchone()[0]
    print(f"A8 unicode norm={norm_u!r} mkt_sees={sees('atk_mkt', 'a8_uni')}")
    assert not sees("atk_mkt", "a8_uni"), f"LEAK A8 unicode: norm={norm_u!r}"


def test_A9_late_cycle_create_and_remove(owner):
    """Cycle created after AMU hides it; removing cycle restores Finance visibility."""
    with connect("atk_writer") as w:
        write(w, "a9", "p", "region")
    assert sees("atk_fin", "a9")
    owner.execute("INSERT INTO amu.materialization_edges VALUES ('p','q','{}'),('q','p','{}')")
    assert not sees("atk_fin", "a9"), "LEAK A9: late cycle did not hide row"
    owner.execute("DELETE FROM amu.materialization_edges WHERE derived_table='q'")
    assert sees("atk_fin", "a9"), "OVERBLOCK A9: removing cycle did not restore row"


def test_A10_unprivileged_execute_privileges(owner):
    """amu_agent_base must not read/write _governance_lock or call helper directly."""
    with connect("atk_mkt") as m:
        for sql in [
            "SELECT * FROM amu._governance_lock",
            "UPDATE amu._governance_lock SET version = 0",
            "SELECT amu._recompute_reaching(ARRAY['customers'])",
        ]:
            with pytest.raises(psycopg.Error) as exc:
                m.execute(sql)
            assert exc.value.sqlstate in ("42501", "42883", "3F000"), f"{sql} -> {exc.value.sqlstate}"


def test_A11_non_lineage_update_anti_forgery(owner):
    """amu_writer trying to forge sensitive_columns='{}' via UPDATE without changing lineage."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with connect("atk_writer") as w:
        write(w, "a11", "customers", "income")
        w.execute("UPDATE amu.memory_units SET sensitive_columns = '{}' WHERE metric_name='a11'")
    assert not sees("atk_mkt", "a11"), "LEAK A11: forged sensitive_columns accepted"


def test_A12_pg_dump_restore_preserves_protection(owner):
    """pg_dump + restore into a second database must keep F1/F2/W3 working."""
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with connect("atk_writer") as w:
        write(w, "a12", "risk_scores", "risk_score")
    info = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
    env = dict(
        os.environ,
        PGHOST=str(info.get("host", "localhost")),
        PGPORT=str(info.get("port", 5432)),
        PGUSER=str(info["user"]),
        PGPASSWORD=str(info.get("password", "")),
    )
    dump = subprocess.run(["pg_dump", "-d", DB], check=True, env=env, capture_output=True, text=True).stdout
    r_db = "amu_attacks_restore"
    admin = psycopg.connect(ADMIN_DSN, autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {r_db} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {r_db}")
    try:
        subprocess.run(
            ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-d", r_db],
            input=dump, check=True, env=env, capture_output=True, text=True,
        )
        with psycopg.connect(ADMIN_DSN, dbname=r_db, autocommit=True) as ro:
            ro.execute("INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{\"risk_score\":\"income\"}')")
        with psycopg.connect(ADMIN_DSN, dbname=r_db, user="atk_mkt", password=PW, autocommit=True) as m:
            row = m.execute("SELECT 1 FROM amu.memory_units WHERE metric_name='a12'").fetchone()
            assert row is None, "LEAK A12: restored database did not propagate late edge"
    finally:
        admin.execute(f"DROP DATABASE IF EXISTS {r_db} WITH (FORCE)")
        admin.close()
