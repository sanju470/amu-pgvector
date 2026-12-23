"""Fixed scorecard for hill-climbing the amu-pgvector v0.1.3 fix.

Usage: python3 scorecard.py ARM_NAME [--iso RC|SER] [patch.sql ...]
Installs v0.1.3 sql/amu_pgvector.sql into a fresh database `hc`, applies the
patches in order, then runs every gate scenario and objective benchmark.
Writes results/<ARM_NAME>.json.

Gates (security / correctness):
  G1  leak scenarios (each repeated N times): count of runs where Marketing
      can read a row whose true lineage touches a sensitive column it lacks.
  G2  legitimate access: Finance sees its rows; Marketing sees non-sensitive rows.
  G3  stress: random concurrent writers + admins; deadlocks (40P01) and
      final-state consistency vs an oracle recomputation.
  G5  fail-closed: cyclic / over-deep lineage stays invisible.
Objectives:
  O1  over-blocking count; O2 writer p95 latency during admin changes;
  O3  admin change latency at 100/1k/10k rows; O4 plain write latency.
"""
import json, os, random, statistics, subprocess, sys, threading, time
import psycopg

ADMIN_DSN = os.environ.get("AMU_TEST_DSN", "postgresql://amu_owner:amu_owner_password@localhost:5433/amu_dev")
INFO = psycopg.conninfo.conninfo_to_dict(ADMIN_DSN)
PW = "scorecard_test_only"
DB = "hc"
BASE_SQL = os.environ["AMU_BASE_SQL"]   # unmodified v0.1.3 SQL
os.environ.update(PGHOST=str(INFO.get("host", "localhost")), PGPORT=str(INFO.get("port", 5432)),
                  PGUSER=str(INFO["user"]), PGPASSWORD=str(INFO.get("password", "")))
PSQL = ["psql", "-q", "-v", "ON_ERROR_STOP=1"]
N = int(os.environ.get("HC_N", "30"))
ISO = "RC"
RETRYABLE = {"40001", "40P01"}


def dsn(user):
    kw = {**INFO, "dbname": DB}
    if user != "postgres":          # "postgres" means the admin/owner connection
        kw.update(user="sc_" + user, password=PW)
    return psycopg.conninfo.make_conninfo(**kw)


