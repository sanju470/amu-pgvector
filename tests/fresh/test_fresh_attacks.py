"""Adversarial attack tests against fresh_labels.protocol.FreshIndex."""
from fresh_labels.protocol import FreshIndex


def test_FA1_heartbeat_matching_seq_clears_restart_stale():
    idx = FreshIndex(["deal_0"], lease_t=5.0, max_drift=0.5)
    idx.on_restart()
    assert not idx.can_show(("deal_0",), 1.0)
    idx.on_heartbeat(hb_seq=0, hb_src_time=1.0, idx_now=1.0)
    assert idx.can_show(("deal_0",), 1.1), "FA1: index stayed dark after matching heartbeat proved seq=0"


def test_FA2_out_of_order_delta_hides_and_does_not_skip():
    idx = FreshIndex(["deal_0", "deal_1"], lease_t=5.0, max_drift=0.5)
    idx.on_delta(seq=2, deal="deal_1", val=False, idx_now=1.0)
    assert idx.applied_seq == 0
    assert not idx.can_show(("deal_1",), 1.1), "FA2: out-of-order revocation deal_1 was still shown"


def test_FA3_clock_drift_lease_expiry():
    idx = FreshIndex(["deal_0"], lease_t=5.0, max_drift=0.5)
    idx.on_heartbeat(hb_seq=0, hb_src_time=0.0, idx_now=0.5)
    # True time = 5.6 -> expired
    assert not idx.can_show(("deal_0",), 5.6)


def test_FA4_multi_source_hide_first():
    idx = FreshIndex(["deal_0", "deal_1"], lease_t=5.0, max_drift=0.5)
    assert idx.can_show(("deal_0", "deal_1"), 1.0)
    idx.on_hide(seq=1, deal="deal_1")
    assert idx.can_show(("deal_0",), 1.1)
    assert not idx.can_show(("deal_0", "deal_1"), 1.1)


def test_FA5_delayed_old_heartbeat_must_not_extend_lease():
    idx = FreshIndex(["deal_0"], lease_t=5.0, max_drift=0.5)
    idx.on_heartbeat(hb_seq=0, hb_src_time=2.0, idx_now=2.0)
    # Old heartbeat from src_time=0.5 arrives late at idx_now=6.0
    idx.on_heartbeat(hb_seq=0, hb_src_time=0.5, idx_now=6.0)
    # True elapsed since last valid source heartbeat (2.0) is > 5.0 at idx_now=7.1
    assert not idx.can_show(("deal_0",), 7.1), "FA5: stale delayed heartbeat extended lease past T"
