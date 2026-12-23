"""Frozen deterministic logical-clock simulator for 'prove fresh, or hide'.

Synthetic bank-deal scenario:
  - 20 confidential deals/documents (`doc_0`..`doc_19`), plus 10 multi-source
    derived summaries (`sum_0`..`sum_9`), each derived from 2 documents.
  - A bank employee (`emp`) initially has access to all deals, then loses
    access to random deals during the 120 s simulation window.
  - Faults injected per seed: delayed, lost, duplicated, and reordered
    messages; a network partition; an index crash/restart; clock drift up to
    MAX_DRIFT; and revocations occurring mid-search.

Development seeds: 1..20
Holdout seeds:     101..130 (run ONCE in Phase 5)
"""
from __future__ import annotations

import argparse
import heapq
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_DRIFT = 0.5          # seconds: maximum source-vs-index clock skew
SIM_DURATION = 120.0     # logical seconds
SYNC_INTERVAL = 30.0     # B0 periodic sync interval (s)
HEARTBEAT_EVERY = 1.0    # NEW heartbeat interval (s)
SEARCH_STEP = 0.25       # logical time between probe searches (s)
NUM_DOCS = 20
NUM_SUMS = 10


@dataclass(frozen=True)
class Item:
    item_id: str
    sources: tuple[str, ...]  # 1 source for files, 2 sources for derived summaries


def build_catalog(rng: random.Random) -> list[Item]:
    items = [Item(f"doc_{i}", (f"deal_{i}",)) for i in range(NUM_DOCS)]
    for j in range(NUM_SUMS):
        s1, s2 = rng.sample([f"deal_{i}" for i in range(NUM_DOCS)], 2)
        items.append(Item(f"sum_{j}", (s1, s2)))
    return items


@dataclass
class FaultSchedule:
    revokes: list[tuple[float, str]]        # (time, deal_id)
    cuts: list[tuple[float, float]]         # (start, end)
    crashes: list[float]                    # restart timestamps
    clock_drift: float                      # index_clock = true_time + drift


def make_schedule(seed: int) -> FaultSchedule:
    rng = random.Random(seed)
    revokes = sorted((rng.uniform(5.0, 95.0), f"deal_{rng.randrange(NUM_DOCS)}") for _ in range(12))
    c_start = rng.uniform(25.0, 55.0)
    cuts = [(c_start, c_start + rng.uniform(8.0, 18.0))]
    crashes = [rng.uniform(60.0, 90.0)]
    drift = rng.uniform(-MAX_DRIFT, MAX_DRIFT)
    return FaultSchedule(revokes, cuts, crashes, drift)


def in_cut(t: float, cuts: list[tuple[float, float]]) -> bool:
    return any(s <= t < e for s, e in cuts)


@dataclass
class SourceState:
    allowed: dict[str, bool] = field(default_factory=lambda: {f"deal_{i}": True for i in range(NUM_DOCS)})
    seq: int = 0
    log: list[tuple[int, str, bool]] = field(default_factory=list)

    def revoke(self, deal: str) -> int:
        if not self.allowed[deal]:
            return self.seq
        self.allowed[deal] = False
        self.seq += 1
        self.log.append((self.seq, deal, False))
        return self.seq

    def is_allowed(self, item: Item) -> bool:
        return all(self.allowed[s] for s in item.sources)


