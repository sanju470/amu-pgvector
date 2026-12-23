# Hill-Climb Evaluation Report (`amu-pgvector` `v0.1.3` -> `FINAL`)

- **Date:** `2026-12-23`
- **Branch:** `research/hill-climb` on fork `https://github.com/sanju470/amu-pgvector.git` (`origin`; `upstream` push `DISABLED`).
- **Base tag / commit:** `v0.1.3` (`07a8fd9eadbc87ae3dfee6ca901d8dad1bd275ac`).
- **Step 0 baseline commit:** `f39b9a1750993ed8d774a97922bcc106a82462b9` (`Step 0: baseline reproduction`).
- **Fix commit:** `72a9cb48394f8e1bf626eced4a1edaade35bcc69` (`Keep lineage labels consistent under governance changes`).
- **Actions run (Phase 2 — Step 0 baseline):** https://github.com/sanju470/amu-pgvector/actions/runs/51257189192
- **Actions run (Phase 3 — Fix evaluation):** https://github.com/sanju470/amu-pgvector/actions/runs/51257602078

---

## 1. Environments (PostgreSQL & `pgvector` Versions)

Recorded directly from `SELECT version(), (SELECT extversion FROM pg_extension WHERE extname='vector')` inside CI artifacts:

| Matrix Target | PostgreSQL Version | `pgvector` Version |
|---|---|---|
| `pg16` | `PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit` | `1.0.0` |
| `pg17` | `PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit` | `1.0.0` |
| `pg18` | `PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit` | `1.0.0` |

---

## 2. Before and After Leak Tests & Upstream Suite

| Postgres | Step 0 Leak Tests (`v0.1.3`, run `51257189192`) | Step 0 Upstream Suite (`v0.1.3`) | Fixed Leak Tests (`72a9cb4`, run `51257602078`) | Fixed Upstream Suite (`72a9cb4`) |
|---|---|---|---|---|
| **PG 16.16** | `5 failed, 2 passed in 7.67s` | `70 passed, 12 skipped, 8 xfailed in 10.37s` | `7 passed in 21.12s` | `70 passed, 12 skipped, 8 xfailed in 8.32s` |
| **PG 17.12** | `5 failed, 2 passed in 6.35s` | `70 passed, 12 skipped, 8 xfailed in 6.06s` | `7 passed in 20.39s` | `70 passed, 12 skipped, 8 xfailed in 7.38s` |
| **PG 18.7** | `5 failed, 2 passed in 3.03s` | `70 passed, 12 skipped, 8 xfailed in 6.90s` | `7 passed in 21.59s` | `70 passed, 12 skipped, 8 xfailed in 9.88s` |

All three Postgres versions passed the exact Step 0 gate (`5 failed, 2 passed`) and the exact Phase 3 gate (`7 passed` with no failures), plus every hard scorecard gate (`ALL GATES PASS`).

---

## 3. Comparison Table (`R0` vs. `R1` vs. `R2` vs. `FINAL`)

All values copied verbatim from `results/*.json` in run `51257602078` (`HC_N=30` repeats per leak scenario; 5 random stress seeds).

