"""Same-server plain-write comparison, ablation, and scale benchmark (100/1k/10k/100k).

Runs R0 (v0.1.3) and FINAL (fix_final.sql) on the SAME Postgres server in one job.
Outputs results/improve_metrics.json.
"""
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time
import psycopg

ADMIN_DSN = os.environ.get(
    "AMU_TEST_DSN", "postgresql://amu_owner:amu_owner_password@localhost:5433/amu_dev"
)
INFO = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
BASE_SQL = os.environ["AMU_BASE_SQL"]
FIX_SQL = os.environ["AMU_FIX_SQL"]
PW = "imp_test_only"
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


def dsn(db, user=None):
    kw = {**INFO, "dbname": db}
    if user:
        kw.update(user=user, password=PW)
    return psycopg.conninfo.make_conninfo(**kw)


def setup_db(db, sql_chunks):
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        a.execute(f"CREATE DATABASE {db}")
    subprocess.run(PSQL + ["-d", db, "-v", "embedding_dim=3", "-f", BASE_SQL], check=True, capture_output=True)
    for chunk in sql_chunks:
        r = subprocess.run(PSQL + ["-d", db], input=chunk, text=True, capture_output=True)
        if r.returncode:
            raise SystemExit(f"SQL chunk failed in {db}: {r.stderr}")
    with psycopg.connect(dsn(db), autocommit=True) as o:
        for role, grp in (("imp_writer", "amu_writer"), ("imp_mkt", "amu_agent_base"), ("imp_fin", "amu_agent_base")):
            if not o.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                o.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{PW}'")
            o.execute(f"GRANT {grp} TO {role}")
        o.execute("TRUNCATE amu.role_departments, amu.department_permissions")
        o.execute("INSERT INTO amu.role_departments VALUES ('imp_mkt','Marketing'),('imp_fin','Finance')")
        o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','income'),('Finance','salary')")


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    med = round(statistics.median(xs), 3)
    q1 = round(xs[max(0, int(round(0.25 * (n - 1))))], 3)
    q3 = round(xs[min(n - 1, int(round(0.75 * (n - 1))))], 3)
    return {"median": med, "iqr": round(q3 - q1, 3), "q1": q1, "q3": q3, "min": round(xs[0], 3), "max": round(xs[-1], 3), "n": n}


def vec(rnd):
    return "[%f,%f,%f]" % (rnd.random(), rnd.random(), rnd.random())


def lin(steps):
    return json.dumps({"steps": [{"table": t, "columns_used": cols} for t, cols in steps]})


def preload(db, n):
    rnd = random.Random(n)
    rows = [(f"m{i}", "d", lin([(f"t{rnd.randrange(50)}", [f"c{rnd.randrange(100)}"])]), vec(rnd)) for i in range(n)]
    with psycopg.connect(dsn(db, "imp_writer"), autocommit=False) as w:
        with w.cursor() as cur:
            cur.executemany(INS, rows)
        w.commit()


def bench_plain_write_alternating(fix_sql_text, repeats=12):
    """Alternate R0 and FINAL plain write latency (100 writes each repeat) on SAME server."""
    setup_db("imp_r0", [])
    setup_db("imp_final", [fix_sql_text])
    preload("imp_r0", 1000)
    preload("imp_final", 1000)
    r0_meds, fn_meds = [], []
    rnd = random.Random(42)
    for rep in range(repeats):
        order = [("r0", "imp_r0"), ("final", "imp_final")] if rep % 2 == 0 else [("final", "imp_final"), ("r0", "imp_r0")]
        for label, db in order:
            lats = []
            with psycopg.connect(dsn(db, "imp_writer"), autocommit=False) as w:
                for i in range(100):
                    t = time.perf_counter()
                    w.execute(INS, (f"pw_{rep}_{i}", "d", lin([(f"t{i % 50}", [f"c{i % 100}"])]), vec(rnd)))
                    w.commit()
                    lats.append((time.perf_counter() - t) * 1000)
            if label == "r0":
                r0_meds.append(statistics.median(lats))
            else:
                fn_meds.append(statistics.median(lats))
    pct_diff = round((statistics.median(fn_meds) - statistics.median(r0_meds)) / statistics.median(r0_meds) * 100, 1)
    return {"R0_ms": stats(r0_meds), "FINAL_ms": stats(fn_meds), "FINAL_vs_R0_pct": pct_diff}


