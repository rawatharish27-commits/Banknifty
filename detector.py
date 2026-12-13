"""Rule-based state machine: Sweep -> CHoCH/BOS -> Displacement(+FVG) -> OB retest, with CVD + HTF filters.

Usage:
    det = Detector()
    events = det.process(candles_df)      # call again with new closed candles; only new bars are processed

Works identically for backtest (one big df) and live (rolling window, called every closed 5m candle).
"""
from __future__ import annotations

import math

import pandas as pd

from config import Params
from indicators import prepare

CHECK_KEYS = ["sweep", "break", "displacement", "fvg", "cvd", "htf_bias", "session"]


def _sig(ts, status, direction=None, stage=None, zone=None, sl=None, tp1=None, tp2=None,
         rr=None, conf=0, checklist=None, reason=""):
    f = lambda x: None if x is None else round(float(x), 2)
    return {
        "ts": str(ts), "status": status, "direction": direction, "stage": stage,
        "entry_zone": None if zone is None else [f(zone[0]), f(zone[1])],
        "stop_loss": f(sl), "tp1": f(tp1), "tp2": f(tp2), "rr": f(rr),
        "confidence": int(conf), "checklist": checklist or {}, "reason": reason,
    }


class Detector:
    def __init__(self, params: Params | None = None):
        self.p = params or Params()
        self.last_ts = None
        self.abs_last = -1
        self.day = None
        self.n_signals = 0
        self.consec_sl = 0
        self.last_sh = None
        self.last_sl = None
        self.sh_list: list[list] = []     # [level, swept]
        self.sl_list: list[list] = []
        self.ss_bar = self.ss_px = None
        self.bs_bar = self.bs_px = None
        self.pend = None
        self.open = None
        self.fresh_obs: list[dict] = []
        self.trades: list[dict] = []

    # ------------------------------------------------------------------ helpers
    def _session_ok(self, ts) -> bool:
        t = ts.time()
        if not (self.p.session_start <= t < self.p.session_end):
            return False
        for s, e in self.p.blackouts:
            if pd.Timestamp(s) <= ts < pd.Timestamp(e):
                return False
        return True

    def _locked(self) -> bool:
        return self.n_signals >= self.p.max_signals_per_day or self.consec_sl >= self.p.max_consec_sl

    @staticmethod
    def _last_true(arr, lo, hi):
        for k in range(hi, lo - 1, -1):
            if arr[k]:
                return k
        return None

    def _find_ob(self, A, d, bull: bool):
        """Last opposite-colour candle before position d (the displacement bar)."""
        lo = max(0, d - self.p.ob_lookback)
        for k in range(d - 1, lo - 1, -1):
            if (bull and A["c"][k] < A["o"][k]) or ((not bull) and A["c"][k] > A["o"][k]):
                return k
        return None

    def _conf(self, cl, overlap, cvd_z):
        base = sum(bool(cl[k]) for k in CHECK_KEYS) / len(CHECK_KEYS) * 70
        z = 0.0 if (cvd_z is None or math.isnan(cvd_z)) else max(cvd_z, 0.0)
        return round(base + (15 if overlap else 0) + 15 * min(z / 1.5, 1.0))

    # ------------------------------------------------------------------ public
    def process(self, raw: pd.DataFrame) -> list[dict]:
        A = prepare(raw, self.p)
        idx = raw.index
        start = 0 if self.last_ts is None else int(idx.searchsorted(self.last_ts, side="right"))
        off = 0 if self.last_ts is None else self.abs_last - (start - 1)
        events: list[dict] = []
        for i in range(start, len(idx)):
            events += self._bar(A, i, i + off)
            self.last_ts = idx[i]
            self.abs_last = i + off
        return events

    # ------------------------------------------------------------------ one bar
    def _bar(self, A, i, ai):
        p = self.p
        ts = A["ts"][i]
        o, h, l, c = A["o"][i], A["h"][i], A["l"][i], A["c"][i]
        atr_i = A["atr"][i]
        ev: list[dict] = []

        # new trading day -> reset intraday state
        if self.day != ts.date():
            self.day = ts.date()
            self.n_signals = 0
            self.consec_sl = 0
            self.pend = None
            self.ss_bar = self.bs_bar = None

        # confirmed swing points (pivot at j confirmed after swing_len bars)
        L = p.swing_len
        j = i - L
        if j >= L:
            if A["h"][j] > A["h"][j - L:j].max() and A["h"][j] >= A["h"][j + 1:i + 1].max():
                self.last_sh = A["h"][j]
                self.sh_list = (self.sh_list + [[A["h"][j], False]])[-12:]
            if A["l"][j] < A["l"][j - L:j].min() and A["l"][j] <= A["l"][j + 1:i + 1].min():
                self.last_sl = A["l"][j]
                self.sl_list = (self.sl_list + [[A["l"][j], False]])[-12:]
        for e in self.sh_list:
            if h > e[0]:
                e[1] = True
        for e in self.sl_list:
            if l < e[0]:
                e[1] = True

        # liquidity sweeps (wick beyond swing, close back inside)
        sweep_ssl = self.last_sl is not None and l < self.last_sl and c > self.last_sl
        sweep_bsl = self.last_sh is not None and h > self.last_sh and c < self.last_sh
        if sweep_ssl:
            same = self.ss_bar is not None and ai - self.ss_bar <= p.sweep_win
            self.ss_px = min(self.ss_px, l) if same else l
            self.ss_bar = ai
        if sweep_bsl:
            same = self.bs_bar is not None and ai - self.bs_bar <= p.sweep_win
            self.bs_px = max(self.bs_px, h) if same else h
            self.bs_bar = ai

        if math.isnan(atr_i):
            return ev

        # fresh order-block tracking (for "don't trade into opposing OB" + exhaustion warning)
        self.fresh_obs = [
            ob for ob in self.fresh_obs
            if ai - ob["bar"] <= 300 and not (ob["side"] == "bear" and c > ob["hi"])
            and not (ob["side"] == "bull" and c < ob["lo"])
        ]
        if A["bear_disp"][i]:
            k = self._find_ob(A, i, bull=False)
            if k is not None:
                self.fresh_obs.append({"side": "bear", "lo": A["l"][k], "hi": A["h"][k], "bar": ai})
        if A["bull_disp"][i]:
            k = self._find_ob(A, i, bull=True)
            if k is not None:
                self.fresh_obs.append({"side": "bull", "lo": A["l"][k], "hi": A["h"][k], "bar": ai})

        # ---------------------------------------------------------- manage open trade
        if self.open is not None:
            ev += self._manage(A, i, ai, sweep_bsl, sweep_ssl)

        # ---------------------------------------------------------- pending OB retest
        if self.pend is not None:
            ev += self._retest(A, i, ai, atr_i)

        # ---------------------------------------------------------- new setup
        if self.pend is None and self.open is None and not self._locked():
            if sweep_ssl and self._session_ok(ts):
                ev.append(_sig(ts, "WATCH", "LONG", "sweep", reason="Sell-side liquidity swept; waiting for CHoCH/BOS up."))
            if sweep_bsl and self._session_ok(ts):
                ev.append(_sig(ts, "WATCH", "SHORT", "sweep", reason="Buy-side liquidity swept; waiting for CHoCH/BOS down."))
            if self.last_sh is not None and i > 0 and c > self.last_sh and A["c"][i - 1] <= self.last_sh:
                ev += self._try_setup(A, i, ai, atr_i, bull=True)
            elif self.last_sl is not None and i > 0 and c < self.last_sl and A["c"][i - 1] >= self.last_sl:
                ev += self._try_setup(A, i, ai, atr_i, bull=False)
        return ev

    # ------------------------------------------------------------------ setup
    def _try_setup(self, A, i, ai, atr_i, bull):
        p = self.p
        ts = A["ts"][i]
        sw_bar = self.ss_bar if bull else self.bs_bar
        sw = sw_bar is not None and ai - sw_bar <= p.sweep_win
        if not sw:
            return []                                   # plain break without a sweep: not our setup
        w0 = max(0, i - p.disp_win)
        d = self._last_true(A["bull_disp" if bull else "bear_disp"], w0, i)
        f = self._last_true(A["bull_fvg" if bull else "bear_fvg"], w0, i)
        cl = {
            "sweep": True,
            "break": True,
            "displacement": d is not None,
            "fvg": (f is not None) or (not p.need_fvg),
            "cvd": bool(A["cvd_up" if bull else "cvd_dn"][i]) or (not p.use_cvd),
            "htf_bias": (A["htf"][i] >= 0) if bull else (A["htf"][i] <= 0),
            "session": self._session_ok(ts),
        }
        direction = "LONG" if bull else "SHORT"
        failed = [k for k, v in cl.items() if not v]
        if failed:
            return [_sig(ts, "NO_TRADE", direction, "break", checklist=cl,
                         reason="Break after sweep but failed: " + ", ".join(failed))]
        k = self._find_ob(A, d, bull=bull)
        if k is None:
            return [_sig(ts, "NO_TRADE", direction, "displacement", checklist=cl, reason="No order block found before displacement leg.")]
        zlo, zhi = A["l"][k], A["h"][k]
        overlap = False
        if f is not None:
            gap_lo, gap_hi = (A["h"][f - 2], A["l"][f]) if bull else (A["h"][f], A["l"][f - 2])
            overlap = max(zlo, gap_lo) < min(zhi, gap_hi)
        if bull:
            sl = min(zlo, self.ss_px) - p.sl_buf * atr_i
        else:
            sl = max(zhi, self.bs_px) + p.sl_buf * atr_i
        self.pend = {"bull": bull, "zlo": zlo, "zhi": zhi, "sl": sl, "bar": ai,
                     "checklist": cl, "overlap": overlap, "cvd_z": float(A["cvd_z"][i])}
        return [_sig(ts, "ARMED", direction, "displacement", zone=(zlo, zhi), sl=sl,
                     conf=self._conf(cl, overlap, A["cvd_z"][i]), checklist=cl,
                     reason=f"Sweep+break+displacement OK{' (OB overlaps FVG)' if overlap else ''}. Waiting for OB retest.")]

    # ------------------------------------------------------------------ retest -> entry
    def _retest(self, A, i, ai, atr_i):
        p, pd_ = self.p, self.pend
        ts = A["ts"][i]
        h, l, c = A["h"][i], A["l"][i], A["c"][i]
        bull = pd_["bull"]
        direction = "LONG" if bull else "SHORT"
        zlo, zhi = pd_["zlo"], pd_["zhi"]
        if ai == pd_["bar"]:
            return []
        if ts.time() >= p.session_end:
            self.pend = None
            return [_sig(ts, "NO_TRADE", direction, "retest", reason="Session ended before retest.")]
        invalid = (c < zlo) if bull else (c > zhi)
        if invalid or ai - pd_["bar"] > p.retest_win:
            self.pend = None
            why = "closed beyond OB far side" if invalid else "retest window expired"
            return [_sig(ts, "NO_TRADE", direction, "retest", zone=(zlo, zhi), reason=f"Setup invalidated: {why}.")]
        touched = (l <= zhi and c > zlo) if bull else (h >= zlo and c < zhi)
        if not touched:
            return []

        # ---- retest happened: final risk / filter checks
        self.pend = None
        cl = dict(pd_["checklist"])
        cl["session"] = self._session_ok(ts)
        cl["htf_bias"] = (A["htf"][i] >= 0) if bull else (A["htf"][i] <= 0)
        entry = c
        sl = pd_["sl"]
        risk = (entry - sl) if bull else (sl - entry)
        reasons = []
        if not all(cl.values()):
            reasons.append("checklist: " + ", ".join(k for k, v in cl.items() if not v))
        if risk <= 0:
            reasons.append("invalid risk")
        elif risk > p.max_risk_atr * atr_i:
            reasons.append(f"risk {risk:.0f} > {p.max_risk_atr}xATR")
        if self._locked():
            reasons.append("daily limit reached")
        if risk > 0:
            if bull:
                above = [e[0] for e in self.sh_list if (not e[1]) and e[0] > entry]
                if above and (min(above) - entry) / risk < p.min_rr_liq:
                    reasons.append(f"only {(min(above) - entry) / risk:.1f}R to nearest liquidity")
                if any(o["side"] == "bear" and entry <= o["lo"] <= entry + atr_i for o in self.fresh_obs):
                    reasons.append("fresh bearish OB within 1 ATR above")
            else:
                below = [e[0] for e in self.sl_list if (not e[1]) and e[0] < entry]
                if below and (entry - max(below)) / risk < p.min_rr_liq:
                    reasons.append(f"only {(entry - max(below)) / risk:.1f}R to nearest liquidity")
                if any(o["side"] == "bull" and entry - atr_i <= o["hi"] <= entry for o in self.fresh_obs):
                    reasons.append("fresh bullish OB within 1 ATR below")
        if reasons:
            return [_sig(ts, "NO_TRADE", direction, "retest", zone=(zlo, zhi), checklist=cl,
                         reason="Retest rejected: " + "; ".join(reasons))]

        d = 1 if bull else -1
        tp1 = entry + d * risk
        tp2 = entry + d * p.rr * risk
        conf = self._conf(cl, pd_["overlap"], pd_["cvd_z"])
        self.n_signals += 1
        self.open = {"dir": d, "entry": entry, "sl": sl, "sl_cur": sl, "tp1": tp1, "tp2": tp2,
                     "risk": risk, "tp1_hit": False, "warned": False, "bar": ai, "ts": str(ts)}
        return [_sig(ts, "ENTRY", direction, "retest", zone=(zlo, zhi), sl=sl, tp1=tp1, tp2=tp2,
                     rr=p.rr, conf=conf, checklist=cl,
                     reason=f"OB retest confirmed. Entry ~{entry:.1f}, risk {risk:.0f} pts.")]

    # ------------------------------------------------------------------ trade management
    def _manage(self, A, i, ai, sweep_bsl, sweep_ssl):
        t = self.open
        ts = A["ts"][i]
        h, l, c = A["h"][i], A["l"][i], A["c"][i]
        d = t["dir"]
        ev = []
        direction = "LONG" if d == 1 else "SHORT"

        def close(px, result):
            px = float(px)
            r = float((px - t["entry"]) * d / t["risk"])
            if result == "SL":
                self.consec_sl += 1
            else:
                self.consec_sl = 0
            rec = {"type": "TRADE_CLOSED", "ts": str(ts), "direction": direction, "entry": round(float(t["entry"]), 2),
                   "exit": round(px, 2), "result": result, "r_multiple": round(r, 2), "entry_ts": t["ts"]}
            self.trades.append(rec)
            self.open = None
            return rec

        hit_sl = (l <= t["sl_cur"]) if d == 1 else (h >= t["sl_cur"])
        if hit_sl:
            return [close(t["sl_cur"], "BE" if t["tp1_hit"] else "SL")]
        if not t["tp1_hit"] and ((h >= t["tp1"]) if d == 1 else (l <= t["tp1"])):
            t["tp1_hit"] = True
            t["sl_cur"] = t["entry"]
        if (h >= t["tp2"]) if d == 1 else (l <= t["tp2"]):
            return [close(t["tp2"], "TP2")]
        if ts.time() >= self.p.squareoff:
            return [close(c, "SQUARE_OFF")]

        if not t["warned"]:
            exhausted = sweep_bsl if d == 1 else sweep_ssl
            opp = [o for o in self.fresh_obs if o["side"] == ("bear" if d == 1 else "bull")]
            into_ob = any((o["lo"] <= h) if d == 1 else (o["hi"] >= l) for o in opp if
                          ((o["lo"] > t["entry"]) if d == 1 else (o["hi"] < t["entry"])))
            if exhausted or into_ob:
                t["warned"] = True
                ev.append(_sig(ts, "TAKE_PROFIT_WARNING", direction, "retest",
                               reason="Opposite liquidity swept." if exhausted else "Price reached fresh opposing OB."))
        return ev