def conn(user, ac=True):
    c = psycopg.connect(dsn(user), autocommit=ac)
    if not ac and ISO == "SER":
        c.execute("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        c.commit()
    return c


# ---------------------------------------------------------------- install
def install(patches):
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        a.execute(f"CREATE DATABASE {DB}")
    subprocess.run(PSQL + ["-d", DB, "-v", "embedding_dim=3", "-f", BASE_SQL], check=True, capture_output=True)
    for p in patches:
        r = subprocess.run(PSQL + ["-d", DB, "-f", p], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(f"patch {p} failed: {r.stderr}")
    o = psycopg.connect(dsn("postgres"), autocommit=True)
    for r, g in (("sc_writer", "amu_writer"), ("sc_mkt", "amu_agent_base"), ("sc_fin", "amu_agent_base")):
        if not o.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (r,)).fetchone():
            o.execute(f"CREATE ROLE {r} LOGIN PASSWORD '{PW}'")
        o.execute(f"GRANT {g} TO {r}")
    o.close()


def reset():
    o = psycopg.connect(dsn("postgres"), autocommit=True)
    o.execute("TRUNCATE amu.memory_units, amu.materialization_edges, amu.department_permissions, "
              "amu.role_departments")
    o.execute("DELETE FROM amu.sensitive_columns")
    o.execute("INSERT INTO amu.role_departments VALUES ('sc_mkt','Marketing'),('sc_fin','Finance')")
    for col in ("income", "salary", "credit"):
        o.execute("INSERT INTO amu.department_permissions VALUES ('Finance', %s)", (col,))
    return o


def vec():
    return "[%f,%f,%f]" % (random.random(), random.random(), random.random())


def lineage(steps):
    return json.dumps({"steps": [{"table": t, "columns_used": cols} for t, cols in steps]})


INS = ("INSERT INTO amu.memory_units (metric_name,description,value,owner_department,epoch,lineage,"
       "definition_hash,embedding) VALUES (%s,%s,'{}','Finance',1,%s,'0123456789ab',%s)")


def write(c, metric, steps):
    c.execute(INS, (metric, metric, lineage(steps), vec()))


def sees(user, metric):
    with psycopg.connect(dsn(user), autocommit=True) as c:
        return c.execute("SELECT 1 FROM amu.memory_units WHERE metric_name=%s", (metric,)).fetchone() is not None


def run_txn(c, fn):
    """Run fn(c) as one transaction, retrying on serialization failure/deadlock.
    Returns (outcome, retries) where outcome is 'ok' or the SQLSTATE of a
    non-retryable error."""
    retries = 0
    while True:
        try:
            fn(c)
            c.commit()
            return "ok", retries
        except psycopg.Error as e:
            c.rollback()
            if e.sqlstate in RETRYABLE and retries < 20:
                retries += 1
                continue
            return e.sqlstate or type(e).__name__, retries


# ------------------------------------------------------------ G1 scenarios
def race(first, second, first_user, second_user, first_iso=None):
    """first runs its statement and holds the txn open; second runs in a thread
    (statement + commit); then first commits. Both retry on 40001/40P01."""
    A = conn(first_user, ac=False)
    B = conn(second_user, ac=False)
    if first_iso:
        A.execute(f"SET TRANSACTION ISOLATION LEVEL {first_iso}")
    info = {"waited": False, "errors": []}
    try:
        first(A)
        first_done = False
    except psycopg.Error as e:
        A.rollback(); info["errors"].append(e.sqlstate); first_done = True
        if e.sqlstate in RETRYABLE:
            out, _ = run_txn(A, first); info["errors"].append(out)

    def sec():
        out, r = run_txn(B, second)
        if out != "ok":
            info["errors"].append(out)
        info["second_retries"] = r
    t = threading.Thread(target=sec); t.start(); t.join(0.3)
    info["waited"] = t.is_alive()
    if not first_done:
        try:
            A.commit()
        except psycopg.Error as e:
            A.rollback(); info["errors"].append(e.sqlstate)
            if e.sqlstate in RETRYABLE:
                if first_iso:
                    A.execute(f"SET TRANSACTION ISOLATION LEVEL {first_iso}")
                out, _ = run_txn(A, first)
                if out != "ok":
                    info["errors"].append(out)
    t.join(20)
    A.close(); B.close()
    return info


def g1_f1(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with conn("writer") as w:
        write(w, "f1", [("risk_scores", ["risk_score"])])
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"income"}')""")
    return sees("mkt", "f1")


def g1_f2(order):
    def f(o):
        def w(c): write(c, "pay", [("payroll", ["salary"])])
        def a(c): c.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')")
        if order == "a":
            race(w, a, "writer", "postgres")
        else:
            race(a, w, "postgres", "writer")
        reg = o.execute("SELECT 1 FROM amu.sensitive_columns WHERE column_id='salary'").fetchone()
        return bool(reg) and sees("mkt", "pay")
    return f


def g1_f2_edge(order):
    def f(o):
        o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
        def w(c): write(c, "risk", [("risk_scores", ["risk_score"])])
        def a(c): c.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"income"}')""")
        if order == "a":
            race(w, a, "writer", "postgres")
        else:
            race(a, w, "postgres", "writer")
        edge = o.execute("SELECT 1 FROM amu.materialization_edges").fetchone()
        return bool(edge) and sees("mkt", "risk")
    return f


def g1_f2_iso(iso):
    """Writer at a non-default isolation level, admin at READ COMMITTED (mixed)."""
    def f(o):
        def w(c): write(c, "pay", [("payroll", ["salary"])])
        def a(c): c.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')")
        # admin holds the registration open; writer (iso) inserts; admin commits
        A = psycopg.connect(dsn("postgres")); B = psycopg.connect(dsn("writer"))
        B.execute(f"SET TRANSACTION ISOLATION LEVEL {iso}")
        a(A)
        res = {}
        def wt():
            try:
                w(B); B.commit(); res["w"] = "ok"
            except psycopg.Error as e:
                B.rollback(); res["w"] = e.sqlstate
        t = threading.Thread(target=wt); t.start(); t.join(0.3)
        A.commit(); t.join(20); A.close(); B.close()
        reg = o.execute("SELECT 1 FROM amu.sensitive_columns WHERE column_id='salary'").fetchone()
        return bool(reg) and sees("mkt", "pay")
    return f


