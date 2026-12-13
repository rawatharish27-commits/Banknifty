"""Angel One (SmartAPI) candle feed for the BNF Big-Move Detector.

Setup
  pip install smartapi-python pyotp
  export ANGEL_API_KEY=...            # from smartapi.angelone.in  (create an app)
  export ANGEL_CLIENT_CODE=...        # your Angel One client id
  export ANGEL_PIN=...                # login PIN / password
  export ANGEL_TOTP_SECRET=...        # the TOTP *secret* shown when you enable TOTP (not the 6-digit code)
Never hard-code these or commit them to git.

Returns CLOSED 5m candles only, index = bar OPEN time (IST, naive), columns open/high/low/close/volume.
Futures token is resolved automatically from Angel's public instrument master (nearest unexpired BANKNIFTY FUT),
or pin one with AngelFeed(expiry="30DEC2026").
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd

SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_Files/files/OpenAPIScripMaster.json"
BAR = pd.Timedelta(minutes=5)


def ist_now() -> datetime:
    """Naive datetime in IST, independent of host timezone / tzdata."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _load_scrip_master(cache="scrip_master.json", max_age_h=12) -> list[dict]:
    if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < max_age_h * 3600:
        with open(cache) as f:
            return json.load(f)
    with urllib.request.urlopen(SCRIP_MASTER_URL, timeout=60) as r:
        raw = r.read()
    with open(cache, "wb") as f:
        f.write(raw)
    return json.loads(raw)


def pick_future(master: list[dict], name: str, today: datetime, exchange="NFO", expiry: str | None = None) -> dict:
    """Nearest unexpired index future (or the exact `expiry`, e.g. '30DEC2026')."""
    best = None
    for x in master:
        if x.get("exch_seg") != exchange or x.get("instrumenttype") != "FUTIDX" or x.get("name") != name:
            continue
        try:
            exp = datetime.strptime(x["expiry"].upper(), "%d%b%Y")
        except Exception:
            continue
        if expiry:
            if x["expiry"].upper() == expiry.upper():
                return x
            continue
        if exp.date() >= today.date() and (best is None or exp < best[0]):
            best = (exp, x)
    if expiry or best is None:
        raise LookupError(f"No {name} future found" + (f" for expiry {expiry}" if expiry else ""))
    return best[1]


class AngelFeed:
    def __init__(self, name="BANKNIFTY", expiry: str | None = None, exchange="NFO", history_days=7,
                 client=None, scrip_master: list[dict] | None = None, now_fn=ist_now):
        self.name, self.expiry, self.exchange = name, expiry, exchange
        self.history_days = history_days
        self.client = client                      # injectable for tests
        self._master = scrip_master
        self.now_fn = now_fn
        self._inst = None
        self._inst_day = None
        self.jwt = None
        self.feed_token = None

    # ---------------------------------------------------------------- auth
    def _login(self):
        try:
            from SmartApi import SmartConnect
            import pyotp
        except ImportError as exc:
            raise ImportError("pip install smartapi-python pyotp") from exc
        key, code = os.environ["ANGEL_API_KEY"], os.environ["ANGEL_CLIENT_CODE"]
        pin, secret = os.environ["ANGEL_PIN"], os.environ["ANGEL_TOTP_SECRET"]
        client = SmartConnect(api_key=key)
        res = client.generateSession(code, pin, pyotp.TOTP(secret).now())
        if not res or not res.get("status"):
            raise RuntimeError(f"Angel login failed: {res.get('message') if res else 'no response'}")
        self.client = client
        self.jwt = (res.get("data") or {}).get("jwtToken")           # needed by the websocket feed
        try:
            self.feed_token = client.getfeedToken()
        except Exception:
            self.feed_token = (res.get("data") or {}).get("feedToken")

    # ---------------------------------------------------------------- instrument
    def _instrument(self) -> dict:
        today = self.now_fn()
        if self._inst is None or self._inst_day != today.date():     # re-resolve daily (handles expiry roll)
            if self._master is None:
                self._master = _load_scrip_master()
            self._inst = pick_future(self._master, self.name, today, self.exchange, self.expiry)
            self._inst_day = today.date()
        return self._inst

    # ---------------------------------------------------------------- data
    def _fetch(self, params: dict) -> list:
        last_err = None
        for attempt in range(3):
            try:
                if self.client is None:
                    self._login()
                res = self.client.getCandleData(params)
                if res and res.get("status") and res.get("data") is not None:
                    return res["data"]
                last_err = f"{(res or {}).get('errorcode')} {(res or {}).get('message')}"
            except Exception as exc:                                   # network / SDK errors
                last_err = f"{type(exc).__name__}: {exc}"
            self.client = None if os.environ.get("ANGEL_API_KEY") else self.client   # force re-login next try
            time.sleep(0.5 * (attempt + 1))                            # also respects Angel's rate limit
        raise RuntimeError(f"Angel getCandleData failed: {last_err}")

    def get_candles(self, n: int = 300) -> pd.DataFrame:
        inst = self._instrument()
        now = self.now_fn()
        frm = (now - timedelta(days=self.history_days)).replace(hour=9, minute=15, second=0, microsecond=0)
        rows = self._fetch({
            "exchange": self.exchange, "symboltoken": inst["token"], "interval": "FIVE_MINUTE",
            "fromdate": frm.strftime("%Y-%m-%d %H:%M"), "todate": now.strftime("%Y-%m-%d %H:%M"),
        })
        if not rows:
            raise RuntimeError("Angel returned no candles (market holiday / bad token?)")
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        ts = pd.to_datetime(df["ts"])
        if getattr(ts.dt, "tz", None) is not None:
            ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        df.index = pd.DatetimeIndex(ts, name="datetime")
        df = df.drop(columns="ts").astype(float).sort_index()
        df = df[~df.index.duplicated(keep="last")]
        df = df[df.index + BAR <= pd.Timestamp(now)]                   # drop the still-forming candle
        return df.tail(n)
