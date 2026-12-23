# Improvement Loop Log (`research/fresh-labels`)

| Round | Change | Attacks | Dev `NEW` `max_leak_s` | Dev `NEW` `forbidden` | Dev `NEW` `wrongly_hidden_rate` | Verdict |
|---|---|---|---:|---:|---:|---|
| **0 (v1)** | Initial `FreshIndex` (`6426b5e`) | `FA1` FAIL, `FA2` FAIL, `FA5` FAIL (2/5 pass) | 4.0 s | 718 | 17.81% (`30,447`) | Baseline |
| **1–3** | Fix `FA1` (clear `global_stale` on matching `hb_seq`), `FA2` (hide out-of-order revocation immediately), `FA5` (ignore stale `hb_src_time`) | **5/5 PASS** | **5.0 s** (`≤ 5.5 s` C1 ✓) | **666** | **9.76%** (`16,687` — down 45%!) | **Kept** |
| **Stop** | No remaining attack failures; 2 consecutive checks with no new defect | 5/5 PASS | 5.0 s | 666 | 9.76% | Loop stopped cleanly before Phase 5 holdout |
