# telegram-bots

## Stock scanner bot (`stock_scanner.py`)

Polls a watchlist of tickers and pushes a Telegram message when a stock does
something worth looking at.

### What it alerts on

| Rule | Fires when | Default |
|---|---|---|
| Price move | % change vs previous close crosses the threshold, and again on every further step | 3% |
| Volume spike | Volume is running N× its 20-day average, scaled to how much of the session has elapsed | 3× |
| 52-week break | Price takes out the 52-week high or low | — |
| Gap | Session open gapped away from the previous close | 2% |

Alerts are deduped in SQLite (`scanner.db`) with a cooldown, so a stock that
sits just over a threshold alerts once, not every minute — and a restart
doesn't replay the day's alerts.

### Setup

```bash
pip install -r requirements.txt

export TELEGRAM_BOT_TOKEN=...   # from @BotFather
export TELEGRAM_CHAT_ID=...     # from @userinfobot
python stock_scanner.py
```

### Configuration (all optional, via environment)

| Variable | Default | Meaning |
|---|---|---|
| `WATCHLIST` | ~23 large caps, movers and index ETFs | Comma-separated tickers |
| `SCAN_INTERVAL_SECONDS` | `60` | Seconds between scans |
| `PRICE_MOVE_PCT` | `3.0` | Price-move threshold and step size |
| `VOLUME_SPIKE_X` | `3.0` | Volume pace multiple |
| `GAP_PCT` | `2.0` | Gap threshold |
| `ALERT_COOLDOWN_MINUTES` | `60` | Minimum gap before the same alert repeats |
| `INCLUDE_PREPOST` | `1` | Include pre/post-market bars |
| `SCANNER_DB` | `scanner.db` | Dedupe state file |

The loop sleeps outside 4:00–20:00 ET and on weekends. Market holidays aren't
in the calendar; on those days it scans and finds nothing.

### Tests

```bash
python -m pytest test_stock_scanner.py -q
```

The rules are pure functions, so the tests cover them with no network access.

### Speed, honestly

This will not get you information before everybody else. It reads Yahoo
Finance, where quotes are delayed (typically ~15 minutes on many exchanges) and
1-minute bars are the finest granularity available. Firms that trade on speed
pay for colocated direct exchange feeds measured in microseconds — that is a
different category of system, not a tuning knob on this one.

What this bot is actually good for: catching moves in names you'd otherwise not
be watching, minutes after they start, without staring at a screen. If you want
lower latency later, the upgrade path is a paid real-time feed (Polygon.io,
Alpaca, IEX Cloud) behind `fetch_quotes()` — the rules and alerting don't
change.

### Adding a rule

Write a function taking `(quote, reference, config)` that returns an `Alert` or
`None`, then add it to `RULES`. Give the alert a `key` that identifies "this
same situation" so the dedupe layer can do its job.

## Lead form bot (`app.py`)

Flask form that captures leads into SQLite and pings Telegram on each
submission. Run with `python app.py` (port 5001 by default).
