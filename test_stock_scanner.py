"""Tests for the scanner rules and dedupe. No network required."""

import os
import tempfile
from datetime import datetime

from zoneinfo import ZoneInfo

from stock_scanner import (
    AlertLog,
    Config,
    Quote,
    Reference,
    market_is_open,
    rule_52w_break,
    rule_gap,
    rule_price_move,
    rule_volume_spike,
    scan,
    session_fraction,
)

ET = ZoneInfo("America/New_York")
CFG = Config(watchlist=("TEST",))


def quote(price=100.0, open_price=100.0, volume=1_000_000, frac=0.5):
    return Quote("TEST", price, open_price, volume, frac)


def ref(prev_close=100.0, avg_volume=2_000_000, high=120.0, low=80.0):
    return Reference(prev_close, avg_volume, high, low)


def test_price_move_fires_above_threshold():
    assert rule_price_move(quote(price=104), ref(), CFG) is not None
    assert rule_price_move(quote(price=96), ref(), CFG) is not None


def test_price_move_quiet_below_threshold():
    assert rule_price_move(quote(price=102), ref(), CFG) is None


def test_price_move_buckets_by_step():
    a = rule_price_move(quote(price=104), ref(), CFG)  # +4% -> step 1
    b = rule_price_move(quote(price=105), ref(), CFG)  # +5% -> step 1, same key
    c = rule_price_move(quote(price=107), ref(), CFG)  # +7% -> step 2, new key
    assert a.key == b.key
    assert c.key != a.key


def test_price_move_direction_keys_differ():
    up = rule_price_move(quote(price=104), ref(), CFG)
    down = rule_price_move(quote(price=96), ref(), CFG)
    assert up.key != down.key


def test_volume_spike_uses_session_pace():
    # Half the session elapsed, avg 2M -> 1M expected. 4M traded = 4x pace.
    assert rule_volume_spike(quote(volume=4_000_000, frac=0.5), ref(), CFG) is not None
    # Same 4M over a full session is only 2x -> below the 3x threshold.
    assert rule_volume_spike(quote(volume=4_000_000, frac=1.0), ref(), CFG) is None


def test_volume_spike_ignores_premarket_zero_fraction():
    assert rule_volume_spike(quote(volume=9_000_000, frac=0.0), ref(), CFG) is None


def test_52w_break():
    assert rule_52w_break(quote(price=121), ref(), CFG).kind == "52w_high"
    assert rule_52w_break(quote(price=79), ref(), CFG).kind == "52w_low"
    assert rule_52w_break(quote(price=100), ref(), CFG) is None


def test_gap():
    assert rule_gap(quote(open_price=103), ref(), CFG) is not None
    assert rule_gap(quote(open_price=97), ref(), CFG) is not None
    assert rule_gap(quote(open_price=101), ref(), CFG) is None


def test_missing_reference_is_survivable():
    assert rule_price_move(quote(), ref(prev_close=0), CFG) is None
    assert rule_volume_spike(quote(), ref(avg_volume=0), CFG) is None


def test_scan_skips_tickers_without_reference():
    alerts = scan([quote()], {}, CFG)
    assert alerts == []


def test_scan_can_return_multiple_alerts_per_ticker():
    q = quote(price=125, open_price=104, volume=9_000_000, frac=0.5)
    alerts = scan([q], {"TEST": ref()}, CFG)
    kinds = {a.kind for a in alerts}
    assert kinds == {"move", "volume", "52w_high", "gap"}


def test_alert_log_dedupes_within_cooldown():
    path = os.path.join(tempfile.mkdtemp(), "state.db")
    alog = AlertLog(path)
    assert alog.should_fire("TEST:move:up:1", 60) is True
    assert alog.should_fire("TEST:move:up:1", 60) is False
    assert alog.should_fire("TEST:move:up:2", 60) is True


def test_alert_log_survives_restart():
    path = os.path.join(tempfile.mkdtemp(), "state.db")
    assert AlertLog(path).should_fire("K", 60) is True
    assert AlertLog(path).should_fire("K", 60) is False


def test_alert_log_refires_after_cooldown():
    path = os.path.join(tempfile.mkdtemp(), "state.db")
    alog = AlertLog(path)
    assert alog.should_fire("K", 60) is True
    assert alog.should_fire("K", 0) is True  # zero cooldown -> always eligible


def test_session_fraction():
    assert session_fraction(datetime(2026, 7, 24, 9, 0, tzinfo=ET)) == 0.0
    assert session_fraction(datetime(2026, 7, 24, 16, 30, tzinfo=ET)) == 1.0
    mid = session_fraction(datetime(2026, 7, 24, 12, 45, tzinfo=ET))
    assert 0.49 < mid < 0.51


def test_market_is_open():
    assert market_is_open(datetime(2026, 7, 24, 10, 0, tzinfo=ET)) is True  # Friday
    assert market_is_open(datetime(2026, 7, 24, 5, 0, tzinfo=ET)) is True  # premarket
    assert market_is_open(datetime(2026, 7, 24, 22, 0, tzinfo=ET)) is False
    assert market_is_open(datetime(2026, 7, 25, 10, 0, tzinfo=ET)) is False  # Saturday
