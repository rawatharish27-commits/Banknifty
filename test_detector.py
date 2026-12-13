"""Synthetic-data tests (no network, no broker needed).  Run:  python -I test_detector.py   (from this folder)"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pandas as pd

from config import Params
from detector import Detector

SCEN_START = 12          # bar index inside day 4 where the hand-made setup begins (10:15 IST)


def base_days(n_days=3, seed=7, step=6.0):
    rng = np.random.default_rng(seed)
    rows, ts = [], []
    px = 64000.0
    day0 = pd.Timestamp("2026-12-07 09:15")
    for d in range(n_days):
        t0 = day0 + pd.Timedelta(days=d)
        for b in range(75):
            o = px
            c = o + rng.normal(0, step)
            hi = max(o, c) + abs(rng.normal(0, step * 0.5))
            lo = min(o, c) - abs(rng.normal(0, step * 0.5))
            rows.append((o, hi, lo, c, 1000 + rng.integers(0, 300)))
            ts.append(t0 + pd.Timedelta(minutes=5 * b))
            px = c
    return rows, ts, px


def scenario(sweep=True):
    """Hand-built bullish setup (relative prices, anchored at ~64000)."""
    R = []
    def bar(o, h, l, c, v=1000):
        R.append((o, h, l, c, v))
    # 0-9: drift up to a swing high 64150
    p = 64000
    for k in range(10):
        o = p; c = p + 15; bar(o, c + 5 if k < 9 else 64150, o - 4, c); p = c
    # 10-19: decline to swing low 63960 (bearish candles)
    for k in range(10):
        o = p; c = p - 19 if k < 9 else 63975
        lo = c - 6 if k < 9 else 63960
        bar(o, o + 4, lo, c); p = c
    # 20-25: bounce, swing high 64025 at bar 25
    for k in range(6):
        o = p; c = p + 9
        bar(o, c + 3 if k < 5 else 64025, o - 2, c if k < 5 else 64020); p = c
    p = 64020
    # 26-30: lower highs / lows stay above 63960
    for k, (h_, l_, c_) in enumerate([(64022, 63996, 64000), (64002, 63986, 63990), (63992, 63976, 63980),
                                       (63982, 63968, 63975), (63972, 63963, 63970)]):
        bar(p, h_, l_, c_); p = c_
    # 31: SWEEP bar (bearish, takes 63960 low, closes back above) -> bull OB candidate
    if sweep:
        bar(63975, 63980, 63940, 63968, 1200)
    else:
        bar(63975, 63980, 63964, 63968, 1200)
    # 32: displacement + FVG + break of 64025 (big buy volume)
    bar(63993, 64070, 63993, 64065, 9000)
    # 33-34: continuation
    bar(64065, 64105, 64060, 64100, 3000)
    bar(64100, 64108, 64085, 64095, 1500)
    # 35-38: pullback into OB (retest)
    bar(64095, 64098, 64050, 64055, 1200)
    bar(64055, 64058, 64010, 64015, 1200)
    bar(64015, 64020, 63990, 63995, 1000)
    bar(63995, 64000, 63972, 63985, 1000)      # touches OB top (63980), closes above OB low (63940) -> ENTRY
    # 39-46: rally to TP
    for k in range(8):
        o = 63985 + k * 40
        bar(o, o + 52, o - 3, o + 45, 2500)
    return R


def build(sweep=True):
    rows, ts, last = base_days()
    # day 4: 12 bars noise then scenario
    rng = np.random.default_rng(11)
    t0 = pd.Timestamp("2026-12-10 09:15")
    px = last
    day4 = []
    for b in range(SCEN_START):
        o = px; c = o + rng.normal(0, 4)
        day4.append((o, max(o, c) + 2, min(o, c) - 2, c, 1000)); px = c
    sc = scenario(sweep)
    delta = px - sc[0][0]
    sc = [(o + delta, h + delta, l + delta, c + delta, v) for o, h, l, c, v in sc]
    day4 += sc
    for b, r in enumerate(day4):
        rows.append(r)
        ts.append(t0 + pd.Timedelta(minutes=5 * b))
    df = pd.DataFrame(rows, index=pd.DatetimeIndex(ts), columns=["open", "high", "low", "close", "volume"])
    return df, t0 + pd.Timedelta(minutes=5 * SCEN_START)


def entries(events):
    return [e for e in events if e.get("status") == "ENTRY"]


def test_detects_setup():
    df, s0 = build(sweep=True)
    det = Detector()
    ev = det.process(df)
    day4 = [e for e in ev if pd.Timestamp(e["ts"]) >= s0]
    print("\n--- events on scenario day ---")
    for e in day4:
        print(e["ts"], e.get("status") or e.get("type"), e.get("direction"), e.get("reason") or e.get("result"))
    assert entries(day4), "expected a LONG ENTRY on the sweep->CHoCH->OB-retest scenario"
    en = entries(day4)[0]
    assert en["direction"] == "LONG" and all(en["checklist"].values())
    assert en["stop_loss"] < en["entry_zone"][0] and en["tp2"] > en["tp1"] > en["entry_zone"][1] - 100
    return det, ev


def test_no_sweep_no_entry():
    """Only the sweep bar right before the break counts (sweep_win=3): remove it -> no setup; keep it -> setup."""
    tight = Params(sweep_win=3)
    df, s0 = build(sweep=False)
    ev = Detector(tight).process(df)
    assert not [e for e in entries(ev) if pd.Timestamp(e["ts"]) >= s0], "no sweep -> must not fire"
    df, s0 = build(sweep=True)
    ev = Detector(tight).process(df)
    assert [e for e in entries(ev) if pd.Timestamp(e["ts"]) >= s0], "with sweep -> must fire"


def test_incremental_equals_batch():
    """Live-style (one candle at a time) must equal one-shot backtest: proves no look-ahead."""
    df, _ = build(sweep=True)
    batch = Detector().process(df)
    det = Detector()
    inc = det.process(df.iloc[:225])
    for k in range(225, len(df)):
        inc += det.process(df.iloc[:k + 1])
    key = lambda L: [(e["ts"], e.get("status") or e.get("type"), e.get("stop_loss")) for e in L]
    assert key(batch) == key(inc), "incremental result differs from batch -> look-ahead or state bug"


def test_session_filter():
    df, s0 = build(sweep=True)
    p = Params(session_start=pd.Timestamp("2026-12-10 15:00").time(), session_end=pd.Timestamp("2026-12-10 15:05").time())
    ev = Detector(p).process(df)
    assert not [e for e in entries(ev) if pd.Timestamp(e["ts"]) >= s0]


if __name__ == "__main__":
    det, ev = test_detects_setup()
    print("\ntrades:", det.trades)
    test_no_sweep_no_entry(); print("ok  no-sweep -> no entry")
    test_incremental_equals_batch(); print("ok  incremental == batch (no look-ahead)")
    test_session_filter(); print("ok  session filter blocks entry")
    print("ALL TESTS PASSED")
