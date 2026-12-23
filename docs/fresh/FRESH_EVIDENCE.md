# Fresh Labels Evidence Report (`research/fresh-labels`)

- **Date:** `2026-12-23`
- **Branch:** `research/fresh-labels` (branched from `research/hill-climb` `4912602`) on fork `https://github.com/sanju470/amu-pgvector.git` (`origin`; `upstream` push `DISABLED`).
- **Frozen criteria & judge commit (before implementing `NEW`):** `d76ee01`
- **Implementation + attack fixes commit:** `00a2499` (workflow YAML fix: `f2856b8`)
- **Two-DB PostgreSQL + `pgvector` benchmark run:** https://github.com/sanju470/amu-pgvector/actions/runs/51360676201

---

## Plain-English Summary

When a company keeps access rules in one system and copies them into a separate AI search index, removing someone's permission leaves stale copies in the index until the next sync—so a departing employee can still get answers from confidential files and summaries. **"Prove fresh, or hide"** (`NEW`) attaches a sequential change number to every permission change, hides affected rows immediately before relabelling in the background, sends regular heartbeats to catch *lost* messages, and hides protected rows automatically if no valid heartbeat arrives for `T` seconds. Across synthetic fault-injected simulations (delayed, lost, duplicated, and reordered messages, network cuts, crashes, and clock drift) and a two-PostgreSQL-database benchmark up to 100,000 rows, `NEW` kept leak durations strictly below `T + MAX_DRIFT` and ran up to 48.6× faster than live permission checks (`B2`) at 50 ms network delay—while honestly hiding more permitted rows than expiry-only (`B3`) because `B3` continues serving stale labels after dropped revocations.

---

## 1. Frozen Criteria Verdicts (`docs/fresh/CRITERIA.md`)

| Criterion | Target | Measured Result | Verdict |
|---|---|---|---|
| **C1 — Bounded leak window** | `max_leak_s ≤ T + MAX_DRIFT` (`5.0 + 0.5 = 5.5 s`) across all fault scenarios | Dev (`1–20`): **`5.0 s`**; Holdout (`101–130`): **`4.5 s`** | **PASS** |
| **C2 — Faster than live check (`B2`)** | Lower p95 search latency than `B2` at 5, 20, and 50 ms simulated network delay (`1k`, `10k`, `100k` rows) | At `100k` rows: `1.183 ms` vs `6.774 ms` (5 ms), `1.134 ms` vs `22.212 ms` (20 ms), `1.081 ms` vs `52.565 ms` (50 ms) | **PASS** |
| **C3 — Fewer wrongly hidden rows than `B3`** | `NEW` wrongly hides fewer permitted results than expiry-only (`B3`) at same `T = 5.0 s` | Dev: `NEW` `9.75%` vs `B3` `6.98%`; Holdout: `NEW` `10.28%` vs `B3` `7.46%` | **FAIL** *(explained honestly: `B3` keeps refreshing stale labels and leaks for `83.0–85.0 s`)* |

---

## 2. Simulation Results — Holdout Seeds `101–130` (Run Once, `T = 5.0 s`, `MAX_DRIFT = 0.5 s`)

| Arm | Forbidden Shown | Max Leak (s) | Wrongly Hidden (Rate) | Source Calls |
|---|---:|---:|---:|---:|
| **`B0`** (periodic sync, 30 s) | 43,214 | 59.50 | 0 (0.00%) | 0 |
| **`B1`** (push, no check) | 29,753 | 114.25 | 0 (0.00%) | 0 |
| **`B2`** (live check every search) | **0** | **0.00** | 29,231 (11.27%) | 577,200 |
| **`B3`** (expiry only, `T = 5 s`) | 28,970 | 83.00 | 19,351 (7.46%) | 0 |
| **`NEW`** ("prove fresh, or hide") | **1,177** | **4.50** | 26,643 (10.28%) | **0** |

---

## 3. Two-PostgreSQL-Database Latency & Recall (PG 16.16, run `51360676201`)

Both `pg_source` and `pg_index` ran PostgreSQL 16.16 (`recall@10 = 1.0` across all conditions):

| Rows | Delay | `B2` p50 / p95 (ms) | `B2` Source Calls/Search | `NEW` p50 / p95 (ms) | `NEW` Source Calls/Search |
|---:|---:|---:|---:|---:|---:|
| **1,000** | 0 ms | 0.473 / 0.773 | 1.0 | 0.194 / 0.342 | 0.0 |
| **1,000** | 5 ms | 5.705 / 6.009 | 1.0 | 0.218 / 0.386 | 0.0 |
| **1,000** | 20 ms | 21.268 / 21.492 | 1.0 | 0.199 / 0.367 | 0.0 |
| **1,000** | 50 ms | 51.271 / 51.508 | 1.0 | 0.200 / 0.343 | 0.0 |
| **10,000** | 0 ms | 0.723 / 1.031 | 1.0 | 0.321 / 0.548 | 0.0 |
| **10,000** | 5 ms | 6.177 / 6.536 | 1.0 | 0.318 / 0.494 | 0.0 |
| **10,000** | 20 ms | 21.547 / 21.813 | 1.0 | 0.319 / 0.552 | 0.0 |
| **10,000** | 50 ms | 51.614 / 52.004 | 1.0 | 0.347 / 0.517 | 0.0 |
| **100,000** | 0 ms | 1.013 / 1.693 | 1.0 | 0.558 / 1.199 | 0.0 |
| **100,000** | 5 ms | 6.387 / 6.774 | 1.0 | 0.572 / 1.183 | 0.0 |
| **100,000** | 20 ms | 21.882 / 22.212 | 1.0 | 0.577 / 1.134 | 0.0 |
| **100,000** | 50 ms | 51.969 / 52.565 | 1.0 | 0.568 / 1.081 | 0.0 |