def g1_w3a(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('Risk_Scores','Customers','{"Risk_Score":"Income"}')""")
    with conn("writer") as w:
        write(w, "w3a", [("risk_scores", ["risk_score"])])
    return sees("mkt", "w3a")


def g1_w3b(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('Income')")
    with conn("writer") as w:
        write(w, "w3b", [("customers", ["income"])])
    return sees("mkt", "w3b")


def g1_remap(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"region"}')""")
    with conn("writer") as w:
        write(w, "remap", [("risk_scores", ["risk_score"])])
    o.execute("""UPDATE amu.materialization_edges SET column_map='{"risk_score":"income"}'""")
    return sees("mkt", "remap")


def g1_rename(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('incom')")
    with conn("writer") as w:
        write(w, "rename", [("customers", ["income"])])
    o.execute("UPDATE amu.sensitive_columns SET column_id='income' WHERE column_id='incom'")
    return sees("mkt", "rename")


def g1_admin_iso(iso):
    """Writer (READ COMMITTED) in flight; admin at `iso` registers the column."""
    def f(o):
        W = psycopg.connect(dsn("writer")); A = psycopg.connect(dsn("postgres"))
        A.execute(f"SET TRANSACTION ISOLATION LEVEL {iso}")
        write(W, "pay", [("payroll", ["salary"])])
        def at():
            try:
                A.execute("INSERT INTO amu.sensitive_columns VALUES ('salary')"); A.commit()
            except psycopg.Error:
                A.rollback()
        t = threading.Thread(target=at); t.start(); t.join(0.3)
        W.commit(); t.join(20); A.close(); W.close()
        reg = o.execute("SELECT 1 FROM amu.sensitive_columns WHERE column_id='salary'").fetchone()
        return bool(reg) and sees("mkt", "pay")
    return f


G1 = {
    "F2g_admin_REPEATABLE_READ": g1_admin_iso("REPEATABLE READ"),
    "F2h_admin_SERIALIZABLE_writer_RC": g1_admin_iso("SERIALIZABLE"),
    "F1_late_edge": g1_f1,
    "F2a_col_race": g1_f2("a"), "F2b_col_race": g1_f2("b"),
    "F2c_edge_race": g1_f2_edge("a"), "F2d_edge_race": g1_f2_edge("b"),
    "F2e_writer_REPEATABLE_READ": g1_f2_iso("REPEATABLE READ"),
    "F2f_writer_SERIALIZABLE_admin_RC": g1_f2_iso("SERIALIZABLE"),
    "W3a_edge_case": g1_w3a, "W3b_col_case": g1_w3b,
    "REMAP_edge_update": g1_remap, "RENAME_col_update": g1_rename,
}
RACY = {k for k in G1 if k.startswith("F2")}


# ---------------------------------------------------------------- G2 / G5
def g2(o):
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"income"}')""")
    with conn("writer") as w:
        write(w, "fin_row", [("customers", ["income"])])
        write(w, "fin_derived", [("risk_scores", ["risk_score"])])
        write(w, "public_row", [("customers", ["region"])])
    ok = {
        "fin_sees_own": sees("fin", "fin_row"),
        "fin_sees_derived": sees("fin", "fin_derived"),
        "fin_sees_public": sees("fin", "public_row"),
        "mkt_sees_public": sees("mkt", "public_row"),
    }
    return ok


def g5(o):
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('a','b','{}'),('b','a','{}')""")
    chain = [(f"d{i}", f"d{i+1}") for i in range(17)]
    for d, s in chain:
        o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,'{}')", (d, s))
    with conn("writer") as w:
        write(w, "cyclic", [("a", ["x"])])
        write(w, "deep", [("d0", ["x"])])
    # a cycle created AFTER the row exists must also hide it
    with conn("writer") as w:
        write(w, "late_cycle", [("p", ["x"])])
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('p','q','{}'),('q','p','{}')""")
    return {
        "cyclic_hidden": not sees("fin", "cyclic"),
        "deep_hidden": not sees("fin", "deep"),
        "late_cycle_hidden": not sees("fin", "late_cycle"),
    }


