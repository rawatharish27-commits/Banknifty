"""Offline tests for tick-level CVD.  Run: python test_tick_cvd.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from tick_cvd import TickCVD, merge_cvd
from detector import Detector


def ms(ist: datetime) -> int:
    return int((ist - timedelta(hours=5, minutes=30)).replace(tzinfo=timezone.utc).timestamp() * 1000)


def msg(ist, price, vol, bid=None, ask=None):
    m = {"last_traded_price": int(round(price * 100)), "volume_trade_for_the_day": vol, "exchange_timestamp": ms(ist)}
    if bid is not None:
        m["best_5_buy_data"] = [{"flag": 1, "quantity": 50, "price": int(round(bid * 100)), "no of orders": 3},
                                {"flag": 1, "quantity": 20, "price": int(round((bid - 0.05) * 100)), "no of orders": 1}]
        m["best_5_sell_data"] = [{"flag": 0, "quantity": 50, "price": int(round(ask * 100)), "no of orders": 2},
                                 {"flag": 0, "quantity": 20, "price": int(round((ask + 0.05) * 100)), "no of orders": 1}]
    return m


T0 = datetime(2026, 12, 11, 10, 5, 0)


def test_quote_and_tick_rule():
    t = TickCVD(min_ticks=1)
    t.on_tick(msg(T0 + timedelta(seconds=1), 64000.0, 1000, 63999.5, 64000.5))      # init (no delta)
    t.on_tick(msg(T0 + timedelta(seconds=2), 64000.5, 1100, 63999.5, 64000.5))      # at ask  -> +100
    t.on_tick(msg(T0 + timedelta(seconds=3), 63999.5, 1150, 63999.5, 64000.5))      # at bid  -> -50
    t.on_tick(msg(T0 + timedelta(seconds=4), 64000.2, 1170, 63999.5, 64000.5))      # above mid(64000.0) -> +20
    t.on_tick(msg(T0 + timedelta(seconds=5), 64000.2, 1200))                        # no quotes, unchanged -> keep side(+) -> +30
    t.on_tick(msg(T0 + timedelta(seconds=6), 64000.0, 1210))                        # no quotes, down-tick -> -10
    rec = t.bars[pd.Timestamp("2026-12-11 10:05")]
    assert rec["d"] == 100 - 50 + 20 + 30 - 10, rec
    assert rec["n"] == 5


def test_ignores_out_of_session_and_bad_msgs():
    t = TickCVD()
    assert not t.on_tick({"foo": 1})
    assert not t.on_tick(msg(datetime(2026, 12, 11, 9, 0, 0), 64000, 10))
    assert not t.on_tick(msg(datetime(2026, 12, 11, 15, 31, 0), 64000, 10))


def test_new_day_volume_reset():
    t = TickCVD(min_ticks=1)
    t.on_tick(msg(T0, 64000, 500000, 63999.5, 64000.5))
    t.on_tick(msg(T0 + timedelta(seconds=1), 64000.5, 500100, 63999.5, 64000.5))
    t.on_tick(msg(T0 + timedelta(days=1), 64100, 50, 64099.5, 64100.5))             # volume reset: must not create a huge negative delta
    assert t.prev_vol == 50
    assert all(abs(r["d"]) <= 100 for r in t.bars.values())


def feed_bar(t, bar_open, n=40, start_sec=1, vol0=10000, side=+1):
    v = vol0
    for k in range(n):
        v += 10
        px = 64000.5 if side > 0 else 63999.5
        t.on_tick(msg(bar_open + timedelta(seconds=start_sec + k * 5), px, v, 63999.5, 64000.5))
    return v


def test_coverage_rules_and_merge():
    t = TickCVD()
    b1, b2, b3 = pd.Timestamp("2026-12-11 10:05"), pd.Timestamp("2026-12-11 10:10"), pd.Timestamp("2026-12-11 10:15")
    t.on_tick(msg(b1.to_pydatetime(), 64000, 10000, 63999.5, 64000.5))              # init
    feed_bar(t, b1.to_pydatetime(), vol0=10000, side=+1)                            # fully observed, buying
    # bar b2: collector "starts" late (first tick 200 s in) -> must NOT count as covered
    feed_bar(t, b2.to_pydatetime(), n=20, start_sec=200, vol0=10400, side=-1)
    idx = pd.DatetimeIndex([b1, b2, b3])
    real = t.delta_for(idx)
    assert real.iloc[0] > 0 and np.isnan(real.iloc[1]) and np.isnan(real.iloc[2])

    df = pd.DataFrame({"open": [64000.0] * 3, "high": [64010.0] * 3, "low": [63990.0] * 3,
                       "close": [64005.0, 63995.0, 64000.0], "volume": [400.0, 300.0, 200.0]}, index=idx)
    out, cov = merge_cvd(df, t)
    assert abs(cov - 1 / 3) < 1e-9
    assert out["cvd"].notna().all() and out["cvd"].iloc[0] == real.iloc[0]          # covered bar uses tick delta
    assert out["cvd"].iloc[1] != out["cvd"].iloc[0]                                 # uncovered bar adds proxy delta


def test_persistence_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "ticks.json")
        t = TickCVD(persist=p)
        t.on_tick(msg(T0, 64000, 1000, 63999.5, 64000.5))
        for k in range(1, 40):
            t.on_tick(msg(T0 + timedelta(seconds=k * 5), 64000.5, 1000 + k * 10, 63999.5, 64000.5))
        t.flush()
        t2 = TickCVD(persist=p)
        assert t2.bars.keys() == t.bars.keys()
        assert t2.bars[pd.Timestamp("2026-12-11 10:05")]["d"] == t.bars[pd.Timestamp("2026-12-11 10:05")]["d"]


def test_orderflow_feed_and_detector():
    from angel_orderflow import AngelOrderFlowFeed
    from test_angel_feed import FakeClient, MASTER, rows_for
    f = AngelOrderFlowFeed(client=FakeClient(rows_for(n=60)), scrip_master=MASTER, persist=None, autostart=False,
                           now_fn=lambda: datetime(2026, 12, 11, 15, 0))
    df = f.get_candles()
    assert "cvd" in df.columns and df["cvd"].notna().all() and f.coverage == 0.0     # no ticks yet -> pure proxy, still valid
    Detector().process(df)                                                           # detector consumes the cvd column


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok ", name)
    print("TICK CVD TESTS PASSED")
