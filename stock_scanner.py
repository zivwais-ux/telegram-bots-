"""Stock market scanner that pushes Telegram alerts.

Polls a watchlist on a short interval, compares live quotes against daily
reference data (previous close, average volume, 52-week range) and pushes a
Telegram message when a ticker trips one of the rules in RULES.

Run with:
    TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python stock_scanner.py
"""

import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

log = logging.getLogger("scanner")

MARKET_TZ = ZoneInfo("America/New_York")

DEFAULT_WATCHLIST = (
    "AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA,AMD,AVGO,NFLX,"
    "COIN,MSTR,PLTR,SOFI,RIVN,LCID,MARA,RIOT,SMCI,ARM,"
    "SPY,QQQ,IWM"
)


def _env_float(name, default):
    return float(os.getenv(name, default))


def _env_int(name, default):
    return int(os.getenv(name, default))


@dataclass
class Config:
    token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    watchlist: tuple = ()
    scan_interval: int = _env_int("SCAN_INTERVAL_SECONDS", 60)
    # A move of this size (vs previous close) fires an alert, and every
    # further step of this size on the same name fires again.
    move_pct: float = _env_float("PRICE_MOVE_PCT", 3.0)
    # Volume pace vs the 20-day average, scaled to the fraction of the
    # session elapsed. 3.0 means "trading at 3x its normal pace".
    volume_spike_x: float = _env_float("VOLUME_SPIKE_X", 3.0)
    gap_pct: float = _env_float("GAP_PCT", 2.0)
    cooldown_minutes: int = _env_int("ALERT_COOLDOWN_MINUTES", 60)
    include_prepost: bool = os.getenv("INCLUDE_PREPOST", "1") == "1"
    db_path: str = os.getenv("SCANNER_DB", "scanner.db")

    @classmethod
    def from_env(cls):
        raw = os.getenv("WATCHLIST", DEFAULT_WATCHLIST)
        tickers = tuple(t.strip().upper() for t in raw.split(",") if t.strip())
        return cls(watchlist=tickers)


@dataclass
class Quote:
    """Live snapshot of one ticker."""

    ticker: str
    price: float
    open_price: float
    volume: float
    session_fraction: float  # 0..1, how much of the regular session has elapsed


@dataclass
class Reference:
    """Daily stats a quote is measured against."""

    prev_close: float
    avg_volume: float
    high_52w: float
    low_52w: float


@dataclass
class Alert:
    ticker: str
    kind: str
    key: str  # dedupe key; the same key won't re-fire during the cooldown
    text: str


# --------------------------------------------------------------------------
# Rules — pure functions, no network. Each takes (quote, reference, config)
# and returns an Alert or None.
# --------------------------------------------------------------------------


