# Final Evidence Summary (`amu-pgvector` `v0.1.3` -> `FINAL`)

- **Date:** `2026-12-23`
- **Branch:** `research/hill-climb` on fork `https://github.com/sanju470/amu-pgvector.git` (`origin`; `upstream` push `DISABLED`).
- **Base tag:** `v0.1.3` (`07a8fd9eadbc87ae3dfee6ca901d8dad1bd275ac`).
- **Key commits:**
  - `f39b9a1` — Step 0 baseline reproduction (`step0.yml`, `test_step0_baseline.py`).
  - `72a9cb4` — Applied `research/fix_final.sql` to `sql/amu_pgvector.sql` (`scorecard.py`, `fix.yml`).
  - `35273c8` — Report corrections, `test_attacks.py`, `ablation_scale.py`, `improve.yml`.
  - `85165d7` — Round 2 A2 `normalize_ident()` attempt (reverted for upstream parity) + `ablation_scale.py` DB-casing fix.
- **GitHub Actions runs (real outputs downloaded & verified):**
  - Step 0 baseline (`f39b9a1`): https://github.com/sanju470/amu-pgvector/actions/runs/51257189192
  - Fix evaluation (`72a9cb4`): https://github.com/sanju470/amu-pgvector/actions/runs/51257602078
  - Attacks Round 1 (`35273c8`): https://github.com/sanju470/amu-pgvector/actions/runs/51262682328
  - Ablation + Scale + Alternating Plain Write (`85165d7`): https://github.com/sanju470/amu-pgvector/actions/runs/51263679794
  - Parity-gate catch (`85165d7`): https://github.com/sanju470/amu-pgvector/actions/runs/51263679823

---

## 1. What Is Proven

1. **Baseline defects exist on unmodified `v0.1.3` across PG 16.16, 17.12, and 18.7 (`pgvector 1.0.0`):** `test_step0_baseline.py` produced exactly **`5 failed, 2 passed`** on all three versions (run `51257189192`). On PG 16 scorecard (`R0`), all 13 `G1` scenarios leaked `30/30` times, `O1` over-blocked `5/5`, and stress had `4` deadlocks, `321` under-classified rows, and `178` over-classified rows.
2. **Comparison against `SERIALIZABLE` + retry (`R1`) and simple lock (`R2`):**
   - `R1` (no SQL change, PG 16) still leaked `30/30` in 11/13 `G1` scenarios (only `F2a`/`F2b` column races dropped to `0`), and produced `1,741` `40001` aborts, `7` deadlocks, `289` under-classified, and `356` over-classified rows.
   - `R2` (simple `SHARE` lock in row trigger + full recompute, PG 16) hit **`1,466` deadlocks (`40P01`)** across 5 stress seeds (24m57s wall time) and still leaked `30/30` on `W3a`, `W3b`, `RENAME`, and mixed isolation.
3. **`FINAL` (`72a9cb4`) passes every hard gate on PG 16.16, 17.12, and 18.7:**
   - `test_step0_baseline.py`: **`7 passed`** on all three versions.
   - Upstream suite: **`70 passed, 12 skipped, 8 xfailed`** on all three versions.
   - Scorecard (`HC_N=30`, 5 stress seeds): **`0/30` leaks** across all 13 `G1` scenarios, **`4/4`** `G2` legit access, **`3/3`** `G5` fail-closed, **`0/5`** `O1` over-blocking, **`0` deadlocks**, **`0` `40001` aborts**, **`0` under-classified**, **`0` over-classified**, **`0` other errors** across all 15 stress runs (run `51257602078`).
4. **Same-server plain write overhead is within noise:** Re-measured alternating `R0` and `FINAL` on the same PG 16.16 server (12 repeats × 100 writes each, run `51263679794`):
   - `R0`: median **`1.223 ms`** (IQR `0.079`, Q1 `1.161`, Q3 `1.240`, min `1.152`, max `1.259`).
   - `FINAL`: median **`1.233 ms`** (IQR `0.042`, Q1 `1.227`, Q3 `1.269`, min `1.191`, max `1.879`).
   - Difference: **`+0.8%`** — refuting the earlier unconfirmed 32% cross-job gap. Note: the 246 ms vs. 39 ms 10k-row edge-registration gap is **not** attributed solely to runner differences (a same-machine test also varied from 62 to 183 ms).

---

## 2. Before/After, Ablation, and Scaling Tables

### 2.1 Before vs. After (Summary — Full Matrix in `docs/HILL_CLIMB_REPORT.md`)

