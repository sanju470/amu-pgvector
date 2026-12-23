"""Minimal FreshIndex implementing 'prove fresh, or hide'."""
from __future__ import annotations

from collections.abc import Iterable


class FreshIndex:
    def __init__(
        self,
        sources: Iterable[str],
        lease_t: float,
        max_drift: float = 0.5,
        *,
        use_seq: bool = True,
        use_hide_first: bool = True,
        use_heartbeat: bool = True,
        use_expiry: bool = True,
    ) -> None:
        self.allowed: dict[str, bool] = {s: True for s in sources}
        self.lease_t = float(lease_t)
        self.max_drift = float(max_drift)
        self.use_seq = use_seq
        self.use_hide_first = use_hide_first
        self.use_heartbeat = use_heartbeat
        self.use_expiry = use_expiry

        self.applied_seq: int = 0
        self.latest_seen_seq: int = 0
        self.pending: dict[int, tuple[str, bool]] = {}
        self.hidden_sources: set[str] = set()
        self.last_hb_idx_time: float = 0.0
        self.last_hb_src_time: float = 0.0
        self.global_stale: bool = False

    def _drain_contiguous(self) -> None:
        while (self.applied_seq + 1) in self.pending:
            next_seq = self.applied_seq + 1
            deal, val = self.pending.pop(next_seq)
            self.allowed[deal] = val
            self.applied_seq = next_seq
            if not val:
                self.hidden_sources.discard(deal)
        if self.applied_seq >= self.latest_seen_seq:
            self.global_stale = False

    def on_hide(self, seq: int, deal: str) -> None:
        if not self.use_hide_first:
            return
        if seq > self.applied_seq:
            self.hidden_sources.add(deal)

    def on_delta(self, seq: int, deal: str, val: bool, idx_now: float) -> None:
        if not self.use_seq:
            self.allowed[deal] = val
            if not val:
                self.hidden_sources.discard(deal)
            return
        if seq <= self.applied_seq:
            return  # duplicate / already applied
        self.pending[seq] = (deal, val)
        if not val and self.use_hide_first:
            self.hidden_sources.add(deal)  # FA2: hide out-of-order revocation immediately
        if seq > self.latest_seen_seq:
            self.latest_seen_seq = seq
        self._drain_contiguous()

    def on_heartbeat(self, hb_seq: int, hb_src_time: float, idx_now: float) -> None:
        if not self.use_heartbeat:
            return
        # FA5: ignore delayed/reordered heartbeats older than the newest seen source timestamp
        if hb_src_time < self.last_hb_src_time:
            return
        if hb_src_time > self.last_hb_src_time:
            self.last_hb_src_time = hb_src_time
            if idx_now > self.last_hb_idx_time:
                self.last_hb_idx_time = idx_now
        if self.use_seq and hb_seq > self.applied_seq:
            self.latest_seen_seq = max(self.latest_seen_seq, hb_seq)
            self.global_stale = True
        elif self.use_seq and hb_seq == self.applied_seq and self.applied_seq >= self.latest_seen_seq:
            # FA1: matching heartbeat proves applied_seq is current after restart
            self.global_stale = False
        elif not self.use_seq:
            self.global_stale = False

    def needs_catchup(self, hb_seq: int) -> bool:
        return self.use_seq and self.use_heartbeat and hb_seq > self.applied_seq

    def on_catchup(self, up_to_seq: int, entries: list[tuple[int, str, bool]], idx_now: float) -> None:
        if not self.use_seq:
            return
        for seq, deal, val in entries:
            if seq > self.applied_seq:
                self.pending[seq] = (deal, val)
        self.latest_seen_seq = max(self.latest_seen_seq, up_to_seq)
        self._drain_contiguous()
        if self.use_heartbeat and idx_now > self.last_hb_idx_time:
            self.last_hb_idx_time = idx_now

    def on_restart(self) -> None:
        # Fail closed on restart until a fresh heartbeat proves applied_seq is current
        if self.use_seq or self.use_heartbeat:
            self.global_stale = True

    def can_show(self, sources: tuple[str, ...], idx_now: float) -> bool:
        if self.global_stale and (self.use_seq or self.use_heartbeat):
            return False
        if self.use_expiry and (idx_now - self.last_hb_idx_time) > self.lease_t:
            return False
        for s in sources:
            if not self.allowed.get(s, False):
                return False
            if self.use_hide_first and s in self.hidden_sources:
                return False
        return True