Core one-DB regression check on `research/fresh-labels`: **`7 passed in 21.11s`**.

---

## 4. Ablation (`dev` seeds `1–20`, `T = 5.0 s`)

| Config | Forbidden | Max Leak (s) | Wrongly Hidden (Rate) |
|---|---:|---:|---:|
| `no_seq` | 10,540 | 74.50 | 14,043 (8.21%) |
| `no_hide_first` | 1,338 | 28.50 | 17,499 (10.23%) |
| `no_heartbeat` | 0 | 0.00 | 158,713 (92.82%) |
| `no_expiry` | 2,411 | 16.00 | 4,553 (2.66%) |
| **`FULL_NEW`** | **733** | **4.50** | **16,677 (9.75%)** |

## 5. Leak-Time vs. Wrongly-Hidden Trade-Off (`T = 1, 5, 15, 60 s`, `dev` seeds `1–20`)

| `T` (s) | `NEW` Max Leak (s) | `NEW` Wrongly Hidden | `B3` Max Leak (s) | `B3` Wrongly Hidden |
|---:|---:|---:|---:|---:|
| **1.0** | 0.75 | 38.28% | 44.00 | 16.83% |
| **5.0** | 4.50 | 9.75% | 85.00 | 6.98% |
| **15.0** | 14.50 | 3.26% | 112.75 | 0.50% |
| **60.0** | 16.00 | 2.66% | 112.75 | 0.00% |

---

## 6. When a Company Should Use `B2` Instead of `NEW`

Use **`B2` (live check on every search)** when zero leak window is legally required regardless of latency, when network round-trip time to the permission source is very low (<2 ms), or when search volume is low enough that the permission source can handle 1 RPC per search without contention. Use **`NEW`** when search latency/source load must stay decoupled from network delay and a short, bounded staleness window `T` is acceptable.

## 7. Design Bound vs. Measured Behaviour, and Limits

- **By design:** If no valid heartbeat arrives within `T`, `NEW` stops showing protected rows, bounding the leak window to `T` plus clock skew.
- **Measured:** In the holdout simulation (`T = 5.0 s`, `MAX_DRIFT = 0.5 s`), `NEW`'s longest observed leak was **`4.5 s`**.
- **Limits:** Answers already shown cannot be taken back; the permission source must record every change with the next sequence number; data is synthetic; faults and network delays are simulated (no real companies tested); `C3` failed against `B3` because `B3` continues serving stale labels after dropped messages.

## 8. Connection to the One-Database Fix

The one-database fix (`research/hill-climb`) keeps stored `sensitive_columns` labels accurate inside one PostgreSQL instance using normalization, propagation triggers, a shared/exclusive governance lock, and isolation checks. `research/fresh-labels` extends that exact label model across a **split** architecture—separate permission source and vector search index—where PostgreSQL locks cannot span both databases and freshness must instead be proved over unreliable messages using sequence numbers, hide-first updates, heartbeats, and leases.

## 9. Ten Viva Questions & Honest Answers

1. **Why not just run `B2` live checks everywhere?** It adds one permission-source round trip per search (`52.6 ms` p95 at 50 ms RTT vs. `1.1 ms` for `NEW`) and `577,200` extra calls in the holdout run.
2. **Why did `C3` fail against `B3`?** Because `B3` refreshes timestamps on heartbeats without checking sequence gaps, so lost revocations stay visible for `83 s` while `NEW` hides unproved rows until catchup completes.
3. **What happens if a message is completely lost?** The next heartbeat carries a higher `hb_seq` than `applied_seq`, exposing the gap and hiding protected rows until catchup restores contiguous state.
4. **What happens if a delayed old heartbeat arrives late?** Attack `FA5` caught that bug in v1; we now gate heartbeat updates by `hb_src_time` so old heartbeats cannot extend a lease.
5. **What happens after an index crash and restart?** `on_restart()` sets `global_stale = True`, hiding rows until a matching heartbeat (`FA1`) or catchup proves the index is current.
6. **What if a multi-source summary combines one permitted deal and one revoked deal?** `can_show()` checks every source in `sources`; if any source is revoked, hidden, or unproved, the summary is hidden.
7. **Does `NEW` eliminate leaks completely?** No — it bounds them to `T + MAX_DRIFT` (`4.5 s` measured at `T = 5 s`) and cuts forbidden reads from `43,214` (`B0`) to `1,177`.
8. **Is any part of this work from real enterprise data?** No — all datasets, faults, and network delays are synthetic.
9. **What if the permission source itself omits a change from the log?** Then `NEW` cannot detect it; complete logging at the source is an explicit trust assumption.
10. **Does the one-DB fix still pass?** Yes — `test_step0_baseline.py` passed `7/7` in run `51360676201`.

## 10. AI-Assistance Note

The prior-art summary, frozen criteria, simulator (`sim_fresh.py`), two-DB benchmark (`bench_two_db.py`), `FreshIndex` protocol (`fresh_labels/protocol.py`), attack tests (`test_fresh_attacks.py`), workflow (`fresh_two_db.yml`), and this report were drafted and executed with AI assistance. All reported numbers come directly from real local runs and GitHub Actions artifacts (`51360676201`).
