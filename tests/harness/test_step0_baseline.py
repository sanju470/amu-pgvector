"""Step 0 baseline: demonstrates F1, F2a, F2b, W3a, W3b on amu-pgvector.

Self-contained: needs only pytest, psycopg, the `psql` client, and a Postgres
superuser DSN in AMU_TEST_DSN (same variable and default as the upstream tests).
Creates and drops its own database `amu_step0`.

Each test asserts the SECURE behaviour, so on unmodified v0.1.3 the five leak
tests are EXPECTED TO FAIL and the two control tests to PASS. On a correct fix
all seven pass. Do not mark the failures xfail: the failure output is the evidence.

Run:  pytest -v tests/harness/test_step0_baseline.py
SQL under test: env AMU_SQL_FILE, else <repo root>/sql/amu_pgvector.sql
"""
import json
import os
import subprocess
import threading
from pathlib import Path

import psycopg
import pytest

ADMIN_DSN = os.environ.get(
    "AMU_TEST_DSN", "postgresql://amu_owner:amu_owner_password@localhost:5433/amu_dev")
DB = "amu_step0"
PW = "step0_test_only"
ROLES = {"step0_writer": ("amu_writer", None),
         "step0_mkt": ("amu_agent_base", "Marketing"),
         "step0_fin": ("amu_agent_base", "Finance")}
RACE_RUNS = int(os.environ.get("STEP0_RACE_RUNS", "30"))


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
    env = dict(os.environ, PGHOST=str(info.get("host", "localhost")), PGPORT=str(info.get("port", 5432)),
               PGUSER=str(info["user"]), PGPASSWORD=str(info.get("password", "")), PGDATABASE=DB)
    subprocess.run(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-v", "embedding_dim=3", "-f", sql_file()],
                   check=True, env=env, capture_output=True, text=True)
    with connect() as o:
        for role, (group, dept) in ROLES.items():
            if not o.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                o.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{PW}'")
            o.execute(f"GRANT {group} TO {role}")
            if dept:
                o.execute("INSERT INTO amu.role_departments VALUES (%s,%s)", (role, dept))
        v = o.execute("SELECT version(), (SELECT extversion FROM pg_extension WHERE extname='vector')").fetchone()
        print("\nENV:", v)
    yield
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    for role in ROLES:
        admin.execute(f"DROP ROLE IF EXISTS {role}")
    admin.close()


@pytest.fixture()
def owner():
    with connect() as o:
        clean(o)
        yield o


def clean(o):
    o.execute("TRUNCATE amu.memory_units, amu.materialization_edges, amu.department_permissions")
    o.execute("DELETE FROM amu.sensitive_columns")
    o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','income'),('Finance','salary')")


def write(c, metric, table, column):
    lineage = json.dumps({"steps": [{"table": table, "columns_used": [column]}]})
    c.execute("INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
              "definition_hash,embedding) VALUES (%s,%s,'{}','Finance',1,%s,'0123456789ab','[1,0,0]')",
              (metric, metric, lineage))


def sees(user, metric):
    with connect(user) as c:
        return bool(c.execute("SELECT 1 FROM amu.search('[1,0,0]'::vector, 100, %s)", (metric,)).fetchall())


def add_edge(o, derived, source, colmap):
    o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)", (derived, source, json.dumps(colmap)))


def test_control_edge_before_memory_is_hidden(owner):
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    add_edge(owner, "risk_scores", "customers", {"risk_score": "income"})
    with connect("step0_writer") as w:
        write(w, "ctl", "risk_scores", "risk_score")
    assert not sees("step0_mkt", "ctl")
    assert sees("step0_fin", "ctl")


def test_control_non_sensitive_stays_visible(owner):
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with connect("step0_writer") as w:
        write(w, "public", "customers", "region")
    assert sees("step0_mkt", "public")


def test_F1_late_edge_registration(owner):
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with connect("step0_writer") as w:
        write(w, "f1", "risk_scores", "risk_score")
    add_edge(owner, "risk_scores", "customers", {"risk_score": "income"})
    assert sees("step0_fin", "f1")
    assert not sees("step0_mkt", "f1"), "LEAK F1: edge registered after the memory was not propagated"


def _race(writer_first: bool) -> bool:
    """True if Marketing can read the row after both transactions commit."""
    w, a = connect("step0_writer", False), connect(None, False)

    def do_write(): write(w, "race", "payroll", "salary")
    def do_register(): a.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')")
    first, first_conn, second, second_conn = (
        (do_write, w, do_register, a) if writer_first else (do_register, a, do_write, w))
    errors = []

    def run_second():
        try:
            second(); second_conn.commit()
        except psycopg.Error as e:
            errors.append(e); second_conn.rollback()
    first()
    t = threading.Thread(target=run_second)
    t.start(); t.join(0.3)          # a correct fix may make the second one wait here
    first_conn.commit()
    t.join(30)
    w.close(); a.close()
    assert not errors, errors
    return sees("step0_mkt", "race")


@pytest.mark.parametrize("writer_first", [True, False], ids=["F2a_writer_first", "F2b_registration_first"])
def test_F2_concurrent_registration(owner, writer_first):
    leaks = 0
    for _ in range(RACE_RUNS):
        clean(owner)
        leaks += _race(writer_first)
    assert leaks == 0, f"LEAK F2: {leaks}/{RACE_RUNS} runs readable by Marketing"


def test_W3a_mixed_case_edge(owner):
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    add_edge(owner, "Risk_Scores", "Customers", {"Risk_Score": "Income"})
    with connect("step0_writer") as w:
        write(w, "w3a", "risk_scores", "risk_score")
    assert not sees("step0_mkt", "w3a"), "LEAK W3a: mixed-case edge silently ignored"


def test_W3b_mixed_case_sensitive_column(owner):
    owner.execute("INSERT INTO amu.sensitive_columns VALUES ('Income')")
    with connect("step0_writer") as w:
        write(w, "w3b", "customers", "income")
    assert not sees("step0_mkt", "w3b"), "LEAK W3b: mixed-case sensitive column silently ignored"
