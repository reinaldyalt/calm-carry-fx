"""Calm Carry FX: low-gross trend bot for predicted-forex-week-01.

Runs outside the make.fun sandbox, on the entrant's own machine, against
predicted.gg paper forex. One cycle per invocation (ONCE=1) or a loop.

Sizing is built for MPPM at gamma 10, which taxes variance hard: target
notional is 3% of equity per pair (9% gross cap), each pair follows its
hourly EMA trend long or short (forex majors have no weekly drift worth
betting one way on), entries are tranched at 1% of equity per cycle, and
a 2% peak drawdown flattens the book for a day. Every race order is
tagged mf1.<commit8>.<n> with asset_class fx.

Env: CT_API_KEY, RACE_COMMIT8 required. Optional: BOT_STATE_PATH,
POLL_INTERVAL_SEC, DRY_RUN=1 (print orders, send nothing), ONCE=1.
"""

from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = "calm-carry-fx/1.0"
# predicted.gg symbol -> (Kraken OHLC pair, min_qty). Fractional qty is
# accepted (qty_increment 1e-8 on all three pairs when listed).
PAIRS = {
    "EUR-USD.KRAKEN": ("EURUSD", 4.0),
    "GBP-USD.KRAKEN": ("GBPUSD", 4.0),
    "AUD-USD.KRAKEN": ("AUDUSD", 7.0),
}
TARGET_WEIGHT = 0.03    # target notional per pair, share of equity
assert TARGET_WEIGHT * len(PAIRS) <= 0.09  # gross cap vs 5% major margin
TRANCHE = 0.01          # most equity one order may add in one cycle
DEADBAND = 0.0035       # ignore target gaps below this share of equity
DRAWDOWN_STOP = 0.02    # flatten and pause a day past this peak drawdown
MIN_SPREAD = 0.0002     # EMA spread under 2bp counts as no trend
NO_NEW_ENTRIES_AFTER = "2027-01-04T12:00:00Z"
FLATTEN_AFTER = "2027-01-04T20:30:00Z"
# Market closure: Thu 2026-12-31 17:00 New York to Sun 2027-01-03 17:00.
CLOSED_FROM = "2026-12-31T22:00:00Z"
CLOSED_UNTIL = "2027-01-03T22:00:00Z"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def http_json(url, payload=None, key=""):
    headers = {"Accept": "application/json", "User-Agent": UA}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = "Bearer " + key
    last = None
    for attempt in range(4):
        req = Request(url, data=data, headers=headers,
                      method="POST" if payload is not None else "GET")
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            if exc.code < 500:
                raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc
            last = RuntimeError(f"HTTP {exc.code} {url}: {body}")
        except (URLError, ConnectionError, TimeoutError,
                http.client.HTTPException) as exc:
            # Order POSTs are idempotent on client_order_id, so retrying
            # after a dropped connection cannot double-fill.
            last = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed {url}: {last}")


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def hourly_closes(kraken_pair):
    """Recent hourly closes from Kraken's public OHLC endpoint."""
    doc = http_json("https://api.kraken.com/0/public/OHLC"
                    f"?pair={kraken_pair}&interval=60")
    if doc.get("error"):
        raise RuntimeError(f"kraken {kraken_pair}: {doc['error']}")
    closes = []
    for name, rows in (doc.get("result") or {}).items():
        if name == "last":
            continue
        for row in rows or []:
            try:
                closes.append(float(row[4]))
            except (IndexError, TypeError, ValueError):
                continue
    return closes[-120:]


def trend_direction(closes):
    """+1 long, -1 short, 0 flat: fast/slow EMA and price must agree."""
    if len(closes) < 30 or closes[-1] <= 0:
        return 0
    fast, slow = ema(closes, 12), ema(closes, 48)
    if abs(fast - slow) / closes[-1] < MIN_SPREAD:
        return 0
    if fast > slow and closes[-1] > slow:
        return 1
    if fast < slow and closes[-1] < slow:
        return -1
    return 0


def realised_vol(closes):
    """Per-hour return stdev over the last day, as a rough risk gauge."""
    tail = closes[-25:]
    rets = [math.log(b / a) for a, b in zip(tail, tail[1:]) if a > 0 and b > 0]
    if len(rets) < 8:
        return 0.0
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def vol_scale(closes):
    """Halve size when hourly vol runs hot; never lever up when calm."""
    vol = realised_vol(closes)
    if vol <= 0.0015:
        return 1.0
    return max(0.35, 0.0015 / vol)


def target_notional(equity, direction, closes):
    """Signed target notional in USD for one pair."""
    return direction * equity * TARGET_WEIGHT * vol_scale(closes)


def order_tag(commit8, seq):
    return f"mf1.{commit8}.{seq}"


def market_closed(now):
    """True in the New Year closure or the daily rollover pause.

    Rollover is 16:55-17:15 New York, i.e. 21:55-22:15 UTC in winter.
    """
    if CLOSED_FROM <= now < CLOSED_UNTIL:
        return True
    hhmm = now[11:16]
    return "21:55" <= hhmm < "22:15"


