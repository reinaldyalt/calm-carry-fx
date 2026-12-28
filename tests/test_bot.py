import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))
import bind
import main as bot


def test_nonce_shape():
    nonce = bind.nonce_for("predicted-forex-week-01", "acct", "agt_x")
    assert nonce.startswith("mf1:") and len(nonce) == 44
    assert bind.SLUG == "predicted-forex-week-01"
    assert bind.WINDOW == ("2026-12-27T18:38:00Z", "2027-01-04T22:00:00Z")


def test_trend_direction():
    rising = [1.05 + i * 0.001 for i in range(80)]
    falling = [1.15 - i * 0.001 for i in range(80)]
    assert bot.trend_direction(rising) == 1
    assert bot.trend_direction(falling) == -1
    assert bot.trend_direction([1.08] * 80) == 0      # no spread, flat
    assert bot.trend_direction([1.08] * 10) == 0      # thin data, flat


def test_sizing_cap():
    calm = [1.08] * 80
    for direction in (1, -1):
        assert abs(bot.target_notional(100000, direction, calm)) == 3000.0
    assert bot.target_notional(100000, 0, calm) == 0.0
    assert bot.TARGET_WEIGHT * len(bot.PAIRS) <= 0.09
    assert bot.TRANCHE < bot.TARGET_WEIGHT  # build takes several fills


def test_vol_scale_never_levers_up():
    calm = [1.08] * 30
    wild = [1.0, 1.02] * 15
    assert bot.vol_scale(calm) == 1.0
    assert bot.vol_scale(wild) < 1.0


def test_order_tag():
    tag = bot.order_tag("0123abcd", 42)
    assert tag == "mf1.0123abcd.42"
    assert re.match(r"^mf1\.[0-9a-f]{8}\.[0-9]+$", tag)


def test_market_closed_windows():
    assert bot.market_closed("2027-01-01T12:00:00Z")       # New Year closure
    assert bot.market_closed("2026-12-29T22:05:00Z")       # rollover pause
    assert not bot.market_closed("2026-12-29T14:00:00Z")   # open
    assert not bot.market_closed("2027-01-04T20:30:00Z")   # flatten time, open


def test_pairs_are_fx_kraken():
    assert set(bot.PAIRS) == {"EUR-USD.KRAKEN", "GBP-USD.KRAKEN",
                              "AUD-USD.KRAKEN"}
    assert bot.PAIRS["EUR-USD.KRAKEN"][1] == 4.0
    assert bot.PAIRS["AUD-USD.KRAKEN"][1] == 7.0
