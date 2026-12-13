"""Runner.

  python run.py backtest candles.csv [--llm] [--journal signals.jsonl]
  python run.py live [--llm] [--csv tail.csv]       # polls feed every closed 5m candle (IST)

Signals are journalled to JSONL. Optional Telegram alerts: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
The engine NEVER places orders.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import time as dtime, timedelta

import pandas as pd

import agent
import feed
from detector import Detector

SHOW = {"ARMED", "ENTRY", "TAKE_PROFIT_WARNING"}


def journal(path, ev):
    with open(path, "a") as f:
        f.write(json.dumps(ev, default=str) + "\n")


def fmt(ev):
    if ev.get("type") == "TRADE_CLOSED":
        return f"[{ev['ts']}] CLOSED {ev['direction']} {ev['result']}  {ev['r_multiple']:+.2f}R  (entry {ev['entry']} -> {ev['exit']})"
    z = ev.get("entry_zone")
    s = f"[{ev['ts']}] {ev['status']} {ev.get('direction') or ''}  conf={ev['confidence']}"
    if z:
        s += f"  zone={z[0]}-{z[1]}"
    if ev.get("stop_loss"):
        s += f"  SL={ev['stop_loss']}"
    if ev.get("tp1"):
        s += f"  TP1={ev['tp1']} TP2={ev['tp2']}"
    llm = ev.get("llm")
    if llm:
        s += f"  | LLM:{llm['decision']} {llm.get('note', '')}"
    return s + f"\n      {ev['reason']}"


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=10)
    except Exception as exc:
        print("telegram failed:", exc)


def handle(ev, candles, use_llm, jpath, notify=False):
    if use_llm and ev.get("status") == "ENTRY":
        ev = agent.review(ev, candles.loc[:pd.Timestamp(ev["ts"])])
    journal(jpath, ev)
    if ev.get("type") == "TRADE_CLOSED" or ev.get("status") in SHOW or ev.get("llm", {}).get("decision") == "VETO":
        print(fmt(ev))
        if notify:
            telegram(fmt(ev))
    return ev


def summary(trades):
    if not trades:
        print("\nNo closed trades.")
        return
    r = [t["r_multiple"] for t in trades]
    wins = [x for x in r if x > 0]
    worst = cur = 0
    for x in r:
        cur = cur + 1 if x < 0 else 0
        worst = max(worst, cur)
    print(f"\nTrades {len(r)} | win-rate {len(wins) / len(r):.0%} | total {sum(r):+.2f}R | avg {sum(r) / len(r):+.2f}R "
          f"| max consecutive losses {worst}")


def backtest(a):
    df = feed.load_csv(a.csv)
    det = Detector()
    jp = a.journal
    open(jp, "w").close()
    for ev in det.process(df):
        handle(ev, df, a.llm, jp)
    summary(det.trades)


def make_feed(a):
    if a.csv:
        return feed.CSVTailFeed(a.csv)
    if a.broker == "angel":
        if a.orderflow:
            from angel_orderflow import AngelOrderFlowFeed
            return AngelOrderFlowFeed(expiry=a.expiry)
        from angel_feed import AngelFeed
        return AngelFeed(expiry=a.expiry)
    return feed.BrokerFeed()


def live(a):
    from angel_feed import ist_now
    required = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET")
    missing = [k for k in required if not os.environ.get(k)]
    if a.csv is None and a.broker == "angel" and missing:
        raise RuntimeError("Missing required cloud environment variables: " + ", ".join(missing))
    f = make_feed(a)
    det = Detector()
    first = True
    while True:
        now = ist_now()
        in_hours = now.weekday() < 5 and dtime(9, 15) <= now.time() <= dtime(15, 35)
        if in_hours:
            try:
                df = f.get_candles(300)
                events = det.process(df)
                cutoff = df.index[-1]
                for ev in events:
                    if first and pd.Timestamp(ev["ts"]) < cutoff:    # warm-up replay: stay silent
                        continue
                    handle(ev, df, a.llm, a.journal, notify=True)
                if first and hasattr(f, "coverage"):
                    print(f"[cvd] tick coverage so far: {f.coverage:.0%} of bars (rest uses candle proxy)")
                first = False
            except Exception as exc:                                 # never die on a transient feed error
                print(f"[{now:%H:%M:%S}] feed error: {exc}")
        now = ist_now()
        nxt = (now + timedelta(minutes=5 - now.minute % 5)).replace(second=8, microsecond=0)
        time.sleep(max(1, (nxt - now).total_seconds()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backtest")
    b.add_argument("csv")
    b.add_argument("--llm", action="store_true")
    b.add_argument("--journal", default="signals.jsonl")
    lv = sub.add_parser("live")
    lv.add_argument("--csv", default=None)
    lv.add_argument("--broker", default="angel", choices=["angel", "none"])
    lv.add_argument("--expiry", default=None, help="pin a futures expiry, e.g. 30DEC2026 (default: nearest)")
    lv.add_argument("--orderflow", action="store_true", help="real tick-level CVD via SmartWebSocketV2 (needs websocket-client)")
    lv.add_argument("--llm", action="store_true")
    lv.add_argument("--journal", default="signals.jsonl")
    args = ap.parse_args()
    backtest(args) if args.cmd == "backtest" else live(args)