class Bot:
    def __init__(self):
        self.key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        self.dry = os.environ.get("DRY_RUN", "") == "1"
        if not self.key and not self.dry:
            raise RuntimeError("CT_API_KEY is required")
        if not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        self.state_path = Path(os.environ.get(
            "BOT_STATE_PATH", str(Path.home() / ".calm-carry-fx-state.json")))
        self.state = self._load()

    def _load(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {"seq": int(time.time()), "peak_equity": 0.0,
                    "paused_until": 0, "orders_sent": 0}

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.state_path)

    def send(self, order):
        self.state["seq"] += 1
        self.state["orders_sent"] = self.state.get("orders_sent", 0) + 1
        self._save()  # persist seq before sending: never reuse a client_order_id
        order["client_order_id"] = order_tag(self.commit8, self.state["seq"])
        order.setdefault("asset_class", "fx")
        order.setdefault("type", "market")
        order.setdefault("time_in_force", "gtc")
        if self.dry:
            print("DRY", json.dumps(order))
            return {"order": {"status": "dry-run"}}
        result = http_json(API + "/v1/orders", payload=order, key=self.key)
        status = (result.get("order") or {}).get("status", "?")
        print(f"order {order['client_order_id']} {order['side']} "
              f"{order['symbol']} qty={order.get('qty')} -> {status}", flush=True)
        return result

    def cycle(self):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if market_closed(now):
            print(f"{now} forex market closed (rollover/New Year), skipped")
            return
        account = http_json(API + "/v1/account", key=self.key) if not self.dry \
            else {"equity": "100000"}
        equity = float(account.get("equity") or 0)
        if equity <= 0 or not math.isfinite(equity):
            # NaN equity would slip past a plain <= 0 check and poison
            # every target/tranche computation for the cycle.
            raise RuntimeError("equity unavailable")
        positions = {}
        if not self.dry:
            for item in http_json(API + "/v1/positions", key=self.key).get("items", []):
                positions[item["symbol"]] = item
        peak = max(self.state.get("peak_equity", 0.0), equity)
        self.state["peak_equity"] = peak
        paused = time.time() < self.state.get("paused_until", 0)
        if peak and equity < peak * (1 - DRAWDOWN_STOP) and not paused:
            print(f"drawdown stop: equity {equity:.0f} vs peak {peak:.0f}")
            self.state["paused_until"] = time.time() + 24 * 3600
            paused = True
        flatten = now >= FLATTEN_AFTER or paused
        entries_open = not flatten and now < NO_NEW_ENTRIES_AFTER
        for symbol, (kraken_pair, min_qty) in PAIRS.items():
            try:
                self._pair(symbol, kraken_pair, min_qty, equity,
                           positions.get(symbol, {}), entries_open)
            except Exception as exc:
                # A refused order (market closed, volume cap, pair left
                # the list) skips this pair this cycle; never crash-loop.
                print(f"{symbol}: skipped ({exc})", file=sys.stderr, flush=True)
        self._save()

    def _pair(self, symbol, kraken_pair, min_qty, equity, held, entries_open):
        held_qty = float(held.get("qty") or 0)
        closes = hourly_closes(kraken_pair)
        if not closes:
            print(f"{symbol}: no prices, skipped")
            return
        price = closes[-1]
        if price <= 0 or not math.isfinite(price):
            # Stale/degenerate feed tick: sizing and qty divide by price,
            # so a zero/NaN/inf print must never reach order math.
            print(f"{symbol}: invalid price {price!r}, skipped")
            return
        direction = trend_direction(closes)
        target = target_notional(equity, direction, closes) if entries_open else 0.0
        # Signed current notional: market_value when marked, else qty*price.
        current = float(held["market_value"]) if held.get("market_value") \
            else held_qty * price
        gap = target - current
        print(f"{symbol} px={price:.5f} trend={direction:+d} "
              f"held=${current:.0f} target=${target:.0f}")
        if abs(gap) < equity * DEADBAND:
            return
        # A gap that only reduces or closes the position trades in full;
        # opening or adding is tranched and never crosses through zero.
        reducing = current != 0 and (gap * current < 0)
        notional = abs(gap)
        if not reducing or notional > abs(current):
            notional = min(notional, equity * TRANCHE)
            if reducing:
                notional = min(notional, abs(current))
        qty = notional / price
        if qty < min_qty:
            # Below the pair minimum: only worth sending as a full close.
            if held_qty and abs(gap) >= abs(current) * 0.99:
                qty = abs(held_qty)
            else:
                print(f"{symbol}: qty {qty:.2f} below min {min_qty}, skipped")
                return
        side = "buy" if gap > 0 else "sell"
        self.send({"symbol": symbol, "side": side, "qty": f"{qty:.4f}"})


def main():
    bot = Bot()
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "1800")))
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep the loop alive across API hiccups
            print(f"cycle error: {exc}", file=sys.stderr, flush=True)
        if os.environ.get("ONCE", "") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
