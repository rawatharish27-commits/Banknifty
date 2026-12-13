"""Tick-level CVD from Angel One SmartWebSocketV2 snap-quote messages (pure logic, no network).

Angel gives no trade-side flag, so each inter-snapshot volume chunk is classified:
  1. Quote rule  : last price >= best ask -> buy ; <= best bid -> sell ; else above/below mid
  2. Tick rule   : fallback - up-tick buy, down-tick sell, unchanged keeps previous side
Volume of a chunk = change in `volume_trade_for_the_day` (captures ALL trades between snapshots, not just the last one).

Per-5m-bar deltas are stored; bars not (fully) observed fall back to the candle-based proxy so the CVD series stays continuous.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, time as dtime, timedelta, timezone

import numpy as np
import pandas as pd

from indicators import volume_delta


def _ist_from_ms(v) -> datetime:
    v = float(v)
    sec = v / 1000.0 if v > 1e11 else v                      # ms or s epoch
    return datetime.fromtimestamp(sec, timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


class TickCVD:
    def __init__(self, persist: str | None = None, min_ticks: int = 30, max_first_gap_s: float = 20.0,
                 price_div: float = 100.0, keep_days: int = 10):
        self.persist, self.min_ticks, self.max_first_gap_s = persist, min_ticks, max_first_gap_s
        self.price_div, self.keep_days = price_div, keep_days      # NFO prices arrive in paise
        self.bars: dict[pd.Timestamp, dict] = {}
        self.prev_vol = self.prev_price = None
        self.prev_side = 0
        self._cur = None
        self.n_ticks = 0
        self.lock = threading.Lock()
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self):
        if self.persist and os.path.exists(self.persist):
            try:
                with open(self.persist) as f:
                    self.bars = {pd.Timestamp(k): v for k, v in json.load(f).items()}
            except Exception:
                self.bars = {}

    def flush(self):
        if not self.persist:
            return
        cut = (self._cur or pd.Timestamp.now()) - pd.Timedelta(days=self.keep_days)
        data = {str(k): v for k, v in self.bars.items() if k >= cut}
        tmp = self.persist + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.persist)

    # ------------------------------------------------------------ classification
    @staticmethod
    def best_quote(m: dict):
        def pick(key, fn):
            px = [x.get("price") for x in (m.get(key) or []) if isinstance(x, dict) and x.get("price")]
            return fn(px) if px else None
        return pick("best_5_buy_data", max), pick("best_5_sell_data", min)

    def _classify(self, price, bid, ask) -> int:
        if bid and ask and ask >= bid:
            if price >= ask:
                return 1
            if price <= bid:
                return -1
            mid = (bid + ask) / 2
            if price > mid:
                return 1
            if price < mid:
                return -1
        if self.prev_price is not None:
            if price > self.prev_price:
                return 1
            if price < self.prev_price:
                return -1
        return self.prev_side

    # ------------------------------------------------------------ ingest
    def on_tick(self, m: dict, now: datetime | None = None) -> bool:
        """Feed one websocket message (dict). Returns True if it was usable."""
        if "last_traded_price" not in m or "volume_trade_for_the_day" not in m:
            return False
        price = m["last_traded_price"] / self.price_div
        vol = float(m["volume_trade_for_the_day"])
        if m.get("exchange_timestamp"):
            ts = _ist_from_ms(m["exchange_timestamp"])
        else:
            ts = now or (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30))
        if not (dtime(9, 15) <= ts.time() < dtime(15, 30)):
            return False
        bid, ask = self.best_quote(m)
        bid = bid / self.price_div if bid else None
        ask = ask / self.price_div if ask else None
        with self.lock:
            self.n_ticks += 1
            if self.prev_vol is None or vol < self.prev_vol:        # first tick or new trading day
                self.prev_vol, self.prev_price = vol, price
                return True
            dv = vol - self.prev_vol
            side = self._classify(price, bid, ask)
            key = pd.Timestamp(ts).floor("5min")
            if self._cur is not None and key != self._cur:
                self._cur = key
                self.flush()
            self._cur = key
            rec = self.bars.get(key)
            if rec is None:
                rec = self.bars[key] = {"d": 0.0, "n": 0, "first": (pd.Timestamp(ts) - key).total_seconds()}
            rec["n"] += 1
            if dv > 0:
                rec["d"] += side * dv
            self.prev_vol, self.prev_price = vol, price
            if side:
                self.prev_side = side
        return True

    # ------------------------------------------------------------ output
    def covered(self, rec) -> bool:
        return bool(rec) and rec["n"] >= self.min_ticks and rec["first"] <= self.max_first_gap_s

    def delta_for(self, index: pd.DatetimeIndex) -> pd.Series:
        with self.lock:
            vals = []
            for ts in index:
                r = self.bars.get(pd.Timestamp(ts))
                vals.append(r["d"] if self.covered(r) else np.nan)
        return pd.Series(vals, index=index, dtype=float)


def merge_cvd(df: pd.DataFrame, tick: TickCVD) -> tuple[pd.DataFrame, float]:
    """Add a continuous `cvd` column: tick-based delta where observed, candle proxy elsewhere.
    Returns (df, fraction_of_bars_with_real_tick_delta)."""
    real = tick.delta_for(df.index)
    delta = real.where(real.notna(), volume_delta(df))
    out = df.copy()
    out["cvd"] = delta.cumsum()
    return out, float(real.notna().mean()) if len(df) else 0.0
