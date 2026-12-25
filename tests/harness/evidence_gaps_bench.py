"""Gap-closure benchmark & diagnostics (Objectives 2, 3, 4, 5).

Runs on ONE PostgreSQL server in one CI job:
  - A12 pg_dump/restore diagnostic (captures exact stderr)
  - A5 sub-parts separated (external_id upsert, COPY FROM, MERGE INTO)
  - 246 ms vs 38.9 ms explanation (same server, fresh vs post-churn, with/without ANALYZE)
  - FINAL vs FINAL_OPT scaling at 1k, 10k, 100k rows (10 repeats each)
"""
from __future__ import annotations

import json
import os
import platform
import random
import statistics
import subprocess
import time
from pathlib import Path
import psycopg

ADMIN_DSN = os.environ["AMU_TEST_DSN"]
INFO = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
BASE_SQL = os.environ["AMU_BASE_SQL"]
FIX_SQL = os.environ["AMU_FIX_SQL"]
OPT_SQL = os.environ["AMU_OPT_SQL"]
PW = "gap_test_only"
os.environ.update(
    PGHOST=str(INFO.get("host", "localhost")),
    PGPORT=str(INFO.get("port", 5432)),
    PGUSER=str(INFO["user"]),
    PGPASSWORD=str(INFO.get("password", "")),
)
PSQL = ["psql", "-q", "-v", "ON_ERROR_STOP=1"]
INS = (
    "INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
    "definition_hash,embedding,external_id) VALUES (%s,%s,'{}','Finance',1,%s,'0123456789ab',%s,%s)"
)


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


def setup_db(db, patches):
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        a.execute(f"CREATE DATABASE {db}")
    subprocess.run(PSQL + ["-d", db, "-v", "embedding_dim=3", "-f", BASE_SQL], check=True, capture_output=True)
    for p in patches:
        subprocess.run(PSQL + ["-d", db, "-f", p], check=True, capture_output=True)
    with psycopg.connect(dsn(db), autocommit=True) as o:
        for role, grp in (("gap_writer", "amu_writer"), ("gap_mkt", "amu_agent_base"), ("gap_fin", "amu_agent_base")):
            if not o.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                o.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{PW}'")
            o.execute(f"GRANT {grp} TO {role}")
        o.execute("TRUNCATE amu.role_departments, amu.department_permissions")
        o.execute("INSERT INTO amu.role_departments VALUES ('gap_mkt','Marketing'),('gap_fin','Finance')")
        o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','income'),('Finance','salary')")


def preload(db, n, tables=50):
    rnd = random.Random(n)
    rows = [
        (
            f"m{i}", "d",
            json.dumps({"steps": [{"table": f"t{rnd.randrange(tables)}", "columns_used": [f"c{rnd.randrange(100)}"]}]}),
            "[%f,%f,%f]" % (rnd.random(), rnd.random(), rnd.random()),
            None,
        )
        for i in range(n)
    ]
    with psycopg.connect(dsn(db), autocommit=False) as o:
        with o.cursor() as cur:
            cur.executemany(INS, rows)
        o.commit()


def diag_a12():
    db = "gap_a12"
    rdb = "gap_a12_restore"
    setup_db(db, [FIX_SQL])
    with psycopg.connect(dsn(db), autocommit=True) as o:
        o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with psycopg.connect(dsn(db, "gap_writer"), autocommit=True) as w:
        w.execute(INS, ("a12", "d", json.dumps({"steps": [{"table": "risk_scores", "columns_used": ["risk_score"]}]}), "[1,0,0]", None))
    dump_proc = subprocess.run(["pg_dump", "-d", db], capture_output=True, text=True)
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {rdb} WITH (FORCE)")
        a.execute(f"CREATE DATABASE {rdb}")
    rest = subprocess.run(
        ["psql", "-v", "ON_ERROR_STOP=1", "-d", rdb],
        input=dump_proc.stdout, capture_output=True, text=True,
    )
    res = {
        "dump_rc": dump_proc.returncode,
        "dump_stderr": dump_proc.stderr[-600:],
        "restore_rc": rest.returncode,
        "restore_stderr": rest.stderr[-1200:],
    }
    if rest.returncode == 0:
        with psycopg.connect(dsn(rdb), autocommit=True) as ro:
            ro.execute("INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{\"risk_score\":\"income\"}')")
        with psycopg.connect(dsn(rdb, "gap_mkt"), autocommit=True) as m:
            res["mkt_sees_after_restore"] = bool(m.execute("SELECT 1 FROM amu.memory_units WHERE metric_name='a12'").fetchone())
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        a.execute(f"DROP DATABASE IF EXISTS {rdb} WITH (FORCE)")
    return res


