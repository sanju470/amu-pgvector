# Frozen Evaluation Criteria (`research/fresh-labels`)

- **Frozen date:** `2026-12-23` (committed **before** implementing `NEW`.)
- **Rule:** After this commit, do **not** change these criteria, the simulator fault model, or the holdout seeds to help `NEW` win.

## Arms Compared

- **`B0` — Periodic sync:** Source changes are copied to the index every `SYNC_INTERVAL` seconds (`30 s` default). No freshness check.
- **`B1` — Change-by-change sync, no freshness check:** Changes are pushed immediately, but messages can be delayed, duplicated, reordered, or lost with no heartbeat/gap/lease check.
- **`B2` — Live permission check on every search (strongest rival):** Index checks the permission source synchronously for every candidate row/document on every search.
- **`B3` — Expiry only:** Every index label expires `T` seconds after it was last written/synced; no change log, no hide-first invalidation, no heartbeat.
- **`NEW` — "Prove fresh, or hide":**
  1. Monotonic change-log sequence number stored in the same transaction as each permission/lineage change.
  2. Hide affected rows first, then relabel in the background.
  3. Periodic heartbeat carrying the newest change number; any missed sequence number hides rows that cannot be proved current.
  4. Lease expiry: if no valid heartbeat arrives for `T` seconds (adjusted for clock drift bound), protected rows are hidden.
  5. Multi-source derived answers obey the same rule for **every** source (fail closed if any source is unproved or expired).

## Hard Pass / Fail Criteria

1. **C1 — Bounded leak window:** Under all fault scenarios (delayed, lost, duplicated, reordered messages; network cuts; crashes/restarts; clock drift up to `MAX_DRIFT`; changes during a search), forbidden results shown by `NEW` **never** stay visible longer than **`T + MAX_DRIFT`** (in logical-clock simulation).
2. **C2 — Faster than live check (`B2`) over a network:** In the real two-PostgreSQL-database benchmark (`1k`, `10k`, `100k` rows), `NEW` has **lower p95 search latency than `B2`** when a **5 ms, 20 ms, or 50 ms** network delay to the source is simulated (also report `0 ms`).
3. **C3 — Less false hiding than expiry-only (`B3`):** At the same lease `T`, `NEW` wrongly hides **fewer** permitted results than `B3` across the development and holdout suites.

## Seeds

- **Development seeds:** `1–20` (used during Phase 4 self-improvement loop).
- **Holdout seeds:** `101–130` (reserved strictly for **Phase 5**, run once).

## Metrics Recorded

- Forbidden results shown (count)
- Longest leak duration (seconds, logical clock)
- Permitted results wrongly hidden (count / rate)
- Search latency p50 and p95 (ms) at `1k`, `10k`, `100k` rows and `0 / 5 / 20 / 50 ms` simulated network delay
- `recall@10` on permitted rows
- Calls to the permission source per search
