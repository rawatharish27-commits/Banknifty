# BNF Big-Move Detector (AI-agent system)

Detects large directional BANKNIFTY moves using:
**Liquidity Sweep -> CHoCH/BOS -> Displacement (+FVG) -> Order-Block retest**, confirmed by **CVD** and **15m bias**.
Signals only. It never places orders.

## Architecture
```
feed.py        closed 5m candles (CSV now, plug your broker into BrokerFeed)
indicators.py  ATR, swing pivots data, FVG, displacement, CVD, 15m bias   (deterministic, causal)
detector.py    state machine -> WATCH / ARMED / ENTRY / TAKE_PROFIT_WARNING / TRADE_CLOSED
agent.py       optional LLM reviewer: CONFIRM or VETO an ENTRY (cannot change any price)
run.py         backtest + live loop, JSONL journal, optional Telegram alerts
test_detector.py  synthetic tests (setup fires, no-sweep doesn't, incremental == batch, session filter)
```
Rule of thumb: **code computes, LLM only judges**. LLMs make arithmetic/level mistakes; the engine does not.

## Run
```
python test_detector.py                              # self-test
python run.py backtest sample_candles.csv            # CSV: datetime,open,high,low,close,volume[,cvd]
export ANTHROPIC_API_KEY=...                         # optional LLM review (model: claude-sonnet-5-5, override with BNF_MODEL)
python run.py backtest your_5m_data.csv --llm
python run.py live --llm                             # after implementing feed.BrokerFeed.get_candles()
```
Run the host in IST. Timestamps = bar OPEN time. Alerts: set TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.

## Angel One live feed
```
pip install smartapi-python pyotp
export ANGEL_API_KEY=... ANGEL_CLIENT_CODE=... ANGEL_PIN=... ANGEL_TOTP_SECRET=...   # TOTP secret, not the 6-digit code
python run.py live --llm                      # auto-picks nearest BANKNIFTY future
python run.py live --expiry 30DEC2026         # or pin an expiry
```
- Futures token resolved from Angel's instrument master (cached `scrip_master.json`, refreshed every 12h, re-resolved daily so expiry roll is handled).
- Polls every closed 5m candle (+8s), only 09:15-15:35 IST on weekdays; drops the still-forming candle; re-logins and retries on errors; a feed error never kills the loop.
- `python test_angel_feed.py` tests it offline with a fake client. It has NOT been run against the live Angel servers.
- Volume from `getCandleData` has no buy/sell split, so by default CVD is a candle-based proxy.

## Tick-level CVD (real order flow) - `--orderflow`
```
pip install smartapi-python pyotp websocket-client
python angel_ticks_probe.py          # run once in market hours: prints 3 raw ticks, confirms field names
python run.py live --orderflow --llm
```
- A background thread subscribes to the futures token in snap-quote mode (SmartWebSocketV2) and classifies each volume chunk
  (change in `volume_trade_for_the_day`) as buy/sell: price at/above best ask = buy, at/below best bid = sell, else mid / tick rule.
- Per-bar deltas are merged into the REST candles as a `cvd` column. Bars the socket did not fully observe (script just started,
  disconnect) fall back to the candle proxy, so the series is always continuous. Deltas persist in `tick_delta.json` across restarts.
- On startup coverage is low, so the first hour mostly uses the proxy; the log prints the % of bars with real tick data.
- Angel sends snapshots (~1/s), not every trade, and gives no trade-side flag, so this is a good estimate, not exchange-grade delta.
- Tests: `python test_tick_cvd.py` (offline). The live websocket path itself has NOT been run against Angel's servers.

## Rules implemented (config.py)
- Sweep: wick beyond last swing, close back inside; valid 25 bars.
- Break: close beyond opposite swing after the sweep.
- Displacement: body >= 1.3 ATR, body/range >= 0.6, within 3 bars of break; FVG required.
- CVD: rising vs 12 bars ago and above its 24-bar EMA (uses `cvd` column if supplied, else volume-delta proxy).
- 15m bias must not oppose. Session 09:30-15:00 IST, square-off 15:15, optional news blackouts.
- Entry on OB retest; SL beyond sweep/OB +0.1 ATR; TP1 1R (SL -> BE), TP2 3R.
- Rejects: risk > 2.5 ATR, < 2R to nearest unswept liquidity, fresh opposing OB within 1 ATR.
- Max 2 signals/day, stop after 2 consecutive SL.

## Caveats (read before going live)
- Tested on synthetic data only. Validate on real BANKNIFTY 5m history and paper trade for weeks.
- Backtest assumes entry at the close of the retest candle; if SL and TP are both inside one candle, SL is assumed first.
  No brokerage, slippage or taxes are modelled.
- Volume-delta CVD is a proxy; use your feed's real CVD if you can.
- Not financial advice.


## Cloud deployment
See `CLOUD_DEPLOYMENT.md`. A Docker/Render background-worker deployment is supplied
(`Dockerfile`, `render.yaml`, `requirements.txt`). Configure broker credentials as
encrypted cloud environment variables. This remains a signal/alert engine; no order
execution is implemented.
