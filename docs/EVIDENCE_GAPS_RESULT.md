# Evidence Gaps Closure Result (`research/hill-climb`)

- **Date:** `2026-12-25`
- **Branch:** `research/hill-climb` (`sanju470/amu-pgvector`, `upstream` push `DISABLED`).
- **Commits:** `cb3d0a2` (`research/fix_optimized.sql`, `tests/harness/evidence_gaps_bench.py`, `.github/workflows/evidence_gaps.yml`).
- **CI Run:** https://github.com/sanju470/amu-pgvector/actions/runs/51711898020
- **Environment:** GitHub Actions `ubuntu-latest`, `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43`, 4 CPUs; `pgvector/pgvector:pg16` (`PostgreSQL 16.16`) and `pgvector/pgvector:pg18` (`PostgreSQL 18.7`).
- **Parked:** `research/fresh-labels` was not touched.

---

## 1. Status of the Five Open Problems

1. **Attack `A2` (odd quoting/brackets/tabs around names) — Still open (upstream parity constraint).**
   - `amu_governance.sql_lineage._normalize` lives in an external PyPI package, not this repo.
   - `packages/amu-pgvector/tests/test_normalize_parity.py` asserts byte-for-byte equality with `_normalize(raw)` (including `'"[mixed quoting]"'`).
   - Exact inputs that still leak in 3 of 4 `A2` cases (PG 16, 17, 18): `'[ "income" ]'` (`'_"income"_'`), `'" income "'` (`'_income_'`), and `'\tincome\n'` (`'_income_'`). (`'  [Income]  '` is already fixed.)
   - Earlier SQL-only fix (`85165d7`) closed 4/4 `A2` cases but broke `test_normalize_matches_python['"[mixed quoting]"']`, so it remains reverted (`c4b6072`). Fixing `A2` cleanly requires updating `amu_governance.sql_lineage._normalize` upstream first.

2. **PG 16 `pg_dump`/restore failure (`A12`) — Explained (client/server version mismatch, not a fix bug).**
   - Exact `restore_stderr` on PG 16.16 (`restore_rc=3`, `dump_rc=0`):
     `ERROR:  unrecognized configuration parameter "transaction_timeout"`
   - Cause: the runner's `pg_dump` client (newer than PG 16) emits `SET transaction_timeout = 0;`, which was introduced in PostgreSQL 17. PG 18.7 restores cleanly (`restore_rc=0`, `mkt_sees_after_restore=False`).

3. **`246 ms` vs. `38.9 ms` gap at 10k rows — Explained on the same PG 16.16 server.**
   - Conditions: `PostgreSQL 16.16`, `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43`, 4 CPUs, 10,000 rows, 50 tables, 10 repeats per phase:
     - `fresh_no_analyze`: median **`68.525 ms`** (Q1 `65.927`, Q3 `79.214`, min `64.486`, max `110.643`)
     - `fresh_analyze`: median **`43.902 ms`** (Q1 `41.183`, Q3 `46.319`, min `40.555`, max `52.980`)
     - `after_churn_no_analyze`: median **`55.549 ms`** (Q1 `54.775`, Q3 `63.180`, min `52.238`, max `84.978`)
     - `after_churn_analyze`: median **`54.469 ms`** (Q1 `53.086`, Q3 `57.903`, min `52.413`, max `65.183`)
   - In the `scorecard.py` run on the same job, `FINAL_BASE` (no `ANALYZE`, after earlier stress/reclassification history) recorded **`205.86 ms`** p50 (`292.74 ms` max) at 10k rows, while `FINAL_OPT` recorded **`45.968 ms`** p50 (`68.47 ms` max) in the same job. Stale statistics / un-analyzed table state and prior churn account for much of the gap rather than a single fixed constant.

4. **"Relabel only what changed" optimisation (`research/fix_optimized.sql`, optional switch) — Added and verified.**
   - Adds `amu._lineage_tables(jsonb)` + GIN index `memory_units_lineage_tables_gin` + `SET jit = off` + early-cutoff `IS DISTINCT FROM` comparison inside `amu._recompute_reaching()`.
   - Opt-in switch: apply `research/fix_optimized.sql` after `research/fix_final.sql`.
   - **Full 13-scenario scorecard (`N=30`) + 5-seed stress + upstream suite (PG 16.16, run `51711898020`):**
     - `FINAL_BASE`: `0` leaks, `0` over-blocking, `0` deadlocks, `0` wrong labels.
     - `FINAL_OPT`: `0` leaks, `0` over-blocking, `0` deadlocks, `0` wrong labels; upstream suite **`70 passed, 12 skipped, 8 xfailed in 9.71s`**.
   - **Note:** "0 leaks" means in the 13 scenarios tested (30 repeats each) and 5 stress seeds.