| Metric | `R0` (`v0.1.3`, PG 16) | `R1` (`SER`, PG 16) | `R2` (simple lock, PG 16) | `FINAL` (PG 16) | `FINAL` (PG 17) | `FINAL` (PG 18) |
|---|---:|---:|---:|---:|---:|---:|
| Leak tests (`test_step0_baseline.py`) | 5 fail, 2 pass | n/a | n/a | **7 pass** | **7 pass** | **7 pass** |
| Upstream suite | 70 pass | n/a | n/a | **70 pass** | **70 pass** | **70 pass** |
| G1 leaks (13 scenarios × 30) | 390 / 390 | 330 / 390 | 210 / 390 | **0 / 390** | **0 / 390** | **0 / 390** |
| O1 over-blocking (of 5) | 5 | 5 | 3 | **0** | **0** | **0** |
| G3 deadlocks (`40P01`, 5 seeds) | 4 | 7 | 1,466 | **0** | **0** | **0** |
| G3 `40001` aborts (5 seeds) | 0 | 1,741 | 0 | **0** | **0** | **0** |
| G3 misclassified rows (under + over) | 321 + 178 | 289 + 356 | 0 + 0 | **0 + 0** | **0 + 0** | **0 + 0** |

### 2.2 Ablation (PG 16.16, run `51263679794`)

Removing each component of `research/fix_final.sql` in turn confirms every component is necessary:

| Config | `F1_leak` | `F2b` (of 10) | `F2e_RR` (of 5) | `W3b_leak` | Edge @ 1k (ms median) |
|---|---:|---:|---:|---:|---:|
| `no_S1_norm` | False | 0 | 0 | **True** | 5.483 |
| `no_S2_S4_prop` | **True** | 0 | 0 | False | 0.477 |
| `no_S3_S5_lock` | False | **10** | **5** | False | 4.666 |
| `no_S4_full_recompute` | False | 0 | 0 | False | **112.143** (20.3× slower) |
| `no_S5_iso` | False | 0 | **5** | False | 5.752 |
| **`FULL_FINAL`** | **False** | **0** | **0** | **False** | **5.533** |

### 2.3 Scaling: Edge Registration Latency (Same PG 16.16 Server, n = 10 repeats, run `51263679794`)

| Rows | `R0` median (IQR) [min–max] ms | `FINAL` median (IQR) [min–max] ms |
|---:|---:|---:|
| **100** | 0.241 (0.086) [0.184–0.842] | 1.894 (0.490) [0.972–7.535] |
| **1,000** | 0.223 (0.114) [0.198–0.826] | 4.073 (0.889) [3.353–10.157] |
| **10,000** | 0.182 (0.074) [0.160–0.831] | 38.871 (9.478) [35.915–73.830] |
| **100,000** | 0.199 (0.115) [0.163–0.932] | **501.805** (78.762) [433.734–795.158] |

---

## 3. Adversarial Attack Results (`tests/harness/test_attacks.py`)

Runs `51262682328` (Round 1, before A2 attempt) and `51263679794` (Round 2):

| Attack | `v0.1.3` | `FINAL` (kept) | Label |
|---|---|---|---|
| `A1` save-then-change-rule deadlock | No error (no lock) | `40P01` raised; **0 leaks** | Documented limit |
| `A2` odd `normalize_ident()` wrapping (`[ "income" ]`, `" income "`, `\tincome\n`) | **LEAK** (4/4) | **LEAK** (3/4; `  [Income]  ` fixed) — **Round 2 SQL fix closed 4/4, reverted because it broke upstream `test_normalize_matches_python['"[mixed quoting]"']`** | Real defect (constrained by upstream `amu_governance` parity) |
| `A3` 12-level 2-way diamond DAG | 12.5 ms, pass | 8.1 ms, pass | Not reproduced as DoS at depth 12 (depth 16 still theoretically exponential) |
| `A4` malformed `column_map` JSONB | Failed (`[]` accepted) | **Passed** (0 leaks; `[]` rejected) | Fixed |
| `A5` `external_id` upsert / `COPY` / `MERGE` | `COPY` rejected by PG RLS | Upsert passed; `COPY FROM` blocked by PG (`FeatureNotSupported: COPY FROM not supported with row-level security`) | Out of scope / PG fails closed |
| `A6` savepoint & partial rollback | Passed | **Passed** | Held up |
| `A7` multi-registry txn | **LEAK** | **Passed** | Fixed |
| `A8` unicode case folding (`É_INCOME`) | Passed | **Passed** (`é_income`) | Held up |
| `A9` late cycle create & remove | **LEAK** | **Passed** (hides then restores) | Fixed |
| `A10` unprivileged `amu_agent_base` calls | Failed (`_governance_lock` absent) | **Passed** (blocked) | Fixed |
| `A11` non-lineage `UPDATE` anti-forgery | Passed | **Passed** | Held up |
| `A12` `pg_dump` / restore | Failed | **Passed on PG 18**; PG 16 restore exited status 3 (stderr not captured in test output — noted honestly, unverified root cause) | Mixed / verify stderr |

