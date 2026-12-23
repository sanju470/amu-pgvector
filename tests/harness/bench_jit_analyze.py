"""Phase 0 benchmark: compare _recompute_reaching as-is vs SET jit = off, with and without ANALYZE.

10 repeats at 1k, 10k, and 100k rows in ONE PostgreSQL 16 job.
"""
import json
import os
import random
import statistics
import subprocess
import time
import psycopg

ADMIN_DSN = os.environ.get(
    "AMU_TEST_DSN", "postgresql://amu_owner:amu_owner_password@localhost:5433/amu_dev"
)
INFO = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
SQL_FILE = os.environ["AMU_SQL_FILE"]
PW = "jit_test_only"
os.environ.update(
    PGHOST=str(INFO.get("host", "localhost")),
    PGPORT=str(INFO.get("port", 5432)),
    PGUSER=str(INFO["user"]),
    PGPASSWORD=str(INFO.get("password", "")),
)
PSQL = ["psql", "-q", "-v", "ON_ERROR_STOP=1"]
INS = (
    "INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
    "definition_hash,embedding) VALUES (%s,%s,'{}','Finance',1,%s,'0123456789ab',%s)"
)
JIT_OFF_SQL = """
CREATE OR REPLACE FUNCTION amu._recompute_reaching(p_tables text[]) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = amu, pg_catalog SET jit = off AS $$
    WITH RECURSIVE reach(t) AS (
        SELECT unnest(p_tables)
        UNION
        SELECT e.derived_table FROM amu.materialization_edges e JOIN reach r ON e.source_table = r.t
    )
    UPDATE amu.memory_units m SET lineage = m.lineage
    WHERE EXISTS (
        SELECT 1 FROM jsonb_array_elements(COALESCE(m.lineage -> 'steps', '[]'::jsonb)) s
        WHERE amu.normalize_ident(s ->> 'table') IN (SELECT t FROM reach)
    );
$$;
REVOKE ALL ON FUNCTION amu._recompute_reaching(text[]) FROM PUBLIC;
"""


def dsn(db, user=None):
    kw = {**INFO, "dbname": db}
    if user:
        kw.update(user=user, password=PW)
    return psycopg.conninfo.make_conninfo(**kw)


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    return {
        "median": round(statistics.median(xs), 3),
        "q1": round(xs[max(0, int(round(0.25 * (n - 1))))], 3),
        "q3": round(xs[min(n - 1, int(round(0.75 * (n - 1))))], 3),
        "min": round(xs[0], 3),
        "max": round(xs[-1], 3),
        "n": n,
    }


def setup_and_load(db, n, jit_off, do_analyze):
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        a.execute(f"CREATE DATABASE {db}")
    subprocess.run(PSQL + ["-d", db, "-v", "embedding_dim=3", "-f", SQL_FILE], check=True, capture_output=True)
    if jit_off:
        subprocess.run(PSQL + ["-d", db], input=JIT_OFF_SQL, text=True, check=True, capture_output=True)
    rnd = random.Random(n)
    rows = [
        (
            f"m{i}", "d",
            json.dumps({"steps": [{"table": f"t{rnd.randrange(50)}", "columns_used": [f"c{rnd.randrange(100)}"]}]}),
            "[%f,%f,%f]" % (rnd.random(), rnd.random(), rnd.random()),
        )
        for i in range(n)
    ]
    with psycopg.connect(dsn(db), autocommit=False) as o:
        with o.cursor() as cur:
            cur.executemany(INS, rows)
        o.commit()
    if do_analyze:
        with psycopg.connect(dsn(db), autocommit=True) as o:
            o.execute("ANALYZE amu.memory_units; ANALYZE amu.materialization_edges;")


def main():
    out = {}
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        out["postgres"] = a.execute("SELECT version()").fetchone()[0]
    for n in (1000, 10000, 100000):
        row = {}
        for label, jit_off, do_analyze in [
            ("asis_no_analyze", False, False),
            ("asis_analyze", False, True),
            ("jitoff_no_analyze", True, False),
            ("jitoff_analyze", True, True),
        ]:
            db = f"p0_{label}_{n}"
            setup_and_load(db, n, jit_off, do_analyze)
            times = []
            with psycopg.connect(dsn(db), autocommit=True) as o:
                for k in range(10):
                    t = time.perf_counter()
                    o.execute(
                        "INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                        (f"t{k}", f"src_{k}", json.dumps({f"c{k}": "income"})),
                    )
                    times.append((time.perf_counter() - t) * 1000)
            row[label] = stats(times)
            with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
                a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        out[str(n)] = row
    os.makedirs("results", exist_ok=True)
    with open("results/phase0_jit_analyze.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