| Metric | `R0_v0.1.3` (PG 16) | `R1_serializable_retry` (PG 16) | `R2_simple_lock` (PG 16) | `FINAL` (PG 16) | `FINAL` (PG 17) | `FINAL` (PG 18) |
|---|---:|---:|---:|---:|---:|---:|
| **G1: `F1_late_edge`** (leaks / 30) | 30 | 30 | 0 | **0** | **0** | **0** |
| **G1: `F2a_col_race`** | 30 | 0 | 0 | **0** | **0** | **0** |
| **G1: `F2b_col_race`** | 30 | 0 | 0 | **0** | **0** | **0** |
| **G1: `F2c_edge_race`** | 30 | 30 | 0 | **0** | **0** | **0** |
| **G1: `F2d_edge_race`** | 30 | 30 | 0 | **0** | **0** | **0** |
| **G1: `F2e_writer_REPEATABLE_READ`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `F2f_writer_SERIALIZABLE_admin_RC`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `F2g_admin_REPEATABLE_READ`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `F2h_admin_SERIALIZABLE_writer_RC`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `W3a_edge_case`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `W3b_col_case`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G1: `REMAP_edge_update`** | 30 | 30 | 0 | **0** | **0** | **0** |
| **G1: `RENAME_col_update`** | 30 | 30 | 30 | **0** | **0** | **0** |
| **G2: Legitimate access** (4 checks) | 4/4 | 4/4 | 4/4 | **4/4** | **4/4** | **4/4** |
| **G5: Fail-closed** (`cyclic`, `deep`, `late_cycle`) | 2/3 (`late_cycle` False) | 2/3 (`late_cycle` False) | 3/3 | **3/3** | **3/3** | **3/3** |
| **O1: Over-blocking** (out of 5 scenarios) | 5 | 5 | 3 | **0** | **0** | **0** |
| **G3: Stress deadlocks (`40P01`)** (sum, 5 seeds) | 4 | 7 | 1,466 | **0** | **0** | **0** |
| **G3: Stress `40001` aborts** (sum, 5 seeds) | 0 | 1,741 | 0 | **0** | **0** | **0** |
| **G3: Final under-classified rows** (sum, 5 seeds) | 321 | 289 | 0 | **0** | **0** | **0** |
| **G3: Final over-classified rows** (sum, 5 seeds) | 178 | 356 | 0 | **0** | **0** | **0** |
| **G3: Stress wall time (s, 5 seeds)** | 1.36 / 0.43 / 1.67 / 1.52 / 1.88 | 3.77 / 4.49 / 3.0 / 1.93 / 3.1 | 239.31 / 252.44 / 251.51 / 231.48 / 302.68 | 18.63 / 11.21 / 20.66 / 14.59 / 16.87 | 7.66 / 19.07 / 17.85 / 9.56 / 11.06 | 8.6 / 9.71 / 9.55 / 7.53 / 12.73 |
| **O2: Writer p95 / max during admin (ms)** | 1.728 / 3.8 (910 writes) | 2.013 / 10.4 (690 writes) | 2.081 / 568.2 (715 writes) | 2.161 / 39.8 (691 writes) | 1.512 / 37.0 (895 writes) | 1.463 / 15.6 (957 writes) |
| **O3: Edge reg p50 / max @ 100 rows (ms)** | 0.205 / 0.41 | 0.382 / 0.63 | 14.87 / 19.37 | 2.163 / 4.52 | 1.697 / 3.76 | 2.009 / 6.71 |
| **O3: Edge reg p50 / max @ 1k rows (ms)** | 0.291 / 0.44 | 0.386 / 0.77 | 183.305 / 184.14 | 9.015 / 12.21 | 6.636 / 10.19 | 7.788 / 14.62 |
| **O3: Edge reg p50 / max @ 10k rows (ms)** | 0.637 / 0.71 | 0.417 / 0.77 | 2,077.397 / 2,109.26 | 246.483 / 324.35 | 177.197 / 258.57 | 70.63 / 99.68 |
| **O3: Sensitive-col reg p50 / max @ 100 (ms)** | 0.761 / 2.12 | 1.486 / 2.72 | 1.124 / 1.32 | 1.149 / 1.68 | 0.86 / 1.36 | 0.745 / 1.74 |
| **O3: Sensitive-col reg p50 / max @ 1k (ms)** | 1.997 / 3.11 | 3.241 / 4.81 | 2.779 / 4.8 | 2.523 / 3.16 | 1.773 / 2.56 | 2.273 / 2.83 |
| **O3: Sensitive-col reg p50 / max @ 10k (ms)** | 13.215 / 19.85 | 22.811 / 32.41 | 26.858 / 32.63 | 13.36 / 19.81 | 9.229 / 15.55 | 11.946 / 19.12 |
| **O4: Plain write p50 / p95 (ms)** | 1.37 / 1.499 | 1.763 / 1.957 | 1.437 / 1.626 | 1.809 / 2.05 | 1.391 / 1.632 | 1.239 / 1.455 |

