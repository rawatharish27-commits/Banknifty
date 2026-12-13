"""AngelFeed + live tick-level CVD (SmartWebSocketV2, snap-quote mode).

REST gives the official closed 5m OHLCV; a background websocket thread classifies ticks into buy/sell volume
and the result is merged into a `cvd` column that the Detector picks up automatically.

  pip install smartapi-python pyotp websocket-client
Run `python angel_ticks_probe.py` once during market hours to confirm the live message fields on your account.
"""
from __future__ import annotations

import os
import threading
from datetime import time as dtime

from angel_feed import AngelFeed, ist_now
from tick_cvd import TickCVD, merge_cvd

EXCH_TYPE_NFO = 2            # SmartWebSocketV2 exchangeType: 1 NSE_CM, 2 NSE_FO, 3 BSE_CM, 4 BSE_FO, 5 MCX_FO
MODE_SNAP_QUOTE = 3          # 1 LTP, 2 Quote, 3 Snap Quote (adds best-5 bid/ask depth)


class AngelOrderFlowFeed(AngelFeed):
    def __init__(self, *a, persist=None, autostart=True, **kw):
        if persist is None:
            persist = os.environ.get("BNF_TICK_PERSIST", "tick_delta.json")
        super().__init__(*a, **kw)
        self.ticks = TickCVD(persist=persist)
        self.autostart = autostart
        self._thread = None
        self._stop = threading.Event()
        self.coverage = 0.0

    # ------------------------------------------------------------ websocket thread
    def start_ticks(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._ws_loop, daemon=True, name="angel-ticks")
        self._thread.start()

    def stop_ticks(self):
        self._stop.set()
        self.ticks.flush()

    def _in_hours(self) -> bool:
        n = ist_now()
        return n.weekday() < 5 and dtime(9, 10) <= n.time() <= dtime(15, 35)

    def _ws_loop(self):
        try:
            from SmartApi.smartWebSocketV2 import SmartWebSocketV2
        except ImportError:
            print("[ticks] pip install smartapi-python websocket-client  -> falling back to proxy CVD")
            return
        while not self._stop.is_set():
            if not self._in_hours():
                self._stop.wait(60)
                continue
            try:
                if self.client is None or not self.jwt or not self.feed_token:
                    self._login()
                inst = self._instrument()
                args = (self.jwt, os.environ["ANGEL_API_KEY"], os.environ["ANGEL_CLIENT_CODE"], self.feed_token)
                try:
                    sws = SmartWebSocketV2(*args, max_retry_attempt=3, retry_strategy=1, retry_delay=5)
                except TypeError:                                    # older SDK without retry kwargs
                    sws = SmartWebSocketV2(*args)

                def on_open(wsapp):
                    sws.subscribe("bnfcvd01", MODE_SNAP_QUOTE,
                                  [{"exchangeType": EXCH_TYPE_NFO, "tokens": [inst["token"]]}])
                    print(f"[ticks] subscribed {inst['symbol']} (token {inst['token']})")

                def on_data(wsapp, message):
                    if isinstance(message, dict):
                        self.ticks.on_tick(message)

                def on_error(wsapp, error):
                    print("[ticks] error:", error)

                def on_close(wsapp, *a):
                    print("[ticks] closed")

                sws.on_open, sws.on_data, sws.on_error, sws.on_close = on_open, on_data, on_error, on_close
                sws.connect()                                        # blocks until the socket closes
            except Exception as exc:
                print(f"[ticks] {type(exc).__name__}: {exc}")
            self.client = None                                       # force fresh login (token may have expired)
            self.jwt = self.feed_token = None
            self._stop.wait(5)

    # ------------------------------------------------------------ candles + cvd
    def get_candles(self, n: int = 300):
        if self.autostart:
            self.start_ticks()
        df = super().get_candles(n)
        df, self.coverage = merge_cvd(df, self.ticks)
        return df