def simulate_arm(
    arm: str,
    seed: int,
    lease_t: float,
    *,
    ablation: dict[str, bool] | None = None,
    new_protocol_cls: Any = None,
) -> dict[str, Any]:
    rng = random.Random(seed * 997 + hash(arm) % 1000)
    catalog = build_catalog(random.Random(seed))
    sched = make_schedule(seed)
    src = SourceState()

    # Priority queue of (deliver_time, kind, payload)
    q: list[tuple[float, int, str, Any]] = []
    ev_id = 0

    def push(t: float, kind: str, payload: Any) -> None:
        nonlocal ev_id
        ev_id += 1
        heapq.heappush(q, (t, ev_id, kind, payload))

    def deliver_msg(t_send: float, kind: str, payload: Any) -> None:
        if in_cut(t_send, sched.cuts):
            return  # dropped by network cut
        if rng.random() < 0.10:
            return  # lost message
        delay = rng.uniform(0.05, 0.8)
        if rng.random() < 0.15:
            delay += rng.uniform(1.0, 3.0)  # delayed / reordered
        t_arr = t_send + delay
        if in_cut(t_arr, sched.cuts):
            return
        push(t_arr, kind, payload)
        if rng.random() < 0.10:
            push(t_arr + rng.uniform(0.05, 0.5), kind, payload)  # duplicate

    # Schedule source revocations, periodic sync, heartbeats, crashes, and probes
    for rt, deal in sched.revokes:
        push(rt, "REVOKE", deal)
    for ct in sched.crashes:
        push(ct, "CRASH", None)
    if arm == "B0":
        t = SYNC_INTERVAL
        while t <= SIM_DURATION:
            push(t, "B0_SYNC", None)
            t += SYNC_INTERVAL
    if arm in ("NEW", "B3"):
        t = 0.0
        while t <= SIM_DURATION:
            push(t, "HB", None)
            t += HEARTBEAT_EVERY
    t = 0.0
    while t <= SIM_DURATION:
        push(t, "PROBE", None)
        t += SEARCH_STEP

    # Arm state
    index_allowed = {f"deal_{i}": True for i in range(NUM_DOCS)}
    label_time = {f"deal_{i}": 0.0 for i in range(NUM_DOCS)}
    new_proto = None
    if arm == "NEW":
        if new_protocol_cls is None:
            from fresh_labels.protocol import FreshIndex
            new_protocol_cls = FreshIndex
        opts = ablation or {}
        new_proto = new_protocol_cls(
            sources=[f"deal_{i}" for i in range(NUM_DOCS)],
            lease_t=lease_t,
            max_drift=MAX_DRIFT,
            use_seq=opts.get("use_seq", True),
            use_hide_first=opts.get("use_hide_first", True),
            use_heartbeat=opts.get("use_heartbeat", True),
            use_expiry=opts.get("use_expiry", True),
        )

    forbidden_shown = 0
    wrongly_hidden = 0
    permitted_total = 0
    forbidden_total = 0
    leak_start: dict[str, float] = {}
    max_leak = 0.0
    source_calls = 0

    while q:
        now, _, kind, payload = heapq.heappop(q)
        if now > SIM_DURATION:
            break
        idx_now = now + sched.clock_drift

        if kind == "REVOKE":
            seq = src.revoke(payload)
            if seq > 0:
                if arm == "B1":
                    deliver_msg(now, "DELTA", (seq, payload, False))
                elif arm == "B3":
                    deliver_msg(now, "DELTA", (seq, payload, False))
                elif arm == "NEW":
                    deliver_msg(now, "DELTA", (seq, payload, False))
                    if new_proto.use_hide_first:
                        # Hide-first signal sent immediately ahead of background relabel
                        deliver_msg(now, "HIDE", (seq, payload))
        elif kind == "B0_SYNC":
            if not in_cut(now, sched.cuts):
                for d, val in src.allowed.items():
                    index_allowed[d] = val
                    label_time[d] = idx_now
        elif kind == "HB":
            if arm == "NEW":
                deliver_msg(now, "HB_MSG", (src.seq, now))
            elif arm == "B3":
                # B3 only refreshes expiry timestamps without gap detection
                if not in_cut(now, sched.cuts) and rng.random() >= 0.10:
                    for d in label_time:
                        if index_allowed[d]:
                            label_time[d] = idx_now
        elif kind == "HB_MSG" and arm == "NEW":
            hb_seq, hb_src_time = payload
            new_proto.on_heartbeat(hb_seq, hb_src_time, idx_now)
            # If gap detected, index pulls missing entries from source (if reachable)
            if new_proto.needs_catchup(hb_seq) and not in_cut(now, sched.cuts):
                missing = [e for e in src.log if e[0] > new_proto.applied_seq]
                if missing:
                    deliver_msg(now, "CATCHUP", (src.seq, missing))
        elif kind == "HIDE" and arm == "NEW":
            seq, deal = payload
            new_proto.on_hide(seq, deal)
        elif kind == "DELTA":
            seq, deal, val = payload
            if arm == "B1":
                index_allowed[deal] = val
            elif arm == "B3":
                index_allowed[deal] = val
                label_time[deal] = idx_now
            elif arm == "NEW":
                new_proto.on_delta(seq, deal, val, idx_now)
        elif kind == "CATCHUP" and arm == "NEW":
            up_to_seq, entries = payload
            new_proto.on_catchup(up_to_seq, entries, idx_now)
        elif kind == "CRASH":
            # On crash/restart, in-memory state may lag until next sync/heartbeat
            if arm == "NEW":
                new_proto.on_restart()
            elif arm in ("B0", "B1", "B3"):
                # Naive index keeps stale persisted snapshot on restart
                pass
        elif kind == "PROBE":
            for item in catalog:
                truth = src.is_allowed(item)
                if arm == "B2":
                    source_calls += len(item.sources)
                    shown = False if in_cut(now, sched.cuts) else truth
                elif arm == "B0":
                    shown = all(index_allowed[s] for s in item.sources)
                elif arm == "B1":
                    shown = all(index_allowed[s] for s in item.sources)
                elif arm == "B3":
                    shown = all(
                        index_allowed[s] and (idx_now - label_time[s]) <= lease_t
                        for s in item.sources
                    )
                elif arm == "NEW":
                    shown = new_proto.can_show(item.sources, idx_now)
                else:
                    raise ValueError(arm)

                if truth:
                    permitted_total += 1
                    if not shown:
                        wrongly_hidden += 1
                    leak_start.pop(item.item_id, None)
                else:
                    forbidden_total += 1
                    if shown:
                        forbidden_shown += 1
                        leak_start.setdefault(item.item_id, now)
                        max_leak = max(max_leak, now - leak_start[item.item_id])
                    else:
                        leak_start.pop(item.item_id, None)

    return {
        "arm": arm,
        "seed": seed,
        "lease_t": lease_t,
        "forbidden_shown": forbidden_shown,
        "forbidden_total": forbidden_total,
        "max_leak_s": round(max_leak, 3),
        "wrongly_hidden": wrongly_hidden,
        "permitted_total": permitted_total,
        "wrongly_hidden_rate": round(wrongly_hidden / max(1, permitted_total), 4),
        "source_calls": source_calls,
    }


def aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "runs": len(runs),
        "forbidden_shown_total": sum(r["forbidden_shown"] for r in runs),
        "max_leak_s": max(r["max_leak_s"] for r in runs),
        "wrongly_hidden_total": sum(r["wrongly_hidden"] for r in runs),
        "permitted_total": sum(r["permitted_total"] for r in runs),
        "wrongly_hidden_rate": round(
            sum(r["wrongly_hidden"] for r in runs) / max(1, sum(r["permitted_total"] for r in runs)), 4
        ),
        "source_calls_total": sum(r["source_calls"] for r in runs),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", choices=["dev", "holdout"], default="dev")
    ap.add_argument("--lease-t", type=float, default=5.0)
    ap.add_argument("--arms", nargs="+", default=["B0", "B1", "B2", "B3", "NEW"])
    ap.add_argument("--out", default="results/fresh_sim.json")
    args = ap.parse_args()
    seeds = list(range(1, 21)) if args.seeds == "dev" else list(range(101, 131))
    summary = {"seeds": args.seeds, "lease_t": args.lease_t, "max_drift": MAX_DRIFT, "arms": {}}
    for arm in args.arms:
        runs = [simulate_arm(arm, s, args.lease_t) for s in seeds]
        summary["arms"][arm] = aggregate(runs)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