def rule_price_move(q, ref, cfg):
    if not ref.prev_close:
        return None
    pct = (q.price - ref.prev_close) / ref.prev_close * 100
    if abs(pct) < cfg.move_pct:
        return None
    # Bucket by step size so a runner keeps alerting as it extends, but a
    # ticker oscillating around the threshold only alerts once.
    step = int(abs(pct) // cfg.move_pct)
    arrow = "🟢" if pct > 0 else "🔴"
    return Alert(
        ticker=q.ticker,
        kind="move",
        key=f"{q.ticker}:move:{'up' if pct > 0 else 'down'}:{step}",
        text=(
            f"{arrow} *{q.ticker}* {pct:+.2f}% on the day\n"
            f"Price {q.price:,.2f} (prev close {ref.prev_close:,.2f})"
        ),
    )


def rule_volume_spike(q, ref, cfg):
    if not ref.avg_volume or q.session_fraction <= 0:
        return None
    expected = ref.avg_volume * q.session_fraction
    if expected <= 0:
        return None
    ratio = q.volume / expected
    if ratio < cfg.volume_spike_x:
        return None
    pct = (q.price - ref.prev_close) / ref.prev_close * 100 if ref.prev_close else 0.0
    return Alert(
        ticker=q.ticker,
        kind="volume",
        key=f"{q.ticker}:volume:{int(ratio // cfg.volume_spike_x)}",
        text=(
            f"📊 *{q.ticker}* volume {ratio:.1f}x normal pace\n"
            f"{q.volume:,.0f} shares vs {expected:,.0f} expected · {pct:+.2f}% today"
        ),
    )


def rule_52w_break(q, ref, cfg):
    if ref.high_52w and q.price > ref.high_52w:
        return Alert(
            ticker=q.ticker,
            kind="52w_high",
            key=f"{q.ticker}:52w_high",
            text=(
                f"🚀 *{q.ticker}* new 52-week high at {q.price:,.2f}\n"
                f"Previous high {ref.high_52w:,.2f}"
            ),
        )
    if ref.low_52w and q.price < ref.low_52w:
        return Alert(
            ticker=q.ticker,
            kind="52w_low",
            key=f"{q.ticker}:52w_low",
            text=(
                f"⚠️ *{q.ticker}* new 52-week low at {q.price:,.2f}\n"
                f"Previous low {ref.low_52w:,.2f}"
            ),
        )
    return None


def rule_gap(q, ref, cfg):
    if not ref.prev_close or not q.open_price:
        return None
    pct = (q.open_price - ref.prev_close) / ref.prev_close * 100
    if abs(pct) < cfg.gap_pct:
        return None
    direction = "up" if pct > 0 else "down"
    return Alert(
        ticker=q.ticker,
        kind="gap",
        key=f"{q.ticker}:gap:{datetime.now(MARKET_TZ):%Y-%m-%d}",
        text=(
            f"↔️ *{q.ticker}* gapped {direction} {abs(pct):.2f}%\n"
            f"Open {q.open_price:,.2f} vs prev close {ref.prev_close:,.2f}"
        ),
    )


RULES = (rule_price_move, rule_volume_spike, rule_52w_break, rule_gap)


def scan(quotes, references, cfg):
    """Run every rule over every quote. Pure — safe to unit test."""
    alerts = []
    for q in quotes:
        ref = references.get(q.ticker)
        if not ref:
            continue
        for rule in RULES:
            try:
                alert = rule(q, ref, cfg)
            except Exception:
                log.exception("rule %s failed on %s", rule.__name__, q.ticker)
                continue
            if alert:
                alerts.append(alert)
    return alerts


# --------------------------------------------------------------------------
# Dedupe state
# --------------------------------------------------------------------------


class AlertLog:
    """Remembers fired alerts across restarts so you don't get spammed."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS fired ("
            "  key TEXT PRIMARY KEY,"
            "  fired_at TIMESTAMP NOT NULL)"
        )
        self.conn.commit()

    def should_fire(self, key, cooldown_minutes):
        row = self.conn.execute(
            "SELECT fired_at FROM fired WHERE key = ?", (key,)
        ).fetchone()
        now = datetime.now(timezone.utc)
        if row:
            last = datetime.fromisoformat(row[0])
            if now - last < timedelta(minutes=cooldown_minutes):
                return False
        self.conn.execute(
            "INSERT INTO fired (key, fired_at) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET fired_at = excluded.fired_at",
            (key, now.isoformat()),
        )
        self.conn.commit()
        return True


# --------------------------------------------------------------------------
# Market data
# --------------------------------------------------------------------------


def session_fraction(now=None):
    """Fraction of the 9:30–16:00 ET regular session that has elapsed."""
    now = now or datetime.now(MARKET_TZ)
    open_at = now.replace(hour=9, minute=30, second=0, microsecond=0)
    close_at = now.replace(hour=16, minute=0, second=0, microsecond=0)
    if now <= open_at:
        return 0.0
    if now >= close_at:
        return 1.0
    return (now - open_at).total_seconds() / (close_at - open_at).total_seconds()


def market_is_open(now=None):
    """Rough check: weekday, 4:00–20:00 ET (includes pre/post market).

    Holidays are not handled — on a holiday the scan just finds nothing new.
    """
    now = now or datetime.now(MARKET_TZ)
    if now.weekday() >= 5:
        return False
    return 4 <= now.hour < 20


def fetch_references(tickers):
    """One year of daily bars → prev close, avg volume, 52-week range."""
    data = yf.download(
        list(tickers),
        period="1y",
        interval="1d",
        group_by="ticker",
        auto_adjust=False,
        progress=False,
        threads=True,
    )
    refs = {}
    for ticker in tickers:
        try:
            df = data[ticker] if len(tickers) > 1 else data
            df = df.dropna(subset=["Close"])
            if len(df) < 2:
                continue
            closes = df["Close"]
            refs[ticker] = Reference(
                prev_close=float(closes.iloc[-1]),
                avg_volume=float(df["Volume"].tail(20).mean()),
                high_52w=float(df["High"].max()),
                low_52w=float(df["Low"].min()),
            )
        except Exception:
            log.warning("no reference data for %s", ticker)
    return refs


def fetch_quotes(tickers, include_prepost):
    """Latest 1-minute bar per ticker, plus cumulative session volume."""
    data = yf.download(
        list(tickers),
        period="1d",
        interval="1m",
        group_by="ticker",
        auto_adjust=False,
        prepost=include_prepost,
        progress=False,
        threads=True,
    )
    frac = session_fraction()
    quotes = []
    for ticker in tickers:
        try:
            df = data[ticker] if len(tickers) > 1 else data
            df = df.dropna(subset=["Close"])
            if df.empty:
                continue
            quotes.append(
                Quote(
                    ticker=ticker,
                    price=float(df["Close"].iloc[-1]),
                    open_price=float(df["Open"].iloc[0]),
                    volume=float(df["Volume"].sum()),
                    session_fraction=frac,
                )
            )
        except Exception:
            log.warning("no quote for %s", ticker)
    return quotes


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------


def send_telegram(cfg, text):
    if not cfg.token or not cfg.chat_id:
        log.warning("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set — printing instead")
        print(text)
        return False
    url = f"https://api.telegram.org/bot{cfg.token}/sendMessage"
    try:
        r = requests.post(
            url,
            data={
                "chat_id": cfg.chat_id,
                "text": text,
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        if r.status_code != 200:
            log.error("telegram error %s: %s", r.status_code, r.text)
            return False
        return True
    except requests.RequestException as exc:
        log.error("telegram request failed: %s", exc)
        return False


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------


def run():
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    cfg = Config.from_env()
    alert_log = AlertLog(cfg.db_path)
    log.info("scanning %d tickers every %ds", len(cfg.watchlist), cfg.scan_interval)
    send_telegram(
        cfg,
        f"📡 Scanner online — watching {len(cfg.watchlist)} tickers\n"
        f"Move ≥{cfg.move_pct}% · Volume ≥{cfg.volume_spike_x}x · Gap ≥{cfg.gap_pct}%",
    )

    references = {}
    refs_stale_after = datetime.min.replace(tzinfo=timezone.utc)

    while True:
        try:
            if not market_is_open():
                log.info("market closed — sleeping 5 min")
                time.sleep(300)
                continue

            now = datetime.now(timezone.utc)
            if now >= refs_stale_after:
                references = fetch_references(cfg.watchlist)
                refs_stale_after = now + timedelta(hours=6)
                log.info("refreshed reference data for %d tickers", len(references))

            quotes = fetch_quotes(cfg.watchlist, cfg.include_prepost)
            for alert in scan(quotes, references, cfg):
                if alert_log.should_fire(alert.key, cfg.cooldown_minutes):
                    log.info("ALERT %s %s", alert.ticker, alert.kind)
                    send_telegram(cfg, alert.text)
        except KeyboardInterrupt:
            log.info("stopping")
            break
        except Exception:
            log.exception("scan cycle failed — continuing")

        time.sleep(cfg.scan_interval)


if __name__ == "__main__":
    run()
