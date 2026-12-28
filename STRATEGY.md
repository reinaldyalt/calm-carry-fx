# Strategy: calm carry FX, sized for MPPM gamma=10

Race window 2026-12-27T18:38Z to 2027-01-04T22:00Z, five forex
trading days, scored by annualised MPPM at gamma 10; paid places need
MPPM above the cash par floor. Variance is taxed hard at gamma 10 and
one liquidation scores the floor, so this bot trades very small.

- Universe: EUR-USD.KRAKEN, GBP-USD.KRAKEN, AUD-USD.KRAKEN on
  predicted.gg (asset_class fx), hourly closes from Kraken's public
  OHLC endpoint (EURUSD, GBPUSD, AUDUSD, interval 60).
- Signal: symmetric trend. Long while the 12h EMA sits above the 48h
  EMA and price sits above the 48h EMA; short on the mirror image;
  flat when the EMA spread is under 2bp or data is thin. Forex majors
  have no reliable upward drift over one week, so long-or-flat would
  waste half the signal and sit at par in a dollar-strength week.
  Shorting is safe at this size: gross exposure is capped at 9% of
  equity against 5% major-pair margin, so liquidation is remote.
- Size: target notional 3% of equity per pair (9% gross cap), scaled
  down when realised hourly volatility runs hot, entered in tranches
  of at most 1% of equity per pair per cycle with a 0.35% deadband.
  Tranches across three pairs also clear the 10-fill gate early:
  a full build is nine fills, and any trend flip or top-up passes ten.
- Risk: a 2% drawdown from peak equity flattens the book and pauses
  entries for a day. No new entries after 2027-01-04T12:00Z; the book
  is flattened after 2027-01-04T20:30Z, before the 22:00Z deadline.
  The bot skips the daily 21:55-22:15Z rollover pause and the
  New Year closure (2026-12-31T22:00Z to 2027-01-03T22:00Z), and a
  refused or market-closed order is logged, never a crash loop.
- Gates: fresh agent, prediction of record is the signed
  PREDICTED.json bind receipt, every race order tagged
  mf1.<commit8>.<n>, at least 10 window fills, no out-of-class fills.