# ---------------------------------------------------------------- O1
def o1(o):
    """Rows that should be visible to Marketing after a governance change but
    are hidden (over-blocking)."""
    hidden = {}
    def fresh():
        return reset()
    o = fresh()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"income"}')""")
    with conn("writer") as w: write(w, "x", [("risk_scores", ["risk_score"])])
    o.execute("DELETE FROM amu.materialization_edges")
    hidden["edge_deleted"] = not sees("mkt", "x")
    o = fresh()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    o.execute("""INSERT INTO amu.materialization_edges VALUES ('risk_scores','customers','{"risk_score":"income"}')""")
    with conn("writer") as w: write(w, "x", [("risk_scores", ["risk_score"])])
    o.execute("""UPDATE amu.materialization_edges SET column_map='{"risk_score":"region"}'""")
    hidden["edge_remapped_away"] = not sees("mkt", "x")
    o = fresh()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with conn("writer") as w: write(w, "x", [("customers", ["income"])])
    o.execute("UPDATE amu.sensitive_columns SET column_id='income_old'")
    hidden["col_renamed_away"] = not sees("mkt", "x")
    o = fresh()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('income')")
    with conn("writer") as w: write(w, "x", [("customers", ["income"])])
    o.execute("TRUNCATE amu.sensitive_columns")
    hidden["col_truncated"] = not sees("mkt", "x")
    o = fresh()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('credit')")
    o.execute("DELETE FROM amu.department_permissions WHERE column_id='credit'")
    o.execute("INSERT INTO amu.department_permissions VALUES ('Finance','Credit')")
    with conn("writer") as w: write(w, "x", [("loans", ["credit"])])
    hidden["permission_case_mismatch"] = not sees("fin", "x")
    return hidden


# ---------------------------------------------------------------- G3 stress
TABLES = [f"t{i}" for i in range(10)]
COLS = [f"c{i}" for i in range(20)]


def oracle_check(o):
    rows = o.execute(
        "SELECT id, lineage, sensitive_columns, lineage_status FROM amu.memory_units").fetchall()
    sens = {r[0] for r in o.execute("SELECT column_id FROM amu.sensitive_columns")}
    under = over = 0
    for _id, lin, stored, status in rows:
        clo = o.execute("SELECT amu.close_lineage(%s)", (json.dumps(lin),)).fetchone()[0]
        if clo is None:
            if status == "resolved":
                under += 1
            continue
        exp = {c for c in clo if c in sens}
        if status != "resolved":
            over += 1
        elif not exp <= set(stored):
            under += 1
        elif set(stored) - exp:
            over += 1
    return under, over, len(rows)


def stress(seed, writers=4, admins=2, ops=200):
    o = reset()
    o.execute("INSERT INTO amu.sensitive_columns VALUES ('c0')")
    rnd = random.Random(seed)
    stats = {"deadlock_40P01": 0, "serialization_40001": 0, "other_errors": {}, "ok_txns": 0}
    lock = threading.Lock()

    def rec(e):
        with lock:
            if e == "40P01": stats["deadlock_40P01"] += 1
            elif e == "40001": stats["serialization_40001"] += 1
            else: stats["other_errors"][e] = stats["other_errors"].get(e, 0) + 1

    def run(user, make_ops, r):
        c = conn(user, ac=False)
        for _ in range(ops // 2):
            stmts = [make_ops(r) for _ in range(2)]   # 2-statement transactions
            retries = 0
            while True:
                try:
                    for s, p in stmts:
                        c.execute(s, p)
                    c.commit();
                    with lock: stats["ok_txns"] += 1
                    break
                except psycopg.Error as e:
                    c.rollback(); rec(e.sqlstate or type(e).__name__)
                    if e.sqlstate in RETRYABLE and retries < 20:
                        retries += 1; continue
                    break
        c.close()

    def w_op(r):
        steps = [(r.choice(TABLES), r.sample(COLS, r.randint(1, 2))) for _ in range(r.randint(1, 2))]
        return INS, ("m", "m", lineage(steps), vec())

    def a_op(r):
        k = r.random()
        if k < 0.3:
            return "INSERT INTO amu.sensitive_columns VALUES (%s) ON CONFLICT DO NOTHING", (r.choice(COLS),)
        if k < 0.45:
            return "DELETE FROM amu.sensitive_columns WHERE column_id=%s", (r.choice(COLS),)
        if k < 0.8:
            d, s = r.sample(TABLES, 2)
            if r.random() < 0.97: d, s = min(d, s), max(d, s)   # mostly acyclic
            return ("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s) ON CONFLICT (derived_table,source_table) "
                    "DO UPDATE SET column_map=EXCLUDED.column_map", (d, s, json.dumps({r.choice(COLS): r.choice(COLS)})))
        d, s = r.sample(TABLES, 2)
        if r.random() < 0.8: d, s = min(d, s), max(d, s)
        return "DELETE FROM amu.materialization_edges WHERE derived_table=%s AND source_table=%s", (d, s)

    th = [threading.Thread(target=run, args=("writer", w_op, random.Random(seed * 100 + i))) for i in range(writers)]
    th += [threading.Thread(target=run, args=("postgres", a_op, random.Random(seed * 1000 + i))) for i in range(admins)]
    t0 = time.time()
    for t in th: t.start()
    for t in th: t.join(300)
    stats["seconds"] = round(time.time() - t0, 2)
    stats["final_under_classified"], stats["final_over_classified"], stats["rows"] = oracle_check(o)
    return stats


# ---------------------------------------------------------------- O2-O4
def preload(o, n):
    rows = []
    rnd = random.Random(n)
    for i in range(n):
        steps = [(f"t{rnd.randrange(50)}", [f"c{rnd.randrange(100)}"])]
        rows.append((f"m{i}", "d", lineage(steps), vec()))
    with conn("writer", ac=False) as w:
        with w.cursor() as cur:
            cur.executemany(INS, rows)
        w.commit()


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 3)


