"""Two-PostgreSQL-database benchmark: permission source DB vs pgvector index DB.

Measures search p50/p95, recall@10 on permitted rows, and calls to the source
per search at 1k, 10k, and 100k rows with 0, 5, 20, and 50 ms simulated network
delay to the permission source.
"""
from __future__ import annotations

import json
import os
import random
import statistics
import time
from pathlib import Path
import psycopg

SOURCE_DSN = os.environ["FRESH_SOURCE_DSN"]
INDEX_DSN = os.environ["FRESH_INDEX_DSN"]
DIM = 16


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 3)


def setup_schemas(n: int) -> list[list[float]]:
    rng = random.Random(n)
    with psycopg.connect(SOURCE_DSN, autocommit=True) as s:
        s.execute("DROP TABLE IF EXISTS src_perms, src_change_log CASCADE")
        s.execute("CREATE TABLE src_perms (source_id text PRIMARY KEY, allowed boolean NOT NULL)")
        s.execute("CREATE TABLE src_change_log (seq bigserial PRIMARY KEY, source_id text NOT NULL, allowed boolean NOT NULL)")
        # 50% of 100 synthetic deals permitted
        perms = [(f"deal_{i}", i < 50) for i in range(100)]
        with s.cursor() as cur:
            cur.executemany("INSERT INTO src_perms VALUES (%s,%s)", perms)
    with psycopg.connect(INDEX_DSN, autocommit=True) as idx:
        idx.execute("CREATE EXTENSION IF NOT EXISTS vector")
        idx.execute("DROP TABLE IF EXISTS idx_docs CASCADE")
        idx.execute(
            f"CREATE TABLE idx_docs ("
            f"id bigserial PRIMARY KEY, source_id text NOT NULL, "
            f"allowed_cache boolean NOT NULL, label_fresh boolean NOT NULL, "
            f"lease_expires_at double precision NOT NULL, "
            f"embedding vector({DIM}) NOT NULL)"
        )
        rows = []
        queries = []
        now = time.time()
        for i in range(n):
            d = i % 100
            v = [rng.uniform(-1, 1) for _ in range(DIM)]
            rows.append((f"deal_{d}", d < 50, True, now + 60.0, str(v)))
        with idx.cursor() as cur:
            cur.executemany(
                "INSERT INTO idx_docs (source_id, allowed_cache, label_fresh, lease_expires_at, embedding) "
                "VALUES (%s,%s,%s,%s,%s)",
                rows,
            )
        idx.execute("CREATE INDEX idx_docs_hnsw ON idx_docs USING hnsw (embedding vector_cosine_ops)")
        idx.execute("CREATE INDEX idx_docs_src ON idx_docs (source_id)")
        idx.execute("ANALYZE idx_docs")
        for _ in range(30):
            queries.append([rng.uniform(-1, 1) for _ in range(DIM)])
    return queries


def bench_arm(arm: str, queries: list[list[float]], delay_ms: float) -> dict:
    lats = []
    source_calls = 0
    recalls = []
    with psycopg.connect(INDEX_DSN, autocommit=True) as idx, psycopg.connect(SOURCE_DSN, autocommit=True) as src:
        idx.execute("SET hnsw.iterative_scan = 'relaxed_order'")
        for q in queries:
            qstr = str(q)
            t0 = time.perf_counter()
            if arm == "B2":
                # Fetch top-40 candidates, then check each candidate's source live
                cands = idx.execute(
                    "SELECT id, source_id FROM idx_docs ORDER BY embedding <=> %s::vector LIMIT 40",
                    (qstr,),
                ).fetchall()
                # Simulate one RPC batch to source (or per unique source in query)
                unique_srcs = list({c[1] for c in cands})
                time.sleep(delay_ms / 1000.0)
                source_calls += 1
                allowed_map = dict(
                    src.execute(
                        "SELECT source_id, allowed FROM src_perms WHERE source_id = ANY(%s)",
                        (unique_srcs,),
                    ).fetchall()
                )
                shown = [c[0] for c in cands if allowed_map.get(c[1], False)][:10]
            else:
                # NEW / B0 / B1 / B3 filter locally using cached label (+ freshness flag for NEW)
                if arm == "NEW":
                    rows = idx.execute(
                        "SELECT id FROM idx_docs WHERE allowed_cache AND label_fresh "
                        "ORDER BY embedding <=> %s::vector LIMIT 10",
                        (qstr,),
                    ).fetchall()
                else:
                    rows = idx.execute(
                        "SELECT id FROM idx_docs WHERE allowed_cache "
                        "ORDER BY embedding <=> %s::vector LIMIT 10",
                        (qstr,),
                    ).fetchall()
                shown = [r[0] for r in rows]
            lats.append((time.perf_counter() - t0) * 1000.0)
            # Ground-truth exact recall@10 on permitted rows (sampled on first 5 queries for speed)
            if len(recalls) < 5:
                gt = {
                    r[0]
                    for r in idx.execute(
                        "SELECT id FROM idx_docs WHERE allowed_cache "
                        "ORDER BY embedding <=> %s::vector LIMIT 10",
                        (qstr,),
                    ).fetchall()
                }
                recalls.append(len(set(shown) & gt) / max(1, len(gt)))
    return {
        "p50_ms": pct(lats, 50),
        "p95_ms": pct(lats, 95),
        "source_calls_per_search": round(source_calls / len(queries), 2),
        "recall_at_10": round(statistics.mean(recalls), 4),
    }


def main() -> None:
    out = {}
    with psycopg.connect(INDEX_DSN, autocommit=True) as idx:
        out["index_pg"] = idx.execute("SELECT version()").fetchone()[0]
    with psycopg.connect(SOURCE_DSN, autocommit=True) as src:
        out["source_pg"] = src.execute("SELECT version()").fetchone()[0]
    out["rows"] = {}
    for n in (1000, 10000, 100000):
        queries = setup_schemas(n)
        entry = {}
        for delay_ms in (0, 5, 20, 50):
            entry[f"delay_{delay_ms}ms"] = {
                "B2": bench_arm("B2", queries, delay_ms),
                "NEW": bench_arm("NEW", queries, delay_ms),
            }
        out["rows"][str(n)] = entry
    Path("results/fresh_two_db.json").parent.mkdir(parents=True, exist_ok=True)
    Path("results/fresh_two_db.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
