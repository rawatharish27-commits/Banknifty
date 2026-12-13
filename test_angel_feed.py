"""Offline tests for AngelFeed using a fake SmartAPI client.  Run: python test_angel_feed.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime

import pandas as pd

from angel_feed import AngelFeed, pick_future
from detector import Detector

MASTER = [
    {"token": "1", "symbol": "NIFTY30DEC26FUT", "name": "NIFTY", "expiry": "30DEC2026", "instrumenttype": "FUTIDX", "exch_seg": "NFO"},
    {"token": "2", "symbol": "BANKNIFTY30DEC26FUT", "name": "BANKNIFTY", "expiry": "30DEC2026", "instrumenttype": "FUTIDX", "exch_seg": "NFO"},
    {"token": "3", "symbol": "BANKNIFTY27JAN27FUT", "name": "BANKNIFTY", "expiry": "27JAN2027", "instrumenttype": "FUTIDX", "exch_seg": "NFO"},
    {"token": "4", "symbol": "BANKNIFTY25NOV26FUT", "name": "BANKNIFTY", "expiry": "25NOV2026", "instrumenttype": "FUTIDX", "exch_seg": "NFO"},  # expired
    {"token": "5", "symbol": "BANKNIFTY30DEC26CE64000", "name": "BANKNIFTY", "expiry": "30DEC2026", "instrumenttype": "OPTIDX", "exch_seg": "NFO"},
]


class FakeClient:
    def __init__(self, rows, fail_first=0):
        self.rows, self.fail_first, self.calls, self.params = rows, fail_first, 0, None

    def getCandleData(self, params):
        self.calls += 1
        self.params = params
        if self.calls <= self.fail_first:
            return {"status": False, "message": "Invalid Token", "errorcode": "AG8001", "data": None}
        return {"status": True, "message": "SUCCESS", "data": self.rows}


def rows_for(start="2026-12-11 09:15", n=40):
    t = pd.Timestamp(start)
    out, px = [], 64000.0
    for k in range(n):
        o, c = px, px + (3 if k % 2 else -2)
        out.append([(t + pd.Timedelta(minutes=5 * k)).strftime("%Y-%m-%dT%H:%M:00+05:30"), o, max(o, c) + 2, min(o, c) - 2, c, 1500 + k])
        px = c
    return out


def test_pick_future():
    today = datetime(2026, 12, 12)
    assert pick_future(MASTER, "BANKNIFTY", today)["token"] == "2"                       # nearest unexpired FUT, not option/expired
    assert pick_future(MASTER, "BANKNIFTY", today, expiry="27JAN2027")["token"] == "3"
    assert pick_future(MASTER, "BANKNIFTY", datetime(2026, 12, 31))["token"] == "3"       # after Dec expiry -> rolls to Jan


def test_candles_clean_and_forming_dropped():
    rows = rows_for("2026-12-11 09:15", 40)                 # 09:15 .. 12:25 on 11 Dec
    now = datetime(2026, 12, 11, 12, 27)                    # 12:25 candle still forming (closes 12:30)
    fc = FakeClient(rows)
    feed = AngelFeed(client=fc, scrip_master=MASTER, now_fn=lambda: now)
    df = feed.get_candles(300)
    assert fc.params["symboltoken"] == "2" and fc.params["interval"] == "FIVE_MINUTE" and fc.params["exchange"] == "NFO"
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df.index.tz is None and df.index[0] == pd.Timestamp("2026-12-11 09:15")      # IST, naive, bar-open stamp
    assert df.index[-1] == pd.Timestamp("2026-12-11 12:20"), df.index[-1]               # forming 12:25 bar dropped
    assert len(feed.get_candles(10)) == 10


def test_relogin_retry():
    fc = FakeClient(rows_for(n=10), fail_first=1)
    feed = AngelFeed(client=fc, scrip_master=MASTER, now_fn=lambda: datetime(2026, 12, 11, 15, 0))
    assert len(feed.get_candles()) > 0 and fc.calls == 2


def test_persistent_failure_raises():
    fc = FakeClient([], fail_first=99)
    feed = AngelFeed(client=fc, scrip_master=MASTER, now_fn=lambda: datetime(2026, 12, 11, 15, 0))
    try:
        feed.get_candles()
    except RuntimeError as e:
        assert "AG8001" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_feeds_detector():
    df = AngelFeed(client=FakeClient(rows_for(n=60)), scrip_master=MASTER,
                   now_fn=lambda: datetime(2026, 12, 11, 15, 0)).get_candles()
    Detector().process(df)          # must run end-to-end without error on feed output


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok ", name)
    print("ANGEL FEED TESTS PASSED")
