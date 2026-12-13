"""Candle feed adapters.  The engine only needs: a DataFrame of CLOSED 5m candles indexed by bar OPEN time (IST, naive),
columns open, high, low, close, volume (+ optional cvd).

Implement BrokerFeed.get_candles() for your broker (Zerodha Kite / Upstox / Angel / Dhan / TradingView webhook ...).
"""
from __future__ import annotations

import pandas as pd


def load_csv(path: str) -> pd.DataFrame:
    """CSV columns: datetime,open,high,low,close,volume[,cvd]   (datetime = bar OPEN time, IST)."""
    df = pd.read_csv(path, parse_dates=["datetime"]).set_index("datetime").sort_index()
    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is not None:
        df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
    return df[~df.index.duplicated(keep="last")]


class BrokerFeed:
    """Fill this in. Must return only CLOSED candles (drop the currently forming one)."""

    def __init__(self, symbol: str = "BANKNIFTY Dec FUT"):
        self.symbol = symbol

    def get_candles(self, n: int = 300) -> pd.DataFrame:
        raise NotImplementedError(
            "Connect your broker API here and return the last n closed 5m candles "
            "(index = bar open time IST, columns open/high/low/close/volume)."
        )


class CSVTailFeed:
    """Re-reads a CSV that another process keeps appending to (handy for testing the live loop)."""

    def __init__(self, path: str):
        self.path = path

    def get_candles(self, n: int = 300) -> pd.DataFrame:
        return load_csv(self.path).tail(n)