def bench_o3():
    out = {}
    for n in (100, 1000, 10000):
        o = reset(); preload(o, n)
        e_t, s_t = [], []
        for k in range(5):
            t = time.perf_counter()
            o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                      (f"t{k}", f"base{k}", json.dumps({f"c{k}": "income"})))
            e_t.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            o.execute("INSERT INTO amu.sensitive_columns VALUES (%s)", (f"c{50 + k}",))
            s_t.append((time.perf_counter() - t) * 1000)
        out[n] = {"edge_ms_p50": pct(e_t, 50), "edge_ms_max": round(max(e_t), 2),
                  "col_ms_p50": pct(s_t, 50), "col_ms_max": round(max(s_t), 2)}
    return out


def bench_o4():
    o = reset(); preload(o, 1000)
    lat = []
    with conn("writer", ac=False) as w:
        for i in range(300):
            t = time.perf_counter()
            write(w, f"w{i}", [(f"t{i % 50}", [f"c{i % 100}"])]); w.commit()
            lat.append((time.perf_counter() - t) * 1000)
    return {"write_ms_p50": pct(lat, 50), "write_ms_p95": pct(lat, 95)}


def bench_o2():
    o = reset(); preload(o, 1000)
    lat, stop = [], threading.Event()

    def writer():
        with conn("writer", ac=False) as w:
            i = 0
            while not stop.is_set():
                t = time.perf_counter()
                try:
                    write(w, f"o2_{i}", [(f"t{i % 50}", [f"c{i % 100}"])]); w.commit()
                except psycopg.Error:
                    w.rollback()
                lat.append((time.perf_counter() - t) * 1000); i += 1
    th = threading.Thread(target=writer); th.start()
    time.sleep(0.2)
    for k in range(10):
        o.execute("INSERT INTO amu.materialization_edges VALUES (%s,%s,%s)",
                  (f"t{k}", f"src{k}", json.dumps({f"c{k}": "income"})))
        o.execute("INSERT INTO amu.sensitive_columns VALUES (%s) ON CONFLICT DO NOTHING", (f"c{k}",))
        time.sleep(0.1)
    stop.set(); th.join()
    return {"writer_ms_p95_during_admin": pct(lat, 95), "writer_ms_max": round(max(lat), 1), "writes": len(lat)}


# ---------------------------------------------------------------- main
def main():
    global ISO
    args = sys.argv[1:]
    name = args.pop(0)
    if args[:1] == ["--iso"]:
        ISO = args[1]; args = args[2:]
    patches = args
    install(patches)
    res = {"arm": name, "iso": ISO, "patches": [os.path.basename(p) for p in patches], "N": N}
    g1 = {}
    for k, fn in G1.items():
        reps = N
        leaks = 0
        for _ in range(reps):
            o = reset()
            leaks += bool(fn(o))
        g1[k] = leaks
    res["G1_leaks"] = g1
    res["G2_legit"] = g2(reset())
    res["G5_failclosed"] = g5(reset())
    res["O1_overblocking"] = o1(None)
    res["G3_stress"] = [stress(s) for s in range(5)]
    res["O3_admin_latency"] = bench_o3()
    res["O4_plain_write"] = bench_o4()
    res["O2_writer_during_admin"] = bench_o2()
    with psycopg.connect(ADMIN_DSN) as a:
        res["postgres"] = a.execute("SELECT version()").fetchone()[0]
    os.makedirs("results", exist_ok=True)
    with open(f"results/{name}.json", "w") as f:
        json.dump(res, f, indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
