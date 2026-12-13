"""Deterministic indicator layer. Everything here is causal (no look-ahead).

Input: DataFrame indexed by bar OPEN time (IST, naive), columns
open, high, low, close, volume and optionally cvd (real CVD from your feed).
"""
import numpy as np
import pandas as pd

from config import Params


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def volume_delta(df: pd.DataFrame) -> pd.Series:
    """Proxy for per-bar delta when tick-level CVD is unavailable."""
    rng = (df["high"] - df["low"]).clip(lower=1e-9)
    return df["volume"] * (2 * df["close"] - df["high"] - df["low"]) / rng


def htf_bias(df: pd.DataFrame, rule: str, plen: int) -> np.ndarray:
    """+1 bullish (HH+HL), -1 bearish (LH+LL), 0 neutral, on higher timeframe.

    Uses only completed HTF bars: an HTF bar is usable from its END time.
    Assumes 5-minute bars stamped with bar open time.
    """
    agg = df.resample(rule, label="left", closed="left").agg(
        {"high": "max", "low": "min", "open": "first", "close": "last"}
    )
    agg = agg.dropna(subset=["open"])
    if len(agg) == 0:
        return np.zeros(len(df))
    h, l = agg["high"].to_numpy(), agg["low"].to_numpy()
    n = len(agg)
    bias = np.zeros(n)
    ph, pl = [], []
    for k in range(n):
        j = k - plen
        if j >= plen:
            if h[j] > h[j - plen:j].max() and h[j] >= h[j + 1:k + 1].max():
                ph.append(h[j])
            if l[j] < l[j - plen:j].min() and l[j] <= l[j + 1:k + 1].min():
                pl.append(l[j])
        if len(ph) >= 2 and len(pl) >= 2:
            if ph[-1] > ph[-2] and pl[-1] > pl[-2]:
                bias[k] = 1
            elif ph[-1] < ph[-2] and pl[-1] < pl[-2]:
                bias[k] = -1
    step = pd.Timedelta(rule)
    avail_from = agg.index + step                       # HTF bar usable once it has closed
    s = pd.Series(bias, index=avail_from)
    s = s[~s.index.duplicated(keep="last")]
    bar_close = df.index + (df.index[1] - df.index[0]) if len(df) > 1 else df.index
    out = s.reindex(s.index.union(bar_close)).ffill().reindex(bar_close).fillna(0.0)
    return out.to_numpy()


def prepare(raw: pd.DataFrame, p: Params) -> dict:
    """Compute all per-bar arrays used by the detector."""
    cols = ["open", "high", "low", "close", "volume"] + (["cvd"] if "cvd" in raw.columns else [])
    df = raw[cols].astype(float)
    a = atr(df, p.atr_len)
    body = (df["close"] - df["open"]).abs()
    rng = (df["high"] - df["low"]).clip(lower=1e-9)
    big = (body >= p.disp_mult * a) & (body / rng >= p.body_ratio)
    bull_disp = (df["close"] > df["open"]) & big
    bear_disp = (df["close"] < df["open"]) & big
    bull_fvg = df["low"] > df["high"].shift(2)
    bear_fvg = df["high"] < df["low"].shift(2)

    delta = volume_delta(df)
    cv = df["cvd"] if "cvd" in df.columns else delta.cumsum()
    cvd_ema = cv.ewm(span=p.cvd_len * 2, adjust=False).mean()
    cvd_up = (cv > cv.shift(p.cvd_len)) & (cv > cvd_ema)
    cvd_dn = (cv < cv.shift(p.cvd_len)) & (cv < cvd_ema)
    dstd = delta.rolling(100, min_periods=20).std() * np.sqrt(p.cvd_len)
    cvd_z = (cv - cv.shift(p.cvd_len)) / dstd

    def b(s):
        return s.fillna(False).to_numpy(dtype=bool)

    return {
        "ts": df.index,
        "o": df["open"].to_numpy(), "h": df["high"].to_numpy(),
        "l": df["low"].to_numpy(), "c": df["close"].to_numpy(),
        "atr": a.to_numpy(),
        "bull_disp": b(bull_disp), "bear_disp": b(bear_disp),
        "bull_fvg": b(bull_fvg), "bear_fvg": b(bear_fvg),
        "cvd_up": b(cvd_up), "cvd_dn": b(cvd_dn),
        "cvd_z": cvd_z.to_numpy(),
        "htf": htf_bias(df, p.htf_rule, p.htf_pivot),
    }