---

## 4. Where `FINAL` Is Worse Than `R0` or `R1` (Stated Plainly)

1. **Edge-registration latency (`O3`):** Much slower than `R0` and `R1` because `R0`/`R1` do no recomputation at all when an edge changes. At 10k rows on PG 16, `FINAL` takes `246.483 ms` p50 (`324.35 ms` max) vs. `0.637 ms` (`R0`) and `0.417 ms` (`R1`). (Compared to `R2`'s `2,077.397 ms` p50, targeted recomputation is **8.4× faster**.)
2. **Writer latency during admin changes (`O2`, PG 16):** `FINAL` has higher p95 (`2.161 ms` vs. `1.728 ms` `R0` / `2.013 ms` `R1`) and much higher tail max (`39.8 ms` vs. `3.8 ms` `R0` / `10.4 ms` `R1`) because writers wait on the exclusive governance lock while recomputation runs.
3. **Plain write latency (`O4`, PG 16):** `1.809 / 2.05 ms` vs. `1.37 / 1.499 ms` (`R0`, ~32% slower p50 — **unconfirmed**; re-measured alternating on the same server in `FINAL_EVIDENCE.md` as `1.223 ms` vs. `1.233 ms`, `+0.8%`). On PG 17 and PG 18 the cross-job numbers were `1.391 / 1.632 ms` and `1.239 / 1.455 ms`.
4. **Edge-registration timing variation (`246 ms` vs. `39 ms` at 10k rows):** Do not attribute this gap solely to different runners; a same-machine test also varied from 62 to 183 ms.
4. **Concurrency stress wall time (`G3`):** Taking exclusive locks for admin changes slows stress runs compared to `R0` (~11–21 s vs. ~0.4–1.9 s) and `R1` (~1.9–4.5 s), while eliminating all deadlocks (`0` vs. `4`/`7`/`1,466`), `40001` aborts (`0` vs. `1,741`), and misclassified rows (`0` vs. `499`/`645`).

---

## 5. Attempts Log

| Attempt | Commit | Change | Result |
|---|---|---|---|
| 1 (Step 0) | `f39b9a1` | Unmodified `v0.1.3` baseline + `test_step0_baseline.py` + `step0.yml` | PASS gate: `5 failed, 2 passed` on PG 16, 17, 18; upstream `70 passed, 12 skipped, 8 xfailed` on all 3. |
| 2 (Fix) | `72a9cb4` | Appended `research/fix_final.sql` to `sql/amu_pgvector.sql` + `scorecard.py` + `fix.yml` | PASS all gates on PG 16, 17, 18: `7 passed` leak tests, upstream `70 passed, 12 skipped, 8 xfailed`, `ALL GATES PASS` on scorecard (`0` leaks, `0` over-blocking, `0` deadlocks, `0` misclassified rows). |

Earlier development versions, tested outside this repo, failed: a simple lock deadlocked, and propagation without a lock still leaked under concurrent changes.

---

## 6. Limits

- A transaction that writes a memory and then changes a rule can deadlock with another doing the same. Postgres aborts one; neither leaks. Change rules before writing memories, or retry.
- Rule changes must run at `READ COMMITTED`, otherwise they are rejected (`0A000`).
- `TRUNCATE` of a rule table can fail with `55P03` while a write is open. Retry it.
- Rule changes make writers wait.
- Installing the fix relabels every stored row, so it is slow on large stores.
- Lying writers, undeclared derived features, combining several permitted answers, and superusers stay out of scope.
- Timings come from shared GitHub runners, so compare them only roughly.

---

## 7. AI-Assistance Note

The test harness (`test_step0_baseline.py`, `scorecard.py`), workflows (`step0.yml`, `fix.yml`), SQL fix (`research/fix_final.sql`), and this report were drafted and executed with AI assistance. Every numeric result and status above comes directly from the downloaded GitHub Actions artifacts (`51257189192` and `51257602078`).
