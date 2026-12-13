"""Connectivity probe: prints the first few raw SmartWebSocketV2 messages for the BANKNIFTY future.
Run during market hours:  python angel_ticks_probe.py
Confirms the field names (last_traded_price, volume_trade_for_the_day, best_5_buy_data ...) that tick_cvd.py relies on."""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from angel_feed import AngelFeed
from SmartApi.smartWebSocketV2 import SmartWebSocketV2

feed = AngelFeed()
feed._login()
inst = feed._instrument()
print("instrument:", inst["symbol"], inst["token"])
sws = SmartWebSocketV2(feed.jwt, os.environ["ANGEL_API_KEY"], os.environ["ANGEL_CLIENT_CODE"], feed.feed_token)
count = {"n": 0}
done = threading.Event()


def on_open(ws):
    sws.subscribe("probe0001", 3, [{"exchangeType": 2, "tokens": [inst["token"]]}])


def on_data(ws, msg):
    count["n"] += 1
    print(f"--- message {count['n']} ---")
    print(json.dumps(msg, indent=1, default=str)[:1500])
    if count["n"] >= 3:
        sws.close_connection()
        done.set()


sws.on_open, sws.on_data = on_open, on_data
sws.on_error = lambda ws, e: print("error:", e)
sws.on_close = lambda ws, *a: print("closed")
threading.Thread(target=sws.connect, daemon=True).start()
done.wait(60) or print("no ticks within 60s (market closed?)")
