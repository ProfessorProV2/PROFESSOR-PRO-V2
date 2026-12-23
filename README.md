# PROFESSOR PRO V2 — Railway

## What this build does
- Reads public OKX Spot and USDT-settled Swap market data.
- Calculates 4H trend and 1H signal scores (0–100).
- Sends Telegram alerts for qualified signals.
- Accepts private Telegram messages such as `BTC`, `ETH`, or `BTC-USDT`.
- Tracks virtual signals and reports TP/SL events.
- Uses one Telegram `getUpdates` polling loop.
- Does not place trades and does not need OKX API keys.

## Railway setup
1. Create a new Railway project and deploy this folder from a GitHub repository.
2. Add a service variable named `BOT_TOKEN` with the Telegram bot token.
3. Optional variables: `SCAN_INTERVAL=300`, `BATCH_SIZE=40`, `MONITOR_INTERVAL=20`.
4. Ensure the service runs as a worker using the included `Procfile`.
5. Start the bot by opening Telegram and sending `/start` to your bot.

## Important persistence note
The bot saves Telegram offset, subscribers, and virtual signals in `professor_state.json`.
Railway's filesystem can be ephemeral. Attach a Railway Volume and set `STATE_FILE`
to a path inside that volume if you want state to survive redeploys/restarts.

## Important limitations
- These are analytical alerts, not executed exchange trades.
- TP/SL monitoring uses confirmed 1-minute candles. If both stop and target fall
  within the same candle, the stop is treated as first (conservative assumption).
- Backtest results from earlier notebook snippets are not included in this live worker.
- Start with a small batch and monitor logs before increasing scan frequency.
