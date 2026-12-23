# Lessons Learned (`research/fresh-labels`)

1. **Matching heartbeat after restart (`FA1`):** Failing closed on restart requires an explicit recovery path when `hb_seq == applied_seq` proves zero changes were missed; otherwise the index stays dark indefinitely.
2. **Out-of-order revocation deltas (`FA2`):** Buffering a revocation in `pending` behind a missing earlier sequence number without immediately adding it to `hidden_sources` leaks the revoked deal until catchup finishes.
3. **Delayed/reordered heartbeats (`FA5`):** Updating lease expiry timestamps solely from arrival time lets old delayed heartbeats extend a stale lease past `T`; heartbeats must be monotonically gated by `hb_src_time`.
4. **Honest trade-off against `B3` (C3):** Expiry-only (`B3`) appears to hide fewer permitted rows than `NEW` (`7.12%` vs. `9.76%` on dev seeds at `T = 5 s`) only because `B3` keeps refreshing stale labels and leaks for `85.0 s`. `NEW` pays higher false hiding to enforce the `T + MAX_DRIFT` bound under lost messages.