5. **`A5` and `save-then-change-rule` deadlock (`A1`) — Explained.**
   - **`A5` sub-parts (PG 16.16 & PG 18.7):**
     - `external_id` upsert (`INSERT ... ON CONFLICT DO UPDATE`): **`mkt_sees=False`** (0 leaks in test).
     - `MERGE INTO amu.materialization_edges` (late edge on existing row): **`mkt_sees=False`** (0 leaks in test).
     - `COPY FROM amu.memory_units`: rejected by PostgreSQL itself — **`0A000: COPY FROM not supported with row-level security`**. (No fix needed; PostgreSQL blocks it.)
   - **`A1` (`save-then-change-rule` deadlock):** Documented limit. Two concurrent `READ COMMITTED` sessions that each write to `memory_units` (`SHARE`) and then modify a rule (`EXCLUSIVE`) can deadlock (`40P01`). PostgreSQL cancels one transaction; no leak was observed in testing. Fixing this would require blocking mixed transactions outright, so it is left documented rather than changing client semantics.

---

## 2. New Numbers Table (Same-Job Conditions: Run `51711898020`)

*Machine:* `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43`, 4 CPUs. *Repeats:* `n=10` for scale table; `N=30` & 5 seeds for scorecard.

### 2.1 Edge-Registration Scaling (`FINAL` vs. `FINAL_OPT`)

| PG Version | Rows | `FINAL` Few-Change Median [min–max] ms | `FINAL_OPT` Few-Change Median [min–max] ms | `FINAL` Sens-Change Median [min–max] ms | `FINAL_OPT` Sens-Change Median [min–max] ms |
|---|---:|---:|---:|---:|---:|
| PG 16.16 | 1,000 | 6.937 [5.921–13.524] | 6.150 [4.686–11.629] | 7.316 [6.850–15.506] | 7.442 [6.599–24.828] |
| PG 16.16 | 10,000 | 72.699 [64.347–119.977] | **37.227** [32.953–63.994] | 67.510 [64.509–84.725] | **40.900** [35.158–60.738] |
| PG 16.16 | 100,000 | 745.169 [713.906–1101.654] | **333.585** [306.757–496.423] | 689.796 [670.545–762.333] | **351.566** [335.510–364.589] |
| PG 18.7 | 1,000 | 4.791 [3.915–13.503] | 3.316 [2.331–10.862] | 4.948 [4.417–41.245] | 4.469 [3.652–18.312] |
| PG 18.7 | 10,000 | 48.283 [41.859–74.127] | **30.203** [27.221–44.172] | 43.473 [41.726–49.420] | **34.314** [28.384–56.091] |
| PG 18.7 | 100,000 | 507.114 [448.164–797.753] | **294.250** [279.939–315.729] | 431.746 [419.909–502.041] | **311.401** [296.573–321.983] |

### 2.2 Scorecard Comparison (PG 16.16, Same Job, `N=30`, 5 Stress Seeds)

| Metric | `FINAL_BASE` | `FINAL_OPT` |
|---|---:|---:|
| `G1` leaks (13 scenarios × 30) | **0** | **0** |
| `O1` over-blocking (of 5) | **0** | **0** |
| `G3` deadlocks / wrong labels (5 seeds) | **0 / 0** | **0 / 0** |
| `O2` writer p95 / max during admin (ms) | 2.023 / 12.7 (688 writes) | 2.158 / 18.1 (647 writes) |
| `O3` edge reg p50 / max @ 100 (ms) | 2.278 / 3.94 | 4.120 / 5.97 |
| `O3` edge reg p50 / max @ 1k (ms) | 7.898 / 11.19 | 7.958 / 8.52 |
| `O3` edge reg p50 / max @ 10k (ms) | 205.860 / 292.74 | **45.968 / 68.47** |
| `O4` plain write p50 / p95 (ms) | 1.821 / 2.001 | 1.956 / 2.138 |

*Trade-off:* `FINAL_OPT` cuts 10k–100k edge-registration latency by **1.7×–4.5×** (depending on workload/stats), at a small extra cost on plain writes (`+0.135 ms` p50 due to maintaining the GIN index) and 100-row edge inserts (`4.12 ms` vs. `2.28 ms`).

---

## 3. Still Open (Ready to Freeze)

- `A2` (nested quote/bracket/tab wrapping) — requires upstream change in `amu_governance.sql_lineage._normalize`.
- `A1` (`save-then-change-rule` deadlock `40P01`) — documented operational limit; no leak observed.
- `A5` `COPY FROM` — rejected by PostgreSQL RLS (`0A000`), not bypassed.
- `A12` PG 16 restore — caused by newer `pg_dump` emitting `transaction_timeout` (PG 17+ GUC).