def run_ablation(fix_sql_text):
    """Split fix_final.sql into sections and remove each one in turn."""
    markers = ["-- S1", "-- S2", "-- S3", "-- S4", "-- S5", "-- Round 2", "-- S7"]
    parts = {}
    idxs = [(m, fix_sql_text.index(m)) for m in markers]
    for i, (m, pos) in enumerate(idxs):
        end = idxs[i + 1][1] if i + 1 < len(idxs) else len(fix_sql_text)
        parts[m] = fix_sql_text[pos:end]

    configs = {
        "no_S1_norm": [parts["-- S2"], parts["-- S3"], parts["-- S4"], parts["-- S5"]],
        "no_S2_S4_prop": [parts["-- S1"], parts["-- Round 2"], parts["-- S3"], parts["-- S5"]],
        "no_S3_S5_lock": [parts["-- S1"], parts["-- Round 2"], parts["-- S2"], parts["-- S4"]],
        "no_S4_full_recompute": [parts["-- S1"], parts["-- Round 2"], parts["-- S2"], parts["-- S3"], parts["-- S5"]],
        "no_S5_iso": [parts["-- S1"], parts["-- Round 2"], parts["-- S2"], parts["-- S3"], parts["-- S4"]],
        "FULL_FINAL": [fix_sql_text],
    }

    def reset_db(db):
        with psycopg.connect(dsn(db), autocommit=True) as o:
            o.execute("TRUNCATE amu.memory_units, amu.materialization_edges, amu.department_permissions")
            o.execute("DELETE FROM amu.sensitive_columns")
            o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','income'),('Finance','salary')")
            return

    def sees(db, user, metric):
        with psycopg.connect(dsn(db, user), autocommit=True) as c:
            return c.execute("SELECT 1 FROM amu.memory_units WHERE metric_name=%s", (metric,)).fetchone() is not None

    out = {}
    for name, chunks in configs.items():
        db = "imp_abl"
        setup_db(db, chunks)
        res = {}
        # F1
        reset_db(db)
        with psycopg.connect(dsn(db), autocommit=True) as o:
            o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
        with psycopg.connect(dsn(db, "imp_writer"), autocommit=True) as w:
            w.execute(INS, ("f1", "d", lin([("risk_scores", ["risk_score"])]), "[1,0,0]"))
        with psycopg.connect(dsn(db), autocommit=True) as o:
            o.execute("INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{\"risk_score\":\"income\"}')")
        res["F1_leak"] = sees(db, "imp_mkt", "f1")
        # F2b (10 trials)
        f2_leaks = 0
        for _ in range(10):
            reset_db(db)
            A = psycopg.connect(dsn(db), autocommit=False)
            W = psycopg.connect(dsn(db, "imp_writer"), autocommit=False)
            A.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')")
            def wt():
                try:
                    W.execute(INS, ("f2", "d", lin([("payroll", ["salary"])]), "[1,0,0]"))
                    W.commit()
                except psycopg.Error:
                    W.rollback()
            t = threading.Thread(target=wt)
            t.start()
            t.join(0.2)
            A.commit()
            t.join(15)
            A.close()
            W.close()
            f2_leaks += sees(db, "imp_mkt", "f2")
        res["F2b_leaks_of_10"] = f2_leaks
        # F2e writer REPEATABLE READ (5 trials)
        iso_leaks = 0
        for _ in range(5):
            reset_db(db)
            A = psycopg.connect(dsn(db), autocommit=False)
            W = psycopg.connect(dsn(db, "imp_writer"), autocommit=False)
            W.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            A.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')")
            def wt2():
                try:
                    W.execute(INS, ("f2e", "d", lin([("payroll", ["salary"])]), "[1,0,0]"))
                    W.commit()
                except psycopg.Error:
                    W.rollback()
            t = threading.Thread(target=wt2)
            t.start()
            t.join(0.2)
            A.commit()
            t.join(15)
            A.close()
            W.close()
            iso_leaks += sees(db, "imp_mkt", "f2e")
        res["F2e_RR_leaks_of_5"] = iso_leaks
        # W3b
        reset_db(db)
        with psycopg.connect(dsn(db), autocommit=True) as o:
            o.execute("INSERT INTO amu.sensitive_columns VALUES ('Income')")
        with psycopg.connect(dsn(db, "imp_writer"), autocommit=True) as w:
            w.execute(INS, ("w3b", "d", lin([("customers", ["income"])]), "[1,0,0]"))
        res["W3b_leak"] = sees(db, "imp_mkt", "w3b")
        # Edge latency at 1k rows (5 repeats)
        reset_db(db)
        preload(db, 1000)
        et = []
        with psycopg.connect(dsn(db), autocommit=True) as o:
            for k in range(5):
                t = time.perf_counter()
                o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)", (f"t{k}", f"b{k}", json.dumps({f"c{k}": "income"})))
                et.append((time.perf_counter() - t) * 1000)
        res["edge_1k_ms_median"] = stats(et)["median"]
        out[name] = res
    return out


def bench_scale(fix_sql_text):
    """Edge registration latency at 100, 1k, 10k, 100k rows (10 repeats) for R0 and FINAL in same job."""
    out = {}
    for n in (100, 1000, 10000, 100000):
        reps = 10
        row = {}
        for label, chunks in [("R0", []), ("FINAL", [fix_sql_text])]:
            db = f"imp_scale_{label.lower()}_{n}"
            setup_db(db, chunks)
            preload(db, n)
            et = []
            with psycopg.connect(dsn(db), autocommit=True) as o:
                for k in range(reps):
                    t = time.perf_counter()
                    o.execute(
                        "INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                        (f"t{k}", f"src_{k}", json.dumps({f"c{k}": "income"})),
                    )
                    et.append((time.perf_counter() - t) * 1000)
            row[label] = stats(et)
            with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
                a.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        out[str(n)] = row
    return out


def main():
    fix_sql_text = open(FIX_SQL, encoding="utf-8").read()
    res = {}
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        res["postgres"] = a.execute("SELECT version()").fetchone()[0]
    res["plain_write_alternating"] = bench_plain_write_alternating(fix_sql_text, repeats=12)
    res["ablation"] = run_ablation(fix_sql_text)
    res["scale"] = bench_scale(fix_sql_text)
    os.makedirs("results", exist_ok=True)
    with open("results/improve_metrics.json", "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