def diag_a5():
    db = "gap_a5"
    setup_db(db, [FIX_SQL])
    out = {}
    with psycopg.connect(dsn(db), autocommit=True) as o:
        o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    # 1. external_id upsert
    with psycopg.connect(dsn(db, "gap_writer"), autocommit=True) as w:
        w.execute(INS, ("up", "d", json.dumps({"steps": [{"table": "customers", "columns_used": ["region"]}]}), "[1,0,0]", "ext-1"))
        w.execute(
            "INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
            "definition_hash,embedding,external_id) VALUES ('up','d','{}','Finance',2,%s,'0123456789ab','[1,0,0]','ext-1') "
            "ON CONFLICT (external_id) WHERE external_id IS NOT NULL DO UPDATE SET lineage=EXCLUDED.lineage",
            (json.dumps({"steps": [{"table": "customers", "columns_used": ["income"]}]}),),
        )
    with psycopg.connect(dsn(db, "gap_mkt"), autocommit=True) as m:
        out["upsert_mkt_sees"] = bool(m.execute("SELECT 1 FROM amu.memory_units WHERE metric_name='up'").fetchone())
    # 2. COPY FROM
    try:
        with psycopg.connect(dsn(db, "gap_writer"), autocommit=True) as w:
            with w.cursor() as cur:
                with cur.copy(
                    "COPY amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
                    "definition_hash,embedding) FROM STDIN"
                ) as cp:
                    cp.write_row(("cp", "d", "{}", "Finance", 1, json.dumps({"steps": [{"table": "customers", "columns_used": ["income"]}]}), "0123456789ab", "[1,0,0]"))
        out["copy_from"] = "SUCCEEDED"
    except psycopg.Error as e:
        out["copy_from"] = f"{e.sqlstate}: {str(e).splitlines()[0]}"
    # 3. MERGE INTO materialization_edges (late edge on existing row)
    with psycopg.connect(dsn(db, "gap_writer"), autocommit=True) as w:
        w.execute(INS, ("mg", "d", json.dumps({"steps": [{"table": "rs_m", "columns_used": ["r"]}]}), "[1,0,0]", None))
    with psycopg.connect(dsn(db), autocommit=True) as o:
        o.execute(
            "MERGE INTO amu.materialization_edges e "
            "USING (VALUES ('rs_m','customers','{\"r\":\"income\"}'::jsonb)) AS src(d,s,m) "
            "ON e.derived_table = src.d AND e.source_table = src.s "
            "WHEN NOT MATCHED THEN INSERT (derived_table, source_table, column_map) VALUES (src.d, src.s, src.m)"
        )
    with psycopg.connect(dsn(db, "gap_mkt"), autocommit=True) as m:
        out["merge_late_edge_mkt_sees"] = bool(m.execute("SELECT 1 FROM amu.memory_units WHERE metric_name='mg'").fetchone())
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    return out


def bench_scale_compare():
    out = {}
    for n in (1000, 10000, 100000):
        row = {}
        for label, patches in [("FINAL", [FIX_SQL]), ("FINAL_OPT", [FIX_SQL, OPT_SQL])]:
            db = f"gap_sc_{label.lower()}_{n}"
            setup_db(db, patches)
            preload(db, n, tables=50)
            with psycopg.connect(dsn(db), autocommit=True) as o:
                o.execute("ANALYZE amu.memory_units; ANALYZE amu.materialization_edges;")
            # Few labels change (edge on table matching ~2% of rows, non-sensitive col)
            times_few = []
            with psycopg.connect(dsn(db), autocommit=True) as o:
                for k in range(10):
                    t = time.perf_counter()
                    o.execute(
                        "INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                        (f"t{k}", f"src_{k}", json.dumps({f"c{k}": "region"})),
                    )
                    times_few.append((time.perf_counter() - t) * 1000)
            # Label actually changes (income registered first)
            with psycopg.connect(dsn(db), autocommit=True) as o:
                o.execute("INSERT INTO amu.sensitive_columns VALUES ('income') ON CONFLICT DO NOTHING")
            times_chg = []
            with psycopg.connect(dsn(db), autocommit=True) as o:
                for k in range(10, 20):
                    t = time.perf_counter()
                    o.execute(
                        "INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                        (f"t{k}", f"src_{k}", json.dumps({f"c{k}": "income"})),
                    )
                    times_chg.append((time.perf_counter() - t) * 1000)
            row[label] = {"few_change_ms": stats(times_few), "sens_change_ms": stats(times_chg)}
            with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
                a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        out[str(n)] = row
    return out


def bench_246_vs_39():
    """Same server, 10k rows: fresh vs after 2k update churn (scorecard-style) with/without ANALYZE."""
    db = "gap_246_39"
    setup_db(db, [FIX_SQL])
    preload(db, 10000, tables=50)
    res = {}
    for phase in ("fresh_no_analyze", "fresh_analyze", "after_churn_no_analyze", "after_churn_analyze"):
        if phase == "after_churn_no_analyze":
            # Simulate scorecard-like prior writes/reclassifications creating dead tuples
            with psycopg.connect(dsn(db), autocommit=True) as o:
                for k in range(5):
                    o.execute("INSERT INTO amu.sensitive_columns VALUES (%s) ON CONFLICT DO NOTHING", (f"c{k}",))
                    o.execute("DELETE FROM amu.sensitive_columns WHERE column_id=%s", (f"c{k}",))
        if phase.endswith("_analyze"):
            with psycopg.connect(dsn(db), autocommit=True) as o:
                o.execute("ANALYZE amu.memory_units; ANALYZE amu.materialization_edges;")
        times = []
        with psycopg.connect(dsn(db), autocommit=True) as o:
            start = {"fresh_no_analyze": 0, "fresh_analyze": 10, "after_churn_no_analyze": 20, "after_churn_analyze": 30}[phase]
            for k in range(start, start + 10):
                t = time.perf_counter()
                o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)", (f"t{k}", f"s_{k}", json.dumps({f"c{k}": "income"})))
                times.append((time.perf_counter() - t) * 1000)
        res[phase] = stats(times)
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    return res


def main():
    out = {
        "machine": platform.platform(),
        "cpu_count": os.cpu_count(),
    }
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        out["postgres"] = a.execute("SELECT version()").fetchone()[0]
    out["A12_restore"] = diag_a12()
    out["A5_parts"] = diag_a5()
    out["explain_246_vs_39"] = bench_246_vs_39()
    out["scale_FINAL_vs_OPT"] = bench_scale_compare()
    Path("results/evidence_gaps.json").parent.mkdir(parents=True, exist_ok=True)
    Path("results/evidence_gaps.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