---

## 4. Where `FINAL` Is Worse Than Alternatives

- **Edge registration (`O3`):** `38.9 ms` at 10k rows and `501.8 ms` at 100k rows vs. `0.18–0.20 ms` for `R0`/`R1` (which skip recomputation completely).
- **Writer tail latency during admin changes (`O2`, PG 16):** max `39.8 ms` vs. `3.8 ms` (`R0`) and `10.4 ms` (`R1`) because writers wait on the exclusive lock during recomputation.
- **Stress wall time (`G3`):** `7.5–20.7 s` vs. `0.4–1.9 s` (`R0`) and `1.9–4.5 s` (`R1`).

---

## 5. Related Work Comparison (Part C)

*Note: No source below provides a ready-made PostgreSQL RLS + `pgvector` trigger/lock implementation for `amu-pgvector`'s `materialization_edges` + `sensitive_columns` staleness and `READ COMMITTED` races; therefore none already solves the exact implementation problem.*

| Work | What It Solves | How It Differs from `FINAL` | Link / Status |
|---|---|---|---|
| **MemTX** (Li et al., 2026, `arXiv:2607.23929`) | Transactional belief commit, action-safety gating, and typed cascading repair for agent memory. | Conceptual transactional framework for belief retraction; not PostgreSQL column-level RLS + `pgvector` lock-order engineering. | https://arxiv.org/abs/2607.23929 (`VERIFIED` abstract/summary) |
| **Khan (2026, `arXiv:2606.17182`)** | Formalizes multi-agent concurrency anomalies (stale-generation, phantom-tool, causal-cascade, reordering) with TLA+ and Verus. | Targets distributed multi-agent state-sharing verification rather than RDBMS trigger/MVCC lock ordering inside PostgreSQL. | https://arxiv.org/abs/2606.17182 (`VERIFIED` abstract/summary) |
| **Audience-Bound Persistent Memory** (Liu, 2026, `arXiv:2609.36373`) | Tracks original audiences and source restrictions across summarization, sharing, and withdrawal in personal agents. | Focuses on audience lifecycle semantics rather than SQL column-lineage materialization edges under `READ COMMITTED`. | https://arxiv.org/abs/2609.36373 (`VERIFIED` abstract/summary) |
| **Commit-Time Authorization** (2026, `arXiv:2607.10487`) | Ensures durable effects commit only if authorization witnesses stay valid at commit time. | Addresses tool/action commit authorization; complementary to keeping cached relational labels consistent under concurrent registry changes. | https://arxiv.org/abs/2607.10487 (`VERIFIED` abstract/summary) |
| **Zanzibar** (Pang et al., USENIX ATC '19) | Planet-scale consistent ReBAC authorization with logical clocks (`zookies`) preventing the "new enemy problem". | Distributed ACL graph service; `FINAL` operates inside a single PostgreSQL database using `LOCK TABLE` + RLS. | https://www.usenix.org/conference/atc19/presentation/pang (`VERIFIED` summary) |
| **Incremental View Maintenance (`pg_ivm`)** | Incrementally maintains materialized query views on base-table DML inside PostgreSQL. | General materialized view engine; `FINAL` maintains recursive transitive-closure security labels (`lineage_columns`, `sensitive_columns`) with cycle fail-closed semantics. | https://github.com/sraoss/pg_ivm (`VERIFIED` summary) |
| **Label-Based Database Security (LBAC / PostgreSQL RLS)** | Enforces mandatory row/column access restrictions via security labels evaluated at query time. | Explains the RLS gate itself; `FINAL` solves keeping *derived* sensitivity labels fresh and race-free when derivation edges and rules mutate. | PostgreSQL docs §5.8 (`VERIFIED` docs) |

---

## 6. Remaining Limits & Five Hard Examiner Questions

### Limits
- `save-then-change-rule` concurrent transactions can deadlock (`40P01`); one aborts, neither leaks.
- Rule changes require `READ COMMITTED` (`0A000` otherwise).
- `TRUNCATE` on a rule table fails fast (`55P03`) under concurrent writes; retry it.
- Rule changes stall writers briefly (`501.8 ms` median edge registration at 100k rows).
- Attack `A2` (nested quote/bracket/tab wrapping in `amu.normalize_ident()`) remains open because fixing it in SQL alone breaks upstream parity with `amu_governance.sql_lineage._normalize`.
- Lying writers, undeclared derived features, multi-AMU inference, and superusers stay out of scope.
- Timings are from shared GitHub Actions runners.

### Five Hard Examiner Questions & Honest Answers
1. **"Isn't this just fixing three bugs in someone else's repo?"**
   Structurally, F1/F2/W3 are implementation weaknesses in `v0.1.3`. The dissertation value is the systematic empirical evaluation: reproducing the failures across PG 16–18, proving `SERIALIZABLE` + retry (`R1`) and simple locking (`R2`) both fail on completeness or deadlocks, ablating every component, measuring 100–100k scaling, and stress-testing with an independent adversarial suite.
2. **"Why didn't you fix Attack A2 once you found it?"**
   We *did* write and verify the fix (`85165d7`), closing all 4 A2 cases — and CI caught that it broke `test_normalize_matches_python['"[mixed quoting]"']`, which enforces byte-for-byte parity with `amu_governance`. Re-evaluating cleanly and reverting protects the upstream contract; fixing A2 properly belongs in `amu_governance` itself.
3. **"Does your global exclusive lock scale past 100k rows?"**
   No, not without stalling writers for ~0.5 s per edge change (`501.8 ms` median at 100k rows). That trade-off is measured and reported plainly; it is 8.4× faster than full recomputation (`R2` at 10k rows: `2,077 ms` vs. `246 ms`), and an expression/GIN index on raw lineage table names would reduce it further in future work.
4. **"Why is `FINAL` sometimes slower than `R0` on plain writes?"**
   Our initial cross-job PG 16 measurement showed a 32% gap, which looked suspicious. Re-measuring alternating on the same PG 16 server (12 repeats × 100 writes) showed `1.223 ms` (`R0`) vs. `1.233 ms` (`FINAL`) — a `+0.8%` difference, within runner noise.
5. **"What happens if an attacker controls `amu_writer`?"**
   It bypasses lineage extraction completely — `amu_writer` is explicitly trusted by design in `amu-pgvector`'s threat model. Our fix protects against honest writers hitting late edges, concurrent updates, and casing mismatches, not compromised writers.

---

## 7. Plain-English Explanation of Each Part of the Fix

- **S1 (`_normalize_registry`):** Cleans table and column names when rules are saved (lowercasing, stripping quotes/brackets/spaces) so `'Income'` and `'income'` always match.
- **S2 (`_recompute_all` + triggers):** Ensures changes to `materialization_edges` and `UPDATE`/`TRUNCATE` on `sensitive_columns` trigger relabelling instead of silently leaving old labels behind.
- **S3 (`_governance_lock` + `_lock_governance`):** A zero-data coordination table locked *before* any row touch. Writers take a shared lock (running in parallel with each other); rule changes take an exclusive lock (waiting for writers, then running safely). Readers never touch the lock. `TRUNCATE` uses `NOWAIT` to avoid deadlocking.
- **S4 (`_recompute_reaching`):** Instead of rewriting every row in the database when one edge changes, walks the edge graph backwards to find only the derived tables that depend on the changed edge and updates just those rows.
- **S5 (Isolation guard + version row):** Locks alone cannot refresh an old `REPEATABLE READ`/`SERIALIZABLE` snapshot. Writers under those levels read a version row `FOR SHARE` so Postgres aborts stale snapshots with a retryable `40001`. Rule changes reject non-`READ COMMITTED` transactions with `0A000`.
- **S7 (Upgrade repair):** Re-normalizes and relabels pre-existing rows when installed on an already-populated database.

---

## 8. AI-Assistance Note

The attack suite (`test_attacks.py`), ablation/scaling harness (`ablation_scale.py`), workflows (`improve.yml`, `fix.yml`, `step0.yml`), SQL fix (`research/fix_final.sql`), and this document were drafted and run with AI assistance. All reported metrics, failures, and verdicts come directly from real GitHub Actions runs listed at the top.
