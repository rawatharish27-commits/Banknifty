# Cloud deployment — BNF Big-Move Detector

## What this deployment does

- Runs the existing BANKNIFTY futures detector continuously as a cloud worker.
- Fetches closed 5-minute Angel One candles and subscribes to SmartWebSocketV2 snapshots for estimated tick CVD.
- Optionally sends ENTRY signals to the configured LLM reviewer (CONFIRM/VETO only).
- Writes the signal/trade journal and tick-CVD persistence file to a persistent cloud disk.
- Sends Telegram alerts when Telegram credentials are configured.
- Restarts automatically under the cloud platform's worker supervision.

## Important limits

- This codebase is a **signal/monitoring engine**. It does not place, modify, or cancel broker orders.
- Tick CVD is an estimate derived from quote snapshots and cumulative volume; it is not exchange-provided aggressor-side data.
- The repository README says live Angel REST/WebSocket connectivity has not been validated against Angel production servers. Offline tests are not proof of live connectivity.
- Strategy tests use synthetic candles. They do not establish profitability or execution quality.
- Do not treat an LLM CONFIRM as a trade guarantee. The deterministic engine remains the source of prices.
- Use a broker-authorized account and comply with broker/API and applicable market rules. Do not put credentials in source code, Git, chat, or this ZIP.

## Deploy on Render

1. Create a private Git repository and upload the contents of this `bnf_agent` folder.
2. In Render, choose **New > Blueprint** and connect that repository. Render reads `render.yaml`.
3. The service is a background worker with a persistent disk mounted at `/var/data`.
4. In the Render service's Environment page, enter the four required Angel One variables:
   - `ANGEL_API_KEY`
   - `ANGEL_CLIENT_CODE`
   - `ANGEL_PIN`
   - `ANGEL_TOTP_SECRET` (the TOTP seed, not a changing six-digit OTP)
5. Optional:
   - `ANTHROPIC_API_KEY` enables the existing LLM review layer.
   - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` enable Telegram alerts.
6. Deploy. Review the worker logs for successful Angel login, instrument resolution, candle retrieval, WebSocket subscription, and CVD coverage.

## Local pre-deploy validation

From this folder:

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

Build the same container locally:

```bash
docker build -t bnf-agent .
```

The container command is configured in the Dockerfile. Do not run multiple replicas of this worker: the strategy state and signal journal are single-process and are not coordinated across replicas.

## Persistent files

- `/var/data/signals.jsonl` — event journal
- `/var/data/tick_delta.json` — recent per-bar tick-CVD data
- `scrip_master.json` — instrument master cache (re-fetched when stale)

## Operational checklist

- Confirm the Angel One API app is active and the account is authorized for the required market-data APIs.
- Confirm WebSocket messages arrive during market hours. The code's tick parser expects `last_traded_price`, `volume_trade_for_the_day`, and best-five quote fields.
- Confirm `tick coverage` is non-zero after the worker has collected enough snapshots. Low coverage means the engine falls back to candle-proxy CVD.
- Check that the worker is running only once.
- Review logs and the JSONL journal daily.
- First run in observation/paper mode; compare signals against actual market data before relying on them.

## What is still required from the account owner

I cannot create the cloud account, accept platform billing, connect a private repository, or enter broker/LLM/Telegram secrets on your behalf. Those steps require your own account access and explicit action. This bundle supplies the deployment configuration; it is not yet deployed to a cloud account.
